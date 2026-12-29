import re

from claude_agent_sdk import tool

from parsing import Request, parse_questionnaire
from runtime.workspace import FILE_NAME
from tools import as_tool_text, tool_error


def intake_tools(text: str, resolved: list[Request]) -> list:
    @tool("submit_intake", "Identify the analyst's assessment request and its evidence source.", {
        "type": "object", "additionalProperties": False,
        "required": ["action", "vendor", "filename", "questionnaire_start"],
        "properties": {
            "action": {"enum": ["assess", "lookup", "needs_vendor", "needs_questionnaire", "help"]},
            "vendor": {"type": "string"},
            "filename": {"type": "string"},
            "questionnaire_start": {"type": "string"},
            "reply": {"type": "string", "description": "Your answer to the analyst for help or needs_* actions."},
        },
    })
    async def submit_intake(args):
        if resolved:
            return tool_error("Intake was already accepted.")
        action, vendor, filename, start = (args[key] for key in
                                           ("action", "vendor", "filename", "questionnaire_start"))
        if action in ("needs_vendor", "needs_questionnaire", "help"):
            reply = args.get("reply", "").strip()
            resolved.append(Request(action, text=reply if 0 < len(reply) <= 800 else None))
        elif action == "lookup":
            # The lookup agent sees the whole turn, so pasted evidence must never reach it.
            if start or filename or "\n" in text or len(text) > 2_000:
                return tool_error("A lookup is a short single-line analyst question without pasted evidence.")
            resolved.append(Request(action, text=text))
        elif action != "assess" or not (1 <= len(vendor) <= 120 and vendor.isprintable()
                  and vendor.casefold() in text.casefold() and bool(filename) != bool(start)):
            return tool_error("Copy one vendor and one evidence source from the turn.")
        elif filename:
            if not FILE_NAME.fullmatch(filename) or not re.search(
                rf"(?<![\w.-]){re.escape(filename)}(?![\w.-])", text
            ):
                return tool_error("Use an explicitly named session filename.")
            resolved.append(Request("assess", vendor, filename=filename))
        else:
            matches = list(re.finditer(rf"(?m)^{re.escape(start)}$", text)) if "\n" not in start else []
            if len(matches) != 1:
                return tool_error("Copy a unique, complete first line of the evidence.")
            evidence = text[matches[0].start():]
            canonical = parse_questionnaire(evidence)
            if canonical:
                if vendor.casefold() not in {
                    canonical.vendor.casefold(), f"v{canonical.vendor.casefold().lstrip('v')}",
                    (canonical.submitted_vendor_name or "").casefold(),
                    canonical.vendor.casefold().lstrip("v"),
                }:
                    return tool_error("The vendor in the request conflicts with the questionnaire. Use needs_vendor.")
                resolved.append(canonical)
            else:
                resolved.append(Request("assess", vendor, text=evidence))
        return as_tool_text("Intake accepted.")

    return [submit_intake]
