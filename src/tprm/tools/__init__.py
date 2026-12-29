"""Every tool Claude can call. See README.md in this folder for the catalog."""

import json


def as_tool_text(value) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}


def tool_error(message: str) -> dict:
    return {"is_error": True, **as_tool_text(message)}
