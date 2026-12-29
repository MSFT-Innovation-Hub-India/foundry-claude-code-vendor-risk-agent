"""Authenticated clients for external services. Tools call these; the model never does."""

import os
import re

from azure.core.credentials_async import AsyncTokenCredential

from errors import SourceError

PROJECT = re.compile(r"https://([a-z0-9-]+)\.services\.ai\.azure\.com/api/projects/[A-Za-z0-9_-]+/?\Z")


def project_url(endpoint: str) -> str:
    if not PROJECT.fullmatch(endpoint):
        raise ValueError("Configure a Microsoft Foundry project HTTPS endpoint.")
    return endpoint.rstrip("/")


async def bearer(credential: AsyncTokenCredential, scope: str) -> dict[str, str]:
    token = await credential.get_token(scope)
    return {"Authorization": f"Bearer {token.token}"}


def gateway_config() -> tuple[str, str, str]:
    url = os.getenv("TPRM_MCP_URL", "")
    auth_mode = os.getenv("TPRM_MCP_AUTH", "entra")
    if not url:
        raise SourceError("Configure the vendor gateway before querying vendor records.")
    if auth_mode == "anonymous":
        return url, "", auth_mode
    if auth_mode != "entra":
        raise SourceError("TPRM_MCP_AUTH must be 'entra' or 'anonymous'.")
    scope = os.getenv("TPRM_MCP_SCOPE", "")
    if not scope:
        raise SourceError("Configure the Entra-protected vendor gateway's audience scope.")
    return url, scope, auth_mode
