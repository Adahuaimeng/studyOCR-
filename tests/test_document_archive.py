from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

import pypdfium2 as pdfium
from pypdf import PdfReader
from PIL import Image, ImageChops
from reportlab.pdfgen.canvas import Canvas

from document_archive import build_archive, original_page, read_archive, restore_member, search_archive, searchable_text
from exports import pdf_fonts
from ocr_core import Rect, Scan, TextLine


class FixtureOcr:
    def __init__(self):
        self.calls = 0

    def recognize(self, image):
        self.calls += 1
        bounds = Rect(14, 18, 175, 43)
        return Scan(image, Rect(0, 0, *image.size), (TextLine(bounds, "归档扫描附件", .95),), 0)


def sample_pdf(path):
    pdf = Canvas(str(path), pagesize=(220, 245))
    pdf.setFont(pdf_fonts()[0], 12)
    pdf.drawString(22, 200, "采购合同及项目档案验收说明甲方签订")
    pdf.setStrokeColorRGB(0.8, 0, 0)
    pdf.circle(162, 51, 22, stroke=1, fill=0)
    pdf.showPage()
    pdf.setPageSize((300, 215))
    pdf.setFillColorRGB(0.7, 0, 0)
    pdf.rect(45, 42, 50, 31, stroke=0, fill=1)
    pdf.showPage()
    pdf.save()


class ArchiveTest(unittest.TestCase):
    def test_compatibility_radicals_are_searchable_as_regular_han(self):
        self.assertEqual(searchable_text("⼄⽅⽂件 x²"), "乙方文件 x²")

    def test_archive_recovers_original_and_matches_pixels_order_and_search(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            source, packed, restored, derived = (folder / name for name in (
                "原件.pdf", "合同.ocrarchive", "恢复.pdf", "可搜索.pdf"))
            sample_pdf(source)
            ocr = FixtureOcr()
            data = build_archive(source, packed, engine=ocr)
            self.assertEqual(ocr.calls, 1)
            self.assertEqual([page["text_source"] for page in data["pages"]], ["embedded", "ocr"])
            self.assertEqual(read_archive(packed), data)
            self.assertEqual(search_archive(data, "采购 合同")[0].page, 1)
            hit, = search_archive(data, "归档扫描附件")
            self.assertEqual((hit.page, hit.bounds), (2, Rect(14, 18, 175, 43)))
            restore_member(packed, restored, original=True)
            restore_member(packed, derived, original=False)
            self.assertEqual(source.read_bytes(), restored.read_bytes())
            self.assertEqual(data["original"]["sha256"], sha256(source.read_bytes()).hexdigest())
            pages = PdfReader(derived).pages
            self.assertEqual(len(pages), 2)
            self.assertEqual([(page.mediabox.width, page.mediabox.height) for page in pages],
                             [(220, 245), (300, 215)])
            for index, page in enumerate(pages, 1):
                source_image = original_page(source, index)
                self.assertIsNone(ImageChops.difference(source_image, page.images[0].image.convert("RGB")).getbbox())
            with pdfium.PdfDocument(derived) as pdf, closing(pdf[1]) as page, closing(page.get_textpage()) as text:
                self.assertIn("归档扫描附件", text.get_text_range())
            with self.assertRaises(FileExistsError):
                restore_member(packed, restored, original=True)
            self.assertEqual(source.read_bytes(), restored.read_bytes())

    def test_archive_hash_blocks_modified_original_before_publishing(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            source, packed, corrupt, target = (folder / name for name in (
                "原件.pdf", "正常.ocrarchive", "损坏.ocrarchive", "恢复.pdf"))
            sample_pdf(source)
            build_archive(source, packed, engine=FixtureOcr())
            with ZipFile(packed) as archive, ZipFile(corrupt, "w") as altered:
                for member in archive.namelist():
                    content = archive.read(member)
                    altered.writestr(member, b"!" + content[1:] if member == "original" else content)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                restore_member(corrupt, target, original=True)
            self.assertFalse(target.exists())

    def test_single_photo_round_trips_and_multiframe_input_fails_before_publishing(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "照片.jpg"
            Image.new("RGB", (240, 190), "salmon").save(source)
            packed = folder / "照片.ocrarchive"
            data = build_archive(source, packed, engine=FixtureOcr())
            self.assertEqual(data["pages"][0]["size"], [240, 190])
            target = folder / "恢复.jpg"
            restore_member(packed, target, original=True)
            self.assertEqual(source.read_bytes(), target.read_bytes())
            multipage = folder / "长图.tiff"
            pages = (Image.new("RGB", (240, 190), "white"), Image.new("RGB", (240, 190), "blue"))
            pages[0].save(multipage, save_all=True, append_images=pages[1:])
            rejected = folder / "长图.ocrarchive"
            with self.assertRaisesRegex(ValueError, "多帧"):
                build_archive(multipage, rejected, engine=FixtureOcr())
            self.assertFalse(rejected.exists())
