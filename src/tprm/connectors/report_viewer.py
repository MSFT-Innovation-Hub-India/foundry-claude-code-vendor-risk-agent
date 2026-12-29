import re
from urllib.parse import urlsplit

import httpx

from connectors.network import tls_verify


async def publish_report(host: str, html: str, title: str) -> str:
    parsed = urlsplit(host)
    if (parsed.scheme != "https" or not parsed.hostname
            or not parsed.hostname.endswith(".azurecontainerapps.io")
            or parsed.netloc != parsed.hostname or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment):
        raise ValueError("Invalid report viewer URL.")
    base = f"https://{parsed.hostname}"
    async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False, verify=tls_verify()) as client:
        response = await client.post(f"{base}/reports", json={"html": html, "title": title})
        response.raise_for_status()
        data = response.json()
    if not isinstance(data, dict):
        raise ValueError("Invalid report viewer response.")
    report_id = data.get("id")
    if not isinstance(report_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", report_id):
        raise ValueError("Invalid report viewer response.")
    url = f"{base}/r/{report_id}"
    if data.get("url") != url:
        raise ValueError("Report viewer returned an unexpected URL.")
    return url
