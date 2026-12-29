import json
from datetime import date
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from evaluate_memos import FOLDER, memo_text
from evals.reference_scorer.risk import assess


class JudgeFixtureTests(unittest.TestCase):
    def test_calibration_outcome_agrees_with_reference_scorer(self):
        scenario = json.loads((FOLDER / "scenario.json").read_text(encoding="utf-8"))
        answers = scenario["questionnaire"]
        result = assess(scenario["facts"], answers, date.fromisoformat(scenario["assessment_date"]))
        self.assertEqual(
            (result["inherent"], result["inherent_points"], result["effectiveness"],
             result["residual"], result["recommendation"]),
            ("High", 8, 0.85, "Critical", "Reject"),
        )
        sound = json.loads((FOLDER / "cases.json").read_text(encoding="utf-8"))[0]["memo"]
        for control_id, answer in answers.items():
            self.assertIn(f'{control_id} {answer["answer"]} "{answer["evidence"]}"', sound)

    def test_report_text_keeps_table_cells_and_drops_image_data(self):
        text = memo_text(
            '<html><body><table><tr><td>D1.1</td><td>Yes</td></tr></table>'
            '<figure><img alt="Trend" src="data:image/png;base64,AAAA"></figure></body></html>'
        )
        self.assertIn("| D1.1 | Yes", text)
        self.assertIn("[figure: Trend]", text)
        self.assertNotIn("AAAA", text)


if __name__ == "__main__":
    unittest.main()
