from claude_agent_sdk import tool

from parsing import Request
from runtime.workspace import Workspace, atomic_write
from tools import as_tool_text


def session_marker_tools(req: Request, workspace: Workspace, result: list[str]) -> list:
    marker_path = workspace.root / "tprm-sandbox-demo.txt"

    @tool("session_marker", "Read or write the fixed sandbox demo artifact for this request.", {})
    async def session_marker(_args):
        if req.action == "sandbox-write":
            atomic_write(marker_path, req.text)
            result.append("Sandbox marker saved.")
        else:
            try:
                value = workspace._read(marker_path.name, 64).decode("utf-8")
                result.append(f"Sandbox marker: {value}")
            except ValueError:
                result.append("No sandbox marker in this session.")
        return as_tool_text(result[-1])

    return [session_marker]
