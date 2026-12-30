"""Foundry traces from the Claude SDK. Message content is recorded only when TPRM_TRACE_CONTENT=1."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
import re
from time import time_ns
from typing import NamedTuple

from azure.ai.agentserver.responses.models import ResponseUsage
from claude_agent_sdk import (
    AssistantMessage, Message, ResultMessage, StreamEvent, TextBlock, ToolResultBlock, ToolUseBlock, UserMessage,
)
from opentelemetry import trace

_tracer = trace.get_tracer(__name__)
_MAX_TEXT = 32_000
_MAX_ATTRIBUTE = 200_000  # Azure Monitor cuts GenAI attributes at 256 KiB, which would break the JSON.
_SECRET = re.compile(r"eyJ[\w-]{8,}\.[\w-]+\.[\w-]+|\b[Bb]earer\s+[\w.~+/=-]{16,}")
_INLINE_DATA = re.compile(r"data:[\w.+/-]+;base64,[A-Za-z0-9+/=]+")
_agent_span: ContextVar[trace.Span | None] = ContextVar("tprm_agent_span", default=None)


def content_enabled() -> bool:
    return os.getenv("TPRM_TRACE_CONTENT") == "1"


def _clean(value, limit: int = _MAX_TEXT):
    if isinstance(value, str):
        value = _SECRET.sub("[redacted]", _INLINE_DATA.sub("[inline data omitted]", value))
        return value if len(value) <= limit else f"{value[:limit]}...[{len(value) - limit} characters omitted]"
    if isinstance(value, dict):
        return {key: _clean(item, limit) for key, item in value.items()}
    if isinstance(value, list):
        return [_clean(item, limit) for item in value]
    return value


def _encode(value) -> str:
    limit = _MAX_TEXT
    while True:
        encoded = json.dumps(_clean(value, limit), ensure_ascii=False, default=str)
        if len(encoded) <= _MAX_ATTRIBUTE or limit <= 100:
            return encoded[:_MAX_ATTRIBUTE]
        limit //= 2


def _message(role: str, text: str) -> dict:
    return {"role": role, "parts": [{"type": "text", "content": text}]}


def _result_text(content: str | list | None) -> str:
    if isinstance(content, list):
        return "\n".join(
            str(item.get("text", "")) if item.get("type") == "text" else f"[{item.get('type')} omitted]"
            for item in content if isinstance(item, dict))
    return content or ""


@contextmanager
def agent_turn(response_id: str) -> Iterator[None]:
    """With content tracing on, wrap a response in the span that carries the request and reply."""
    if not content_enabled():
        yield
        return
    with _tracer.start_as_current_span(
        "invoke_agent tprm-claude", record_exception=False, set_status_on_exception=False,
        attributes={"gen_ai.operation.name": "invoke_agent", "gen_ai.response.id": response_id},
    ) as span:
        scope = _agent_span.set(span)
        try:
            yield
        finally:
            _agent_span.reset(scope)


def record_request(text: str) -> None:
    span = _agent_span.get()
    if span is not None:
        span.set_attribute("gen_ai.input.messages", _encode([_message("user", text)]))


def record_reply(text: str) -> None:
    span = _agent_span.get()
    if span is not None:
        span.set_attribute("gen_ai.output.messages", _encode([_message("assistant", text)]))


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


class _ModelCall:
    def __init__(self, span: trace.Span, message_id: str | None):
        self.span = span
        self.message_id = message_id
        self.start_usage: dict = {}
        self.usage: TokenUsage | None = None
        self.parts: list[dict] = []
        self.end_time: int | None = None
        self.closed = False


class ClaudeTelemetry:
    """One SDK turn: a `chat` span for each model call and an `execute_tool` span for each tool call."""

    def __init__(self, deployment: str, tool_names: list[str], instructions: str = ""):
        self._deployment = deployment
        self._tool_names = frozenset(tool_names)
        self._instructions = instructions
        self._content = content_enabled()
        self._input: list[dict] = []
        self._calls: list[_ModelCall] = []
        self._pending: dict[str, trace.Span] = {}
        self._result: ResultMessage | None = None
        self._total: TokenUsage | None = None
        self._since = time_ns()
        self._usage = response_usage.get()
        self._usage_index = 0
        if self._usage is not None:
            self._usage_index = len(self._usage)
            self._usage.append(None)

    def query(self, prompt: str) -> None:
        self._since = time_ns()
        if self._content:
            self._input.append(_message("user", prompt))

    def observe(self, message: Message) -> None:
        if isinstance(message, StreamEvent):
            if message.parent_tool_use_id is None:
                self._observe_stream(message.event)
        elif isinstance(message, AssistantMessage):
            self._observe_reply(message)
        elif isinstance(message, UserMessage) and isinstance(message.content, list):
            self._observe_tool_results(message.content)
        elif isinstance(message, ResultMessage) and self._result is None:
            self._result = message
            self._total = TokenUsage.from_sdk(message.usage)
            if self._usage is not None:
                self._usage[self._usage_index] = self._total

    def _call(self, message_id: str | None) -> _ModelCall:
        if message_id is not None:
            for call in reversed(self._calls):
                if call.message_id == message_id:
                    return call
        elif self._calls and not self._calls[-1].closed:
            return self._calls[-1]
        span = _tracer.start_span(
            f"chat {self._deployment}", kind=trace.SpanKind.CLIENT, start_time=self._since,
            attributes={
                "gen_ai.operation.name": "chat",
                "gen_ai.provider.name": "anthropic",
                "gen_ai.request.model": self._deployment,
                "gen_ai.response.model": self._deployment,
                "tprm.trace.scope": "claude_model_call",
            },
        )
        if self._content:
            if self._instructions and not self._calls:
                span.set_attribute("gen_ai.system_instructions",
                                   _encode([{"type": "text", "content": self._instructions}]))
            # Only what is new since the previous call: the prompt, then each batch of tool results.
            if self._input:
                span.set_attribute("gen_ai.input.messages", _encode(self._input))
                self._input = []
        self._calls.append(_ModelCall(span, message_id))
        return self._calls[-1]

    def _observe_stream(self, event: dict) -> None:
        # Only the stream reports each call's final output tokens; AssistantMessage.usage is a partial count.
        kind = event.get("type")
        if kind == "message_start":
            message = event.get("message") or {}
            self._call(message.get("id")).start_usage = message.get("usage") or {}
        elif kind == "message_delta" and self._calls:
            call = self._calls[-1]
            call.usage = TokenUsage.from_sdk({**call.start_usage, **(event.get("usage") or {})})
        elif kind == "message_stop" and self._calls:
            self._calls[-1].end_time = time_ns()
            self._calls[-1].closed = True

    def _observe_reply(self, message: AssistantMessage) -> None:
        call = self._call(message.message_id)
        if not call.closed:
            call.end_time = time_ns()
        for block in message.content:
            if isinstance(block, TextBlock) and self._content:
                call.parts.append({"type": "text", "content": block.text})
            if not isinstance(block, ToolUseBlock):
                continue
            if self._content:
                call.parts.append({"type": "tool_call", "id": block.id, "name": block.name, "arguments": block.input})
            if block.name in self._tool_names and block.id not in self._pending:
                attributes = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": block.name}
                if self._content:
                    attributes["gen_ai.tool.call.id"] = block.id
                    attributes["gen_ai.tool.call.arguments"] = _encode(block.input)
                self._pending[block.id] = _tracer.start_span(f"execute_tool {block.name}", attributes=attributes)

    def _observe_tool_results(self, blocks: list) -> None:
        for block in blocks:
            if not isinstance(block, ToolResultBlock):
                continue
            text = _clean(_result_text(block.content)) if self._content else ""
            if self._content:
                self._input.append({"role": "tool", "parts": [
                    {"type": "tool_call_response", "id": block.tool_use_id, "response": text}]})
            span = self._pending.pop(block.tool_use_id, None)
            if span is not None:
                if self._content:
                    span.set_attribute("gen_ai.tool.call.result", text)
                if block.is_error:
                    self._mark_error(span, "tool_result_error")
                span.end()
        self._since = time_ns()
        if self._calls:
            self._calls[-1].closed = True

    def _call_usage(self) -> list[TokenUsage | None]:
        counts = [call.usage for call in self._calls]
        if self._total is None:
            return counts
        if None not in counts and TokenUsage(*map(sum, zip(*counts))) == self._total:
            return counts
        # The per-call figures are incomplete, so report the turn's total once rather than a wrong split.
        return [None] * (len(counts) - 1) + [self._total]

    @staticmethod
    def _mark_error(span: trace.Span, category: str) -> None:
        span.set_attribute("error.type", category)
        span.set_status(trace.StatusCode.ERROR)

    def close(self) -> None:
        for span in self._pending.values():
            self._mark_error(span, "tool_result_missing")
            span.end()
        if not self._calls:
            self._call(None)
        for call, usage in zip(self._calls, self._call_usage()):
            if usage is not None:
                call.span.set_attributes({
                    "gen_ai.usage.input_tokens": usage.input,
                    "gen_ai.usage.output_tokens": usage.output,
                    "gen_ai.usage.cache_read.input_tokens": usage.cache_read,
                    "gen_ai.usage.cache_creation.input_tokens": usage.cache_write,
                })
            if call.parts:
                call.span.set_attribute("gen_ai.output.messages",
                                        _encode([{"role": "assistant", "parts": call.parts}]))
        last = self._calls[-1].span
        if self._result is None:
            self._mark_error(last, "sdk_result_missing")
        else:
            last.set_attribute("tprm.claude.api_duration_ms", self._result.duration_api_ms)
            if self._result.is_error:
                self._mark_error(last, "sdk_result_error")
        for call in self._calls:
            call.span.end(end_time=call.end_time)
