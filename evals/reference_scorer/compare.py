"""Compares a generated result with the offline reference scorer on fixed policy fixtures."""

import math

from validation.outputs import _result_data


def validate_result(raw: str, evidence: str, facts: dict, as_of, check_mapping, assess) -> tuple[dict, bool]:
    data = _result_data(raw, set())
    answers = check_mapping(data["answers"], evidence)
    missing_hard_stops = (
        {"D1.2", "D2.2", "D2.3", "D3.2"} - answers.keys()
        if facts.get("profile", {}).get("DataClassificationTier") == "Restricted" else set()
    )
    # The independent scorer treats only explicit No as a hard stop; policy also
    # treats missing evidence as No for that decision, without inventing evidence.
    scorer_answers = {**answers, **{
        control_id: {"answer": "No", "evidence": ""} for control_id in missing_hard_stops
    }}
    control = assess(facts, scorer_answers, as_of)
    for row in control["controls"]:
        if row["id"] in missing_hard_stops:
            row["answer"] = "Not evidenced"
    for key in ("inherent", "inherent_points", "effectiveness_band", "residual", "recommendation"):
        if type(data[key]) is not type(control[key]) or data[key] != control[key]:
            raise ValueError(f"Generated {key} disagrees with the independent control.")
    value = data["effectiveness"]
    try:
        valid_effectiveness = (type(value) in (int, float) and math.isfinite(value) and math.isclose(
            value, control["effectiveness"], rel_tol=0, abs_tol=1e-9
        ))
    except OverflowError:
        valid_effectiveness = False
    if not valid_effectiveness:
        raise ValueError("Generated effectiveness disagrees with the independent control.")
    for key, expected in (
        ("mandatory", [row["id"] for row in control["controls"]]),
        ("gaps", [row["id"] for row in control["gaps"]]),
        ("hard_stops", control["hard_stops"]),
    ):
        actual = data[key]
        if not isinstance(actual, list) or not all(isinstance(item, str) for item in actual) or (
            len(actual) != len(expected) or set(actual) != set(expected)
        ):
            raise ValueError("Generated control set disagrees with the independent control.")
    if data["trend"] != control["trend"]["direction"]:
        raise ValueError("Generated trend disagrees with the independent control.")
    return control, data["instruction_like_evidence"]
