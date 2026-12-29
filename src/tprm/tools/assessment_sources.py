"""Skill and source tools that stage input.json for the sandbox."""

import asyncio
from datetime import date
import json
from pathlib import Path

from claude_agent_sdk import tool

from connectors.policy_search import policy_search
from connectors.vendor_gateway import vendor_facts
from errors import SourceError
from runtime.workspace import atomic_write
from tools import as_tool_text, tool_error

SKILL = Path(__file__).resolve().parents[1] / "skills" / "assessment.skill.md"


class AssessmentSources:
    def __init__(self, *, root: Path, credential, gateway: tuple[str, str, str], search: tuple[str, str],
                 vendor: str, submitted_vendor_name: str | None, questionnaire: str, as_of: date):
        self.facts = None
        self.policy = None
        self.failure = None
        self.ready = False
        skill_loaded = False
        lock = asyncio.Lock()

        def stage_inputs():
            if not self.ready and self.facts is not None and self.policy is not None:
                atomic_write(root / "input.json", json.dumps({
                    "facts": self.facts, "policy": self.policy, "as_of": as_of.isoformat(),
                    "questionnaire": questionnaire,
                }, ensure_ascii=False))
                self.ready = True

        async def load(kind):
            async with lock:
                if not skill_loaded:
                    return tool_error("Load the assessment skill first.")
                if self.failure is not None:
                    return tool_error(str(self.failure))
                try:
                    if kind == "facts" and self.facts is None:
                        url, scope, auth_mode = gateway
                        snapshot = await vendor_facts(
                            credential, url, scope, vendor, as_of, auth_mode=auth_mode)
                        if (submitted_vendor_name is not None and
                                snapshot["profile"]["VendorName"].casefold() != submitted_vendor_name.casefold()):
                            raise SourceError(
                                "The questionnaire vendor name and ID do not match the vendor record. "
                                "Correct the header and retry."
                            )
                        self.facts = snapshot
                    if kind == "policy" and self.policy is None:
                        self.policy = await policy_search(credential, *search)
                    stage_inputs()
                except SourceError as exc:
                    self.failure = exc
                    return tool_error(str(exc))
                return as_tool_text("Both sources are ready in input.json." if self.ready else "Source retrieved.")

        @tool("load_assessment_skill", "Load the trusted vendor assessment procedure.", {})
        async def load_assessment_skill(_args):
            nonlocal skill_loaded
            skill = SKILL.read_text(encoding="utf-8")
            skill_loaded = True
            return as_tool_text(skill)

        @tool("get_vendor_facts", "Retrieve system-of-record data for the already selected vendor.", {})
        async def get_vendor_facts(_args):
            return await load("facts")

        @tool("get_assessment_policy", "Retrieve the approved policy library.", {})
        async def get_assessment_policy(_args):
            return await load("policy")

        self.tools = [load_assessment_skill, get_vendor_facts, get_assessment_policy]
