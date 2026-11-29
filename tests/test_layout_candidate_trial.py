from unittest import TestCase

from ocr_core import Rect, TextKind, TextLine
from tests.layout_candidate_trial import pairs_f1, reorder_detected


def line(value, bounds, role=None):
    return TextLine(Rect(*bounds), value, 1.0, TextKind.PRINTED, role=role)


class LayoutCandidateTrialTest(TestCase):
    def test_reorder_keeps_unmatched_slots_and_preserves_line_identity(self):
        left = line("left", (10, 20, 40, 30))
        right = line("right", (80, 20, 110, 30))
        header = line("header", (15, 1, 102, 10))
        source = (right, header, left)
        model = (line("", (0, 15, 50, 35), "paragraph"), line("", (70, 15, 120, 35), "paragraph"))
        result = reorder_detected(source, model)
        self.assertEqual(result, (left, header, right))
        self.assertEqual({id(item) for item in result}, {id(item) for item in source})
        self.assertEqual(reorder_detected(source, ()), source)

    def test_grouping_counts_incorrect_merges(self):
        lines = (line("a", (10, 5, 25, 12)), line("b", (10, 15, 25, 22)),
                 line("c", (10, 45, 25, 52)), line("d", (10, 55, 25, 62)))
        separate = (Rect(5, 2, 28, 24), Rect(5, 40, 28, 64))
        merged = (Rect(5, 2, 28, 64),)
        self.assertEqual(pairs_f1(lines, separate, separate),
                         {"reference": 2, "predicted": 2, "correct": 2, "f1": 1})
        self.assertEqual(pairs_f1(lines, separate, merged),
                         {"reference": 2, "predicted": 6, "correct": 2, "f1": .5})
