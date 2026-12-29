"""Deterministic assessment of MCP facts and questionnaire responses."""

import calendar
from datetime import date, timedelta
from decimal import Decimal
from math import isfinite
import re


CONTROLS = {
    "D1.1": "MFA on all user access to company data",
    "D1.2": "Enforced MFA on all administrative access",
    "D1.3": "Least-privilege access and role-based permissions",
    "D2.1": "Encryption in transit",
    "D2.2": "Encryption at rest",
    "D2.3": "Backup encryption with managed key custody and rotation",
    "D3.1": "Documented incident-response plan",
    "D3.2": "Contractual breach notification within 72 hours",
    "D4.1": "Continuity and recovery plan with defined RTO and RPO",
    "D4.2": "Recovery restore test in the last 12 months",
    "D5.1": "Signed data-processing agreement",
    "D5.2": "Data residency guaranteed for the contracted region",
    "D5.3": "Documented data retention and secure deletion",
    "D6.1": "Complete, disclosed subprocessor inventory",
    "D6.2": "Contractual advance notice of subprocessor changes",
    "D7.1": "Security governance or certification required by the data tier",
    "D7.2": "Penetration test in the last 12 months",
    "D7.3": "Vulnerability management program",
}
_CLOSURE = dict(zip(CONTROLS, (
    "Identity policy and enforcement sample covering all users with data access.",
    "Administrative role inventory and an MFA enforcement export.",
    "Role matrix and a recent access review.",
    "TLS configuration and transport-encryption test results.",
    "Storage inventory and encryption configuration for all in-scope stores.",
    "Backup encryption configuration, custody controls and key-rotation records.",
    "Approved incident-response plan and owner.",
    "Executed contract clause committing to notification within 72 hours.",
    "Approved recovery plan specifying RTO and RPO.",
    "Dated report of a successful restore test within 12 months.",
    "Executed DPA covering the service.",
    "Contractual region guarantee and processing-location inventory.",
    "Retention schedule and secure deletion procedures.",
    "Current, complete list of subprocessors for the service.",
    "Executed terms requiring advance notice of subprocessor changes.",
    "Current SOC 2 Type II report or ISO 27001 certificate.",
    "Dated penetration-test summary from the past 12 months.",
    "Vulnerability management policy and recent tracking records.",
)))
_TIER_ADDS = {
    "Public": ("D7.1",),
    "Internal": ("D1.3", "D2.1", "D3.1"),
    "Confidential": ("D1.1", "D2.2", "D4.1", "D5.1", "D5.3", "D6.1"),
    "Restricted": ("D1.2", "D2.3", "D3.2", "D4.2", "D5.2", "D6.2", "D7.2"),
}
_HARD_STOPS = {"D1.2", "D2.2", "D2.3", "D3.2"}
_BANDS = ("Low", "Medium", "High", "Critical")
_SCORES = {"Yes": 1.0, "Partial": 0.5, "No": 0.0, "Not evidenced": 0.0}
_POLICIES = (
    "03_control_requirements_by_tier.md", "04_risk_scoring_methodology.md",
    "05_incident_and_sla_adjustments.md", "06_recommendation_thresholds.md",
    "07_report_standards.md",
)


def _object(value, path):
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be an object")
    return value


def _required(row, key):
    if key not in row:
        raise ValueError(f"Missing field: {key}")
    return row[key]


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be nonempty text")
    return value


def _one_of(value, options, label):
    if not isinstance(value, str) or value not in options:
        raise ValueError(f"Invalid {label}")
    return value


def _positive_id(value, label):
    if type(value) is not int or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _amount(value, label):
    if type(value) not in (int, float):
        raise ValueError(f"{label} must be a nonnegative finite number")
    number = Decimal(str(value))
    if not number.is_finite() or number < 0 or not isfinite(float(number)):
        raise ValueError(f"{label} must be a nonnegative finite number")
    return number


def _date(value, label):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError(f"{label} must be a valid YYYY-MM-DD date")


def _months_back(day, months):
    year, month = divmod(day.year * 12 + day.month - 1 - months, 12)
    if year < 1:
        return date.min
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def _rows(facts, key, id_key, vendor_id):
    value = _required(facts, key)
    if not isinstance(value, list):
        raise ValueError(f"{key} must be a list of rows")
    seen = set()
    for row in value:
        row = _object(row, key)
        row_id = _positive_id(_required(row, id_key), id_key)
        if row_id in seen:
            raise ValueError(f"Duplicate {id_key}: {row_id}")
        if "VendorId" in row and _positive_id(row["VendorId"], "VendorId") != vendor_id:
            raise ValueError(f"{key} contains another vendor's row")
        seen.add(row_id)
        yield row, row_id


