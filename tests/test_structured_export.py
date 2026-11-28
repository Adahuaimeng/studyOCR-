import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from PIL import Image
from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas

from document_archive import build_archive, combine_archive_pdf
from ocr_core import Rect, Scan, TextKind, TextLine
from question_regions import QuestionPart, QuestionRole
from structure_ir import validate_ir
from structured_export import default_template, export_archive_bundle, export_project_bundle, read_template
from study import BlockFormat, Extraction, StructuredBlock, StudyDraft, StudyPage
from study_notebook import EntryKind, EntryMode, NotebookEntry
from tests.test_archive_structure import layout_pdf


class StructuredExportTest(TestCase):
    def export_project(self, root, draft, scope="custom"):
        return export_project_bundle(root, default_template("notes"), draft, scope=scope, mode=Extraction.ALL,
                                     auto_figures=False, name="课后笔记.ocrproj")

    def test_working_draft_custom_order_rich_blocks_and_relocation(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            image = Image.new("RGB", (600, 800), "white")
            first = StudyPage("甲.png", image)
            second = StudyPage("乙.png", image)
            first.scan = Scan(image, first.bounds, (TextLine(Rect(40, 56, 200, 82), "复习清单", 1,
                                                            TextKind.PRINTED, role="heading"),
                                                    TextLine(Rect(40, 103, 230, 129), "先核对条件", 1,
                                                             TextKind.PRINTED, role="list_item")), 0)
            second.scan = Scan(image, second.bounds, (TextLine(Rect(40, 58, 290, 86), "已确认数学公式", 1,
                                                              TextKind.PRINTED, role="heading"),), 0)
            second.blocks = (
                StructuredBlock(Rect(40, 170, 250, 216), TextKind.PRINTED, BlockFormat.EQUATION, r"x^{2}+1"),
                StructuredBlock(Rect(40, 270, 410, 455), TextKind.PRINTED, BlockFormat.TABLE,
                                "[表头]\n项目|数值\n甲|@crop(550,300,990,900)\n^|$x^{2}$"),
            )
            draft = StudyDraft([first, second], export_order=(second.id, first.id))
            result = self.export_project(root / "bundle", draft)
            self.assertEqual(result["assets"], 2)
            moved = (root / "bundle").rename(root / "moved")
            data = json.loads((moved / "document.json").read_text(encoding="utf-8"))
            self.assertTrue(validate_ir(moved / "document.json")["valid"])
            self.assertEqual([page["source_page"] for page in data["pages"]], [2, 1])
            md = (moved / "document.md").read_text(encoding="utf-8")
            self.assertLess(md.index("已确认数学公式"), md.index("复习清单"))
            self.assertIn("$$x^{2}+1$$", md)
            self.assertIn("- 先核对条件", md)
            self.assertIn("[原表裁片](assets/", md)
            table = next(item for item in data["pages"][0]["blocks"] if item["kind"] == "table")
            self.assertEqual(table["input_bounds"], [40, 270, 410, 455])
            self.assertTrue(table["table"]["rows"][2][0]["merge_up"])
            for item in (table, table["table"]["rows"][1][1]):
                with Image.open(moved / item["asset"]["path"]) as picture:
                    self.assertGreater(picture.width, 0)
            template = read_template(moved / "template.json")
            self.assertEqual(template, default_template("notes"))
            rerun = root / "rerun"
            export_project_bundle(rerun, template, draft, scope="custom", mode=Extraction.ALL,
                                  auto_figures=False, name="课后笔记.ocrproj")
            for path in moved.rglob("*"):
                if path.is_file():
                    self.assertEqual(path.read_bytes(), (rerun / path.relative_to(moved)).read_bytes())
            draft.export_order = (first.id, second.id)
            reordered = root / "reordered"
            self.export_project(reordered, draft)
            new = json.loads((reordered / "document.json").read_text(encoding="utf-8"))
            self.assertEqual([p["source_page"] for p in new["pages"]], [1, 2])
            ids = {p["source_id"]: [b["source_block_id"] for b in p["blocks"]] for p in data["pages"]}
            self.assertEqual(ids, {p["source_id"]: [b["source_block_id"] for b in p["blocks"]] for p in new["pages"]})
            with self.assertRaises(FileExistsError):
                self.export_project(moved, draft)

    def test_archive_objects_footnote_and_caption_links(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            pdf = root / "report.pdf"
            layout_pdf(pdf)
            data = build_archive(pdf, root / "report.ocrarchive")
            out = root / "paper"
            export_archive_bundle(out, default_template("research"), pdf, data, (1,), {})
            doc = json.loads((out / "document.json").read_text(encoding="utf-8"))
            blocks = doc["pages"][0]["blocks"]
            by_id = {item["id"]: item for item in blocks}
            self.assertEqual({by_id[item["target"]]["kind"] for item in blocks if item["kind"] == "caption"},
                             {"figure", "table"})
            md = (out / "document.md").read_text(encoding="utf-8")
            self.assertIn("脚注", md)
            self.assertIn("原页 1", md)
            self.assertLess(md.index("Left column paragraph line 6"), md.index("Right column paragraph line 1"))

    def test_notebook_modes_keep_transcript_and_selected_assets(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = StudyPage("笔迹.jpg", Image.new("RGB", (420, 380), "white"))
            figure = QuestionPart.from_page(source, Rect(35, 85, 280, 183), QuestionRole.FIGURE)
            draft = StudyDraft([source], notebook_entries=(
                NotebookEntry("transcript", "补记", EntryKind.NOTE, EntryMode.TRANSCRIPT,
                              (figure,), transcript="原图转写"),
                NotebookEntry("index", "仅定位", EntryKind.NOTE, EntryMode.INDEX, (figure,)),
            ))
            out = root / "notes"
            result = self.export_project(out, draft, "notebook")
            self.assertEqual(result["assets"], 1)
            md = (out / "document.md").read_text(encoding="utf-8")
            self.assertLess(md.index("原图转写"), md.index("仅定位"))
            self.assertIn("来源位置", md)
            doc = json.loads((out / "document.json").read_text(encoding="utf-8"))
            self.assertEqual([page["notebook"]["mode"] for page in doc["pages"]], ["transcript", "index"])
            self.assertFalse(any("asset" in block for block in doc["pages"][1]["blocks"]))

    def test_archive_selection_has_identical_order_in_pdf_and_bundle(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            pdf = root / "source.pdf"
            archive = root / "source.ocrarchive"
            writer = Canvas(str(pdf))
            for marker in ("ALPHA", "BETA", "GAMMA"):
                writer.drawString(45, 550, f"{marker} has distinctive source text in this fixture")
                writer.showPage()
            writer.save()
            data = build_archive(pdf, archive)
            order = (3, 1)
            target = root / "arranged.pdf"
            result = combine_archive_pdf(archive, order, target)
            self.assertEqual(result["source_pages"], order)
            self.assertEqual([page.extract_text().split()[0] for page in PdfReader(target).pages], ["GAMMA", "ALPHA"])

            out = root / "bundle"
            export_archive_bundle(out, default_template("research"), pdf, data, order, {})
            doc = json.loads((out / "document.json").read_text(encoding="utf-8"))
            self.assertEqual([page["source_page"] for page in doc["pages"]], list(order))
            md = (out / "document.md").read_text(encoding="utf-8")
            self.assertLess(md.index("GAMMA"), md.index("ALPHA"))
            with self.assertRaises(FileExistsError):
                combine_archive_pdf(archive, order, target)
            with self.assertRaisesRegex(ValueError, "只能选择一次"):
                combine_archive_pdf(archive, (1, 1), root / "duplicate.pdf")
            with self.assertRaisesRegex(ValueError, "只能选择一次"):
                export_archive_bundle(root / "duplicate", default_template("research"), pdf, data, (1, 1), {})
            self.assertFalse((root / "duplicate").exists())
