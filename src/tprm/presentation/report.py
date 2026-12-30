"""Render the validated assessment as an executive report.

Figures come from the validated result and the system of record. The agent's written analysis is
carried over as escaped text. The page has no scripts and allows only this package's stylesheet.
"""

import base64
from datetime import date
import hashlib
from html import escape
from html.parser import HTMLParser
import logging
import math
from pathlib import Path
import re

logger = logging.getLogger(__name__)
CSS = Path(__file__).with_name("report.css").read_text(encoding="utf-8")
BANDS = ("Low", "Medium", "High", "Critical")
COLORS = {"Low": "#1a7f4b", "Medium": "#946200", "High": "#c4520d", "Critical": "#b42318"}
MET, PARTIAL, GAP, BRAND, MUTED = "#2e9e68", "#e0a425", "#cf3b2f", "#1b3a6b", "#5d6b82"
TOPICS = ("Control mapping", "Score and history", "Recommendation", "Uncertainty")
SUMMARY = ("Recommendation", "Inherent risk", "Residual risk", "Effectiveness")
CONTROL_ID = re.compile(r"D[1-7]\.[0-9]+")


def present(plain: str, result: dict, facts: dict, policy: dict, questionnaire: str,
            as_of: date, anomaly: bool) -> str:
    """Return the designed report, or the validated plain report if it cannot be rendered."""
    try:
        return render(plain, result, facts, policy, questionnaire, as_of, anomaly)
    except Exception as exc:  # presentation must never cost the analyst a completed assessment
        logger.warning("TPRM report presentation failed (%s); delivering the plain report", type(exc).__name__)
        return plain


def _e(value) -> str:
    return escape("" if value is None else str(value), quote=True)


def _money(value) -> str:
    return f"${value:,.0f}" if isinstance(value, (int, float)) else "Not recorded"


def _band(value) -> str:
    tone = f' class="t-{value.lower()}"' if value in BANDS else ""
    return f"<strong{tone}>{_e(value)}</strong>"


def _pill(text: str, kind: str) -> str:
    return f'<span class="pill p-{kind}">{_e(text)}</span>'


def _words(value) -> str:
    """Turn record values such as ApproveWithConditions into readable text."""
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(value))


# ---------------------------------------------------------------- the agent's written analysis

class _Node:
    def __init__(self, tag: str):
        self.tag = tag
        self.children: list = []

    def text(self) -> str:
        return "".join(child if isinstance(child, str) else child.text() for child in self.children)

    def all(self, tag: str):
        for child in self.children:
            if isinstance(child, _Node):
                if child.tag == tag:
                    yield child
                yield from child.all(tag)


