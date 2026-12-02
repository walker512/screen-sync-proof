import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import proof

FIXTURE = Path(__file__).with_name("example.json")


class ScreenSyncTests(unittest.TestCase):
    def setUp(self):
        self.doc = proof.load(FIXTURE)

    def result(self):
        return proof.evaluate(self.doc)

    def issues(self):
        return [issue["code"] for issue in self.result()["issues"]]

    def test_clean_markers(self):
        output = self.result()
        self.assertEqual(output["status"], "passed")
        self.assertEqual(output["drift_summary"]["east-wall"]["peak_upper_bound_us"], 100)

    def test_every_cue_needs_exactly_one_marker_per_screen(self):
        self.doc["markers"].pop(0)
        self.doc["markers"].append(self.doc["markers"][-1].copy())
        output = self.result()
        self.assertEqual(output["status"], "failed")
        self.assertIn("missing_marker", self.issues())
        self.assertIn("duplicate_marker", self.issues())

    def test_outlier_cannot_hide_behind_final_sample(self):
        self.doc["markers"][3]["at_us"] = 2_000_700
        self.doc["markers"][5]["at_us"] = 3_000_100
        self.assertEqual(self.result()["status"], "failed")
        self.assertIn("skew_threshold", self.issues())
        self.assertIn("drift_threshold", self.issues())
        self.assertEqual(self.result()["drift_summary"]["east-wall"]["peak_upper_bound_cue"], "midshow")

    def test_no_pass_with_unknown_clock(self):
        self.doc["screens"]["east-wall"]["uncertainty_us"] = None
        self.assertEqual(self.result()["status"], "inconclusive")
        self.assertIn("unknown_clock", self.issues())

    def test_interval_thresholds_never_round_to_a_pass(self):
        self.doc["screens"]["east-wall"]["uncertainty_us"] = 26
        self.assertEqual(self.result()["status"], "inconclusive")
        self.assertIn("drift_threshold", self.issues())
        self.doc["max_drift_us"] = 153
        self.assertEqual(self.result()["status"], "passed")

    def test_unverified_reference_clock(self):
        self.doc["screens"]["west-wall"]["domain"] = None
        self.assertEqual(self.result()["status"], "inconclusive")
        self.assertEqual(set(self.issues()), {"reference_clock_not_declared"})

    def test_clock_anchor_scope_projection_and_consistency(self):
        self.doc["screens"]["east-wall"]["domain"] = "local-east"
        self.doc["screens"]["east-wall"]["offset_us"] = 300
        self.assertIn("missing_clock_anchors", self.issues())
        self.doc["screens"]["east-wall"]["anchors"] = [
            {"local_us": 900000, "reference_us": 900300, "uncertainty_us": 1},
            {"local_us": 3100000, "reference_us": 3100300, "uncertainty_us": 1},
        ]
        self.assertIn("anchors_exceed_declared_uncertainty", self.issues())
        self.doc["screens"]["east-wall"]["uncertainty_us"] = 1
        self.doc["max_skew_us"] = 600
        result = self.result()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["clock_evidence"]["east-wall"], "two_anchor_offset")
        self.assertEqual(result["cues"][0]["comparisons"][0]["skew"]["signed_us"], 400)
        self.doc["screens"]["east-wall"]["anchors"][0]["local_us"] = 1000101
        self.assertIn("markers_outside_clock_anchors", self.issues())

    def test_pairwise_skew_when_reference_is_between_opposite_screens(self):
        self.doc["screens"]["middle-wall"] = self.doc["screens"]["west-wall"].copy()
        for i, cue in enumerate(self.doc["cues"], 1):
            self.doc["markers"].append({"cue": cue, "screen": "middle-wall", "at_us": i * 1000000 - 450})
        self.assertIn("pairwise_skew_threshold", self.issues())

    def test_nonincreasing_markers_are_explicit(self):
        self.doc["markers"][3]["at_us"] = 500_000
        self.assertIn("nonincreasing_cue_marker", self.issues())

    def test_shared_clock_cannot_carry_fictional_offset(self):
        self.doc["screens"]["east-wall"]["offset_us"] = 1
        self.assertIn("inconsistent_shared_domain", self.issues())
        self.assertEqual(self.result()["status"], "inconclusive")

    def test_bad_numeric_inputs_never_coerce(self):
        for invalid in (True, 100.0, 5e8, "1", -1, proof.CAP + 1):
            self.doc["markers"][0]["at_us"] = invalid
            with self.assertRaises(proof.Invalid):
                self.result()

    def test_cli_exits_for_every_verdict(self):
        with tempfile.TemporaryDirectory() as t:
            path = Path(t, "capture.json")
            for exp, action in (
                ((0, "passed"), lambda: None),
                ((1, "failed"), lambda: self.doc["markers"].pop(0)),
                ((3, "inconclusive"), lambda: (
                    self.doc["markers"].insert(0, proof.load(FIXTURE)["markers"][0]),
                    self.doc["screens"]["east-wall"].update(domain=None))),
                ((2, "invalid"), lambda: self.doc.update(schema=True)),
            ):
                action()
                path.write_text(json.dumps(self.doc), encoding="utf-8")
                process = subprocess.run([sys.executable, str(FIXTURE.with_name("proof.py")), str(path)],
                                         capture_output=True, text=True, check=False)
                self.assertEqual(process.stderr, "")
                self.assertEqual((process.returncode, json.loads(process.stdout)["status"]), exp)

    def test_duplicate_json_and_limit(self):
        with tempfile.TemporaryDirectory() as t:
            path = Path(t, "bad.json")
            for data in (b'{"schema":1,"schema":1}', b" " * (proof.LIMIT + 1)):
                path.write_bytes(data)
                with self.assertRaises(proof.Invalid):
                    proof.load(path)


if __name__ == "__main__":
    unittest.main()
