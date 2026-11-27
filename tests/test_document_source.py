from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from docx import Document
from PIL import Image

from batch_jobs import BatchJournal
from document_source import source_document
from ocr_core import Rect, Scan, TextKind, TextLine
from ocr_quality import ScanAttempt
from study import (BlockFormat, StructuredBlock, StudyDraft, StudyPage, apply_scan,
                   collect_selection, read_draft, rotate_page, set_reviewed_lines, write_draft)
from tests.baseline import CLI, ROOT, call, pdf_text, write_json


def sample(name, label):
    image = Image.new("RGB", (680, 810), "white")
    extent = Rect(0, 0, *image.size)
    first = TextLine(Rect(100, 160, 465, 185), label, .96, TextKind.PRINTED)
    second = TextLine(Rect(100, 230, 465, 258), "Original line", .92, TextKind.PRINTED)
    page = StudyPage(name, image, id=name, scan=Scan(image, extent, (first, second), 0))
    page.handout_title = label
    page.blocks = (StructuredBlock(Rect(100, 350, 510, 430), TextKind.PRINTED, BlockFormat.TABLE,
                                   "[表头]\n内容|类型\n表格|@crop(500,250,800,750)"),)
    return page


class DocumentSourceTest(unittest.TestCase):
    def test_review_survives_resize_rotate_and_reopen(self):
        page = sample("first", "FirstMarker")
        draft = StudyDraft([page])
        original = page.scan.lines[1]
        set_reviewed_lines(page, (page.scan.lines[0], replace(original, text="Verified line", role="paragraph")))
        draft.selections.append(collect_selection(page, Rect(70, 200, 520, 480), "Selection"))
        before = source_document([page.export_sheet()])["pages"][0]
        selection = source_document(draft.selection_sheets())["pages"][0]
        record = before["lines"][1]
        self.assertEqual(selection["lines"][0]["block_id"], record["block_id"])
        self.assertEqual(record["ocr_text"], "Original line")

        area = Rect(70, 60, 540, 205)
        apply_scan(page, Scan(area.crop(page.image), area, (), .2))
        after_crop = source_document([page.export_sheet()])["pages"][0]
        self.assertEqual(after_crop["inactive_confirmations"][0]["block_id"], record["block_id"])
        self.assertFalse(after_crop["objects"][0]["in_scope"])
        rotate_page(draft, page, 90)
        with TemporaryDirectory() as folder:
            saved = Path(folder) / "saved.ocrproj"
            write_draft(draft, saved)
            loaded = read_draft(saved)
        reopened = loaded.pages[0]
        dormant = reopened.inactive_reviews[0]
        new_ocr = replace(dormant, text="OCR replacement", original_text=None, role=None)
        apply_scan(reopened, Scan(reopened.image, reopened.bounds, (new_ocr,), .3))
        active = source_document([reopened.export_sheet()])["pages"][0]
        confirmed, = active["lines"]
        self.assertEqual((confirmed["block_id"], confirmed["input_bounds"]),
                         (record["block_id"], record["input_bounds"]))
        self.assertNotEqual(confirmed["bounds"], record["bounds"])
        self.assertEqual(confirmed["text"], "Verified line")
        self.assertEqual(active["suppressed_ocr"][0]["text"], "OCR replacement")
        self.assertEqual(active["objects"][0]["block_id"], before["objects"][0]["block_id"])
        self.assertEqual(source_document(loaded.selection_sheets())["pages"][0]["lines"][0]["block_id"],
                         record["block_id"])

    def test_batch_recovery_uses_the_same_review_policy(self):
        page = sample("batch", "BatchMarker")
        first, old = page.scan.lines
        # Splitting a line confirms both pieces and suppresses a single overlapping OCR line on retry.
        left = replace(old, bounds=Rect(100, 230, 270, 258), text="Verified left")
        right = replace(old, bounds=Rect(270, 230, 465, 258), text="Verified right")
        set_reviewed_lines(page, (first, left, right))
        scan = Scan(page.image, page.bounds, (replace(old, text="New combined OCR"),), .4)
        attempt = ScanAttempt(page.image, scan, 0, {"status": "ok", "reason": "", "action": ""})
        with TemporaryDirectory() as folder:
            journal = BatchJournal.begin(Path(folder), StudyDraft([page]))
            journal.record(0, page, attempt)
            recovered = journal.recover().pages[0].scan
        apply_scan(page, scan)
        self.assertEqual(recovered.lines, page.scan.lines)
        self.assertEqual(recovered.suppressed_lines, page.scan.suppressed_lines)
        self.assertEqual([line.text for line in recovered.lines], ["Verified left", "Verified right"])

    def test_legacy_role_is_retained_without_inventing_ocr_text(self):
        page = sample("legacy-role", "FirstMarker")
        old = replace(page.scan.lines[0], role="heading", review_order=0)
        page.scan = replace(page.scan, lines=(old,))
        new = replace(old, text="New OCR", role=None, review_order=None)
        apply_scan(page, replace(page.scan, lines=(new,)))
        line, = source_document([page.export_sheet()])["pages"][0]["lines"]
        self.assertEqual((line["state"], line["text"], line["role"]), ("confirmed", "FirstMarker", "heading"))
        self.assertIsNone(line["ocr_text"])

    def test_cli_edit_and_export_use_stable_ordered_sources(self):
        one, two = sample("one", "FirstMarker"), sample("two", "SecondMarker")
        draft = StudyDraft([one, two], export_order=(two.id, one.id))
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source, revised = root / "source.ocrproj", root / "revised.ocrproj"
            write_draft(draft, source)
            ordinary = call(CLI, "inspect", source, "--no-figures")
            extra = call(CLI, "inspect", source, "--no-figures", "--source-map")
            index = extra.pop("source_map")
            self.assertEqual(extra, ordinary)
            self.assertEqual(index["export_order"], ["two", "one"])
            row = ordinary["pages"][0]["lines"][1]
            patch = root / "edits.json"
            write_json(patch, {"schema_version": 1,
                               "edits": [{"line_id": row["line_id"], "text": "Verified marker"}]})
            call(CLI, "edit", source, "--edits", patch, "--output", revised, "--no-figures")
            word, photo = root / "result.docx", root / "result.pdf"
            result = call(CLI, "export", revised, "--scope", "custom", "--layout", "handout",
                          "--pdf-style", "photo", "--docx", word, "--pdf", photo, "--source-map", "--no-figures")
            for key in ("docx", "pdf"):
                pages = result["source_maps"][key]["pages"]
                self.assertEqual([page["source_id"] for page in pages], ["two", "one"])
                self.assertEqual([page["source_order"] for page in pages], [1, 2])
            word_index, photo_index = (result["source_maps"][key]["pages"][1] for key in ("docx", "pdf"))
            verified, = [line for line in word_index["lines"] if line["state"] == "confirmed"]
            self.assertEqual(verified["block_id"], index["pages"][0]["lines"][1]["block_id"])
            self.assertIn(verified["block_id"], photo_index["search_line_block_ids"])
            self.assertEqual(verified["ocr_text"], "Original line")
            self.assertEqual([p.text for p in Document(word).paragraphs if p.style.name == "Heading 1"],
                             ["SecondMarker", "FirstMarker"])
            first, second = pdf_text(photo)
            self.assertIn("SecondMarker", first)
            self.assertIn("FirstMarker", second)
            self.assertIn("Verified marker", second)
            self.assertEqual(word_index["assets"][0]["role"], "table_cell")
            self.assertEqual(photo_index["assets"][0]["role"], "photo")

    def test_unrecognized_custom_page_can_only_be_exported_as_photo(self):
        one, two = sample("one", "FirstMarker"), sample("two", "SecondMarker")
        one.scan = None
        draft = StudyDraft([one, two], export_order=(two.id, one.id))
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source, word, photo = root / "source.ocrproj", root / "result.docx", root / "result.pdf"
            write_draft(draft, source)
            call(CLI, "export", source, "--scope", "custom", "--layout", "handout", "--docx", word,
                 expected_exit=1)
            self.assertFalse(word.exists())
            result = call(CLI, "export", source, "--scope", "custom", "--pdf-style", "photo",
                          "--pdf", photo, "--source-map")
            pages = result["source_maps"]["pdf"]["pages"]
            self.assertEqual([page["source_id"] for page in pages], ["two", "one"])
            self.assertEqual(pdf_text(photo)[1].strip(), "")

    def test_legacy_workbooks_accept_opt_in_source_map(self):
        for source in sorted((ROOT / "tests/fixtures").glob("v*.ocrproj")):
            ordinary = call(CLI, "inspect", source, "--no-figures")
            extra = call(CLI, "inspect", source, "--no-figures", "--source-map")
            sources = extra.pop("source_map")
            self.assertEqual(extra, ordinary)
            self.assertEqual(sources["pages"][0]["source_id"], ordinary["pages"][0]["page_id"])


if __name__ == "__main__":
    unittest.main()
