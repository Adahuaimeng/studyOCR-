"""Store an unchanged original and a searchable image copy in one local archive."""

from contextlib import closing
from dataclasses import dataclass
from hashlib import file_digest, sha256
import json
from math import ceil, isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from unicodedata import normalize
from zipfile import BadZipFile, ZipFile

import pypdfium2 as pdfium
from PIL import Image
from pypdf import PdfReader, PdfWriter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from exports import draw_pdf_text, pdf_fonts
from file_publish import publish_files
from ocr_core import LocalOcr, Rect, Scan, TextLine, open_image
from page_structure import enclosing_bounds, group_rows, page_layout
from pdf_import import render_scan
from study import MAX_PAGES, MAX_PIXELS


SUFFIX = ".ocrarchive"
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"}
MAX_SOURCE = 512 * 1024**2
MAX_PDF = 1024**3
MAX_INDEX = 24 * 1024**2
ORIGINAL = "original"
PDF = "searchable.pdf"
INDEX = "index.json"


@dataclass(frozen=True)
class ArchiveHit:
    page: int
    text: str
    bounds: Rect


def search_key(text):
    return "".join(normalize("NFKC", text).casefold().split())


def searchable_text(text):
    # Some born-digital PDFs encode common letters as compatibility radicals.
    # Use the equivalent Han character so an ordinary PDF reader can match it.
    return "".join(normalize("NFKC", char) if "\u2f00" <= char <= "\u2fdf" else char for char in text)


def archive_scale(width, height):
    return min(200 / 72, 2800 / max(width, height))


def pdf_text_lines(page, bitmap, image):
    origin = Rect(0, 0, *image.size)
    transform = bitmap.get_posconv(page)
    lines = []
    with closing(page.get_textpage()) as text_page:
        count = text_page.count_rects()
        for index in range(count):
            left, bottom, right, top = text_page.get_rect(index)
            value = " ".join(text_page.get_text_bounded(left, bottom, right, top).split())
            if not value:
                continue
            corners = [transform.to_bitmap(x, y) for x in (left, right) for y in (bottom, top)]
            xs, ys = zip(*corners)
            if bounds := Rect(min(xs), min(ys), max(xs), max(ys)).intersection(origin):
                lines.append(TextLine(bounds, value, 1.0))
    return tuple(dict.fromkeys(lines))


def meaningful(lines):
    fragments = ["".join(character for character in search_key(line.text) if character.isalnum())
                 for line in lines]
    good = sum(map(len, fragments))
    if good < 15 or sum(line.text.count("\ufffd") for line in lines) >= good / 10:
        return False
    # A dense tiled watermark can be the entire embedded text layer of a scanned PDF.
    shingles = [value[i:i + 5] for value in fragments for i in range(len(value) - 4)]
    return len(shingles) < 60 or len(set(shingles)) / len(shingles) >= .10


def page_records(image, lines, source):
    scan = Scan(image, Rect(0, 0, *image.size), lines, 0)
    records = []
    for band in page_layout(scan).bands:
        for column in band.columns:
            for row in group_rows(column):
                bounds = enclosing_bounds(row)
                value = searchable_text(" ".join(line.text for line in row)).strip()
                if value:
                    records.append({"bounds": [bounds.left, bounds.top, bounds.right, bounds.bottom], "text": value})
    return {"size": list(image.size), "text_source": source if records else "empty", "lines": records}


def archive_pages(path, engine, progress):
    if path.suffix.lower() != ".pdf":
        with Image.open(path) as photo:
            if getattr(photo, "n_frames", 1) != 1:
                raise ValueError("多帧图片请先转换为 PDF，以保留全部页面")
        image = open_image(path, max_pixels=MAX_PIXELS)
        scan = engine.recognize(image)
        yield image, (image.width * 0.48, image.height * 0.48), page_records(image, scan.lines, "ocr")
        return
    with pdfium.PdfDocument(path) as document:
        total = len(document)
        if not 1 <= total <= MAX_PAGES:
            raise ValueError(f"归档支持 1 至 {MAX_PAGES} 页")
        sizes = []
        estimated = 0
        for index in range(total):
            with closing(document[index]) as page:
                width, height = page.get_size()
            if not all(isfinite(value) and value > 0 for value in (width, height)):
                raise ValueError(f"第 {index + 1} 页页面尺寸无效")
            scale = archive_scale(width, height)
            estimated += ceil(width * scale) * ceil(height * scale)
            if estimated > MAX_PIXELS:
                raise ValueError(f"前 {index + 1} 页超过归档像素上限")
            sizes.append((width, height, scale))
        used = 0
        for index, (width, height, scale) in enumerate(sizes):
            if progress:
                progress(index + 1, total)
            with closing(document[index]) as page:
                with closing(page.render(scale=scale, draw_annots=True)) as bitmap:
                    image = bitmap.to_pil().convert("RGB")
                    lines = pdf_text_lines(page, bitmap, image)
            used += image.width * image.height
            if used > MAX_PIXELS:
                raise ValueError(f"第 {index + 1} 页超过归档像素上限")
            if meaningful(lines):
                source = "embedded"
            else:
                source, lines = "ocr", engine.recognize(image).lines
            yield image, (width, height), page_records(image, lines, source)


