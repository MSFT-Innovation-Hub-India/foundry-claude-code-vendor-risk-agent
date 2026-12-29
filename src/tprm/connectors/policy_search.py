"""Reads the approved policy library from Azure AI Search and verifies its integrity."""

import asyncio
import hashlib
import re

from azure.core.credentials_async import AsyncTokenCredential
import httpx

from connectors import bearer
from connectors.network import tls_verify
from errors import SourceError

POLICIES = (
    "01_tprm_policy_overview.md",
    "02_control_domains.md",
    "03_control_requirements_by_tier.md",
    "04_risk_scoring_methodology.md",
    "05_incident_and_sla_adjustments.md",
    "06_recommendation_thresholds.md",
    "07_report_standards.md",
)
SEARCH_SCOPE = "https://search.azure.com/.default"


async def policy_search(credential: AsyncTokenCredential, endpoint: str, store: str) -> dict[str, str]:
    if not re.fullmatch(r"https://[a-z0-9-]+\.search\.windows\.net/?", endpoint):
        raise SourceError("A valid Azure AI Search endpoint is required.")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,126}[a-z0-9]", store) or "--" in store:
        raise SourceError("A valid policy search index is required.")
    url = f"{endpoint.rstrip('/')}/indexes/{store}/docs/search"
    try:
        async with asyncio.timeout(45), httpx.AsyncClient(
            headers=await bearer(credential, SEARCH_SCOPE), timeout=12, trust_env=False,
            verify=tls_verify(),
        ) as client:
            async def search(name: str) -> str:
                response = await client.post(url, params={"api-version": "2024-07-01"}, json={
                    "search": "*", "filter": f"source eq '{name}'",
                    "orderby": "ordinal asc", "top": 100,
                })
                response.raise_for_status()
                rows = response.json()["value"]
                if not rows or len(rows) != rows[0]["chunk_count"]:
                    raise SourceError(f"Policy search returned an incomplete document: {name}.")
                if any(row["source"] != name or row["ordinal"] != i or
                       row["chunk_count"] != len(rows) or row["sha256"] != rows[0]["sha256"] or
                       row["revision"] != rows[0]["revision"] for i, row in enumerate(rows)):
                    raise SourceError(f"Policy search returned inconsistent chunks: {name}.")
                text = "".join(row["content"] for row in rows)
                if len(text) > 8_000 or hashlib.sha256(text.encode("utf-8")).hexdigest() != rows[0]["sha256"]:
                    raise SourceError(f"Policy search failed integrity checks: {name}.")
                return text

            texts = await asyncio.gather(*(search(name) for name in POLICIES))
            return dict(zip(POLICIES, texts, strict=True))
    except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError) as exc:
        raise SourceError("Unable to retrieve the approved TPRM policy library.") from exc
