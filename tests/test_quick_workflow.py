from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from docx import Document
from pypdf import PdfReader

from ocr_core import TextKind
from quick_workflow import QuickPreset, quick_scope
from study import PdfOrigin, StudyDraft, StudyPage, read_draft, write_draft
from tests.baseline import pdf_text
from tests.test_document_source import sample


class QuickWorkflowTest(unittest.TestCase):
    def test_one_recommendation_uses_available_evidence(self):
        page = sample("one", "FirstMarker")
        draft = StudyDraft([page])
        blocks = page.blocks
        page.blocks = ()
        scope = quick_scope(draft, "pages")
        self.assertEqual(scope.recommendation()[0], QuickPreset.EDITABLE)
        page.pdf_origin = PdfOrigin("scans.pdf", 1, 1, 200, "origin")
        self.assertEqual(scope.recommendation()[0], QuickPreset.PHOTO)
        page.blocks = blocks
        self.assertEqual(scope.recommendation()[0], QuickPreset.HANDOUT)

    def test_dual_exports_keep_same_sources_and_real_content(self):
        one, two = sample("one", "FirstMarker"), sample("two", "SecondMarker")
        original = (two.image.tobytes(), one.image.tobytes())
        draft = StudyDraft([one, two], export_order=(two.id, one.id))
        with TemporaryDirectory() as folder:
            root = Path(folder)
            project, word, photo = (root / name for name in ("project.ocrproj", "quick.docx", "quick.pdf"))
            write_draft(draft, project)
            scope = quick_scope(read_draft(project), "custom")
            word_spec = scope.document(QuickPreset.HANDOUT, auto_figures=False, contents=True).with_content()
            pdf_spec = scope.document(QuickPreset.PHOTO, auto_figures=False).with_content()
            maps = []
            word_spec.write(word, capture_sources=maps.append)
            pdf_spec.write(photo, capture_sources=maps.append)
            for record in maps:
                self.assertEqual([page["source_id"] for page in record["pages"]], ["two", "one"])
            doc = Document(word)
            self.assertEqual([p.text for p in doc.paragraphs if p.style.name == "Heading 1"],
                             ["SecondMarker", "FirstMarker"])
            self.assertEqual(len(doc.tables), 2)
            first, second = pdf_text(photo)
            self.assertIn("SecondMarker", first)
            self.assertIn("FirstMarker", second)
            pictures = [p.images[0].image.convert("RGB").tobytes() for p in PdfReader(photo).pages]
            self.assertEqual(tuple(pictures), original)

    def test_pending_or_empty_pages_cannot_be_dropped_from_word(self):
        one, two = sample("one", "FirstMarker"), sample("two", "SecondMarker")
        pending = StudyPage("pending", one.image)
        draft = StudyDraft([one, pending])
        scope = quick_scope(draft, "pages")
        self.assertEqual(scope.pending, (pending,))
        self.assertIn("1 页待识别", scope.review_summary())
        with self.assertRaisesRegex(ValueError, "pending"):
            scope.document(QuickPreset.EDITABLE, auto_figures=False)
        self.assertEqual(len(scope.document(QuickPreset.PHOTO, auto_figures=False).sheets), 2)

        two.blocks = ()
        two.scan = replace(two.scan, lines=tuple(replace(line, kind=TextKind.OMIT) for line in two.scan.lines))
        scope = quick_scope(StudyDraft([one, two]), "pages")
        self.assertIn("1 页暂无正文", scope.review_summary())
        with self.assertRaisesRegex(ValueError, "two"):
            scope.document(QuickPreset.HANDOUT, auto_figures=False).with_content()

    def test_failed_photo_keeps_page_in_original_order(self):
        one, two = sample("one", "FirstMarker"), sample("two", "SecondMarker")
        two.quality = {"status": "error"}
        scope = quick_scope(StudyDraft([one, two]), "pages")
        self.assertEqual(scope.pending, (two,))
        self.assertIn("1 页识别失败", scope.review_summary())
        self.assertEqual([sheet.source_id for sheet in scope.document(QuickPreset.PHOTO, auto_figures=False).sheets],
                         ["one", "two"])


if __name__ == "__main__":
    unittest.main()
