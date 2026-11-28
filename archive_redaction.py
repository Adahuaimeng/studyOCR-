"""Create a verified image-only sharing copy from an archive original."""

from collections import defaultdict
from contextlib import closing
from hashlib import file_digest, sha256
import json
from math import ceil, floor
from pathlib import Path

from PIL import Image, ImageDraw
from pypdf import PdfReader
import pypdfium2 as pdfium
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from document_archive import MAX_PDF, archive_scale
from file_publish import publish_files
from ocr_core import Rect, open_image
from study import MAX_PIXELS


MAX_REGIONS = 5000
MAX_PLAN = 1024**2
MAX_SIDE = 2800
TITLE = "StudyOCR sharing copy"
CATALOG_KEYS = {"/Type", "/Pages", "/PageMode"}
PAGE_KEYS = {"/Contents", "/MediaBox", "/Parent", "/Resources", "/Rotate", "/Trans", "/Type"}
IMAGE_KEYS = {"/Type", "/Subtype", "/Width", "/Height", "/BitsPerComponent", "/ColorSpace", "/Filter"}
PAGE_OPERATORS = {b"cm", b"BT", b"Tf", b"TL", b"ET", b"q", b"Do", b"Q"}


def pixel_box(rect):
    return rect.left, rect.top, rect.right, rect.bottom


def validate_regions(data, marks):
    if not 1 <= len(marks) <= MAX_REGIONS:
        raise ValueError(f"请提供 1 至 {MAX_REGIONS} 个脱敏区域")
    result = defaultdict(list)
    for number, bounds in marks:
        if type(number) is not int or not 1 <= number <= len(data["pages"]):
            raise ValueError("脱敏区域页码超出范围")
        width, height = data["pages"][number - 1]["size"]
        if (not all(type(coord) is int for coord in pixel_box(bounds)) or
                not (0 <= bounds.left < bounds.right <= width and 0 <= bounds.top < bounds.bottom <= height)):
            raise ValueError(f"第 {number} 页的脱敏区域无效或超出原页")
        result[number].append(bounds)
    return {number: tuple(dict.fromkeys(boxes)) for number, boxes in result.items()}


def read_redaction_plan(path, data):
    with path.open("rb") as stream:
        payload = stream.read(MAX_PLAN + 1)
    if len(payload) > MAX_PLAN:
        raise ValueError("脱敏标注文件超出大小上限")
    try:
        plan = json.loads(payload)
        if not isinstance(plan, dict) or set(plan) != {"original_sha256", "regions"}:
            raise ValueError
        records = plan["regions"]
        if not isinstance(records, list) or not 1 <= len(records) <= MAX_REGIONS:
            raise ValueError
        if any(not isinstance(item, dict) or set(item) != {"page", "bounds"}
               or not isinstance(item["bounds"], list) or len(item["bounds"]) != 4 for item in records):
            raise ValueError
        marks = tuple((item["page"], Rect(*item["bounds"])) for item in records)
    except (ValueError, TypeError, RecursionError) as error:
        raise ValueError("脱敏标注应包含原件 SHA-256 及页码、四角像素坐标") from error
    if plan["original_sha256"] != data["original"]["sha256"]:
        raise ValueError("脱敏标注与当前归档原件的 SHA-256 不一致")
    validate_regions(data, marks)
    return marks


def pdf_raster(page):
    size = page.get_size()
    with closing(page.render(scale=archive_scale(*size), draw_annots=False, may_draw_forms=False,
                             fill_color=(255, 255, 255, 255))) as bitmap:
        return bitmap.to_pil().convert("RGB"), size


def source_image(path):
    image = open_image(path, max_pixels=MAX_PIXELS)
    return image, (image.width * .48, image.height * .48)


def preview_source(path, number, size):
    if path.suffix.lower() == ".pdf":
        with pdfium.PdfDocument(path) as document, closing(document[number - 1]) as page:
            image, _ = pdf_raster(page)
    else:
        image, _ = source_image(path)
    if image.size != tuple(size):
        raise ValueError("预览尺寸与归档原页不一致")
    return image


def painted_page(image, boxes):
    """Overwrite pixels before the image is passed to the PDF encoder."""
    width, height = image.size
    result = image.copy()
    draw = ImageDraw.Draw(result)
    for box in boxes:
        draw.rectangle((box.left, box.top, box.right - 1, box.bottom - 1), fill=(0, 0, 0))
    if max(width, height) > MAX_SIDE:
        result.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.BOX)
        sx, sy = result.width / width, result.height / height
        # Keep every intersecting output pixel opaque after resampling.
        draw = ImageDraw.Draw(result)
        for box in boxes:
            draw.rectangle((floor(box.left * sx), floor(box.top * sy),
                            ceil(box.right * sx) - 1, ceil(box.bottom * sy) - 1), fill=(0, 0, 0))
    return result