def _duration(value):
    units = {"s": 1, "sec": 1, "m": 60, "min": 60, "h": 3600, "hr": 3600, "d": 86400}
    match = re.fullmatch(
        r"([0-9]+(?:\.[0-9]+)?)\s*(s|sec|m|min|h|hr|d)",
        _text(value, "ResolutionTime value").strip().lower(),
    )
    if not match:
        raise ValueError("ResolutionTime values require explicit duration units")
    return Decimal(match[1]) * units[match[2]]


def _band(index):
    return _BANDS[max(0, min(index, len(_BANDS) - 1))]


def _domain(control_id):
    return control_id.split(".", 1)[0]


def _history(facts, vendor_id, as_of):
    cutoff12 = _months_back(as_of, 12)
    cutoff24 = _months_back(as_of, 24)
    incident_refs, breach_refs = [], []
    data_breaches, severe, unresolved, compliance = [], [], [], []
    availability, material, resolution = [], [], []

    for row, row_id in _rows(facts, "incidents", "IncidentId", vendor_id):
        day = _date(_required(row, "IncidentDate"), "IncidentDate")
        resolved = _required(row, "ResolvedDate")
        if resolved is not None:
            resolved = _date(resolved, "ResolvedDate")
            if resolved < day:
                raise ValueError("ResolvedDate cannot precede IncidentDate")
        severity = _one_of(_required(row, "Severity"), _BANDS, "Severity")
        category = _one_of(_required(row, "Category"), (
            "DataBreach", "Outage", "Compliance", "Other",
        ), "Category")
        if day > as_of:
            continue
        ref = {"id": row_id, "date": day.isoformat(), "type": category, "source": "Incident"}
        incident_refs.append(ref)
        if day >= cutoff12 and category == "DataBreach":
            data_breaches.append(ref)
        if day >= cutoff12 and severity in ("High", "Critical"):
            severe.append(ref)
        if resolved is None or resolved > as_of:
            unresolved.append(ref)
        if day >= cutoff24 and category == "Compliance":
            compliance.append(ref)

    for row, row_id in _rows(facts, "breaches", "BreachId", vendor_id):
        day = _date(_required(row, "BreachDate"), "BreachDate")
        kind = _one_of(_required(row, "SLAType"), (
            "Availability", "ResponseTime", "ResolutionTime",
        ), "SLAType")
        penalty = _amount(_required(row, "PenaltyAppliedUSD"), "PenaltyAppliedUSD")
        target = _text(_required(row, "TargetValue"), "TargetValue")
        actual = _text(_required(row, "ActualValue"), "ActualValue")
        slow = False
        if kind == "ResolutionTime":
            target_duration = _duration(target)
            if target_duration <= 0:
                raise ValueError("ResolutionTime target must be positive")
            slow = _duration(actual) > 3 * target_duration
        if day > as_of:
            continue
        ref = {
            "id": row_id, "date": day.isoformat(), "type": kind, "source": "SLA breach",
            "target": target, "actual": actual, "penalty_usd": float(penalty),
        }
        breach_refs.append(ref)
        if day >= cutoff24:
            if kind == "Availability":
                availability.append(ref)
                if penalty > 1000:
                    material.append(ref)
            elif slow:
                resolution.append(ref)

    adjustments = []

    def add(rule, movement, refs, domains=()):
        if refs:
            adjustments.append({
                "rule": rule, "bands": movement, "sources": sorted(
                    refs, key=lambda ref: (ref["date"], ref["id"]),
                ), "domains": list(domains), "policy": _POLICIES[2],
            })

    add("Data breach in the last 12 months", 1, data_breaches)
    for ref in sorted(severe, key=lambda item: (item["date"], item["id"])):
        add("High or Critical incident in the last 12 months", 1, [ref])
    add("Incident unresolved as of assessment", 1, unresolved)
    add("Compliance incident corroborates relevant privacy or subprocessor gaps",
        0, compliance, ("D5", "D6"))
    add("Repeated availability breaches or penalty above $1,000",
        1, availability if len(availability) >= 2 else material)
    add("Resolution time exceeded three times the target",
        1, resolution, ("D3",))
    return adjustments, incident_refs, breach_refs


