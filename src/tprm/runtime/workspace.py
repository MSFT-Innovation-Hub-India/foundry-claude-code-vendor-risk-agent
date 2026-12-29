"""Strict, explicit session file operations; never load instructions from uploads."""

import io
import os
from pathlib import Path
import re
import tempfile
import zipfile

from openpyxl import load_workbook

MAX_UPLOAD = 2_000_000
MAX_TEXT = 48_000
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\Z")
REPORT_NAME = re.compile(r"report-[a-f0-9]{32}\.html\Z")


def atomic_write(target: Path, text: str) -> None:
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


class Workspace:
    def __init__(self, root: Path):
        self.root = root.resolve(strict=True)

    def _read(self, name: str, limit: int) -> bytes:
        if not FILE_NAME.fullmatch(name):
            raise ValueError("Supply a single session filename, not a path.")
        path = self.root / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("The requested file is not present in this session.")
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
        if len(data) > limit:
            raise ValueError("The file is larger than this demo accepts.")
        return data

    def questionnaire(self, *, filename: str | None, text: str | None) -> str:
        if (filename is None) == (text is None):
            raise ValueError("Provide either an uploaded questionnaire or pasted evidence.")
        if filename is not None:
            suffix = Path(filename).suffix.lower()
            if suffix not in {".xlsx", ".md", ".txt", ".csv"}:
                raise ValueError("Supported questionnaires: XLSX, Markdown, TXT, and CSV.")
            data = self._read(filename, MAX_UPLOAD if suffix == ".xlsx" else MAX_TEXT * 4)
            text = self._spreadsheet(data) if suffix == ".xlsx" else data.decode("utf-8-sig")
        if not text or not text.strip() or len(text) > MAX_TEXT or "\x00" in text:
            raise ValueError("Questionnaire must contain 1–48,000 text characters.")
        return text.strip()

    @staticmethod
    def _spreadsheet(data: bytes) -> str:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                entries = archive.infolist()
                if len(entries) > 200 or sum(item.file_size for item in entries) > 12_000_000:
                    raise ValueError("Workbook decompression limit exceeded.")
            workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
            try:
                lines = []
                if len(workbook.worksheets) > 12:
                    raise ValueError("Workbook contains too many sheets.")
                for sheet in workbook.worksheets:
                    lines.append(f"[{sheet.title}]")
                    for count, row in enumerate(sheet.iter_rows(max_col=40, values_only=True), 1):
                        if count > 1000:
                            raise ValueError("Workbook contains too many rows.")
                        if any(value is not None for value in row):
                            lines.append(f"{count}: " + " | ".join("" if value is None else str(value) for value in row))
                return "\n".join(lines)
            finally:
                workbook.close()
        except (zipfile.BadZipFile, KeyError, OSError, SyntaxError) as exc:
            raise ValueError("Unable to read the XLSX questionnaire.") from exc

    def write_report(self, name: str, html: str) -> None:
        if not REPORT_NAME.fullmatch(name):
            raise ValueError("Invalid generated report filename.")
        atomic_write(self.root / name, html)

    def read_report(self, name: str) -> str:
        if not REPORT_NAME.fullmatch(name):
            raise ValueError("Supply the generated report filename.")
        return self._read(name, 2_000_000).decode("utf-8")
