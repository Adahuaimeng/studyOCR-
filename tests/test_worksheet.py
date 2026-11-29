from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from docx import Document
from PIL import Image
from pypdf import PdfReader

from file_publish import publish_files
from ocr_core import Rect, Scan, TextKind, TextLine
from question_regions import Question, QuestionPart, QuestionRole as Role
from study import StudyDraft, StudyPage, rotate_page, split_page
from study import read_draft, write_draft
from study_notebook import EntryKind, EntryMode, NotebookEntry
from worksheet import Content, prepare_worksheet, worksheet_sources
from worksheet_render import save_pdf, save_word, save_worksheet


def page_with_lines(name, values, size=(450, 550)):
    page = StudyPage(name, Image.new("RGB", size, "white"))
    page.scan = Scan(page.image, page.bounds, tuple(TextLine(box, value, .97, kind)
                                                   for box, value, kind in values), 0)
    return page


def part(page, bounds, role):
    return QuestionPart.from_page(page, bounds, role)


def content_of(path):
    if path.suffix == ".docx":
        text = "\n".join(paragraph.text for paragraph in Document(path).paragraphs)
        with ZipFile(path) as archive:
            images = [Image.open(BytesIO(archive.read(name))).convert("RGB") for name in archive.namelist()
                      if name.startswith("word/media/")]
            binary = b"\n".join(archive.read(name) for name in archive.namelist() if name.endswith(".xml"))
            assert not any(name.startswith("word/embeddings/") for name in archive.namelist())
    else:
        reader = PdfReader(path)
        text = "\n".join(page.extract_text() for page in reader.pages)
        images = [item.image.convert("RGB") for page in reader.pages for item in page.images]
        binary = str(reader.metadata).encode()
        assert not reader.attachments
        assert not any(page.get("/Annots") for page in reader.pages)
    return text, [image.getpixel((0, 0)) for image in images], binary


