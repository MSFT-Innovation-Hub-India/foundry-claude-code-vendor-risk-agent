from datetime import date
import unittest

from evals.reference_scorer.risk import CONTROLS, assess


DAY = date(2026, 12, 31)


def facts(tier="Internal", criticality="Medium", annual=125_000, pii=False):
    return {
        "profile": {
            "VendorId": 1007, "VendorName": "Example Vendor",
            "DataClassificationTier": tier, "Criticality": criticality,
            "AnnualValueUSD": annual, "ProcessesPII": pii,
        },
        "incidents": [], "breaches": [], "prior": [], "spend": [],
    }


def answers(**overrides):
    result = {key: {"answer": "Yes", "evidence": "Control documents submitted."} for key in CONTROLS}
    for key, status in overrides.items():
        result[key.replace("_", ".")]["answer"] = status
    return result


def incident(row_id, day, category="Outage", severity="Low", resolved="2026-12-31"):
    return {
        "IncidentId": row_id, "IncidentDate": day, "Category": category,
        "Severity": severity, "ResolvedDate": resolved,
    }


def breach(row_id, day, kind="Availability", penalty=0, target="99.9%", actual="99.5%"):
    return {
        "BreachId": row_id, "BreachDate": day, "SLAType": kind,
        "TargetValue": target, "ActualValue": actual, "PenaltyAppliedUSD": penalty,
    }