def source_pages(source):
    if source.suffix.lower() != ".pdf":
        yield source_image(source)
        return
    with pdfium.PdfDocument(source) as document:
        for number in range(len(document)):
            with closing(document[number]) as page:
                yield pdf_raster(page)


def verify_sharing_copy(path, expected):
    with path.open("rb") as stream:
        reader = PdfReader(stream, strict=True)
        if (len(reader.pages) != len(expected) or set(reader.root_object) - CATALOG_KEYS
                or set(reader.trailer) - {"/Size", "/Root", "/ID", "/Info"}):
            raise ValueError("分享副本的文档结构校验失败")
        info = reader.metadata or {}
        if (info.get("/Title") != TITLE
                or set(info) - {"/Title", "/Author", "/Subject", "/Creator", "/Keywords",
                                "/Producer", "/CreationDate", "/ModDate", "/Trapped"}
                or any(info.get(key) for key in ("/Author", "/Subject", "/Keywords"))):
            raise ValueError("分享副本的元数据校验失败")
        for number, (size, pixel_size, digest) in enumerate(expected, 1):
            page = reader.pages[number - 1]
            resources = page["/Resources"]
            pictures = resources.get("/XObject", {})
            contents = page.get_contents()
            placed = [str(args[0]) for args, operation in contents.operations if operation == b"Do"]
            if (set(page) - PAGE_KEYS or set(resources) - {"/Font", "/ProcSet", "/XObject"}
                    or len(pictures) != 1 or placed != list(pictures)
                    or any(op not in PAGE_OPERATORS for _, op in contents.operations)
                    or page.extract_text()
                    or any(abs(actual - wanted) > .01 for actual, wanted in
                           zip((float(page.mediabox.width), float(page.mediabox.height)), size))):
                raise ValueError(f"第 {number} 页包含非预期的 PDF 内容")
            picture = pictures[placed[0]]
            if (set(picture) - IMAGE_KEYS or picture.get("/Subtype") != "/Image"
                    or picture.get("/ColorSpace") != "/DeviceRGB"):
                raise ValueError(f"第 {number} 页包含非预期的图像对象")
            pixels = page.images[0].image
            if pixels.size != pixel_size or sha256(pixels.convert("RGB").tobytes()).digest() != digest:
                raise ValueError(f"第 {number} 页的脱敏像素校验失败")


def create_sharing_copy(source, data, marks, target, *, progress=None):
    source, target = Path(source), Path(target)
    boxes = validate_regions(data, marks)
    if target.suffix.lower() != ".pdf" or source.resolve() == target.resolve():
        raise ValueError("请另存为新的 PDF 文件")
    if target.exists() or target.is_symlink():
        raise FileExistsError("目标已存在，请为分享副本使用新的文件名")
    with source.open("rb") as original:
        if file_digest(original, "sha256").hexdigest() != data["original"]["sha256"]:
            raise ValueError("原件的 SHA-256 校验失败")
    total = len(data["pages"])

    def write(staged):
        pdf = Canvas(str(staged), pageCompression=1, invariant=1)
        pdf.setTitle(TITLE)
        pdf.setAuthor("")
        pdf.setSubject("")
        pdf.setKeywords("")
        pdf.setCreator("StudyOCR")
        expected = []
        with closing(source_pages(source)) as pages:
            for number, (image, size) in enumerate(pages, 1):
                if number > total or image.size != tuple(data["pages"][number - 1]["size"]):
                    raise ValueError("原件的页数或尺寸与归档不一致")
                if progress:
                    progress(number, total)
                painted = painted_page(image, boxes.get(number, ()))
                pdf.setPageSize(size)
                pdf.drawImage(ImageReader(painted), 0, 0, *size)
                pdf.showPage()
                expected.append((size, painted.size, sha256(painted.tobytes()).digest()))
        if len(expected) != total:
            raise ValueError("原件的页数与归档不一致")
        pdf.save()
        if staged.stat().st_size > MAX_PDF:
            raise ValueError("分享副本超过 PDF 文件大小上限")
        verify_sharing_copy(staged, expected)

    publish_files(((target, write),))
    return {"pages": total, "redacted_pages": len(boxes), "regions": sum(map(len, boxes.values()))}
