"""File, chart and finish tools for the generated program, plus the Bash permission rule."""

import base64
from collections.abc import Callable
import hashlib
import logging
from pathlib import Path

from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny, tool

from errors import HarnessError
from tools import as_tool_text, tool_error
from validation.outputs import read_file, report_figures, write_program

_logger = logging.getLogger(__name__)


class Sandbox:
    def __init__(self, root: Path, validate_output: Callable[[str, str], tuple[dict, bool, str]],
                 inputs_ready: Callable[[], bool] | None = None):
        self.completed: tuple[dict, bool, str] | None = None
        runs = 0
        needs_run = True
        inspected: dict[int, bytes] = {}

        @tool("read_file", "Read an assessment input, program, or generated JSON file.", {
            "type": "object", "required": ["name"], "additionalProperties": False,
            "properties": {"name": {"enum": ["input.json", "program.py", "result.json"]}},
        })
        async def read_assessment_file(args):
            _logger.info("Dynamic assessment: read input or result")
            try:
                name = args["name"]
                if name not in ("input.json", "program.py", "result.json"):
                    raise ValueError()
                return as_tool_text(read_file(root, name, 300_000))
            except (KeyError, OSError, UnicodeError, ValueError):
                return tool_error("The requested assessment file is unavailable.")

        @tool("write_file", "Replace the per-assessment Python program.", {
            "type": "object", "required": ["content"], "additionalProperties": False,
            "properties": {"content": {"type": "string"}},
        })
        async def write_assessment_file(args):
            nonlocal needs_run
            if self.completed is not None:
                return tool_error("The assessment has already been accepted.")
            _logger.info("Dynamic assessment: write program")
            try:
                write_program(root, args["content"])
            except (KeyError, OSError, TypeError, ValueError):
                return tool_error("Could not write the assessment program.")
            needs_run = True
            return as_tool_text("Program saved.")

        @tool("edit_file", "Replace one exact matching fragment in program.py.", {
            "type": "object", "required": ["old", "new"], "additionalProperties": False,
            "properties": {"old": {"type": "string", "minLength": 1}, "new": {"type": "string"}},
        })
        async def edit_assessment_file(args):
            nonlocal needs_run
            if self.completed is not None:
                return tool_error("The assessment has already been accepted.")
            try:
                old, new = args["old"], args["new"]
                program = read_file(root, "program.py", 400_000)
                offset = program.find(old)
                if not old or offset < 0 or program.find(old, offset + 1) >= 0:
                    raise ValueError()
                write_program(root, program[:offset] + new + program[offset + len(old):])
            except (KeyError, OSError, TypeError, UnicodeError, ValueError):
                return tool_error("Edit requires one exact, unique fragment in program.py.")
            needs_run = True
            _logger.info("Dynamic assessment: edit program")
            return as_tool_text("Program updated. Run it again before finishing.")

        @tool("inspect_figure", "Inspect one generated report figure by its position (1, 2, or 3).", {
            "type": "object", "required": ["number"], "additionalProperties": False,
            "properties": {"number": {"type": "integer", "minimum": 1, "maximum": 3}},
        })
        async def inspect_figure(args):
            try:
                number = args["number"]
                if type(number) is not int or number not in (1, 2, 3):
                    raise ValueError("Figure number must be 1, 2 or 3.")
                png = report_figures(read_file(root, "report.html"))[number - 1]
            except (KeyError, OSError, UnicodeError):
                return tool_error("report.html is missing or unreadable.")
            except ValueError as exc:
                _logger.info("Dynamic assessment: figure rejected: %s", exc)
                return tool_error(f"report.html is invalid: {exc}")
            inspected[number] = hashlib.sha256(png).digest()
            _logger.info("Dynamic assessment: inspected figure %d", number)
            return {"content": [{"type": "image", "data": base64.b64encode(png).decode("ascii"),
                                 "mimeType": "image/png"}]}

        @tool("finish", "Validate result.json and report.html. Correct any errors and retry.", {})
        async def finish(_args):
            if self.completed is not None:
                return as_tool_text("Assessment already accepted.")
            if needs_run:
                return tool_error("Run the current program before finishing.")
            try:
                report = read_file(root, "report.html")
                figures = report_figures(report)
                if any(inspected.get(number) != hashlib.sha256(png).digest()
                       for number, png in enumerate(figures, 1)):
                    raise ValueError()
            except (OSError, UnicodeError, ValueError):
                return tool_error("Inspect all three current report figures before finishing.")
            try:
                result = read_file(root, "result.json", 300_000)
            except (OSError, UnicodeError, ValueError):
                return tool_error("result.json was missing or unreadable.")
            try:
                self.completed = validate_output(result, report)
            except HarnessError as exc:
                _logger.info("Dynamic assessment: output validation rejected: %s", exc)
                return tool_error(str(exc))
            _logger.info("Dynamic assessment: output validation accepted after %d runs", runs)
            return as_tool_text("Assessment accepted. End the turn without any further tools.")

        async def guard(inputs, _tool_use_id, _context):
            # Claude Code can auto-allow read-only commands without asking `permit`.
            if inputs.get("tool_input", {}).get("command") == "python program.py":
                return {}
            return {"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny",
                "permissionDecisionReason": "Only `python program.py` may run. Use read_file to view files.",
            }}

        async def permit(name, inputs, _context):
            nonlocal needs_run, runs
            if (name == "Bash" and inputs.get("command") == "python program.py"
                    and not inputs.get("run_in_background") and not inputs.get("dangerouslyDisableSandbox")):
                if inputs_ready is not None and not inputs_ready():
                    return PermissionResultDeny(
                        message="Load the assessment skill and retrieve the required sources first.")
                if self.completed is not None:
                    return PermissionResultDeny(message="The assessment has already been accepted.")
                if runs >= 10:
                    return PermissionResultDeny(message="The assessment execution budget is exhausted.")
                try:
                    for filename in ("result.json", "report.html"):
                        (root / filename).unlink(missing_ok=True)
                except OSError:
                    _logger.warning("Dynamic assessment: could not clear previous outputs")
                    return PermissionResultDeny(message="Could not clear previous assessment output.")
                inspected.clear()
                runs += 1
                needs_run = False
                _logger.info("Dynamic assessment: execute program, run %d", runs)
                return PermissionResultAllow()
            return PermissionResultDeny(message="Only the sandboxed assessment program may be run.")

        self.permit = permit
        self.guard = guard
        self.tools = [read_assessment_file, write_assessment_file, edit_assessment_file, inspect_figure, finish]
