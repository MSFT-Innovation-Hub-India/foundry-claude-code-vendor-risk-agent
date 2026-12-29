from parsing import Request
from runtime.claude import run
from runtime.workspace import Workspace
from tools.session_marker import session_marker_tools


async def sandbox_demo(req: Request, workspace: Workspace, credential, endpoint: str, deployment: str) -> str:
    result: list[str] = []
    await run(prompt="Call session_marker once.", instructions="Call the single available tool.",
              tools=session_marker_tools(req, workspace, result), deployment=deployment, endpoint=endpoint,
              credential=credential, on_tool=lambda: bool(result))
    return result[-1]
