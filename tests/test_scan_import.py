from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw
from pypdf import PdfReader

from batch_jobs import pending_indices
from document_preview import DocumentExport
from document_source import source_document
from ocr_core import Rect, Scan, TextKind, TextLine
from ocr_quality import recognize_page
from page_preprocess import Preprocessing, prepare_page
from pdf_import import read_pdf_pages
from study import (Extraction, StudyDraft, StudyPage, read_draft, rotate_page, set_reviewed_lines,
                   set_split_enabled, split_page, write_draft)


def page_image():
    image = Image.new("RGB", (640, 420), (150, 150, 150))
    draw = ImageDraw.Draw(image)
    draw.rectangle((90, 105, 280, 117), fill="black")
    draw.rectangle((365, 180, 555, 192), fill="black")
    return image


class SampleEngine:
    def __init__(self):
        self.inputs = []

    def recognize(self, image, area=None, **_):
        self.inputs.append(image)
        area = area or Rect(0, 0, *image.size)
        line = TextLine(Rect(8, 12, area.width - 6, 25), "Scan sample", .98, TextKind.PRINTED)
        return Scan(area.crop(image), area, (line,), .1)


class ScanImportTest(unittest.TestCase):
    def test_pdf_order_and_failure_isolation_survive_reopen(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "scan.pdf"
            image = page_image()
            image.save(source, save_all=True, append_images=[image.rotate(90, expand=True), image])
            with patch("pdf_import.render_scan", side_effect=[image, ValueError("page damaged"), image]):
                partial = read_pdf_pages(source, page_limit=5, pixel_limit=10_000_000)
            self.assertEqual(partial.total, 3)
            self.assertEqual([page.pdf_origin.page for page in partial.pages], [1, 3])
            self.assertEqual(partial.errors, ((2, "page damaged"),))
            self.assertIsNone(partial.unprocessed_from)
            draft = StudyDraft(list(partial.pages))
            self.assertEqual(pending_indices(draft), [0, 1])
            saved = root / "scan.ocrproj"
            write_draft(draft, saved)
            reopened = read_draft(saved)
            self.assertTrue(reopened.protects_source(source))
            self.assertFalse(reopened.protects_source(root / "same-name-in-another-folder" / source.name))
            mapped = source_document([page.photo_sheet() for page in reopened.pages])["pages"]
            self.assertEqual([page["pdf_origin"]["page"] for page in mapped], [1, 3])
            limited = read_pdf_pages(source, page_limit=2, pixel_limit=30_000_000)
            self.assertEqual([page.pdf_origin.page for page in limited.pages], [1, 2])
            self.assertEqual(limited.unprocessed_from, 3)

    def test_preprocessing_remaps_ocr_onto_original_photo(self):
        image = page_image()
        raw = image.tobytes()
        crop = Rect(70, 70, 295, 170)
        page = StudyPage("shadow", image, preprocessing=Preprocessing(shadow=True, crop=crop))
        engine = SampleEngine()
        recognized = recognize_page(engine, image, rotation="keep", preprocessing=page.preprocessing)
        self.assertEqual(recognized.scan.area, page.bounds)
        self.assertEqual(engine.inputs[0].size, (225, 100))
        self.assertGreater(engine.inputs[0].getpixel((0, 0))[0], image.getpixel((70, 70))[0])
        self.assertEqual(recognized.scan.lines[0].bounds, Rect(78, 82, 289, 95))
        page.scan = recognized.scan
        self.assertEqual(page.scan.image.tobytes(), raw)
        selection = Rect(360, 165, 570, 225)
        attempt = recognize_page(engine, image, selection, rotation="keep", preprocessing=page.preprocessing)
        self.assertEqual(attempt.scan.area, selection)
        self.assertEqual(engine.inputs[-1].size, (210, 60))

        with TemporaryDirectory() as folder:
            root = Path(folder)
            saved = root / "prepared.ocrproj"
            photo = root / "photo.pdf"
            write_draft(StudyDraft([page]), saved)
            restored = read_draft(saved).pages[0]
            self.assertEqual(restored.preprocessing, page.preprocessing)
            spec = DocumentExport("photo.pdf", (restored.photo_sheet(),), Extraction.ALL, True, False)
            spec.write(photo)
            rendered_image = PdfReader(photo).pages[0].images[0].image
            self.assertEqual(rendered_image.convert("RGB").tobytes(), raw)
            restored.preprocessing = Preprocessing()
            self.assertEqual(restored.image.tobytes(), raw)

    def test_deskew_keeps_a_coordinate_transform_and_rotation_preset(self):
        image = page_image()
        crop = Rect(70, 60, 570, 325)
        settings = Preprocessing(angle=-12, crop=crop)
        prepared = prepare_page(image, crop, settings)
        self.assertGreater(prepared.image.width, crop.width)
        x, y = (dimension // 2 for dimension in prepared.image.size)
        located = prepared.source_bounds(Rect(x - 2, y - 2, x + 2, y + 2))
        self.assertTrue(located.left <= 320 < located.right and located.top <= 192 < located.bottom)
        page = StudyPage("tilt", image, preprocessing=settings)
        draft = StudyDraft([page])
        rotate_page(draft, page, 90)
        self.assertEqual(page.preprocessing.crop, Rect(95, 70, 360, 570))
        self.assertEqual(page.preprocessing.angle, -12)

    def test_split_keeps_source_and_switches_without_discarding_edits(self):
        image = page_image()
        parent = StudyPage("spread", image, id="spread")
        lines = (TextLine(Rect(90, 105, 280, 117), "Left", .99, TextKind.PRINTED),
                 TextLine(Rect(365, 180, 555, 192), "Right", .99, TextKind.PRINTED),
                 TextLine(Rect(275, 220, 370, 242), "Seam", .99, TextKind.PRINTED))
        parent.scan = Scan(image, parent.bounds, lines, .4)
        draft = StudyDraft([parent], export_order=("spread",))
        left, right = split_page(draft, parent, vertical=True, cut=320)
        self.assertEqual(draft.document_pages(), (left, right))
        self.assertEqual(draft.export_pages(), (left, right))
        self.assertEqual([line.text for line in parent.scan.lines], ["Left", "Right", "Seam"])
        self.assertEqual(right.scan.lines[0].bounds, Rect(45, 180, 235, 192))
        set_reviewed_lines(left, (replace(left.scan.lines[0], text="Verified left"),))
        rotate_page(draft, right, 90)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "split.ocrproj"
            write_draft(draft, path)
            draft = read_draft(path)
        parent, left, right = draft.pages
        self.assertEqual(right.split_origin.input_bounds, Rect(320, 0, 640, 420))
        mapped = source_document(draft.document_sheets("custom"))["pages"][1]["split_origin"]
        self.assertEqual(mapped["parent_input_bounds"], [320, 0, 640, 420])
        set_split_enabled(draft, parent, (left, right), False)
        self.assertEqual(draft.document_pages(), (parent,))
        self.assertEqual(draft.export_pages(), (parent,))
        self.assertEqual(parent.image.tobytes(), image.tobytes())
        self.assertEqual(split_page(draft, parent, vertical=True, cut=320), (left, right))
        self.assertEqual(left.scan.lines[0].text, "Verified left")


if __name__ == "__main__":
    unittest.main()