def member_record(path):
    with path.open("rb") as stream:
        return {"size": path.stat().st_size, "sha256": file_digest(stream, "sha256").hexdigest()}


def to_pdf(path, source, engine, progress):
    canvas = Canvas(str(path), pageCompression=1)
    canvas.setTitle("StudyOCR searchable archive")
    fonts = pdf_fonts()
    pages = []
    for image, (width, height), data in archive_pages(source, engine, progress):
        canvas.setPageSize((width, height))
        canvas.drawImage(ImageReader(image), 0, 0, width, height)
        # Text positioning uses the exact horizontal and vertical scales of the raster.
        canvas.saveState()
        canvas.scale(width / image.width, height / image.height)
        for row in data["lines"]:
            draw_pdf_text(canvas, row["text"], Rect(*row["bounds"]), image.height, 1, fonts, visible=False)
        canvas.restoreState()
        canvas.showPage()
        pages.append(data)
    canvas.save()
    return pages


def build_archive(source, output, *, engine=None, progress=None):
    source, output = Path(source).resolve(), Path(output)
    if output.is_symlink():
        raise FileExistsError("归档目标已存在，请使用新的文件名")
    output = output.resolve()
    suffix = source.suffix.lower()
    if suffix not in IMAGE_SUFFIXES | {".pdf"} or output.suffix.lower() != SUFFIX or source == output:
        raise ValueError("请选择 PDF 或图片原件以及新的 .ocrarchive 目标")
    if output.exists() or output.is_symlink():
        raise FileExistsError("归档目标已存在，请使用新的文件名")
    if not 0 < source.stat().st_size <= MAX_SOURCE:
        raise ValueError("原件不能为空，大小上限为 512 MiB")
    with TemporaryDirectory(prefix="studyocr-archive-") as folder:
        # Work from a byte snapshot so source edits cannot change the original after rendering.
        snapshot = Path(folder) / ("input" + suffix)
        with source.open("rb") as stream, snapshot.open("wb") as copied:
            copy_member(stream, copied, MAX_SOURCE)
        pdf = Path(folder) / PDF
        pages = to_pdf(pdf, snapshot, LocalOcr() if engine is None else engine, progress)
        data = {"version": 1, "original": {"name": source.name, **member_record(snapshot)},
                "searchable": member_record(pdf), "pages": pages}
        layout = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(layout) > MAX_INDEX or data["searchable"]["size"] > MAX_PDF:
            raise ValueError("归档内容超过大小上限")

        def write(path):
            with ZipFile(path, "w") as archive:
                archive.write(snapshot, ORIGINAL)
                archive.write(pdf, PDF)
                archive.writestr(INDEX, layout)

        publish_files(((output, write),))
    return data


def copy_member(source, target, limit):
    digest = sha256()
    size = 0
    while chunk := source.read(1024**2):
        size += len(chunk)
        if size > limit:
            raise ValueError("归档成员超过大小上限")
        digest.update(chunk)
        target.write(chunk)
    return {"size": size, "sha256": digest.hexdigest()}


