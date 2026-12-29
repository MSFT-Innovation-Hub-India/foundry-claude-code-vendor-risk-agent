"""Bounded Claude Code Agent SDK turns, using only application-owned tools."""

import asyncio
import base64
import binascii
from collections.abc import Callable
from contextvars import ContextVar
import json
import logging
import os
from pathlib import Path
import re
import sys
import tempfile

from azure.core.credentials_async import AsyncTokenCredential
from claude_agent_sdk import (
    AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, HookMatcher, ResultMessage, SystemMessage,
    ToolResultBlock, ToolUseBlock, UserMessage, create_sdk_mcp_server,
)

from connectors import PROJECT
from errors import HarnessError
from runtime.telemetry import ClaudeTelemetry
from tools.sandbox import Sandbox

MODEL_SCOPE = "https://cognitiveservices.azure.com/.default"
MODELS = ("claude-sonnet-5", "claude-opus-5-5")
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
UNSAFE_OVERRIDES = (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_FOUNDRY_API_KEY",
    "ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS", "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX", "ANTHROPIC_FOUNDRY_RESOURCE",
)


_dynamic_logging = ContextVar("tprm_dynamic_logging", default=False)
_logger = logging.getLogger(__name__)


def _claude_effort() -> str | None:
    effort = os.getenv("TPRM_CLAUDE_EFFORT")
    if effort is None or effort == "":
        return None
    if effort not in EFFORT_LEVELS:
        raise HarnessError("TPRM_CLAUDE_EFFORT must be a supported Claude effort level.")
    return effort


class _DynamicLogFilter(logging.Filter):
    def filter(self, _record):
        return not _dynamic_logging.get()


for _name in (
    "claude_agent_sdk._internal.transport.subprocess_cli",
    "claude_agent_sdk._internal.query",
    "mcp.server.lowlevel.server",
):
    logging.getLogger(_name).addFilter(_DynamicLogFilter())


async def run(
    *, prompt: str, instructions: str, tools: list, deployment: str, endpoint: str,
    credential: AsyncTokenCredential, on_tool: Callable[[], bool], max_turns: int = 9,
) -> str | None:
    """Run one turn and return Claude's final text once `on_tool` confirms the required work."""
    resource = PROJECT.fullmatch(endpoint)
    if resource is None or deployment not in MODELS:
        raise ValueError("Configure the specified Foundry project and a supported Claude deployment.")
    token = await credential.get_token(MODEL_SCOPE)
    if not token.token:
        raise HarnessError("The Foundry identity did not return a bearer token.")
    with tempfile.TemporaryDirectory(prefix="tprm-claude-") as directory:
        root = Path(directory)
        server = create_sdk_mcp_server(name="tprm", tools=tools)
        options = ClaudeAgentOptions(
            cwd=root, env={
                **dict.fromkeys(UNSAFE_OVERRIDES, ""),
                "HOME": str(root),
                "USERPROFILE": str(root),
                "CLAUDE_CONFIG_DIR": str(root / "config"),
                "CLAUDE_CODE_USE_FOUNDRY": "1",
                "ANTHROPIC_FOUNDRY_BASE_URL": f"https://{resource[1]}.services.ai.azure.com/anthropic",
                "ANTHROPIC_FOUNDRY_AUTH_TOKEN": token.token,
                "ANTHROPIC_MODEL": deployment,
                "ANTHROPIC_DEFAULT_OPUS_MODEL": deployment,
                "ANTHROPIC_DEFAULT_SONNET_MODEL": deployment,
                "ANTHROPIC_DEFAULT_HAIKU_MODEL": deployment,
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            },
            model=deployment, tools=[], setting_sources=[], strict_mcp_config=True,
            extra_args={"no-session-persistence": None},
            permission_mode="dontAsk", mcp_servers={"tprm": server},
            allowed_tools=[f"mcp__tprm__{tool.name}" for tool in tools],
            max_turns=max_turns, system_prompt=instructions, stderr=lambda _: None,
            effort=_claude_effort(),
        )
        logging_scope = _dynamic_logging.set(True)
        telemetry = ClaudeTelemetry(deployment, options.allowed_tools)
        try:
            async with asyncio.timeout(110), ClaudeSDKClient(options=options) as client:
                await client.query(prompt)
                async for message in client.receive_response():
                    telemetry.observe(message)
                    if isinstance(message, ResultMessage) and not message.is_error and on_tool():
                        return message.result
        except TimeoutError as exc:
            raise HarnessError("Claude Code exceeded the turn deadline.") from exc
        finally:
            telemetry.close()
            _dynamic_logging.reset(logging_scope)
    raise HarnessError("Claude Code did not complete the required tool workflow.")


