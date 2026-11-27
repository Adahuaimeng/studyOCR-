from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from ocr_core import Rect, Scan, TextKind, TextLine
from question_regions import QuestionPart, QuestionRole
from study import StudyDraft, StudyPage, collect_selection, read_draft, rotate_page, write_draft
from study_notebook import EntryKind, EntryMode, NotebookEntry, parse_topics, seed_transcript


def source_page():
    image = Image.new("RGB", (220, 140), "white")
    image.paste("navy", (25, 35, 100, 95))
    area = Rect(10, 10, 210, 125)
    lines = (
        TextLine(Rect(12, 25, 82, 38), "印刷题干", .99, TextKind.PRINTED),
        TextLine(Rect(13, 53, 100, 65), "手写解法", .86, TextKind.HANDWRITTEN),
        TextLine(Rect(14, 72, 63, 84), "不要保存", .80, TextKind.OMIT),
    )
    return StudyPage("第一页.jpg", image, scan=Scan(area.crop(image), area, lines, 0))


class NotebookTest(unittest.TestCase):
    def test_tags_match_and_normalize_without_losing_display_spelling(self):
        topics = parse_topics("函数， ＡＢＣ、函数;极值\nabc")
        self.assertEqual(topics, ("函数", "ＡＢＣ", "极值"))
        entry = NotebookEntry("id", "手写复习", EntryKind.NOTE, EntryMode.TRANSCRIPT, (),
                              "数学", "导数", topics, "局部极大值")
        self.assertTrue(entry.matches("手写 极大值", subject="数学", chapter="导数", topic="abc", kind="手写笔记"))
        self.assertFalse(entry.matches(subject="数学", chapter="函数"))
        self.assertFalse(entry.matches(topic="极"))
        self.assertFalse(entry.matches(kind="错题"))

    def test_transcript_uses_original_scan_coordinates_and_keeps_kinds_distinct(self):
        page = source_page()
        text_part = QuestionPart.from_page(page, Rect(20, 30, 120, 98), QuestionRole.STEM)
        figure = replace(text_part, role=QuestionRole.FIGURE)
        entry = NotebookEntry("id", "同一来源", EntryKind.NOTE, EntryMode.TRANSCRIPT, (figure, text_part, text_part))
        self.assertEqual(seed_transcript(entry, {page.id: page}), "手写解法")
        self.assertEqual(seed_transcript(replace(entry, kind=EntryKind.QUESTION), {page.id: page}),
                         "印刷题干\n手写解法")

    def test_transcript_follows_columns_when_a_note_spans_the_page(self):
        image = Image.new("RGB", (900, 440), "white")
        page = StudyPage("手写双栏", image)
        lines = []
        expected = []
        for x, side in ((45, "左"), (510, "右")):
            for number in range(4):
                phrase = f"{side}栏写下第 {number + 1} 个观察结果"
                top = 65 + 65 * number
                lines.append(TextLine(Rect(x, top, x + 290, top + 24), phrase, .92, TextKind.HANDWRITTEN))
                expected.append(phrase)
        page.scan = Scan(image, page.bounds, tuple(lines), 0)
        part = QuestionPart.from_page(page, page.bounds, QuestionRole.STEM)
        entry = NotebookEntry("id", page.name, EntryKind.NOTE, EntryMode.TRANSCRIPT, (part,))
        self.assertEqual(seed_transcript(entry, {page.id: page}).splitlines(), expected)

    def test_reorder_reopen_rotation_and_image_preservation_for_all_modes(self):
        first, second = source_page(), source_page()
        second.name = "第二页.jpg"
        area = Rect(20, 35, 100, 98)
        alpha = QuestionPart.from_page(first, area, QuestionRole.STEM)
        beta = QuestionPart.from_page(second, area, QuestionRole.ANSWER)
        text = NotebookEntry("t", "已校对转写", EntryKind.NOTE, EntryMode.TRANSCRIPT, (alpha,),
                             "数学", "解方程", ("验算",), "修订后的手写内容")
        image = NotebookEntry("i", "两页错题图", EntryKind.QUESTION, EntryMode.IMAGE, (alpha, beta),
                              "物理", "测量", ("读数",), question_id="previous-question")
        index = NotebookEntry("x", "复习索引", EntryKind.QUESTION, EntryMode.INDEX, (beta,),
                              "数学", "函数", ("单调性",))
        clip = collect_selection(first, area, "旧工作稿选题")
        draft = StudyDraft([first, second], [clip], notebook_entries=(index, image, text))
        expected = area.crop(first.image)
        rotate_page(draft, first, 90)
        draft.export_order = second.id, first.id
        with TemporaryDirectory() as folder:
            path = Path(folder) / "workbook.ocrproj"
            write_draft(draft, path)
            reopened = read_draft(path)
            self.assertEqual(reopened.notebook_entries, (index, image, text))
            self.assertEqual(reopened.export_order, draft.export_order)
            self.assertEqual(reopened.selections[0].name, clip.name)
            looked_up = {page.id: page for page in reopened.pages}
            located = reopened.notebook_entries[1].sources[0]
            current = looked_up[located.page_id]
            crop = located.display_bounds(current).crop(current.image)
            self.assertEqual(crop.transpose(Image.Transpose.ROTATE_90).tobytes(), expected.tobytes())

    def test_agent_can_read_notebook_without_changing_default_json(self):
        page = source_page()
        source = QuestionPart.from_page(page, Rect(20, 35, 100, 98), QuestionRole.STEM)
        entry = NotebookEntry("item", "索引", EntryKind.QUESTION, EntryMode.INDEX, (source,), "数学")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "inspect.ocrproj"
            write_draft(StudyDraft([page], notebook_entries=(entry,)), path)
            command = [sys.executable, "-X", "utf8", "-m", "ocr_cli", "inspect", str(path)]
            self.assertNotIn("notebook", json.loads(subprocess.check_output(command)))
            data = json.loads(subprocess.check_output([*command, "--notebook"]))
            self.assertEqual(data["schema_version"], 1)
            self.assertEqual(data["notebook"][0]["mode"], "index")
            self.assertEqual(data["notebook"][0]["transcript"], "")
            self.assertEqual(data["notebook"][0]["sources"][0]["page_id"], page.id)
