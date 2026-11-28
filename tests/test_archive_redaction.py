from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw, PngImagePlugin
from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Text
from pypdf.xmp import XmpInformation
from reportlab.lib.colors import Color
from reportlab.pdfgen.canvas import Canvas

from archive_redaction import create_sharing_copy, painted_page, preview_source, read_redaction_plan
from document_archive import build_archive, original_page, restore_member
from ocr_core import Rect, Scan


SECRET_TEXT = "PRIVATEVISIBLE4F27"
SECRET_IMAGE = "PRIVATEIMAGE334A"
SECRET_HIDDEN = "PRIVATEINVISIBLE589B"
SECRET_ANNOTATION = "PRIVATECOMMENT3B98"
SECRET_ATTACHMENT = "PRIVATEATTACHMENT9DBD"
SECRET_METADATA = "PRIVATEMETADATA5358"
SECRET_OUTLINE = "PRIVATEOUTLINE8AC1"
SECRET_WIDGET = "PRIVATEFORM2AB1"
SENTINELS = (SECRET_TEXT, SECRET_IMAGE, SECRET_HIDDEN, SECRET_ANNOTATION, SECRET_ATTACHMENT,
             SECRET_METADATA, SECRET_OUTLINE, SECRET_WIDGET)


def fixture(root):
    layout = root / "layout.pdf"
    image = Image.new("RGB", (155, 31), "#fcdf91")
    ImageDraw.Draw(image).text((3, 8), SECRET_IMAGE, fill="#733e24")
    pdf = Canvas(str(layout), pagesize=(360, 290), invariant=1)
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(30, 245, "Shareable project summary")
    pdf.setFont("Helvetica", 14)
    pdf.drawString(32, 195, SECRET_TEXT)
    pdf.drawInlineImage(image, 31, 108, 155, 31)
    hidden = pdf.beginText(34, 80)
    hidden.setTextRenderMode(3)
    hidden.textLine(SECRET_HIDDEN)
    pdf.drawText(hidden)
    pdf.setFillColor(Color(.64, .13, .17))
    pdf.circle(269, 121, 21, fill=1, stroke=0)
    pdf.drawString(35, 32, "Public project notes and totals")
    pdf.showPage()
    pdf.setPageSize((260, 310))
    pdf.drawString(36, 225, "PUBLIC-SECOND-PAGE")
    pdf.drawString(40, 132, "Second page baseline text")
    pdf.acroForm.textfield(name="private_field", value=SECRET_WIDGET, x=41, y=72, width=150, height=22)
    pdf.showPage()
    pdf.save()
    original = root / "original.pdf"
    with PdfWriter() as writer:
        writer.append(str(layout))
        writer.add_metadata({"/Title": SECRET_METADATA, "/Subject": SECRET_METADATA})
        xmp = XmpInformation.create()
        xmp.dc_title = {"x-default": SECRET_METADATA}
        writer.xmp_metadata = xmp
        writer.add_outline_item(title=SECRET_OUTLINE, page_number=0)
        writer.add_attachment(f"{SECRET_ATTACHMENT}.txt", SECRET_ATTACHMENT.encode())
        writer.add_annotation(0, Text(rect=(210, 185, 230, 202), text=SECRET_ANNOTATION, open=False))
        writer.pages[1].rotate(90)
        writer.write(original)
    return original


def sample_marks():
    return ((1, Rect(72, 222, 535, 299)), (1, Rect(75, 407, 530, 516)))


class ImageFixtureOCR:
    def recognize(self, image):
        return Scan(image, Rect(0, 0, *image.size), (), 0)