def _run_outcome(block: ToolResultBlock, root: Path) -> tuple[str, str, str, str]:
    """Describe a program run for logs without copying any of its output."""
    content = block.content
    if isinstance(content, list):
        content = "\n".join(str(item.get("text", "")) for item in content if isinstance(item, dict))
    text = content if isinstance(content, str) else ""
    errors = re.findall(r"(?m)^(?:[A-Za-z_]\w*\.)*([A-Za-z_]\w*(?:Error|Exception|Exit|Interrupt))\b", text)
    lines = re.findall(r'program\.py", line (\d{1,6})', text)
    outputs = ",".join(name for name in ("result.json", "report.html") if (root / name).is_file())
    return ("failed" if block.is_error else "succeeded", errors[-1] if errors else "none",
            lines[-1] if lines else "none", outputs or "none")


def _require_dynamic_host() -> None:
    if os.getenv("TPRM_DYNAMIC_EXECUTION") != "1" or os.getenv("TPRM_LOCAL_ROOT") or sys.platform != "linux":
        raise HarnessError("Dynamic execution is not enabled for this hosted Linux session.")


async def dynamic_token(credential) -> str:
    """Require the platform's placeholder, not a locally usable bearer credential."""
    _require_dynamic_host()
    token = (await credential.get_token(MODEL_SCOPE)).token
    try:
        if not isinstance(token, str) or len(token) > 32768:
            raise ValueError()
        parts = token.split(".")
        if len(parts) != 3 or not all(parts):
            raise ValueError()
        payload = base64.b64decode(parts[1] + "=" * (-len(parts[1]) % 4), altchars=b"-_", validate=True)
        claims = json.loads(payload)
        if not isinstance(claims, dict) or claims.get("token_use") != "foundry_credential_placeholder":
            raise ValueError()
    except (ValueError, TypeError, binascii.Error, UnicodeError):
        raise HarnessError("Dynamic execution requires a Foundry credential placeholder.") from None
    return token


