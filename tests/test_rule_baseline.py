from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tests.rule_baseline import input_plan, measure, rates, score, scoring_text, verify_inputs


class RuleBaselineTest(TestCase):
    def test_plan_keeps_inputs_and_redacts_annotation(self):
        sample = {"id": "p1", "path": "page.png", "reference": {"text": "private"}, "annotation": {"review": True}}
        plan = input_plan({"dataset_version": "fixture", "samples": [sample], "private_notes": "text"})
        self.assertEqual(plan["samples"], [{"id": "p1", "path": "page.png"}])
        self.assertNotIn("private_notes", plan)
        changed = input_plan({"dataset_version": "fixture", "samples": [{**sample, "page": 2}]})
        self.assertNotEqual(plan["input_sha256"], changed["input_sha256"])

    def test_manifest_validates_hash_and_prevents_group_leakage(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            photo = root / "a.png"
            photo.write_bytes(b"test")
            target = {"id": "sample", "document_group": "original", "cohort": "private",
                      "split": "calibration", "path": photo.name, "page": 1, "usage": "internal",
                      "stratum": "printed", "tasks": ["text"], "sha256": sha256(b"test").hexdigest()}
            verify_inputs({"samples": [target]}, root)
            with self.assertRaisesRegex(ValueError, "页码超出"):
                verify_inputs({"samples": [{**target, "page": 2}]}, root)
            with self.assertRaisesRegex(ValueError, "同一原件"):
                verify_inputs({"samples": [target, {**target, "id": "copy", "split": "holdout"}]}, root)
            photo.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                verify_inputs({"samples": [target]}, root)

    def test_cer_keeps_math_and_digits_and_scores_missing_prediction(self):
        self.assertEqual(scoring_text(" e\u0301  00 1.0  x² "), "é001.0x²")
        sample = {"id": "p1", "cohort": "public", "split": "calibration", "stratum": "printed",
                  "tasks": ["text"], "reference": {"text": "001.0"}}
        result = score({"samples": [sample]}, {})
        self.assertEqual(result["groups"]["public/calibration/printed"]["rates"]["cer"], 1)
        self.assertEqual(result["samples"][0]["counts"]["missing_predictions"], 1)
        self.assertEqual(rates(measure(sample, {"text": "0010"}))["cer"], .2)

    def test_layout_counts_wrong_classes_duplicate_detection_and_missing_pairs(self):
        a = {"id": "a", "label": "heading", "bounds": [1, 1, 21, 21]}
        b = {"id": "b", "label": "paragraph", "bounds": [30, 1, 51, 21]}
        c = {"id": "c", "label": "caption", "bounds": [1, 30, 21, 51]}
        sample = {"tasks": ["layout"], "reference": {"layout": {
            "blocks": [a, b, c], "order": [["a", "b"], ["b", "c"]]}}}
        actual = {"layout": [b, dict(a, label="paragraph"), b]}
        counts = measure(sample, actual)
        self.assertEqual(counts["layout.geometric_matches"], 2)
        self.assertEqual(rates(counts)["layout_f1"], .333333)
        self.assertEqual(rates(counts)["order_accuracy"], 0)
        self.assertEqual(rates(counts)["order_coverage"], .5)

    def test_table_structure_distinguishes_a_merge_from_two_ordinary_cells(self):
        base = {"bounds": [0, 0, 9000, 9000], "rows": 1, "columns": 2}
        reference = dict(base, cells=[[0, 0, 1, 2]])
        sample = {"tasks": ["table"], "reference": {"table": [reference]}}
        result = rates(measure(sample, {"table": [dict(base, cells=[[0, 0, 1, 1], [0, 1, 1, 1]])]}))
        self.assertEqual(result["table_recall"], 1)
        self.assertEqual(result["table_exact_grid"], 0)
        self.assertEqual(result["table_cell_f1"], 0)
        self.assertEqual(rates(measure(sample, {"table": [reference]}))["table_cell_f1"], 1)

    def test_unrated_annotator_agreement_uses_an_empty_denominator(self):
        sample = {"tasks": ["text"], "reference": {"text": "参考"}}
        counts = measure(sample, {}, agreement=True)
        self.assertEqual(counts["text.unrated"], 1)
        self.assertIsNone(rates(counts)["cer"])
