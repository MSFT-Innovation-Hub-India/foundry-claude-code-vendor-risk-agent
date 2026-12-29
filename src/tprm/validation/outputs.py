"""Validation boundary for the opt-in, model-authored assessment."""

import base64
import binascii
from html.parser import HTMLParser
import io
import json
import os
from pathlib import Path
import re
import stat

MAX_OUTPUT = 2_000_000
FILES = {"input.json", "program.py", "result.json", "report.html"}


def read_file(root: Path, name: str, limit: int = MAX_OUTPUT) -> str:
    if name not in FILES:
        raise ValueError("Invalid assessment file.")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    if (root / name).is_symlink():
        raise ValueError("Assessment files must not be links.")
    fd = os.open(root / name, flags)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Assessment files must be regular files.")
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Assessment file is too large.")
    return data.decode("utf-8")


def write_program(root: Path, content: str) -> None:
    if not isinstance(content, str) or not 1 <= len(content) <= 100_000:
        raise ValueError("Invalid program.")
    (root / "program.py").unlink(missing_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(root / "program.py", flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("Invalid program file.")
        handle.write(content)


def _png(value: str) -> bytes:
    from PIL import Image

    prefix = "data:image/png;base64,"
    if not value.startswith(prefix):
        raise ValueError("Figures must be embedded PNGs.")
    try:
        data = base64.b64decode(value[len(prefix):], validate=True)
        if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) > 500_000:
            raise ValueError("Invalid PNG.")
        with Image.open(io.BytesIO(data)) as image:
            if image.format != "PNG" or image.width > 2400 or image.height > 2400:
                raise ValueError("Invalid PNG dimensions.")
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
        return data
    except (binascii.Error, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Invalid PNG.") from exc


class _ReportParser(HTMLParser):
    allowed = {
        "html", "head", "title", "body", "main", "section", "header", "footer",
        "h1", "h2", "h3", "h4", "p", "strong", "em", "b", "i", "ul", "ol",
        "li", "table", "thead", "tbody", "tr", "th", "td", "figure", "figcaption",
        "img", "br",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.figures = []
        self.text = []
        self.tags = {}
        self.rows = []
        self.row = None
        self.cell = None
        self.head_closed = False

    def handle_decl(self, decl):
        if decl.lower() != "doctype html" or self.tags or self.stack:
            raise ValueError("Invalid declaration.")

    def handle_comment(self, data):
        raise ValueError("Comments are not allowed.")

    def handle_pi(self, data):
        raise ValueError("Processing instructions are not allowed.")

    def unknown_decl(self, data):
        raise ValueError("Invalid declaration.")

    def handle_starttag(self, tag, attrs):
        if tag not in self.allowed:
            raise ValueError(f"The <{tag[:20]}> tag is not allowed.")
        if len(dict(attrs)) != len(attrs):
            raise ValueError("Duplicate HTML attribute.")
        if tag == "html":
            if self.stack or self.tags.get("html"):
                raise ValueError("Invalid document root.")
        elif tag == "head":
            if self.stack != ["html"] or self.tags.get("head") or self.tags.get("body"):
                raise ValueError("Invalid document head.")
        elif tag == "body":
            if self.stack != ["html"] or not self.head_closed or self.tags.get("body"):
                raise ValueError("Invalid document body.")
        elif self.stack == ["html", "head"]:
            if tag != "title" or self.tags.get("title"):
                raise ValueError("Invalid head content.")
        elif self.stack[:2] != ["html", "body"]:
            raise ValueError("Invalid document content.")
        attrs = dict(attrs)
        self.tags[tag] = self.tags.get(tag, 0) + 1
        if tag == "img":
            if set(attrs) != {"src", "alt"} or not attrs["alt"] or "figure" not in self.stack:
                raise ValueError("Invalid figure.")
            self.figures[-1]["png"] = _png(attrs["src"] or "")
            self.figures[-1]["images"] += 1
        elif attrs:
            raise ValueError("HTML attributes are not allowed.")
        if tag == "figure":
            if "figure" in self.stack:
                raise ValueError("Nested figure.")
            self.figures.append({"images": 0, "caption": "", "png": b""})
        if tag == "figcaption":
            if "figure" not in self.stack:
                raise ValueError("Invalid figure caption.")
            if self.figures[-1]["caption"]:
                raise ValueError("Duplicate figure caption.")
        if tag == "tr":
            if self.row is not None or "table" not in self.stack:
                raise ValueError("Invalid table row.")
            self.row = []
        if tag in {"td", "th"}:
            if self.row is None or self.cell is not None:
                raise ValueError("Invalid table cell.")
            self.cell = []
        if tag not in {"img", "br"}:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag not in {"img", "br"}:
            raise ValueError("Invalid self-closing tag.")
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if not self.stack or self.stack.pop() != tag:
            raise ValueError("Invalid HTML nesting.")
        if tag == "head":
            self.head_closed = True
        if tag in {"td", "th"}:
            self.row.append("".join(self.cell).strip())
            self.cell = None
        if tag == "tr":
            self.rows.append(self.row)
            self.row = None

    def handle_data(self, data):
        if (not self.stack or self.stack in (["html"], ["html", "head"])) and data.strip():
            raise ValueError("Invalid document text.")
        if "figcaption" in self.stack and "figure" in self.stack:
            self.figures[-1]["caption"] += data
        if self.cell is not None:
            self.cell.append(data)
        self.text.append(data)


def report_figures(html: str) -> list[bytes]:
    if not isinstance(html, str) or not 1 <= len(html.encode("utf-8")) <= MAX_OUTPUT:
        raise ValueError("Missing or oversized report.")
    parser = _ReportParser()
    parser.feed(html)
    parser.close()
    if (parser.stack or len(parser.figures) != 3 or
            any(figure["images"] != 1 for figure in parser.figures)):
        raise ValueError("Report requires three embedded figures.")
    return [figure["png"] for figure in parser.figures]


def validate_report(html: str, result: dict, *, require_justification: bool = False) -> None:
    if (not isinstance(html, str) or not 1 <= len(html.encode("utf-8")) <= MAX_OUTPUT
            or any(ord(char) < 32 and char not in "\t\r\n" for char in html)):
        raise ValueError("Missing or oversized report.")
    parser = _ReportParser()
    parser.feed(html)
    parser.close()
    if (parser.stack or any(parser.tags.get(tag) != 1 for tag in ("html", "head", "body"))
            or parser.tags.get("figcaption") != 3 or len(parser.figures) != 3 or any(
                figure["images"] != 1 or not figure["caption"].strip() for figure in parser.figures
            )):
        raise ValueError("Report requires three captioned PNG figures.")
    if len({figure["png"] for figure in parser.figures}) != 3:
        raise ValueError("Report figures must be distinct.")
    visible = " ".join(parser.text).casefold()
    if result["vendor"].casefold() not in visible:
        raise ValueError("Report is missing the vendor.")
    summary_rows = [
        ["Recommendation", result["recommendation"]],
        ["Inherent risk", result["inherent"]],
        ["Residual risk", result["residual"]],
        ["Effectiveness", f'{result["effectiveness"]:.2%}'],
    ]
    controls = [[row["id"], row["answer"], row["evidence"].strip()] for row in result["controls"]]
    if (any([row for row in parser.rows if len(row) == 2 and row[0] == expected[0]] != [expected]
            for expected in summary_rows) or any(row not in parser.rows for row in controls)):
        raise ValueError("Report tables do not match the validated assessment.")
    if require_justification:
        topics = ("Control mapping", "Score and history", "Recommendation", "Uncertainty")
        for topic in topics:
            rows = [row for row in parser.rows if len(row) == 3 and row[0] == topic]
            if len(rows) != 1 or not all(rows[0][1:]):
                raise ValueError("Report requires one cited justification for each decision topic.")


def secure_report(html: str, result: dict) -> str:
    validate_report(html, result, require_justification=True)
    csp = ("<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; "
           "img-src data:; style-src 'none'; base-uri 'none'; form-action 'none'\">")
    secured, count = re.subn(r"(?i)<head\s*>", lambda match: match.group() + csp, html, count=1)
    if count != 1:
        raise ValueError("Report has no usable head element.")
    return secured


def _result_data(raw: str, extra_keys: set[str]) -> dict:
    try:
        data = json.loads(raw, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, RecursionError) as exc:
        raise ValueError("Invalid generated assessment.") from exc
    if not isinstance(data, dict) or set(data) != extra_keys | {
        "answers", "instruction_like_evidence", "inherent", "inherent_points",
        "effectiveness", "effectiveness_band", "residual", "recommendation",
        "mandatory", "gaps", "hard_stops", "trend",
    } or not isinstance(data["answers"], dict) or type(data["instruction_like_evidence"]) is not bool:
        raise ValueError("Invalid generated assessment.")
    return data


def validate_submission(raw: str, evidence: str, vendor: str, check_mapping) -> tuple[dict, bool]:
    """Validate the output contract, without reapplying business policy in production."""
    data = _result_data(raw, {"driver"})
    answers = check_mapping(data["answers"], evidence)
    bands = ("Low", "Medium", "High", "Critical")
    value = data["effectiveness"]
    if (type(value) not in (int, float) or not 0 <= value <= 1
            or type(data["inherent_points"]) is not int or data["inherent_points"] < 0
            or data["inherent"] not in bands or data["residual"] not in bands
            or data["effectiveness_band"] not in ("Strong", "Adequate", "Weak", "Poor")
            or data["recommendation"] not in ("Approve", "Approve with Conditions", "Reject")
            or data["trend"] not in ("No prior assessment", "Increased", "Improved", "Unchanged")
            or not isinstance(data["driver"], str) or not 1 <= len(data["driver"].strip()) <= 500
            or not data["driver"].isprintable()):
        raise ValueError("Invalid generated assessment values.")
    for key in ("mandatory", "gaps", "hard_stops"):
        ids = data[key]
        if (not isinstance(ids, list)
                or not all(isinstance(item, str) and re.fullmatch(r"D[1-7]\.[1-9][0-9]?", item) for item in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("Invalid generated control set.")
    gaps = set(data["gaps"])
    hard_stops = set(data["hard_stops"])
    controls = [
        {"id": control_id, "hard_stop": control_id in hard_stops,
         **answers.get(control_id, {"answer": "Not evidenced", "evidence": ""})}
        for control_id in data["mandatory"]
    ]
    if (gaps != {row["id"] for row in controls if row["answer"] != "Yes"}
            or not hard_stops <= gaps or (hard_stops and data["recommendation"] != "Reject")):
        raise ValueError("Generated gaps or hard stops are inconsistent with the assessment.")
    data.update(vendor=vendor, controls=controls, gaps=[row for row in controls if row["id"] in gaps])
    return data, data["instruction_like_evidence"]


def check_mapping(data: dict, evidence: str) -> dict:
    """Every answer must quote the questionnaire exactly."""
    if not all(re.fullmatch(r"D[1-7]\.[1-9][0-9]?", key) for key in data):
        raise ValueError("Use policy control IDs.")
    for row in data.values():
        if not isinstance(row, dict) or set(row) != {"answer", "evidence"}:
            raise ValueError("Each row needs an answer and its evidence quote.")
        quote = row["evidence"]
        if (row["answer"] not in ("Yes", "Partial", "No") or not isinstance(quote, str)
                or not quote.strip() or len(quote) > 500 or quote not in evidence):
            raise ValueError("Quote the questionnaire exactly; omit unsupported controls.")
    return data
