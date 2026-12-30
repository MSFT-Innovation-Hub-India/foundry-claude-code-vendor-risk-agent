"""Foundry Responses adapter. Parses the turn and routes it to a workflow."""

import asyncio
import logging
import os
from pathlib import Path
import re
from urllib.parse import urlencode

from azure.ai.agentserver.responses import ResponsesAgentServerHost, TextResponse
from azure.ai.agentserver.responses.models import CreateResponse, ResponseUsage
from azure.ai.agentserver.responses.streaming import ResponseEventStream
from azure.core.exceptions import AzureError
from azure.identity.aio import AzureCliCredential, DefaultAzureCredential
from claude_agent_sdk import ClaudeSDKError

from connectors import project_url
from errors import HarnessError, InputError, SourceError
from parsing import parse
from runtime.telemetry import TokenUsage, agent_turn, record_reply, record_request, response_usage, total_usage
from runtime.workspace import REPORT_NAME, Workspace
from workflows import safe_markdown
from workflows.assessment import assessment
from workflows.intake import interpret
from workflows.lookup import lookup
from workflows.sandbox_demo import sandbox_demo

logger = logging.getLogger("tprm")
app = ResponsesAgentServerHost()
HELP = (
    "Paste the completed security questionnaire and tell me which vendor to assess, "
    "or upload it under Files in this session and mention its filename and vendor. "
    "If the pasted questionnaire identifies the vendor, you can send it on its own. "
    "You can also ask a question about vendor records, such as incidents, SLA breaches, spend or prior "
    "assessments, without requesting an assessment."
)


def session_workspace() -> tuple[Workspace, bool]:
    local = os.getenv("TPRM_LOCAL_ROOT")
    if local:
        path = Path(local)
        path.mkdir(parents=True, exist_ok=True)
        return Workspace(path), True
    home = os.environ.get("HOME")
    if not home or not Path(home).is_absolute():
        raise RuntimeError("The Foundry session volume is not configured.")
    return Workspace(Path(home)), False


def earlier_turns(items) -> list[dict]:
    """Recent conversation text, so follow-ups make sense. Pasted evidence is never replayed."""
    turns = []
    for item in items:
        role = item.get("role")
        if role not in ("user", "assistant"):
            continue
        text = "\n".join(part.get("text", "") for part in item.get("content") or []
                         if part.get("type") in ("input_text", "output_text"))
        if role == "user" and ("\n" in text or len(text) > 2_000):
            text = "[pasted evidence omitted]"
        if text:
            turns.append({"role": role, "text": text[:1_500]})
    return turns[-6:]


async def respond(text: str, earlier: tuple = ()) -> str:
    req = parse(text)
    if req.action == "help":
        return HELP
    workspace, local = session_workspace()
    if req.action == "report":
        workspace.read_report(req.filename)
        return f"Report `{req.filename}` is available in this session."
    endpoint = project_url(os.getenv("FOUNDRY_PROJECT_ENDPOINT") or os.getenv("AZURE_AI_PROJECT_ENDPOINT", ""))
    deployment = os.getenv("TPRM_MODEL") or "claude-sonnet-5"
    identity = AzureCliCredential() if local else DefaultAzureCredential(
        exclude_environment_credential=True, exclude_cli_credential=True,
        exclude_powershell_credential=True, exclude_developer_cli_credential=True,
        exclude_visual_studio_code_credential=True, exclude_shared_token_cache_credential=True,
        exclude_broker_credential=True,
    )
    async with identity:
        if req.action == "interpret":
            req = await interpret(req.text or "", identity, endpoint, deployment, earlier)
        fallback = {
            "needs_vendor": "Which vendor? Include the name or vendor ID, plus the questionnaire if requesting an assessment.",
            "needs_questionnaire": "Please paste the completed questionnaire or upload it under Files and mention its name.",
            "help": HELP,
        }.get(req.action)
        if fallback:
            return safe_markdown(req.text) if req.text else fallback
        if req.action == "lookup":
            return await lookup(req, identity, endpoint, deployment, earlier)
        if req.action.startswith("sandbox-"):
            return await sandbox_demo(req, workspace, identity, endpoint, deployment)
        answer = await assessment(req, workspace, identity, endpoint, deployment)
    session_id = os.getenv("FOUNDRY_AGENT_SESSION_ID")
    if req.action == "assess" and session_id and re.fullmatch(r"[A-Za-z0-9_-]{8,128}", session_id) and not local:
        match = re.search(r"Session report: `(report-[a-f0-9]{32}\.html)`", answer)
        if match and REPORT_NAME.fullmatch(match.group(1)):
            agent = os.getenv("TPRM_AGENT_NAME", "tprm-claude")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", agent):
                logger.warning("TPRM authenticated download link unavailable: invalid agent name")
                return answer + "\n\nOpen the session's Files to download the report."
            query = urlencode({"api-version": "v1", "path": match.group(1)})
            answer += f"\n\n[Authenticated download]({endpoint}/agents/{agent}/endpoint/sessions/{session_id}/files/content?{query})"
    return answer


