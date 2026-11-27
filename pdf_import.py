"""Import a PDF as ordered, independent OCR pages."""

from contextlib import closing
from dataclasses import dataclass
from math import ceil, isfinite
from uuid import uuid4

import pypdfium2 as pdfium

from study import MAX_PAGES, PdfOrigin, StudyPage, source_path_key


@dataclass(frozen=True)
class PdfImport:
    total: int
    pages: tuple[StudyPage, ...]
    errors: tuple[tuple[int, str], ...]
    unprocessed_from: int | None


def render_scan(page, scale):
    with closing(page.render(scale=scale, draw_annots=True)) as bitmap:
        return bitmap.to_pil().convert("RGB")


def read_pdf_pages(path, *, page_limit, pixel_limit):
    key = source_path_key(path)
    with pdfium.PdfDocument(path) as document:
        total = len(document)
        document_id = uuid4().hex
        pages, errors = [], []
        for index in range(min(total, MAX_PAGES)):
            if len(pages) >= page_limit:
                return PdfImport(total, tuple(pages), tuple(errors), index + 1)
            try:
                with closing(document[index]) as page:
                    width, height = page.get_size()
                    if min(width, height) <= 0 or not all(map(isfinite, (width, height))):
                        raise ValueError("页面尺寸无效")
                    scale = min(200 / 72, 2800 / max(width, height))
                    if ceil(width * scale) * ceil(height * scale) > pixel_limit:
                        raise ValueError("当前工作稿剩余像素不足")
                    image = render_scan(page, scale)
                pixels = image.width * image.height
                if pixels > pixel_limit:
                    raise ValueError("当前工作稿剩余像素不足")
            except (OSError, ValueError, pdfium.PdfiumError) as error:
                errors.append((index + 1, str(error)))
                continue
            pixel_limit -= pixels
            origin = PdfOrigin(path.name, index + 1, total, 72 * scale, document_id)
            pages.append(StudyPage(f"{path.stem} · 第 {index + 1} 页", image, pdf_origin=origin, input_path_key=key))
    return PdfImport(total, tuple(pages), tuple(errors), MAX_PAGES + 1 if total > MAX_PAGES else None)