class RiskTests(unittest.TestCase):
    def test_internal_approval_uses_only_mandatory_controls_and_prior(self):
        source = facts()
        source["prior"] = [
            {"AssessmentId": 9, "AssessmentDate": "2023-10-15", "ResidualRisk": "High"},
            {"AssessmentId": 10, "AssessmentDate": "2025-10-15", "ResidualRisk": "Low"},
            {"AssessmentId": 11, "AssessmentDate": "2027-10-15", "ResidualRisk": "High"},
        ]
        result = assess(source, answers(D2_3="No"), DAY)
        self.assertEqual(("Approve", "Medium", 1.0, "Low"), (
            result["recommendation"], result["inherent"], result["effectiveness"], result["residual"],
        ))
        self.assertEqual({"D1.3", "D2.1", "D3.1", "D7.1"}, {row["id"] for row in result["controls"]})
        self.assertEqual([], result["gaps"])
        self.assertEqual(("Unchanged", 10), (result["trend"]["direction"], result["trend"]["prior"]["id"]))

    def test_tiers_include_only_policy_requirements_and_missing_counts(self):
        expected = {
            "Public": {"D7.1"},
            "Internal": {"D7.1", "D1.3", "D2.1", "D3.1"},
            "Confidential": {"D7.1", "D1.3", "D2.1", "D3.1", "D1.1", "D2.2",
                             "D4.1", "D5.1", "D5.3", "D6.1"},
            "Restricted": set(CONTROLS) - {"D7.3"},
        }
        for tier, mandatory in expected.items():
            with self.subTest(tier=tier):
                result = assess(facts(tier), {}, DAY)
                self.assertEqual(mandatory, {row["id"] for row in result["gaps"]})
                self.assertEqual({"Not evidenced"}, {row["answer"] for row in result["controls"]})
                self.assertEqual(0, result["effectiveness"])

    def test_hard_stops_override_low_even_when_each_is_the_only_no(self):
        for control in ("D1.2", "D2.2", "D2.3", "D3.2"):
            with self.subTest(control=control):
                response = answers()
                response[control]["answer"] = "No"
                result = assess(facts("Restricted", "Low", 10_000), response, DAY)
                self.assertEqual(("Low", "Reject", [control]), (
                    result["residual"], result["recommendation"], result["hard_stops"],
                ))
                self.assertEqual("Before onboarding", result["remediations"][0]["due"])

    def test_restricted_walkthrough_reconciles_effectiveness_and_hard_stops(self):
        response = answers(D1_2="No", D1_3="Partial", D2_2="Partial", D2_3="No",
                           D3_2="No", D4_2="No", D5_2="Partial", D6_1="No",
                           D6_2="Partial", D7_1="No", D7_2="No")
        result = assess(facts("Restricted", "High", 480_000, True), response, DAY)
        self.assertEqual(8 / 17, result["effectiveness"])
        self.assertEqual(("Critical", "Poor", "Critical", "Reject"), (
            result["inherent"], result["effectiveness_band"], result["residual"], result["recommendation"],
        ))
        self.assertEqual(["D1.2", "D2.3", "D3.2"], result["hard_stops"])

    def test_conditions_cover_restricted_and_mandatory_no_overrides(self):
        result = assess(facts("Restricted", "Low", 10_000), answers(D2_2="Partial"), DAY)
        self.assertEqual(("Low", "Approve with Conditions", []), (
            result["residual"], result["recommendation"], result["hard_stops"],
        ))
        self.assertTrue(any("CISO" in item["action"] for item in result["remediations"]))
        result = assess(facts("Confidential", "Low", 10_000), answers(D5_1="No"), DAY)
        self.assertEqual(("Low", "Approve with Conditions"), (result["residual"], result["recommendation"]))
        self.assertEqual("2027-01-30", result["remediations"][0]["due"])
        self.assertEqual("D5.1", result["remediations"][0]["control"])

    def test_history_uses_exact_calendar_bounds_strict_thresholds_and_real_ids(self):
        source = facts("Restricted", "High", 480_000, True)
        source["incidents"] = [
            incident(7001, "2025-12-31", "DataBreach", "High"),
            incident(7002, "2024-12-31", "Compliance"),
            incident(7003, "2025-12-30", "DataBreach", "Critical"),
            incident(7004, "2024-12-30", "Compliance"),
            incident(7005, "2027-01-01", "DataBreach", "Critical", None),
            incident(7006, "2023-12-31", resolved=None),
            incident(7007, "2026-12-31", severity="High"),
        ]
        source["breaches"] = [
            breach(8001, "2024-12-31", penalty=1000),
            breach(8002, "2024-12-30", penalty=5000),
            breach(8003, "2026-12-31", "ResolutionTime", target="1h", actual="180min"),
            breach(8004, "2026-12-31", "ResolutionTime", target="1h", actual="181min"),
            breach(8005, "2027-01-01", penalty=5000),
        ]
        source["prior"] = [{"AssessmentId": 9001, "AssessmentDate": "2025-10-15", "ResidualRisk": "High"}]
        result = assess(source, answers(D5_1="Partial"), DAY)
        self.assertEqual([7001, 7001, 7007, 7006, 7002, 8004], [
            ref["id"] for adjustment in result["adjustments"] for ref in adjustment["sources"]
        ])
        self.assertIn("05_incident_and_sla_adjustments.md", result["adjustments"][0]["policy"])
        self.assertEqual([7002], [ref["id"] for ref in result["gaps"][0]["corroborating_sources"]])
        self.assertEqual(("Critical", "Increased"), (result["residual"], result["trend"]["direction"]))

        source["breaches"] = [breach(8010, "2026-01-01", penalty=1000.01)]
        result = assess(source, answers(), DAY)
        self.assertEqual([8010], [ref["id"] for ref in result["adjustments"][-1]["sources"]])
        source["breaches"] = [breach(8011, "2026-01-01"), breach(8012, "2026-02-01")]
        result = assess(source, answers(), DAY)
        self.assertEqual([8011, 8012], [ref["id"] for ref in result["adjustments"][-1]["sources"]])

    def test_history_is_applied_after_control_movement(self):
        source = facts("Public", "Low", 10_000)
        source["incidents"] = [incident(7001, "2026-01-01", "DataBreach")]
        result = assess(source, answers(), DAY)
        self.assertEqual(("Low", "Medium", "Approve with Conditions"), (
            result["before_history"], result["residual"], result["recommendation"],
        ))

    def test_invalid_facts_and_answers_raise_value_error(self):
        source = facts()
        sources = [
            {key: val for key, val in source.items() if key != "incidents"},
            {**source, "spend": {}},
            {**source, "profile": {**source["profile"], "ProcessesPII": "False"}},
            {**source, "profile": {**source["profile"], "AnnualValueUSD": float("nan")}},
            {**source, "incidents": [incident(7001, "2026-02-30")]},
            {**source, "incidents": [incident(7001, "2026-03-01"), incident(7001, "2026-04-01")]},
            {**source, "breaches": [breach(8001, "2026-03-01", "ResolutionTime", target="4")]},
            {**source, "prior": [{"AssessmentId": 9001, "AssessmentDate": "2024-12-01",
                                  "ResidualRisk": "Unknown"}]},
        ]
        for item in sources:
            with self.subTest(facts=item), self.assertRaises(ValueError):
                assess(item, answers(), DAY)
        for item in ({"D9.1": {"answer": "Yes", "evidence": ""}},
                     {"D1.1": {"answer": "yes", "evidence": ""}},
                     {"D1.1": {"answer": "Yes", "evidence": []}}):
            with self.subTest(answers=item), self.assertRaises(ValueError):
                assess(source, item, DAY)