async def respond_to_input(context) -> str:
    items = await context.get_input_items()
    for item in reversed(items):
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        if item.get("role") != "user":
            raise InputError("Send a new user message to request an assessment.")
        parts = item.get("content") or []
        if any(not isinstance(part, dict) or part.get("type") != "input_text" for part in parts):
            raise InputError(
                "This chat cannot process message attachments directly. Paste the questionnaire "
                "or upload it to the agent's session files and reference its filename."
            )
        text = "\n".join(part.get("text", "") for part in parts)
        record_request(text)
        return await respond(text, earlier_turns(await context.get_history()))
    raise InputError("Send a user message to request an assessment.")


@app.response_handler
async def handler(request, context, cancellation_signal):
    turns: list[TokenUsage | None] = []
    with agent_turn(context.response_id):
        answer = await answer_turn(context, cancellation_signal, turns)
        record_reply(answer)
    usage = total_usage(turns)
    if usage is None:
        return TextResponse(context, request, text=answer)
    return response_with_usage(context.response_id, request, answer, usage)


async def answer_turn(context, cancellation_signal, turns: list[TokenUsage | None]) -> str:
    scope = response_usage.set(turns)
    try:
        work = asyncio.create_task(respond_to_input(context))
    finally:
        response_usage.reset(scope)
    stop = asyncio.create_task(cancellation_signal.wait())
    shutdown = asyncio.create_task(context.shutdown.wait())
    try:
        done, _ = await asyncio.wait((work, stop, shutdown), return_when=asyncio.FIRST_COMPLETED)
        if work not in done or cancellation_signal.is_set() or context.shutdown.is_set():
            raise asyncio.CancelledError
        answer = work.result()
    except InputError as exc:
        answer = f"{exc}\n\n{HELP}"
    except SourceError as exc:
        logger.warning("TPRM assessment blocked by a source dependency")
        answer = f"**Request not completed.** {exc}"
    except HarnessError as exc:
        logger.warning("TPRM operation blocked by the Claude harness")
        answer = f"**Assessment not completed.** {exc} No verdict was issued."
    except (ValueError, AzureError, ClaudeSDKError, OSError) as exc:
        logger.warning("TPRM operation failed (%s)", type(exc).__name__)
        answer = "**Operation not completed.** Check the input, session files and service configuration. No verdict was issued."
    finally:
        for task in (work, stop, shutdown):
            if not task.done():
                task.cancel()
        await asyncio.gather(work, stop, shutdown, return_exceptions=True)
    return answer


async def response_with_usage(response_id: str, request: CreateResponse, answer: str, usage: ResponseUsage):
    stream = ResponseEventStream(response_id=response_id, request=request)
    yield stream.emit_created()
    yield stream.emit_in_progress()
    message = stream.add_output_item_message()
    yield message.emit_added()
    text = message.add_text_content()
    yield text.emit_added()
    yield text.emit_delta(answer)
    yield text.emit_text_done(answer)
    yield text.emit_done()
    yield message.emit_done()
    yield stream.emit_completed(usage=usage)


if __name__ == "__main__":
    app.run(host="127.0.0.1" if os.getenv("TPRM_LOCAL_ROOT") else "0.0.0.0", port=8088)
