"""Reads system-of-record vendor data from the MCP gateway (Entra or explicitly anonymous)."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date
import json
import re
from urllib.parse import urlsplit

from azure.core.credentials_async import AsyncTokenCredential
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from connectors import bearer
from connectors.network import tls_verify
from errors import SourceError


def gateway_url(endpoint: str) -> str:
    url = urlsplit(endpoint)
    if (url.scheme != "https" or not url.hostname or url.username or url.password or
            url.query or url.fragment or not url.path.strip("/")):
        raise ValueError("Configure the trusted MCP HTTPS endpoint without embedded credentials.")
    return endpoint


def decode_result(result):
    if result.isError:
        raise SourceError("The vendor facts service reported a tool error.")
    payload = result.structuredContent
    if isinstance(payload, dict) and set(payload) == {"result"}:
        return payload["result"]
    if payload is not None:
        return payload
    if not result.content:
        return []
    if not all(item.type == "text" for item in result.content):
        raise SourceError("Unexpected response from the vendor facts service.")
    rows = [json.loads(item.text) for item in result.content]
    return rows[0] if len(rows) == 1 else rows


async def with_gateway(
    credential: AsyncTokenCredential, endpoint: str, scope: str,
    work: Callable[[ClientSession], Awaitable], *, auth_mode: str = "entra",
):
    """Run `work` inside one explicitly configured MCP session."""
    endpoint = gateway_url(endpoint)
    if auth_mode not in ("entra", "anonymous"):
        raise SourceError("The vendor gateway authentication mode is invalid.")
    if auth_mode == "entra" and not re.fullmatch(r"(?:api://|https://)[^?#\s]+/\.default", scope):
        raise SourceError("Configure the MCP gateway's Entra application scope.")
    try:
        headers = await bearer(credential, scope) if auth_mode == "entra" else {}
        async with asyncio.timeout(55), httpx.AsyncClient(
            headers=headers,
            timeout=15, trust_env=False, verify=tls_verify(),
        ) as http:
            async with streamable_http_client(endpoint, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as mcp:
                    await mcp.initialize()
                    return await work(mcp)
    except SourceError:
        raise
    except (ExceptionGroup, httpx.HTTPError, TimeoutError, KeyError, TypeError, ValueError) as exc:
        errors: list[BaseException] = [exc]
        while errors:
            error = errors.pop()
            if isinstance(error, SourceError):
                raise SourceError(str(error)) from exc
            if isinstance(error, BaseExceptionGroup):
                errors.extend(error.exceptions)
        raise SourceError("Unable to retrieve vendor facts from the MCP service.") from exc


async def list_gateway_tools(
    credential: AsyncTokenCredential, endpoint: str, scope: str, *, auth_mode: str = "entra",
) -> list:
    async def work(mcp):
        return (await mcp.list_tools()).tools

    return await with_gateway(credential, endpoint, scope, work, auth_mode=auth_mode)


async def call_gateway_tool(
    credential: AsyncTokenCredential, endpoint: str, scope: str, name: str, args: dict,
    *, auth_mode: str = "entra",
):
    async def work(mcp):
        return decode_result(await mcp.call_tool(name, args))

    return await with_gateway(credential, endpoint, scope, work, auth_mode=auth_mode)


async def vendor_facts(
    credential: AsyncTokenCredential, endpoint: str, scope: str, vendor: str, as_of: date,
    *, auth_mode: str = "entra",
) -> dict:
    """Fixed fact set for an assessment, checked to belong to one vendor."""
    async def work(mcp):
        async def call(name: str, args: dict):
            return decode_result(await mcp.call_tool(name, args))

        if re.fullmatch(r"V?\d{1,9}", vendor, re.IGNORECASE):
            vendor_id = int(vendor.lstrip("Vv"))
        else:
            matches = await call("list_vendors", {"name_like": vendor})
            if isinstance(matches, dict) and "VendorId" in matches:
                matches = [matches]
            if not isinstance(matches, list):
                raise SourceError("Unexpected vendor lookup response.")
            exact = [row for row in matches if row["VendorName"].casefold() == vendor.casefold()]
            matches = exact or matches
            if len(matches) != 1 or (not exact and len(matches) >= 25):
                raise SourceError("Vendor name is not unique or was not found. Supply the vendor ID.")
            vendor_id = matches[0]["VendorId"]
        args = {"vendor_id": vendor_id}
        profile = await call("get_vendor_profile", args)
        if isinstance(profile, list) and len(profile) == 1:
            profile = profile[0]
        if (not isinstance(profile, dict) or type(profile.get("VendorId")) is not int
                or profile["VendorId"] != vendor_id or not isinstance(profile.get("VendorName"), str)
                or not profile["VendorName"].strip()):
            raise SourceError("Vendor profile not found or does not match the requested vendor.")
        facts = {"profile": profile}
        for key, tool, extra in (
            ("incidents", "get_incident_history", {"since": f"{max(as_of.year - 3, 1):04}-01-01"}),
            ("breaches", "get_sla_breaches", {"window_months": 24}),
            ("prior", "get_prior_assessments", {}),
            ("spend", "get_spend_history", {}),
        ):
            rows = await call(tool, {**args, **extra})
            if isinstance(rows, dict) and rows:
                rows = [rows]
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise SourceError("Vendor facts returned an invalid row set.")
            if any("VendorId" in row and (
                type(row["VendorId"]) is not int or row["VendorId"] != vendor_id
            ) for row in rows):
                raise SourceError("Vendor history contains records for a different vendor.")
            if len(rows) >= 500:
                raise SourceError("Vendor history reached the source row cap; the result may be incomplete.")
            facts[key] = rows
        return facts

    return await with_gateway(credential, endpoint, scope, work, auth_mode=auth_mode)