def read_archive(path):
    try:
        with ZipFile(path) as archive:
            if sorted(archive.namelist()) != sorted((ORIGINAL, PDF, INDEX)):
                raise ValueError("归档成员不完整或重复")
            if any(item.flag_bits & 1 for item in archive.infolist()):
                raise ValueError("归档成员不支持加密")
            if archive.getinfo(INDEX).file_size > MAX_INDEX:
                raise ValueError("归档索引过大")
            data = json.loads(archive.read(INDEX))
            if type(data["version"]) is not int or data["version"] != 1:
                raise ValueError("不支持此归档版本")
            name = data["original"]["name"]
            if (not name or Path(name).name != name or "/" in name or "\\" in name or ":" in name
                    or Path(name).suffix.lower() not in IMAGE_SUFFIXES | {".pdf"}):
                raise ValueError("归档原件名称无效")
            for member, record, limit in ((ORIGINAL, data["original"], MAX_SOURCE),
                                          (PDF, data["searchable"], MAX_PDF)):
                size = record["size"]
                if (type(size) is not int or not 0 < size <= limit or archive.getinfo(member).file_size != size
                        or len(record["sha256"]) != 64 or any(c not in "0123456789abcdef" for c in record["sha256"])):
                    raise ValueError("归档成员记录无效")
            pages = data["pages"]
            if not isinstance(pages, list) or not 1 <= len(pages) <= MAX_PAGES:
                raise ValueError("归档页数无效")
            for page in pages:
                width, height = page["size"]
                if (type(width) is not int or type(height) is not int or min(width, height) < 1
                        or width * height > MAX_PIXELS or page["text_source"] not in {"embedded", "ocr", "empty"}
                        or not isinstance(page["lines"], list)):
                    raise ValueError("归档页记录无效")
                for line in page["lines"]:
                    coords = line["bounds"]
                    if len(coords) != 4 or not all(type(value) is int for value in coords):
                        raise ValueError("归档坐标无效")
                    box = Rect(*coords)
                    if box.intersection(Rect(0, 0, width, height)) != box or not isinstance(line["text"], str):
                        raise ValueError("归档文字记录无效")
            return data
    except (BadZipFile, KeyError, TypeError, AttributeError, UnicodeError) as error:
        raise ValueError("无法读取归档，文件或索引已损坏") from error


def restore_member(path, target, *, original):
    data = read_archive(path)
    key = "original" if original else "searchable"
    member = ORIGINAL if original else PDF
    expected = {field: data[key][field] for field in ("size", "sha256")}

    def write(temporary):
        try:
            with ZipFile(path) as archive, archive.open(member) as source, temporary.open("wb") as output:
                actual = copy_member(source, output, expected["size"])
        except BadZipFile as error:
            raise ValueError("归档成员已损坏") from error
        if actual != expected:
            raise ValueError("归档成员的 SHA-256 校验失败")

    target = Path(target)
    if target.is_symlink():
        raise FileExistsError("目标已存在，请使用新的文件名")
    target = target.resolve()
    suffix = Path(data["original"]["name"]).suffix.lower() if original else ".pdf"
    if target.suffix.lower() != suffix:
        raise ValueError(f"目标扩展名应为 {suffix}")
    if target.exists() or target.is_symlink():
        raise FileExistsError("目标已存在，请使用新的文件名")
    publish_files(((target, write),))


def search_archive(data, query):
    key = search_key(query)
    if not key:
        return ()
    return tuple(ArchiveHit(number, row["text"], Rect(*row["bounds"]))
                 for number, page in enumerate(data["pages"], 1)
                 for row in page["lines"] if key in search_key(row["text"]))


def original_page(path, number):
    path = Path(path)
    if path.suffix.lower() != ".pdf":
        return open_image(path, max_pixels=MAX_PIXELS)
    with pdfium.PdfDocument(path) as document, closing(document[number - 1]) as page:
        return render_scan(page, archive_scale(*page.get_size()))


def selected_archive_pages(data, pages):
    selected = tuple(pages)
    if not selected or any(type(page) is not int or not 1 <= page <= len(data["pages"]) for page in selected):
        raise ValueError("所选页码无效或超出归档范围")
    if len(set(selected)) != len(selected):
        raise ValueError("每个原页只能选择一次")
    return selected


def combine_archive_pdf(archive, pages, target):
    data = read_archive(archive)
    selected = selected_archive_pages(data, pages)
    target = Path(target)
    if target.suffix.lower() != ".pdf":
        raise ValueError("合册目标需要使用 .pdf 扩展名")
    if target.exists() or target.is_symlink():
        raise FileExistsError("合册目标已存在，请使用新的文件名")
    with TemporaryDirectory(prefix="studyocr-combine-") as directory:
        source = Path(directory) / "source.pdf"
        restore_member(archive, source, original=False)

        def write(path):
            with source.open("rb") as stream:
                reader = PdfReader(stream, strict=True)
                if len(reader.pages) != len(data["pages"]):
                    raise ValueError("可搜索 PDF 与归档索引的页数不一致")
                with PdfWriter() as writer:
                    for number in selected:
                        writer.add_page(reader.pages[number - 1])
                    writer.write(path)
            with path.open("rb") as stream:
                if len(PdfReader(stream, strict=True).pages) != len(selected):
                    raise ValueError("合册 PDF 的页数校验失败")
            if path.stat().st_size > MAX_PDF:
                raise ValueError("合册 PDF 超过文件大小上限")

        publish_files(((target, write),))
    return {"output": str(target.resolve()), "source_pages": selected, "pages": len(selected)}
