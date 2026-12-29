"""Exposes the gateway's read-only tools to Claude, using the gateway's own descriptions and schemas."""

from claude_agent_sdk import tool

from connectors.vendor_gateway import call_gateway_tool, list_gateway_tools
from errors import SourceError
from tools import as_tool_text, tool_error

# A tool the gateway adds later is not exposed until it is reviewed and listed here.
READ_ONLY = (
    "list_vendors", "get_vendor_profile", "get_incident_history",
    "get_sla_breaches", "get_prior_assessments", "get_spend_history",
)
ROW_CAPS = {"list_vendors": 25}
MAX_CALLS = 20


class VendorLookup:
    def __init__(self, credential, url: str, scope: str, auth_mode: str = "entra"):
        self._gateway = (credential, url, scope)
        self._auth_mode = auth_mode
        self._attempts = 0
        self.calls: list[str] = []
        self.failure: SourceError | None = None
        self.tools: list = []

    async def load(self) -> None:
        offered = {
            item.name: item for item in
            await list_gateway_tools(*self._gateway, auth_mode=self._auth_mode)
        }
        self.tools = [self._forward(offered[name]) for name in READ_ONLY if name in offered]
        if not self.tools:
            raise SourceError("The vendor gateway offers no approved read-only tools.")

    def _forward(self, spec):
        @tool(spec.name, spec.description or spec.name, spec.inputSchema)
        async def forward(args):
            if self._attempts >= MAX_CALLS:
                return tool_error("The lookup call budget is exhausted. Answer from the records already retrieved.")
            self._attempts += 1
            try:
                rows = await call_gateway_tool(*self._gateway, spec.name, args, auth_mode=self._auth_mode)
            except SourceError as exc:
                self.failure = exc
                return tool_error(str(exc))
            self.calls.append(spec.name)
            capped = isinstance(rows, list) and len(rows) >= ROW_CAPS.get(spec.name, 500)
            return as_tool_text({"data": rows, "possibly_truncated": capped})

        return forward