class WorksheetTest(unittest.TestCase):
    def test_teacher_answer_pictures_keep_their_question_number_when_split(self):
        data = BytesIO()
        Image.new("RGB", (650, 500), "blue").save(data, format="PNG")
        picture = Content(Role.ANSWER, png=data.getvalue(), size=(650, 500))
        questions = ((Content(Role.STEM, text="问题一"), *([picture] * 4)),)
        with TemporaryDirectory() as folder:
            pdf, docx = Path(folder) / "teacher.pdf", Path(folder) / "teacher.docx"
            save_pdf(pdf, questions, "教师版")
            save_word(docx, questions, "教师版")
            pages = PdfReader(pdf).pages
            self.assertGreater(len(pages), 1)
            for page in pages:
                if len(page.images):
                    self.assertIn("第1题", page.extract_text().replace(" ", ""))
            paragraphs = Document(docx).paragraphs
            labels = [p for p in paragraphs if p.text == "第1题 · 答案"]
            self.assertEqual(len(labels), 4)
            self.assertTrue(all(p.paragraph_format.keep_with_next for p in labels))

    def test_paired_word_and_pdf_share_order_without_copying_hidden_content(self):
        stem_a = Rect(18, 26, 224, 49)
        stem_b = Rect(18, 26, 232, 49)
        option_a = Rect(18, 57, 228, 80)
        option_b = Rect(18, 82, 232, 106)
        answer = Rect(21, 270, 250, 296)
        analysis = Rect(22, 320, 280, 349)
        graph = Rect(80, 122, 220, 201)
        private_picture = Rect(40, 375, 193, 451)
        a = page_with_lines("PRIVATEPAGENAME.png", [(stem_a, "第9题 单调性 x²", TextKind.PRINTED),
                                                   (option_a, "A. 恒为常数", TextKind.PRINTED)])
        b = page_with_lines("B.png", [(stem_b, "4．四边形面积", TextKind.PRINTED),
                                      (option_b, "B. 两条直线平行", TextKind.PRINTED),
                                      (answer, "【答案】ANSWERLEAK7", TextKind.HANDWRITTEN),
                                      (analysis, "解析：DETAILLEAK8", TextKind.PRINTED)])
        b.image.paste("blue", (graph.left, graph.top, graph.right, graph.bottom))
        b.image.paste("red", (private_picture.left, private_picture.top, private_picture.right, private_picture.bottom))
        b.image.info["comment"] = "IMAGEEXIFLEAK9"
        first = Question("a", "PRIVATECAPTION1", (part(a, stem_a, Role.STEM), part(a, option_a, Role.OPTION),
                                                  part(b, answer, Role.ANSWER)))
        second = Question("b", "PRIVATECAPTION2", (part(b, stem_b, Role.STEM), part(b, option_b, Role.OPTION),
                                                  part(b, graph, Role.FIGURE), part(b, analysis, Role.ANALYSIS),
                                                  part(b, private_picture, Role.ANSWER)))
        entries = (NotebookEntry("e", second.label, EntryKind.QUESTION, EntryMode.TRANSCRIPT, second.parts,
                                 transcript="NOTEBOOKSECRET"),)
        draft = StudyDraft([a, b], questions=(first, second), notebook_entries=entries)
        sources = (*worksheet_sources(draft, notebook=True), worksheet_sources(draft)[0])
        worksheet = prepare_worksheet(draft, sources)
        self.assertFalse(worksheet.issues)
        self.assertEqual(worksheet.student[1][0].text, "单调性 x²")
        with TemporaryDirectory() as folder:
            for suffix in (".docx", ".pdf"):
                with self.subTest(suffix=suffix):
                    student = Path(folder) / ("student" + suffix)
                    teacher = Path(folder) / ("teacher" + suffix)
                    save_worksheet(student, worksheet, student=True)
                    save_worksheet(teacher, worksheet, student=False)
                    public, public_pixels, metadata = content_of(student)
                    full, full_pixels, _ = content_of(teacher)
                    for edition in (public, full):
                        offsets = [edition.index(phrase) for phrase in ("第1题", "四边形面积", "第2题", "单调性")]
                        self.assertEqual(offsets, sorted(offsets))
                        self.assertNotIn("第9题", edition)
                    for secret in ("ANSWERLEAK7", "DETAILLEAK8", "PRIVATEPAGENAME", "PRIVATECAPTION",
                                   "IMAGEEXIFLEAK9", "NOTEBOOKSECRET"):
                        self.assertNotIn(secret, public)
                        self.assertNotIn(secret.encode(), metadata)
                        self.assertNotIn(secret.encode(), student.read_bytes())
                    self.assertIn("ANSWERLEAK7", full)
                    self.assertIn("DETAILLEAK8", full)
                    self.assertEqual(public_pixels, [(0, 0, 255)])
                    self.assertIn((0, 0, 255), full_pixels)
                    self.assertIn((255, 0, 0), full_pixels)

    def test_inline_answer_that_shares_one_ocr_line_blocks_student_file(self):
        first = Rect(10, 10, 230, 39)
        joined = Rect(10, 41, 200, 60)
        page = page_with_lines("交叠.png", [(first, "第2题 方法分析", TextKind.PRINTED),
                                           (joined, "求值出结果 甲乙丙", TextKind.REVIEW)])
        item = Question("a", "行内答案", (part(page, first, Role.STEM),
                                         part(page, Rect(10, 41, 135, 60), Role.STEM),
                                         part(page, Rect(135, 41, 200, 60), Role.ANSWER)))
        draft = StudyDraft([page], questions=(item,))
        worksheet = prepare_worksheet(draft, worksheet_sources(draft))
        self.assertEqual([line.text for line in worksheet.student[0]], ["方法分析"])
        self.assertIn("交叠", worksheet.issues[0].message)
        with TemporaryDirectory() as folder:
            student = Path(folder) / "blocked.pdf"
            with self.assertRaisesRegex(ValueError, "待解决"):
                save_worksheet(student, worksheet, student=True)
            self.assertFalse(student.exists())

    def test_hidden_area_on_rotated_child_blocks_parent_figure(self):
        stem = Rect(10, 10, 230, 39)
        page = page_with_lines("双页.png", [(stem, "第1题 可见题干", TextKind.PRINTED)])
        draft = StudyDraft([page])
        rotate_page(draft, page, 90)
        left, _ = split_page(draft, page, vertical=True, cut=250)
        crop = Rect(20, 95, 200, 160)
        forbidden = Rect(25, 100, 30, 110)
        visible = Question("a", "图题", (QuestionPart(page.id, stem, Role.STEM),
                                      part(page, crop, Role.FIGURE)))
        marked = Question("b", "其他来源", (part(left, forbidden, Role.ANSWER),))
        draft.questions = visible, marked
        rotate_page(draft, left, 270)
        worksheet = prepare_worksheet(draft, worksheet_sources(draft)[:1])
        self.assertIn("图表碰到答案区", worksheet.issues[0].message)
        self.assertTrue(any(token.png for token in worksheet.teacher[0]))
        self.assertFalse(any(token.png for token in worksheet.student[0]))

    def test_unmarked_answer_marker_and_handwriting_need_review(self):
        stem = Rect(20, 30, 225, 53)
        line = Rect(20, 65, 225, 88)
        ink = Rect(90, 110, 225, 129)
        figure = Rect(130, 115, 180, 165)
        page = page_with_lines("待确认.png", [(stem, "第1题 可见题干", TextKind.PRINTED),
                                            (line, "【答案】甲乙丙", TextKind.REVIEW),
                                            (ink, "未标注字迹", TextKind.HANDWRITTEN)])
        question = Question("a", "待确认", (part(page, stem, Role.STEM), part(page, line, Role.STEM),
                                           part(page, figure, Role.FIGURE)))
        draft = StudyDraft([page], questions=(question,))
        worksheet = prepare_worksheet(draft, worksheet_sources(draft))
        self.assertEqual(len(worksheet.issues), 2)
        self.assertEqual([line.text for line in worksheet.student[0]], ["可见题干"])

    def test_neighboring_stem_regions_do_not_block_an_already_contained_line(self):
        first = Rect(10, 15, 190, 42)
        second = Rect(10, 28, 245, 53)
        page = page_with_lines("相邻行.png", [(first, "第3题 函数图象", TextKind.PRINTED),
                                            (second, "求交点的横坐标", TextKind.PRINTED)])
        question = Question("q", "题目", (part(page, first, Role.STEM), part(page, second, Role.STEM)))
        draft = StudyDraft([page], questions=(question,))
        worksheet = prepare_worksheet(draft, worksheet_sources(draft))
        self.assertFalse(worksheet.issues)
        self.assertEqual([token.text for token in worksheet.student[0]], ["函数图象", "求交点的横坐标"])

    def test_reviewed_worksheet_text_replaces_overlaid_ocr_and_stays_with_its_source(self):
        stem, answer = Rect(10, 15, 205, 45), Rect(155, 20, 230, 45)
        page = page_with_lines("叠写题.png", [(stem, "第8题 求和 RAWSECRET", TextKind.REVIEW),
                                           (answer, "OVERLAYSECRET", TextKind.HANDWRITTEN)])
        corrected = part(page, stem, Role.STEM).with_worksheet_text("第8题 求和")
        hidden = part(page, answer, Role.ANSWER)
        question = Question("q", "题目", (corrected, hidden))
        draft = StudyDraft([page], questions=(question,))
        worksheet = prepare_worksheet(draft, worksheet_sources(draft))
        self.assertFalse(worksheet.issues)
        self.assertEqual([item.text for item in worksheet.student[0]], ["求和"])
        self.assertIn("OVERLAYSECRET", [item.text for item in worksheet.teacher[0]])
        self.assertFalse(any(item.png for item in worksheet.student[0]))
        with TemporaryDirectory() as folder:
            workbook = Path(folder) / "repeat.ocrproj"
            write_draft(draft, workbook)
            self.assertEqual(read_draft(workbook).questions, (question,))
        with self.assertRaises(ValueError):
            hidden.with_worksheet_text("答案")
        unsafe = corrected.with_worksheet_text("题干。答案：甲")
        draft.questions = (question.edited((unsafe, hidden)),)
        self.assertTrue(prepare_worksheet(draft, worksheet_sources(draft)).issues)

    def test_pair_publication_rolls_back_when_a_destination_exists(self):
        with TemporaryDirectory() as folder:
            first, second = (Path(folder) / name for name in ("student.pdf", "teacher.pdf"))
            second.write_bytes(b"existing")
            with self.assertRaises(FileExistsError):
                publish_files([(first, lambda path: path.write_bytes(b"student")),
                               (second, lambda path: path.write_bytes(b"teacher"))])
            self.assertFalse(first.exists())
            self.assertEqual(second.read_bytes(), b"existing")

    def test_captioned_figure_moves_with_its_preceding_prompt(self):
        data = BytesIO()
        Image.new("RGB", (510, 230), "blue").save(data, format="PNG")
        parts = tuple(Content(Role.STEM, text=f"前面的练习内容 {i}") for i in range(28))
        parts += (Content(Role.STEM, text="请观察下图"),
                  Content(Role.FIGURE, png=data.getvalue(), size=(510, 230)))
        with TemporaryDirectory() as folder:
            docx, pdf = (Path(folder) / name for name in ("practice.docx", "practice.pdf"))
            save_word(docx, (parts,), "图表练习")
            preceding = next(para for para in Document(docx).paragraphs if para.text == "请观察下图")
            self.assertTrue(preceding.paragraph_format.keep_with_next)
            save_pdf(pdf, (parts,), "图表练习")
            pages = PdfReader(pdf).pages
            self.assertGreater(len(pages), 1)
            picture_page = next(page for page in pages if page.images)
            self.assertIn("请观察下图", picture_page.extract_text())