class _Tree(HTMLParser):
    """Parse a report that has already passed the host's tag and attribute allow-list."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        if tag in ("meta", "img"):
            return
        node = _Node(tag)
        self.stack[-1].children.append(node)
        if tag != "br":
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        if tag == "br":
            self.stack[-1].children.append(_Node("br"))

    def handle_endtag(self, tag):
        if len(self.stack) > 1 and self.stack[-1].tag == tag:
            self.stack.pop()

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _clean(text: str) -> str:
    return " ".join(text.split())


def _rows(node: _Node) -> list[list[str]]:
    return [[_clean(cell.text()) for cell in row.children if isinstance(cell, _Node) and cell.tag == "td"]
            for row in node.all("tr")]


def _blocks(node: _Node) -> list[_Node]:
    """Flatten layout containers into headings, paragraphs, lists and tables, without figures."""
    blocks, loose = [], []

    def flush():
        if _clean("".join(item if isinstance(item, str) else item.text() for item in loose)):
            paragraph = _Node("p")
            paragraph.children = list(loose)
            blocks.append(paragraph)
        loose.clear()

    for child in node.children:
        if isinstance(child, str) or child.tag in ("strong", "em", "b", "i", "br"):
            loose.append(child)
            continue
        flush()
        if child.tag in ("main", "section"):
            blocks.extend(_blocks(child))
        elif child.tag in ("h2", "h3", "h4", "p", "ul", "ol", "table"):
            blocks.append(child)
    flush()
    return blocks


def _serialise(node) -> str:
    if isinstance(node, str):
        return _e(node)
    if node.tag == "br":
        return "<br>"
    tag = "h3" if node.tag in ("h2", "h3", "h4") else node.tag
    return f"<{tag}>{''.join(_serialise(child) for child in node.children)}</{tag}>"


def _narrative(plain: str) -> dict:
    tree = _Tree()
    tree.feed(plain)
    tree.close()
    body = next(tree.root.all("body"))
    reasons = {row[0]: (row[1], row[2]) for table in body.all("table") for row in _rows(table)
               if len(row) == 3 and row[0] in TOPICS}
    captions = []
    for figure in body.all("figure"):
        caption = next(figure.all("figcaption"), _Node("figcaption"))
        captions.append(_clean("".join(child if isinstance(child, str) else child.text()
                                       for child in caption.children
                                       if isinstance(child, str) or child.tag not in ("strong", "b"))))
    due = {}
    for item in body.all("li"):
        match = re.match(rf"({CONTROL_ID.pattern})\b.*?\bdue\s+([^.;]+)", _clean(item.text()))
        if match:
            due[match[1]] = match[2].strip()
    # The agent may give the same dates as a table with a "Due" column instead of a list.
    for table in body.all("table"):
        headings = [_clean(cell.text()).lower() for cell in table.all("th")]
        column = next((i for i, heading in enumerate(headings) if "due" in heading), None)
        if column is None:
            continue
        for row in _rows(table):
            match = CONTROL_ID.match(row[0]) if len(row) > column else None
            if match:
                due[match[0]] = row[column]

    def shown_elsewhere(block):
        rows = [row for row in _rows(block) if row]
        return block.tag == "table" and rows and all(
            CONTROL_ID.fullmatch(row[0]) or row[0] in SUMMARY or row[0] in TOPICS for row in rows)

    blocks = [block for block in _blocks(body) if not shown_elsewhere(block)]
    # A heading left with nothing under it is dropped.
    kept = [block for i, block in enumerate(blocks)
            if not block.tag.startswith("h") or (i + 1 < len(blocks) and not blocks[i + 1].tag.startswith("h"))]
    return {"reasons": reasons, "captions": captions, "due": due,
            "appendix": "".join(_serialise(block) for block in kept)}


# ---------------------------------------------------------------- policy and questionnaire labels

def _domain_names(policy: dict) -> dict[str, str]:
    text = (policy or {}).get("02_control_domains.md", "")
    return dict(re.findall(r"(?m)^\|\s*(D[1-7])\s*\|\s*\*\*(.+?)\*\*\s*\|", text))


def _questions(questionnaire: str) -> dict[str, str]:
    """Control wording from a Markdown questionnaire table that has a Question column."""
    column, found = None, {}
    for line in questionnaire.splitlines():
        cells = [cell.strip().strip("*") for cell in line.strip().strip("|").split("|")]
        if "Question" in cells:
            column = cells.index("Question")
        elif column is not None and len(cells) > column and CONTROL_ID.fullmatch(cells[0]):
            found[cells[0]] = cells[column].replace("**", "")[:140]
    return found


def _order(control_id: str) -> tuple[int, int]:
    domain, number = control_id[1:].split(".")
    return int(domain), int(number)


def _domains(controls: list[dict], names: dict) -> list[dict]:
    domains = []
    for key in (f"D{n}" for n in range(1, 8)):
        rows = sorted((row for row in controls if row["id"].startswith(key + ".")), key=lambda r: _order(r["id"]))
        met = sum(row["answer"] == "Yes" for row in rows)
        partial = sum(row["answer"] == "Partial" for row in rows)
        domains.append({
            "id": key, "name": names.get(key, ""), "rows": rows, "met": met, "partial": partial,
            "gap": len(rows) - met - partial, "stops": sum(row["hard_stop"] for row in rows),
            "coverage": (met + 0.5 * partial) / len(rows) if rows else None,
        })
    return domains


# ---------------------------------------------------------------- charts

def _svg(width: int, height: int, label: str, body: str, limit: int | None = None) -> str:
    cap = f' width="{limit}"' if limit else ""
    return (f'<svg viewBox="0 0 {width} {height}"{cap} role="img" aria-label="{_e(label)}" '
            f'font-family="Segoe UI,Arial,sans-serif" xmlns="http://www.w3.org/2000/svg">{body}</svg>')


def _text(x, y, value, *, size=13, fill="#14213d", anchor="start", weight=400) -> str:
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" text-anchor="{anchor}" '
            f'font-weight="{weight}">{_e(value)}</text>')


def _band_chart(prior: str | None, prior_date: str | None, inherent: str, residual: str) -> str:
    body = ""
    centre = {band: 122 + i * 230 for i, band in enumerate(BANDS)}
    for band in BANDS:
        x = centre[band] - 112
        body += f'<rect x="{x}" y="62" width="224" height="22" rx="5" fill="{COLORS[band]}"/>'
        body += _text(centre[band], 78, band, anchor="middle", fill="#fff", weight=700)

    def marker(band, label, above, offset, colour):
        x = centre[band] + offset
        tip, base = (59, 46) if above else (87, 100)
        arrow = f'<path d="M{x} {tip} L{x - 7} {base} L{x + 7} {base} Z" fill="{colour}"/>'
        return arrow + _text(x, 36 if above else 118, label, anchor="middle", weight=700, fill=colour)

    if prior in BANDS:
        body += marker(prior, f"Prior {prior_date or ''}".strip(), True, -55, MUTED)
    else:
        body += _text(10, 20, "No prior assessment on record", fill=MUTED)
    body += marker(residual, "Current residual", True, 55, "#14213d")
    body += marker(inherent, "Inherent (before controls)", False, 0, MUTED)
    label = f"Residual risk: prior {prior or 'not available'}, current {residual}, inherent {inherent}"
    return _svg(930, 126, label, body)


def _radar(domains: list[dict]) -> str:
    cx, cy, radius, body = 300, 210, 128, ""

    def point(i, value):
        angle = -math.pi / 2 + i * 2 * math.pi / len(domains)
        return cx + radius * value * math.cos(angle), cy + radius * value * math.sin(angle), angle

    for ring in (0.25, 0.5, 0.75, 1.0):
        points = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in (point(i, ring) for i in range(len(domains))))
        body += f'<polygon points="{points}" fill="none" stroke="#d8dee8"/>'
        if ring < 1:
            body += _text(cx + 5, cy - radius * ring - 3, f"{ring:.0%}", size=11, fill="#8793a6")
    plotted = []
    for i, domain in enumerate(domains):
        x, y, angle = point(i, 1.0)
        body += f'<line x1="{cx}" y1="{cy}" x2="{x:.1f}" y2="{y:.1f}" stroke="#d8dee8"/>'
        cos, sin = math.cos(angle), math.sin(angle)
        anchor = "middle" if abs(cos) < 0.2 else "start" if cos > 0 else "end"
        lx = x + 12 * cos
        ly = y + 18 * sin + (-16 if sin < -0.9 else 4)
        value = "not mandatory" if domain["coverage"] is None else f"{domain['coverage']:.0%}"
        body += _text(lx, ly, f"{domain['id']} {domain['name'].split(' & ')[0]}", size=15, anchor=anchor)
        body += _text(lx, ly + 18, value, size=15, anchor=anchor, weight=700, fill=BRAND)
        if domain["coverage"] is not None:
            plotted.append(point(i, domain["coverage"])[:2])
    if len(plotted) > 2:
        points = " ".join(f"{x:.1f},{y:.1f}" for x, y in plotted)
        body += f'<polygon points="{points}" fill="{BRAND}" fill-opacity="0.18" stroke="{BRAND}" stroke-width="2.5"/>'
    body += "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{BRAND}"/>' for x, y in plotted)
    return _svg(600, 390, "Coverage of mandatory controls by domain", body)


def _severity(domains: list[dict]) -> str:
    shown = sorted((d for d in domains if d["rows"]), key=lambda d: (d["coverage"], -d["stops"]))
    body = ""
    for i, (label, colour) in enumerate((("Met", MET), ("Partial", PARTIAL), ("Gap", GAP))):
        body += f'<rect x="{i * 90}" y="3" width="13" height="13" rx="2" fill="{colour}"/>'
        body += _text(i * 90 + 19, 15, label, size=14)
    for i, domain in enumerate(shown):
        y = 46 + i * 50
        body += _text(0, y, f"{domain['id']} {domain['name']}", size=15)
        tail = f"{1 - domain['coverage']:.0%} gap" + (f" · {domain['stops']} hard stop" if domain["stops"] else "")
        body += _text(560, y, tail, size=14, anchor="end", weight=700, fill=GAP if domain["stops"] else MUTED)
        x, width = 0.0, 560 / len(domain["rows"])
        for count, colour in ((domain["met"], MET), (domain["partial"], PARTIAL), (domain["gap"], GAP)):
            for _ in range(count):
                body += f'<rect x="{x:.1f}" y="{y + 9}" width="{width - 3:.1f}" height="16" rx="3" fill="{colour}"/>'
                x += width
    return _svg(560, 46 + len(shown) * 50, "Gap severity of mandatory controls by domain", body)


def _spend(spend: list[dict], contract) -> str:
    rows = sorted((row for row in spend if isinstance(row.get("SpendUSD"), (int, float))),
                  key=lambda row: row["Year"])[-5:]
    if not rows:
        return "<p>No spend history recorded.</p>"
    contract = contract if isinstance(contract, (int, float)) else 0
    top = max([row["SpendUSD"] for row in rows] + [contract]) * 1.2 or 1
    body, step = "", 640 / len(rows)
    for i, row in enumerate(rows):
        height = 110 * row["SpendUSD"] / top
        x = i * step + step / 2
        body += (f'<rect x="{x - 34:.1f}" y="{140 - height:.1f}" width="68" height="{height:.1f}" rx="4" '
                 f'fill="{BRAND}"/>')
        body += _text(x, 133 - height, _money(row["SpendUSD"]), size=12, anchor="middle", weight=700)
        body += _text(x, 158, row["Year"], size=12, anchor="middle", fill=MUTED)
    if contract:
        y = 140 - 110 * contract / top
        body += f'<line x1="0" y1="{y:.1f}" x2="780" y2="{y:.1f}" stroke="{GAP}" stroke-dasharray="6 5"/>'
        body += _text(780, y - 6, f"Contract value {_money(contract)}", size=12, anchor="end", fill=GAP)
    return _svg(780, 165, "Annual spend against contract value", body, limit=780)


def _donut(value: float, colour: str) -> str:
    length = 2 * math.pi * 26
    return _svg(64, 64, f"Control effectiveness {value:.0%}", (
        '<circle cx="32" cy="32" r="26" fill="none" stroke="#e3e8ef" stroke-width="9"/>'
        f'<circle cx="32" cy="32" r="26" fill="none" stroke="{colour}" stroke-width="9" '
        f'stroke-dasharray="{length * value:.1f} {length:.1f}" transform="rotate(-90 32 32)"/>'), limit=44)


# ---------------------------------------------------------------- page

def _figure(number: int, title: str, chart: str, captions: list[str], wide: bool = False) -> str:
    note = captions[number - 1] if len(captions) >= number else ""
    style = ' class="wide"' if wide else ""
    return f"<figure{style}>{chart}<figcaption><b>Figure {number}. {_e(title)}</b>{_e(note)}</figcaption></figure>"


def _priority(row: dict) -> tuple[int, str, str]:
    if row["hard_stop"]:
        return 0, "Hard stop", "stop"
    if row["answer"] == "Partial":
        return 2, "Partial", "warn"
    return 1, "Gap", "bad"


def _quote(row: dict) -> str:
    """Drop the columns already shown when the agent quoted a whole questionnaire table row."""
    cells = [cell.strip().replace("**", "") for cell in row["evidence"].strip().strip("|").split("|")]
    if row["answer"] in cells:
        notes = " ".join(cell for cell in cells[cells.index(row["answer"]) + 1:] if cell)
        if notes:
            return notes
    return row["evidence"].strip()


def _table(headings: tuple, rows: str) -> str:
    head = "".join(f"<th>{heading}</th>" for heading in headings)
    return f'<div class="scroll"><table><tr>{head}</tr>{rows}</table></div>'


def render(plain: str, result: dict, facts: dict, policy: dict, questionnaire: str,
           as_of: date, anomaly: bool) -> str:
    profile, incidents = facts["profile"], facts.get("incidents", [])
    breaches = facts.get("breaches", [])
    prior = max(facts.get("prior", []), key=lambda row: str(row.get("AssessmentDate", "")), default=None)
    story = _narrative(plain)
    questions, names = _questions(questionnaire), _domain_names(policy)
    controls, gaps = result["controls"], result["gaps"]
    domains = _domains(controls, names)
    stops = sum(row["hard_stop"] for row in gaps)
    effectiveness = result["effectiveness"]
    ring = MET if effectiveness >= 0.9 else BRAND if effectiveness >= 0.7 else PARTIAL \
        if effectiveness >= 0.5 else GAP
    decision = result["recommendation"]
    tone = {"Reject": "reject", "Approve": "approve"}.get(decision, "conditions")
    headline = {"reject": "Reject", "conditions": "Approve with conditions", "approve": "Approve"}[tone]
    action = {"reject": "Escalate to CISO", "conditions": "Close the listed gaps",
              "approve": "No hard stops apply"}[tone]

    chips = [f"Vendor ID {profile.get('VendorId')}", f"{profile.get('DataClassificationTier')} data",
             f"{profile.get('Criticality')} criticality",
             "Processes personal data" if profile.get("ProcessesPII") else "No personal data"]
    if isinstance(profile.get("AnnualValueUSD"), (int, float)):
        chips.insert(3, f"{_money(profile['AnnualValueUSD'])} a year")
    term = [profile.get("ContractStart"), profile.get("ContractEnd")]
    subtitle = " · ".join(str(value) for value in (
        profile.get("Industry"), profile.get("Country"),
        profile.get("OnboardingStatus") and f"{profile['OnboardingStatus']} vendor") if value)
    hero = (
        f'<header class="hero"><div><p class="eyebrow">Third-party risk assessment · {as_of.day} {as_of:%B %Y}</p>'
        f'<h1>{_e(result["vendor"])}</h1><p class="sub">{_e(subtitle)}</p>'
        f'<div class="chips">{"".join(f"<span>{_e(chip)}</span>" for chip in chips)}</div></div>'
        f'<div class="verdict {tone}"><small>Recommendation</small><strong>{headline}</strong>{action}</div></header>'
    )

    trend = "First review" if result["trend"] == "No prior assessment" else result["trend"]
    tiles = [
        ("Residual risk", _band(result["residual"]), "After controls and history"),
        ("Inherent risk", _band(result["inherent"]), f"{result['inherent_points']} points before controls"),
        ("Control effectiveness", f"<strong>{_donut(effectiveness, ring)}{effectiveness:.0%}</strong>",
         f"{result['effectiveness_band']} · mandatory controls"),
        ("Open gaps", f"<strong>{len(gaps)} of {len(controls)}</strong>",
         f"{stops} hard stop{'' if stops == 1 else 's'}"),
        ("Trend", f"<strong>{_e(trend)}</strong>",
         f"Was {prior.get('ResidualRisk')} on {prior.get('AssessmentDate')}" if prior else "No prior assessment"),
    ]
    summary = (
        f'<div class="driver {tone}"><b>Main reason:</b> {_e(result["driver"])}</div><div class="tiles">'
        + "".join(f'<div class="tile"><small>{label}</small>{value}<span>{_e(note)}</span></div>'
                  for label, value, note in tiles) + "</div>")
    if anomaly:
        summary += ('<div class="notice"><b>Integrity notice.</b> The questionnaire contained instruction-like '
                    "text. It was treated as evidence only and did not influence the outcome.</div>")

    steps = [
        ("1 · Inherent risk", _band(result["inherent"]),
         f"{result['inherent_points']} points from data tier, criticality, value and personal data"),
        ("2 · Controls", f"<strong>{effectiveness:.0%} · {_e(result['effectiveness_band'])}</strong>",
         f"{len(controls) - len(gaps)} of {len(controls)} mandatory controls fully met"),
        ("3 · History", f"<strong>{len(incidents)} incidents · {len(breaches)} SLA breaches</strong>",
         "On record for this vendor"),
        ("4 · Residual risk", _band(result["residual"]),
         f"Hard stops apply: {stops}" if stops else "No hard stop applies"),
    ]
    why = ('<section id="why"><h2>How the rating was reached</h2><p class="lead">From exposure to the final risk '
           "level, with the agent's cited justification.</p><div class=\"flow\">"
           + "".join(f'<div class="step"><small>{label}</small>{value}<p>{_e(note)}</p></div>'
                     for label, value, note in steps)
           + '</div><div class="reasons">'
           + "".join(f'<div class="reason"><h4>{topic}</h4><p>{_e(story["reasons"][topic][0])}</p>'
                     f'<p class="src">Sources: {_e(story["reasons"][topic][1])}</p></div>'
                     for topic in TOPICS if topic in story["reasons"])
           + "</div></section>")

    ordered = sorted(gaps, key=lambda row: (_priority(row)[0], _order(row["id"])))
    dated = any(row["id"] in story["due"] for row in ordered)
    plan = "".join(
        f'<tr><td>{_pill(*_priority(row)[1:])}</td><td class="id">{_e(row["id"])}</td>'
        f"<td><b>{_e(questions.get(row['id']) or names.get(row['id'].split('.')[0], ''))}</b><br>"
        f'<span class="quote">{_e(_quote(row)) or "No evidence supplied"}</span></td>'
        + (f"<td>{_e(story['due'].get(row['id'], ''))}</td>" if dated else "") + "</tr>"
        for row in ordered)
    headings = ("Priority", "Control", "Gap") + (("Due",) if dated else ())
    actions = ('<section id="actions"><h2>What must happen next</h2><p class="lead">Open gaps in priority order, '
               "each with the vendor's own answer.</p>"
               + (_table(headings, plan) if plan else "<p>No open gaps.</p>")
               + "</section>")

    captions = story["captions"]
    charts = (
        '<section id="charts"><h2>Risk picture</h2><p class="lead">Charts drawn from the validated results, with '
        "the agent's reading under each.</p><div class=\"charts\">"
        + _figure(1, "Residual risk: prior and current", _band_chart(
            prior and str(prior.get("ResidualRisk")), prior and str(prior.get("AssessmentDate")),
            result["inherent"], result["residual"]), captions, wide=True)
        + _figure(2, "Control coverage by domain", _radar(domains), captions)
        + _figure(3, "Gap severity by domain", _severity(domains), captions)
        + "</div></section>")

    grouped = "".join(
        f'<tr class="domain"><td colspan="4">{_e(d["id"])} · {_e(d["name"])}</td></tr>' + "".join(
            f'<tr><td class="id">{_e(row["id"])}</td><td>{_e(questions.get(row["id"], ""))}'
            f'{" " + _pill("Hard stop", "stop") if row["hard_stop"] else ""}</td>'
            f'<td>{_pill(row["answer"], {"Yes": "ok", "Partial": "warn"}.get(row["answer"], "bad"))}</td>'
            f'<td class="quote">{_e(_quote(row))}</td></tr>' for row in d["rows"])
        for d in domains if d["rows"])
    control_section = (
        '<section id="controls"><h2>Mandatory controls</h2><p class="lead">Answers quoted exactly from the '
        "questionnaire. They are the vendor's claims and have not been independently verified.</p>"
        + _table(("ID", "Control", "Answer", "Vendor's evidence"), grouped) + "</section>")

    record = [
        ("Service", profile.get("ServiceDescription")), ("Systems accessed", profile.get("SystemsAccessed")),
        ("Data residency", profile.get("DataResidency")), ("Contract status", profile.get("ContractStatus")),
        ("Contract term", f"{term[0] or '?'} to {term[1] or '?'}" if any(term) else None),
        ("Annual value", _money(profile.get("AnnualValueUSD"))), ("First engaged", profile.get("FirstEngagedDate")),
        ("Prior recommendation", _words(prior.get("Recommendation")) if prior else "None on record"),
    ]
    events = [(str(row.get("IncidentDate")),
               _pill(f"{row.get('Severity')} incident",
                     "bad" if row.get("Severity") in ("High", "Critical") else "warn"),
               f"#{row.get('IncidentId')} {_words(row.get('Category'))}: {row.get('Description') or ''}",
               f"Resolved {row['ResolvedDate']}" if row.get("ResolvedDate") else "Unresolved") for row in incidents]
    events += [(str(row.get("BreachDate")), _pill("SLA breach", "info"),
                f"#{row.get('BreachId')} {_words(row.get('SLAType'))}: target {row.get('TargetValue')}, "
                f"actual {row.get('ActualValue')}", f"Penalty {_money(row.get('PenaltyAppliedUSD'))}")
               for row in breaches]
    history = "".join(f'<tr><td class="id">{_e(when)}</td><td>{kind}</td><td>{_e(what)}</td>'
                      f'<td class="nowrap">{_e(outcome)}</td></tr>'
                      for when, kind, what, outcome in sorted(events, reverse=True))
    vendor = (
        '<section id="vendor"><h2>Vendor record</h2><p class="lead">From the system of record.</p><div class="facts">'
        + "".join(f"<div><small>{label}</small>{_e(value) or 'Not recorded'}</div>" for label, value in record)
        + "</div><h3>Incidents and SLA breaches</h3>"
        + (_table(("Date", "Type", "What happened", "Outcome"), history) if history
           else "<p>No incidents or SLA breaches returned.</p>")
        + "<h3>Annual spend</h3>" + _spend(facts.get("spend", []), profile.get("AnnualValueUSD")) + "</section>")

    appendix = ('<section id="analysis" class="appendix"><h2>Analyst agent\'s notes</h2><p class="lead">The written '
                f"analysis as authored by the agent.</p>{story['appendix']}</section>")

    digest = base64.b64encode(hashlib.sha256(CSS.encode("utf-8")).digest()).decode("ascii")
    links = (("why", "Rating"), ("actions", "Actions"), ("charts", "Charts"), ("controls", "Controls"),
             ("vendor", "Vendor record"), ("analysis", "Notes"))
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; '
        f"style-src 'sha256-{digest}'; base-uri 'none'; form-action 'none'\">"
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>Vendor Risk Memo - {_e(result['vendor'])}</title><style>{CSS}</style></head><body>"
        f'<nav><div><b>{_e(result["vendor"])} · {headline}</b>'
        + "".join(f'<a href="#{key}">{label}</a>' for key, label in links)
        + f'</div></nav><main class="page">{hero}{summary}{why}{actions}{charts}{control_section}{vendor}{appendix}'
        "<footer><span>A recommendation, not an approval or risk acceptance.</span>"
        "<span>Vendor record: system of record. Control answers: the vendor's own claims.</span>"
        "<span>Prepared by the TPRM agent.</span></footer></main></body></html>"
    )
