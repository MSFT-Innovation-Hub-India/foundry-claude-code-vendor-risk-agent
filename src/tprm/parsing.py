"""Deterministic reading of the analyst's turn, before any model is involved."""

from dataclasses import dataclass
import re

from errors import InputError

QUESTIONNAIRE_HEADING = re.compile(
    r"#[ \t]+Vendor Security Questionnaire(?:[ \t]+[—-][ \t]+submitted response)?", re.IGNORECASE,
)
QUESTIONNAIRE_VENDOR = re.compile(
    r"\*\*Vendor:\*\*[ \t]*(.+?)[ \t]+\*\*Vendor ID:\*\*[ \t]*(V?[0-9]{1,9})", re.IGNORECASE,
)
MARKER = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}\Z")


@dataclass(frozen=True)
class Request:
    action: str
    vendor: str = ""
    filename: str | None = None
    text: str | None = None
    submitted_vendor_name: str | None = None


def parse_questionnaire(text: str) -> Request | None:
    heading, _, body = text.partition("\n")
    if not QUESTIONNAIRE_HEADING.fullmatch(heading.strip()):
        return None
    metadata, _, answers = body.lstrip().partition("\n")
    match = QUESTIONNAIRE_VENDOR.fullmatch(metadata.strip())
    if not match:
        return None
    name, vendor_id = match.groups()
    if not 1 <= len(name) <= 120 or not name.isprintable():
        raise InputError("Supply a valid vendor name in the questionnaire header.")
    if not re.search(r"(?m)^[ \t]*\|[ \t]*D[1-7]\.[0-9]+[ \t]*\|", answers):
        raise InputError("Supply a completed questionnaire with at least one control response.")
    return Request("assess", vendor_id, text=text, submitted_vendor_name=name)


def parse(text: str) -> Request:
    if len(text) > 49_000:
        raise InputError("Questionnaire input is too long.")
    text = text.lstrip("\ufeff").strip().replace("\r\n", "\n")
    questionnaire = parse_questionnaire(text)
    if questionnaire is not None:
        return questionnaire
    header, _, evidence = text.partition("\n\n")
    verb, _, args = header.partition(" ")
    if verb.casefold() == "assess" and "|" in header and "\n" not in header:
        vendor, _, filename = args.partition("|")
        vendor = vendor.strip()
        if not 1 <= len(vendor) <= 120 or any(not ch.isprintable() for ch in vendor):
            raise InputError("Supply one vendor name or ID.")
        if not filename.strip() or evidence:
            raise InputError("Supply one uploaded filename or pasted questionnaire, not both.")
        return Request("assess", vendor, filename=filename.strip())
    if verb.casefold() == "read" and args and not evidence:
        return Request("report", filename=args.strip())
    if header.casefold() == "sandbox read" and not evidence:
        return Request("sandbox-read")
    if header.casefold().startswith("sandbox write ") and not evidence:
        marker = header[14:].strip()
        if not MARKER.fullmatch(marker):
            raise InputError("Use a short alphanumeric sandbox marker.")
        return Request("sandbox-write", text=marker)
    if not text or text.casefold() == "help":
        return Request("help")
    return Request("interpret", text=text)
