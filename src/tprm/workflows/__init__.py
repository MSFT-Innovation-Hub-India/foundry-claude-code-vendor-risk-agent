"""One module per route: it picks the tools, runs Claude and formats the answer."""

from html import escape
import re


def safe_markdown(text: str) -> str:
    """Keep tables and emphasis, but render no HTML, links or images from model output."""
    return escape(text, quote=False).replace("[", "\\[")


def markdown_text(text: str) -> str:
    return re.sub(r"([\\`*_\[\]()!|~])", r"\\\1", escape(" ".join(text.split())))