def assess(facts: dict, answers: dict[str, dict[str, str]], as_of: date) -> dict:
    """Validate the MCP snapshot and apply tier, scoring, history and decision policy."""
    if type(as_of) is not date:
        raise ValueError("as_of must be a date")
    facts = _object(facts, "facts")
    profile = _object(_required(facts, "profile"), "profile")
    vendor_id = _positive_id(_required(profile, "VendorId"), "VendorId")
    vendor = _text(_required(profile, "VendorName"), "VendorName")
    tier = _one_of(_required(profile, "DataClassificationTier"), _TIER_ADDS, "DataClassificationTier")
    criticality = _one_of(_required(profile, "Criticality"), _BANDS[:3], "Criticality")
    annual = _amount(_required(profile, "AnnualValueUSD"), "AnnualValueUSD")
    pii = _required(profile, "ProcessesPII")
    if type(pii) is not bool:
        raise ValueError("ProcessesPII must be a boolean")

    collected = {}
    for control_id, answer in _object(answers, "answers").items():
        if control_id not in CONTROLS:
            raise ValueError("Unknown control ID")
        answer = _object(answer, "control answer")
        status = _one_of(_required(answer, "answer"), ("Yes", "Partial", "No"), "answer")
        evidence = _required(answer, "evidence")
        if not isinstance(evidence, str):
            raise ValueError("evidence must be text")
        collected[control_id] = (status, evidence)

    tiers = tuple(_TIER_ADDS)
    tier_points = tiers.index(tier) + 1
    mandatory = {control for level in tiers[:tier_points] for control in _TIER_ADDS[level]}
    controls, informational = [], []
    for control_id, label in CONTROLS.items():
        status, evidence = collected.get(control_id, ("Not evidenced", ""))
        closure = _CLOSURE[control_id]
        if control_id == "D7.1" and tier_points <= 2:
            label = "Current SOC 2 or ISO 27001, or documented security program"
            closure = "Current SOC 2 report, ISO 27001 certificate or approved security program."
        elif control_id == "D7.1":
            label = "Current SOC 2 Type II or ISO 27001"
        row = {
            "id": control_id, "domain": _domain(control_id), "label": label,
            "answer": status, "evidence": evidence, "score": _SCORES[status],
            "hard_stop": tier == "Restricted" and control_id in _HARD_STOPS and status == "No",
            "closure": closure, "policy": _POLICIES[0],
        }
        if control_id in mandatory:
            controls.append(row)
        elif control_id in collected:
            informational.append(row)
    gaps = [row for row in controls if row["answer"] != "Yes"]
    hard_stops = [row["id"] for row in gaps if row["hard_stop"]]

    factors = {
        "Data tier": tier_points, "Criticality": _BANDS.index(criticality) + 1,
        "Annual contract value": 1 if annual < 100_000 else 2 if annual <= 300_000 else 3,
        "Processes PII": int(pii),
    }
    points = sum(factors.values())
    inherent = _BANDS[0 if points <= 3 else 1 if points <= 6 else 2 if points <= 9 else 3]
    effectiveness = sum(row["score"] for row in controls) / len(controls)
    effectiveness_band, movement = next(
        (label, shift) for minimum, label, shift in (
            (0.90, "Strong", -1), (0.70, "Adequate", 0), (0.50, "Weak", 1), (0, "Poor", 2),
        ) if effectiveness >= minimum
    )
    before_history = _band(_BANDS.index(inherent) + movement)
    adjustments, incidents, breaches = _history(facts, vendor_id, as_of)
    increase = sum(row["bands"] for row in adjustments)
    residual = _band(_BANDS.index(before_history) + increase)
    for row in gaps:
        row["corroborating_sources"] = [
            source for adjustment in adjustments if row["domain"] in adjustment["domains"]
            for source in adjustment["sources"]
        ]

    prior = []
    for row, row_id in _rows(facts, "prior", "AssessmentId", vendor_id):
        day = _date(_required(row, "AssessmentDate"), "AssessmentDate")
        band = _one_of(_required(row, "ResidualRisk"), _BANDS, "ResidualRisk")
        recommendation = row.get("Recommendation")
        if recommendation is not None:
            _one_of(recommendation, ("Approve", "ApproveWithConditions", "Reject"), "Recommendation")
        if "InherentRisk" in row:
            _one_of(row["InherentRisk"], _BANDS, "InherentRisk")
        if day < as_of:
            prior.append({"id": row_id, "date": day.isoformat(), "residual": band,
                          "recommendation": recommendation})
    previous = max(prior, key=lambda row: (row["date"], row["id"]), default=None)
    delta = _BANDS.index(residual) - _BANDS.index(previous["residual"]) if previous else 0
    direction = ("No prior assessment" if previous is None else "Increased" if delta > 0 else
                 "Improved" if delta < 0 else "Unchanged")
    trend = {"direction": direction, "prior": previous, "current": residual}

    spend_rows = []
    for row, year in _rows(facts, "spend", "Year", vendor_id):
        if year > date.max.year:
            raise ValueError("Invalid spend Year")
        amount = _amount(_required(row, "SpendUSD"), "SpendUSD")
        if year <= as_of.year:
            spend_rows.append((year, amount))
    spend_rows.sort()
    spend = [{"year": year, "usd": float(amount)} for year, amount in spend_rows]
    spend_above_contract = bool(spend_rows and spend_rows[-1][1] > annual)
    for field in ("DataResidency", "ServiceDescription"):
        if profile.get(field) is not None:
            _text(profile[field], field)

    negatives = [row["id"] for row in gaps if row["answer"] in ("No", "Not evidenced")]
    rejects = bool(hard_stops) or residual in ("High", "Critical")
    conditional = not rejects and (residual == "Medium" or tier == "Restricted" or bool(negatives))
    recommendation = "Reject" if rejects else "Approve with Conditions" if conditional else "Approve"
    if hard_stops:
        driver = "Restricted hard-stop controls: " + ", ".join(hard_stops)
    elif residual in ("High", "Critical") and increase:
        driver = "Risk increased by system-of-record history adjustments"
    elif rejects or residual == "Medium":
        driver = f"{inherent} inherent risk with {effectiveness_band.lower()} control effectiveness"
    elif tier == "Restricted":
        driver = "Restricted engagements require CISO sign-off"
    elif negatives:
        driver = "Mandatory controls failed or not evidenced: " + ", ".join(negatives)
    else:
        driver = "Low residual risk with no mandatory control failed or unevidenced"

    remediations = []
    if recommendation != "Approve":
        due = "Before onboarding" if rejects else (
            as_of + timedelta(days=min(30, (date.max - as_of).days))
        ).isoformat()
        for row in gaps:
            remediations.append({
                "control": row["id"], "action": row["label"], "evidence": row["closure"],
                "due": due, "trigger": "Validate closure evidence and re-score the assessment.",
            })
        if rejects or not gaps or increase:
            remediations.append({
                "control": "Decision", "action": "Reassess residual risk and document risk treatment",
                "evidence": "Updated risk assessment and documented treatment of all material findings.",
                "due": due, "trigger": "Reassess before onboarding or after material new evidence.",
            })
        if tier == "Restricted":
            remediations.append({
                "control": "Governance", "action": "Obtain documented CISO sign-off",
                "evidence": "CISO decision on the updated assessment.", "due": "Before onboarding",
                "trigger": "Refer the revised risk assessment to the CISO.",
            })

    return {
        "vendor": vendor, "vendor_id": vendor_id, "as_of": as_of.isoformat(), "tier": tier,
        "criticality": criticality, "processes_pii": pii, "annual_value_usd": float(annual),
        "residency": profile.get("DataResidency"), "service": profile.get("ServiceDescription"),
        "recommendation": recommendation, "driver": driver, "inherent": inherent,
        "inherent_points": points, "inherent_factors": factors, "effectiveness": effectiveness,
        "effectiveness_band": effectiveness_band, "before_history": before_history,
        "residual": residual, "controls": controls, "informational_controls": informational,
        "gaps": gaps, "hard_stops": hard_stops, "adjustments": adjustments, "trend": trend,
        "incident_count": len(incidents), "breach_count": len(breaches),
        "data_breach_count": sum(row["type"] == "DataBreach" for row in incidents),
        "spend": spend, "spend_above_contract": spend_above_contract,
        "remediations": remediations, "policies": list(_POLICIES),
    }
