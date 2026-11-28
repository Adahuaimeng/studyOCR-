from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from PIL import Image
from pypdf import PdfReader

from document_preview import DocumentExport, publish_document_volumes
from ocr_core import Rect, Scan, TextLine, open_image
from page_order import apply_suggestion, order_suggestion, split_order
from study import Extraction, StudyDraft, StudyPage, read_draft, write_draft


def with_footer(name, value):
    image = Image.new("RGB", (120, 240), "white")
    page = StudyPage(name, image)
    area = Rect(0, 190, 120, 240)
    page.scan = Scan(area.crop(image), area, (TextLine(Rect(43, 39, 75, 48), value, 1.0),), 0)
    return page


class PageOrderTest(TestCase):
    def test_conflicts_keep_multiple_evidence_orders_and_allow_subsets(self):
        first = with_footer("scan-03.jpg", "133152-1")
        second = with_footer("scan-02.jpg", "第 2 页 ／ 共 3 页")
        third = with_footer("scan-01.jpg", "Page 3 of 3")
        source = (third, first, second)
        report = order_suggestion(source)
        self.assertEqual(report.recommended, "printed")
        self.assertEqual(report.orders["printed"], (first.id, second.id, third.id))
        self.assertEqual(report.orders["filename"], (third.id, second.id, first.id))
        self.assertTrue(any("不同" in message for message in report.conflicts))
        subset = {first.id, third.id}
        reordered = apply_suggestion((third.id, second.id, first.id), subset, (first.id, third.id))
        self.assertEqual(reordered, (first.id, second.id, third.id))

    def test_exif_and_custom_order_survive_project_reopen(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            photo = folder / "alpha.jpg"
            exif = Image.Exif()
            exif[36867], exif[36881], exif[37521] = "2026:11:27 04:30:00", "+08:00", "25"
            Image.new("RGB", (90, 130)).save(photo, exif=exif)
            first = StudyPage("alpha.jpg", open_image(photo))
            second = StudyPage("beta.jpg", first.image.copy(), capture_at="2026-11-27T02:00:00+00:00")
            self.assertEqual(first.capture_at, "2026-11-27T04:30:00.250000+08:00")
            order = (first.id, second.id)
            path = folder / "demo.ocrproj"
            write_draft(StudyDraft([second, first], export_order=order), path)
            restored = read_draft(path)
            self.assertEqual(restored.export_order, order)
            self.assertEqual(order_suggestion(restored.pages).orders["capture"], order)

    def test_volumes_use_exact_selection_and_refuse_partial_publish(self):
        with TemporaryDirectory() as directory:
            parent = Path(directory)
            pages = [StudyPage(str(i), Image.new("RGB", (110, 150), (40 * i, 10, 30))) for i in range(3)]
            order = tuple(page.id for page in pages)
            groups = split_order(order[::-1], (order[0],))
            spec = DocumentExport("工作稿.pdf", tuple(page.photo_sheet() for page in pages),
                                  Extraction.ALL, True, True)
            first, second = publish_document_volumes(spec, groups, parent, protects_source=lambda _: False)
            read = [PdfReader(path) for path in (first, second)]
            self.assertEqual([len(doc.pages) for doc in read], [2, 1])
            self.assertEqual([page.images[0].image.getpixel((10, 10))[0] for doc in read for page in doc.pages],
                             [80, 40, 0])
            stored = sha256(second.read_bytes()).digest()
            first.unlink()
            with self.assertRaises(FileExistsError):
                publish_document_volumes(spec, groups, parent, protects_source=lambda _: False)
            self.assertFalse(first.exists())
            self.assertEqual(sha256(second.read_bytes()).digest(), stored)
