from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from ocr_core import Rect, Scan, TextKind, TextLine
from question_detection import propose_questions, refresh_questions
from question_regions import QuestionPart, QuestionRole as Role
from study import PdfOrigin, StudyDraft, StudyPage, read_draft, rotate_page, write_draft


def make_page(rows, figures=(), origin=None, area=None):
    image = Image.new("RGB", (900, 980), "white")
    page = StudyPage("题页", image, regions=tuple(figures), pdf_origin=origin)
    area = area or page.bounds
    lines = tuple(TextLine(Rect(x, y, x + width, y + 23), text, .97, kind)
                  for x, y, width, text, kind in rows)
    page.scan = Scan(area.crop(image), area, lines, 0)
    return page


def line(y, text, x=25, width=310, kind=TextKind.PRINTED):
    return (x, y, width, text, kind)


class QuestionRegionsTest(unittest.TestCase):
    def test_unrelated_numbered_notes_and_orphan_answer_are_ignored(self):
        page = make_page([line(10, "1. 定义与表示方法"), line(35, "2. 终边相同的角"),
                          line(65, "【答案】B")])
        self.assertEqual(propose_questions([page]), ())

    def test_wrapped_textbook_question_can_start_before_task_phrase(self):
        page = make_page([line(40, "3.（北师大必修一"),
                          line(70, "改编）函数的定义域为多少？")])
        question, = propose_questions([page])
        self.assertEqual(len(question.parts), 2)

    def test_scanned_crop_and_inline_answer_analysis(self):
        page = make_page([line(10, "第1题 已知函数，请计算。"),
                          line(38, "【答案】A 【解析】代入得到结果。"),
                          line(67, "（1）比较下列数据。"),
                          line(95, "第99题 无关文字", kind=TextKind.OMIT)],
                         area=Rect(15, 120, 720, 750))
        question, = propose_questions([page])
        self.assertEqual([part.role for part in question.parts],
                         [Role.STEM, Role.ANSWER, Role.ANALYSIS, Role.STEM])
        self.assertEqual(question.parts[0].bounds.top, 130)
        self.assertEqual(question.parts[1].bounds.right, question.parts[2].bounds.left)

    def test_cross_page_requires_structural_evidence_and_consecutive_pdf_page(self):
        def page_number(number, *rows, document_id="paper"):
            return make_page(rows, origin=PdfOrigin("样本.pdf", number, 4, 150, document_id))

        start = page_number(1, line(800, "第1题 已知函数。"))
        continuation = page_number(2, line(15, "（2）计算函数值。"), line(46, "答案：三", kind=TextKind.HANDWRITTEN))
        unrelated = page_number(3, line(12, "第2题 已知四边形。"), document_id="other")
        next_page = page_number(4, line(12, "【解析】不连续的原始 PDF 页"))
        first, second = propose_questions([start, continuation, unrelated, next_page])
        self.assertEqual([part.page_id for part in first.parts], [start.id, continuation.id, continuation.id])
        self.assertEqual([part.role for part in first.parts], [Role.STEM, Role.STEM, Role.ANSWER])
        self.assertEqual(second.parts[0].page_id, unrelated.id)
        self.assertEqual(len(second.parts), 1)
        self.assertEqual(len(propose_questions([start, make_page([]), continuation])[0].parts), 1)

    def test_figures_follow_their_own_columns_and_explicit_conflict_stays_unassigned(self):
        rows, figures = [], []
        for number, (left, top) in enumerate(((25, 60), (25, 260), (490, 60), (490, 260)), 1):
            rows += [line(top, f"第{number}题 已知题目中的图形。", left),
                     line(top + 25, "依据横轴和纵轴求函数值。", left),
                     line(top + 115, f"第{9 if number == 4 else number}题图", left + 30, 90),
                     line(top + 146, "【解析】计算函数在区间内的极值。", left)]
            figures.append(Rect(left + 20, top + 56, left + 120, top + 112))
        # Neither column has enough overlap with this box to own it.
        figures.append(Rect(375, 138, 470, 171))
        page = make_page(rows, figures)
        questions = propose_questions([page])
        self.assertEqual([question.label[:3] for question in questions], ["第1题", "第2题", "第3题", "第4题"])
        self.assertEqual([[part.bounds for part in question.parts if part.role == Role.FIGURE]
                          for question in questions], [[figure] for figure in figures[:3]] + [[]])

    def test_manual_split_merge_rotation_and_workbook_round_trip(self):
        page = make_page([line(40, "第1题 已知三角形。"), line(70, "答案：四"), line(180, "第2题 已知圆。")])
        detected = propose_questions((page,))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "test.ocrdraft"
            draft = StudyDraft([page])
            write_draft(draft, path)
            self.assertEqual(read_draft(path).questions, ())
            manual = detected[0].merge(detected[1])
            self.assertEqual(refresh_questions((manual,), detected, [page.id]), (manual,))
            first, last = manual.split(2)
            draft.questions = first, last
            original = {part for question in draft.questions for part in question.parts}
            rotate_page(draft, page, 90)
            write_draft(draft, path)
            loaded = read_draft(path)
            self.assertEqual(loaded.questions, draft.questions)
            for part in original:
                current = loaded.pages[0]
                self.assertEqual(QuestionPart.from_page(current, part.display_bounds(current), part.role), part)
            rotate_page(loaded, loaded.pages[0], 270)
            self.assertTrue(all(part.display_bounds(loaded.pages[0]) == part.bounds for part in original))


if __name__ == "__main__":
    unittest.main()
