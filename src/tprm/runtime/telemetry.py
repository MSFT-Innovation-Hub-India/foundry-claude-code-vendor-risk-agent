"""Foundry trace metadata from the Claude SDK, without recording message content."""

from contextvars import ContextVar
from typing import NamedTuple

from azure.ai.agentserver.responses.models import ResponseUsage
from claude_agent_sdk import AssistantMessage, Message, ResultMessage, ToolResultBlock, ToolUseBlock, UserMessage
from opentelemetry import trace

_tracer = trace.get_tracer(__name__)


class TokenUsage(NamedTuple):
    input: int
    output: int
    cache_read: int
    cache_write: int

    @classmethod
    def from_sdk(cls, usage: dict | None) -> "TokenUsage | None":
        if not isinstance(usage, dict):
            return None
        counts = [usage.get("input_tokens"), usage.get("output_tokens"),
                  usage.get("cache_read_input_tokens", 0), usage.get("cache_creation_input_tokens", 0)]
        if any(type(count) is not int or count < 0 for count in counts):
            return None
        uncached, output, cache_read, cache_write = counts
        return cls(uncached + cache_read + cache_write, output, cache_read, cache_write)


response_usage: ContextVar[list[TokenUsage | None] | None] = ContextVar("tprm_response_usage", default=None)


def total_usage(turns: list[TokenUsage | None]) -> ResponseUsage | None:
    if not turns or None in turns:
        return None
    complete = [turn for turn in turns if turn is not None]
    input_tokens = sum(turn.input for turn in complete)
    output_tokens = sum(turn.output for turn in complete)
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "input_tokens_details": {
            "cached_tokens": sum(turn.cache_read for turn in complete),
            "cache_write_tokens": sum(turn.cache_write for turn in complete),
        },
        # Responses requires the field; Claude does not report a separate reasoning count.
        "output_tokens_details": {"reasoning_tokens": 0},
    }


class ClaudeTelemetry:
    def __init__(self, deployment: str, tool_names: list[str]):
        self._chat = _tracer.start_span(
            f"chat {deployment}", kind=trace.SpanKind.CLIENT,
            attributes={
                "gen_ai.operation.name": "chat",
                "gen_ai.provider.name": "anthropic",
                "gen_ai.request.model": deployment,
                "gen_ai.response.model": deployment,
                "tprm.trace.scope": "claude_sdk_turn",
            },
        )
        self._tool_names = frozenset(tool_names)
        self._pending: dict[str, trace.Span] = {}
        self._received_result = False
        self._usage = response_usage.get()
        self._usage_index = 0
        if self._usage is not None:
            self._usage_index = len(self._usage)
            self._usage.append(None)

    def observe(self, message: Message) -> None:
        if isinstance(message, AssistantMessage):
            for block in message.content:
                if (isinstance(block, ToolUseBlock) and block.name in self._tool_names
                        and block.id not in self._pending):
                    self._pending[block.id] = _tracer.start_span(
                        f"execute_tool {block.name}",
                        attributes={
                            "gen_ai.operation.name": "execute_tool",
                            "gen_ai.tool.name": block.name,
                        },
                    )
        elif isinstance(message, UserMessage) and isinstance(message.content, list):
            for block in message.content:
                if isinstance(block, ToolResultBlock):
                    span = self._pending.pop(block.tool_use_id, None)
                    if span is not None:
                        if block.is_error:
                            self._mark_error(span, "tool_result_error")
                        span.end()
        elif isinstance(message, ResultMessage) and not self._received_result:
            self._received_result = True
            usage = TokenUsage.from_sdk(message.usage)
            if self._usage is not None:
                self._usage[self._usage_index] = usage
            if usage is not None:
                self._chat.set_attributes({
                    "gen_ai.usage.input_tokens": usage.input,
                    "gen_ai.usage.output_tokens": usage.output,
                    "gen_ai.usage.cache_read.input_tokens": usage.cache_read,
                    "gen_ai.usage.cache_creation.input_tokens": usage.cache_write,
                })
            self._chat.set_attribute("tprm.claude.api_duration_ms", message.duration_api_ms)
            if message.is_error:
                self._mark_error(self._chat, "sdk_result_error")

    @staticmethod
    def _mark_error(span: trace.Span, category: str) -> None:
        span.set_attribute("error.type", category)
        span.set_status(trace.StatusCode.ERROR)

    def close(self) -> None:
        for span in self._pending.values():
            self._mark_error(span, "tool_result_missing")
            span.end()
        if not self._received_result:
            self._mark_error(self._chat, "sdk_result_missing")
        self._chat.end()