async def run_dynamic(*, root: Path, credential: AsyncTokenCredential, endpoint: str,
                      deployment: str, instructions: str,
                      validate_output: Callable[[str, str], tuple[dict, bool, str]],
                      setup_tools: tuple = (), inputs_ready: Callable[[], bool] | None = None,
                      ) -> tuple[dict, bool, str]:
    resource = PROJECT.fullmatch(endpoint)
    if resource is None or deployment not in MODELS:
        raise ValueError("Configure the specified Foundry project and a supported Claude deployment.")
    token = await dynamic_token(credential)
    sandbox = Sandbox(root, validate_output, inputs_ready)
    tools = [*setup_tools, *sandbox.tools]
    home = root.parent / "home"
    home.mkdir(mode=0o700, exist_ok=True)
    env = dict.fromkeys(os.environ, "")
    for name in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS"):
        if name in os.environ:
            env[name] = os.environ[name]
    env.update({
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home), "USERPROFILE": str(home), "CLAUDE_CONFIG_DIR": str(home / "config"),
        "MPLCONFIGDIR": str(root / ".matplotlib"),
        "BAGGAGE": "", "TRACEPARENT": "", "TRACESTATE": "",
        "CLAUDE_CODE_USE_FOUNDRY": "1",
        "ANTHROPIC_FOUNDRY_BASE_URL": f"https://{resource[1]}.services.ai.azure.com/anthropic",
        "ANTHROPIC_FOUNDRY_AUTH_TOKEN": token,
        "ANTHROPIC_MODEL": deployment, "ANTHROPIC_DEFAULT_OPUS_MODEL": deployment,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": deployment, "ANTHROPIC_DEFAULT_HAIKU_MODEL": deployment,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    })
    secret_names = {key for key in env if re.search(r"TOKEN|SECRET|PASSWORD|CREDENTIAL|API_KEY|AUTHORIZATION", key, re.I)}
    sandbox_settings = {
        "enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
        "autoAllowBashIfSandboxed": False, "excludedCommands": [],
        "network": {"strictAllowlist": True, "allowedDomains": [], "allowUnixSockets": []},
        "filesystem": {"denyRead": ["/"], "allowRead": [str(root), "/usr", "/bin", "/lib", "/lib64"]},
        "credentials": {"envVars": [{"name": name, "mode": "deny"} for name in sorted(secret_names)]},
    }
    options = ClaudeAgentOptions(
        cwd=root, env=env, model=deployment, tools=["Bash"], setting_sources=[],
        strict_mcp_config=True, extra_args={"no-session-persistence": None},
        permission_mode="default", can_use_tool=sandbox.permit, sandbox=sandbox_settings,
        mcp_servers={"tprm": create_sdk_mcp_server(name="tprm", tools=tools)},
        allowed_tools=[f"mcp__tprm__{item.name}" for item in tools],
        max_turns=60, system_prompt=instructions, stderr=lambda _: None,
        hooks={"PreToolUse": [HookMatcher(matcher="Bash", hooks=[sandbox.guard])]},
        effort=_claude_effort(),
    )
    logging_scope = _dynamic_logging.set(True)
    telemetry = ClaudeTelemetry(deployment, ["Bash", *options.allowed_tools])
    last_system = None
    bash_calls: set[str] = set()
    try:
        async with asyncio.timeout(900), ClaudeSDKClient(options=options) as client:
            _logger.info("Dynamic assessment: SDK connected")
            await client.query("Complete the requested vendor assessment using the available tools.")
            _logger.info("Dynamic assessment: query submitted")
            async for message in client.receive_response():
                telemetry.observe(message)
                if isinstance(message, SystemMessage):
                    subtype = message.subtype if message.subtype in {
                        "init", "status", "api_retry", "compact_boundary", "hook_started",
                        "hook_progress", "hook_response", "task_started", "task_progress",
                    } else "other"
                    code = message.data.get("status_code")
                    event = (subtype, code if type(code) is int else None)
                    if event != last_system:
                        _logger.info("Dynamic assessment: system %s, HTTP status %s",
                                     subtype, event[1] if event[1] is not None else "unknown")
                        last_system = event
                elif isinstance(message, AssistantMessage):
                    bash_calls.update(block.id for block in message.content
                                      if isinstance(block, ToolUseBlock) and block.name == "Bash")
                    if message.error is not None:
                        error = message.error if message.error in {
                            "authentication_failed", "billing_error", "rate_limit",
                            "invalid_request", "server_error",
                        } else "unknown"
                        _logger.warning("Dynamic assessment: assistant error category %s", error)
                else:
                    if isinstance(message, UserMessage) and isinstance(message.content, list):
                        for block in message.content:
                            if isinstance(block, ToolResultBlock) and block.tool_use_id in bash_calls:
                                _logger.info("Dynamic assessment: run %s, exception %s, line %s, outputs %s",
                                             *_run_outcome(block, root))
                    _logger.info("Dynamic assessment: received %s", type(message).__name__)
                if isinstance(message, ResultMessage):
                    subtype = message.subtype if message.subtype in {
                        "success", "error_max_turns", "error_during_execution",
                    } else "other"
                    _logger.info("Dynamic assessment: ended %s after %d turns", subtype, message.num_turns)
                if isinstance(message, ResultMessage) and not message.is_error and sandbox.completed is not None:
                    return sandbox.completed
    except TimeoutError as exc:
        _logger.warning("Dynamic assessment: SDK deadline exceeded")
        raise HarnessError("Dynamic assessment exceeded the turn deadline.") from exc
    finally:
        telemetry.close()
        _dynamic_logging.reset(logging_scope)
    raise HarnessError("Dynamic assessment did not complete.")