class RedactionTest(TestCase):
    def test_pdf_pages_are_reencoded_without_original_data(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            original = fixture(root)
            raw = original.read_bytes()
            archive = root / "document.ocrarchive"
            data = build_archive(original, archive)
            saved_archive = sha256(archive.read_bytes()).digest()
            share = root / "sharing.pdf"
            result = create_sharing_copy(original, data, sample_marks(), share)
            self.assertEqual(result, {"pages": 2, "redacted_pages": 1, "regions": 2})

            source = PdfReader(original)
            self.assertIn(SECRET_TEXT, source.pages[0].extract_text())
            self.assertIn(SECRET_HIDDEN, source.pages[0].extract_text())
            self.assertIn(SECRET_ANNOTATION, source.pages[0]["/Annots"][0].get_object()["/Contents"])
            self.assertIn(f"{SECRET_ATTACHMENT}.txt", source.attachments)
            self.assertEqual(source.xmp_metadata.dc_title["x-default"], SECRET_METADATA)
            self.assertEqual(source.get_fields()["private_field"]["/V"], SECRET_WIDGET)
            clean = PdfReader(share)
            self.assertEqual([page.extract_text() for page in clean.pages], ["", ""])
            self.assertFalse(clean.attachments)
            self.assertFalse(clean.outline)
            self.assertFalse(clean.xmp_metadata)
            self.assertTrue(all("/Annots" not in page for page in clean.pages))
            self.assertTrue(all(token.encode() not in share.read_bytes() for token in SENTINELS))

            for number, size in enumerate((page["size"] for page in data["pages"]), 1):
                # Full-pixel comparison outside and inside approved regions.
                expected = preview_source(original, number, size)
                if number == 1:
                    for _, box in sample_marks():
                        expected.paste("black", (box.left, box.top, box.right, box.bottom))
                actual = clean.pages[number - 1].images[0].image.convert("RGB")
                self.assertIsNone(ImageChops.difference(expected, actual).getbbox())
            self.assertEqual(tuple(clean.pages[1].mediabox)[2:], (310, 260))
            self.assertEqual(raw, original.read_bytes())
            self.assertEqual(saved_archive, sha256(archive.read_bytes()).digest())
            restored = root / "restored.pdf"
            restore_member(archive, restored, original=True)
            self.assertEqual(raw, restored.read_bytes())

    def test_failed_validation_does_not_publish_or_overwrite(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            original = fixture(root)
            data = build_archive(original, root / "doc.ocrarchive")
            target = root / "sharing.pdf"
            with self.assertRaisesRegex(ValueError, "页码"):
                create_sharing_copy(original, data, ((3, Rect(0, 0, 10, 10)),), target)
            with self.assertRaisesRegex(ValueError, "超出原页"):
                create_sharing_copy(original, data, ((1, Rect(0, 0, 4000, 5)),), target)
            with patch("archive_redaction.verify_sharing_copy", side_effect=ValueError("验证失败")):
                with self.assertRaisesRegex(ValueError, "验证失败"):
                    create_sharing_copy(original, data, sample_marks(), target)
            self.assertFalse(target.exists())
            target.write_bytes(b"existing")
            with self.assertRaises(FileExistsError):
                create_sharing_copy(original, data, sample_marks(), target)
            self.assertEqual(target.read_bytes(), b"existing")

            plan = root / "plan.json"
            plan.write_text(json.dumps({"original_sha256": "a" * 64,
                                        "regions": [{"page": 1, "bounds": [0, 0, 10, 10]}]}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                read_redaction_plan(plan, data)

    def test_large_transparent_image_and_source_metadata(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            image = Image.new("RGBA", (3201, 360), (0, 0, 0, 0))
            image.paste((249, 217, 189, 255), (1614, 57, 1840, 152))
            tags = PngImagePlugin.PngInfo()
            tags.add_text("Comment", SECRET_METADATA)
            original = root / "image.png"
            image.save(original, pnginfo=tags)
            data = build_archive(original, root / "image.ocrarchive", engine=ImageFixtureOCR())
            share = root / "sharing.pdf"
            box = Rect(1600, 50, 1858, 163)
            create_sharing_copy(original, data, ((1, box),), share)
            page = PdfReader(share).pages[0]
            self.assertEqual(page.extract_text(), "")
            self.assertNotIn(SECRET_METADATA.encode(), share.read_bytes())
            actual = page.images[0].image.convert("RGB")
            self.assertEqual(actual.width, 2800)
            self.assertEqual(actual.getpixel((1440, 67)), (0, 0, 0))
            self.assertEqual(actual.getpixel((1100, 150)), (255, 255, 255))
            painted = painted_page(original_page(original, 1), (box,))
            self.assertIsNone(ImageChops.difference(painted, actual).getbbox())
