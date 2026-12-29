"""Invoke the hosted demo and exchange files using a signed-in Azure CLI identity."""

import argparse
import json
from pathlib import Path
import re
import sys

from azure.identity import AzureCliCredential
import httpx

PROJECT = re.compile(r"https://[a-z0-9-]+\.services\.ai\.azure\.com/api/projects/[A-Za-z0-9_-]+/?\Z")
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\Z")


class Demo:
    def __init__(self, client: httpx.Client, endpoint: str, agent: str):
        if not PROJECT.fullmatch(endpoint) or not IDENTIFIER.fullmatch(agent):
            raise ValueError("Invalid Foundry project URL or agent name.")
        self.client = client
        self.endpoint = f"{endpoint.rstrip('/')}/agents/{agent}/endpoint"

    def request(self, method, path, *, params=None, **kwargs):
        if not re.fullmatch(r"/[A-Za-z0-9_:/-]+", path):
            raise ValueError("Invalid API path.")
        response = self.client.request(method, self.endpoint + path,
                                       params={"api-version": "v1", **(params or {})}, **kwargs)
        response.raise_for_status()
        return response

    def session(self):
        return self.request("POST", "/sessions", json={}).json()["agent_session_id"]

    def invoke(self, session, text, *, timeout=240):
        with self.client.stream(
            "POST", self.endpoint + "/protocols/openai/responses",
            params={"api-version": "v1"}, headers={"Accept": "text/event-stream"},
            json={"input": text, "agent_session_id": session, "stream": True},
            timeout=httpx.Timeout(timeout, connect=15),
        ) as response:
            response.raise_for_status()
            payload = []
            for line in response.iter_lines():
                if line.startswith("data:"):
                    payload.append(line[5:].lstrip(" "))
                elif not line and payload:
                    data = "\n".join(payload)
                    payload.clear()
                    if data == "[DONE]":
                        break
                    event = json.loads(data)
                    if event["type"] == "response.completed":
                        return "\n".join(
                            part["text"] for item in event["response"]["output"]
                            for part in item.get("content", []) if part["type"] == "output_text"
                        )
                    if event["type"] in {"error", "response.failed", "response.incomplete"}:
                        raise RuntimeError(f"Agent response ended with {event['type']}.")
        raise RuntimeError("The response stream ended before the assessment completed.")

    def file(self, session, name, *, data=None):
        if not IDENTIFIER.fullmatch(session) or not FILENAME.fullmatch(name):
            raise ValueError("Invalid session ID or filename.")
        path = f"/sessions/{session}/files/content"
        if data is not None:
            return self.request("PUT", path, content=data, params={"path": name},
                                headers={"Content-Type": "application/octet-stream"})
        return self.request("GET", path, params={"path": name}).content

    def sandbox_test(self):
        sessions = []
        try:
            first = self.session()
            sessions.append(first)
            second = self.session()
            sessions.append(second)
            marker = "blue heron 42"
            for session, prompt, expected in (
                (first, f"sandbox write {marker}", "Sandbox marker saved."),
                (first, "sandbox read", f"Sandbox marker: {marker}"),
                (second, "sandbox read", "No sandbox marker in this session."),
            ):
                if expected != self.invoke(session, prompt).strip():
                    raise RuntimeError(f"Sandbox behavior did not match for {prompt!r}.")
            if self.file(first, "tprm-sandbox-demo.txt").decode("utf-8") != marker:
                raise RuntimeError("The authenticated session file download did not match the saved marker.")
            try:
                self.file(second, "tprm-sandbox-demo.txt")
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 404:
                    raise
            else:
                raise RuntimeError("The fresh session unexpectedly exposed the marker file.")
            self.request("POST", f"/sessions/{first}:stop")
            if self.invoke(first, "sandbox read").strip() != f"Sandbox marker: {marker}":
                raise RuntimeError("The session did not retain its marker across stop/resume.")
        finally:
            for session in sessions:
                self.request("DELETE", f"/sessions/{session}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--agent", default="tprm-claude")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("sandbox-test")
    assess = sub.add_parser("assess")
    assess.add_argument("vendor")
    assess.add_argument("questionnaire", type=Path)
    assess.add_argument("--report", type=Path, required=True)
    options = parser.parse_args()
    credential = AzureCliCredential()
    token = credential.get_token("https://ai.azure.com/.default")
    with httpx.Client(headers={"Authorization": f"Bearer {token.token}"}, timeout=240, trust_env=False) as http:
        demo = Demo(http, options.endpoint, options.agent)
        if options.action == "sandbox-test":
            demo.sandbox_test()
            print("Passed: session write, read, isolation, stop/resume.")
            return
        if options.report.exists():
            raise ValueError("Report output already exists; choose a different filename.")
        with options.questionnaire.open("rb") as file:
            data = file.read(2_000_001)
        if not 0 < len(data) <= 2_000_000:
            raise ValueError("Questionnaire must be nonempty and no larger than 2 MB.")
        session = demo.session()
        try:
            name = "questionnaire" + options.questionnaire.suffix.lower()
            demo.file(session, name, data=data)
            answer = demo.invoke(session, f"assess {options.vendor} | {name}", timeout=900)
            print(answer)
            match = re.search(r"Session report: `(report-[a-f0-9]{32}\.html)`", answer)
            if not match:
                raise RuntimeError("The agent did not produce an assessment report.")
            report = demo.file(session, match[1])
            with options.report.open("xb") as file:
                file.write(report)
            print(f"Downloaded {options.report}")
        finally:
            demo.request("POST", f"/sessions/{session}:stop")


if __name__ == "__main__":
    try:
        main()
    except httpx.HTTPStatusError as exc:
        sys.exit(f"Foundry returned HTTP {exc.response.status_code} during the demo.")
    except httpx.TransportError as exc:
        sys.exit(f"Foundry request interrupted ({type(exc).__name__}).")
    except (RuntimeError, ValueError, OSError) as exc:
        sys.exit(str(exc))
