"""Create a dedicated Azure AI Search index from a pinned upstream policy snapshot."""

import base64
import hashlib
import json
import os
import subprocess
import time

from azure.identity import AzureCliCredential
import httpx

from connectors.policy_search import POLICIES

REVISION = "8c4fb573bc5febdcb4b270591114460e32683e99"
INDEX = f"tprm-claude-policies-{REVISION[:8]}"
API = "2024-07-01"
CHUNK_SIZE = 1200


def chunks(name: str, text: str) -> list[dict]:
    parts = [text[i:i + CHUNK_SIZE] for i in range(0, len(text), CHUNK_SIZE)]
    if not parts:
        raise ValueError(f"{name} is empty")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return [{
        "id": f"{name[:-3]}-{i:04d}", "source": name, "ordinal": i,
        "chunk_count": len(parts), "content": part, "sha256": digest,
        "revision": REVISION,
    } for i, part in enumerate(parts)]


def fetch(name: str) -> str:
    path = f"repos/MSFT-Innovation-Hub-India/foundry-vendor-risk-agent/contents/knowledge/{name}?ref={REVISION}"
    result = subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True)
    data = json.loads(result.stdout)
    if data["encoding"] != "base64":
        raise ValueError(f"Unexpected encoding for {name}")
    return base64.b64decode(data["content"]).decode("utf-8")


def main() -> None:
    endpoint = os.environ["TPRM_SEARCH_ENDPOINT"].rstrip("/")
    if not endpoint.startswith("https://") or not endpoint.endswith(".search.windows.net"):
        raise ValueError("Configure an Azure AI Search HTTPS endpoint.")
    documents = [chunk for name in POLICIES for chunk in chunks(name, fetch(name))]
    fields = [
        {"name": "id", "type": "Edm.String", "key": True},
        {"name": "source", "type": "Edm.String", "filterable": True},
        {"name": "ordinal", "type": "Edm.Int32", "sortable": True},
        {"name": "chunk_count", "type": "Edm.Int32"},
        {"name": "content", "type": "Edm.String", "searchable": True},
        {"name": "sha256", "type": "Edm.String"},
        {"name": "revision", "type": "Edm.String"},
    ]
    token = AzureCliCredential().get_token("https://search.azure.com/.default")
    with httpx.Client(base_url=endpoint, headers={"Authorization": f"Bearer {token.token}"},
                      params={"api-version": API}, timeout=30, trust_env=False) as client:
        existing = client.get(f"/indexes/{INDEX}")
        if existing.status_code != 404:
            existing.raise_for_status()
            raise RuntimeError("The target index already exists; refusing to overwrite it.")
        response = client.post("/indexes", json={"name": INDEX, "fields": fields})
        response.raise_for_status()
        response = client.post(f"/indexes/{INDEX}/docs/index", json={
            "value": [{"@search.action": "upload", **doc} for doc in documents],
        })
        response.raise_for_status()
        if not all(row["status"] for row in response.json()["value"]):
            raise RuntimeError("One or more policy chunks could not be indexed.")
        for _ in range(20):
            response = client.post(f"/indexes/{INDEX}/docs/search", json={"search": "*", "top": 1000})
            response.raise_for_status()
            rows = response.json()["value"]
            if len(rows) == len(documents):
                by_id = {row["id"]: {key: row[key] for key in doc}
                         for doc in documents for row in rows if row["id"] == doc["id"]}
                if all(by_id.get(doc["id"]) == doc for doc in documents):
                    print(f"Indexed and verified {len(documents)} chunks from {len(POLICIES)} documents in {INDEX}.")
                    return
            time.sleep(2)
        raise RuntimeError("The index did not return every exact policy chunk before the deadline.")


if __name__ == "__main__":
    main()
