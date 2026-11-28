"""Extract ruled tables from an archive original with page-pixel provenance."""

from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass, replace
from itertools import pairwise
import re
from statistics import median
from unicodedata import category, normalize

import cv2
import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageOps

from document_archive import archive_scale, original_page, pdf_text_lines, searchable_text, meaningful
from ocr_core import LocalOcr, Rect
from ocr_quality import TRANSPOSE, rotated_bounds
from page_structure import group_rows


NUMERIC_MARK = re.compile(r"^[¥$€£+−-]|%$")
NUMERIC_TEXT = re.compile(r"[¥$€£]?[+−-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?%?")


@dataclass(frozen=True)
class Cell:
    row: int
    column: int
    rowspan: int
    colspan: int
    bounds: Rect
    text: str = ""


@dataclass(frozen=True)
class RuledTable:
    page: int
    number: int
    bounds: Rect
    rows: int
    columns: int
    cells: tuple[Cell, ...]
    source: str = ""
    warnings: tuple[str, ...] = ()


def bands(counts, minimum):
    positions = np.flatnonzero(counts >= minimum)
    if not positions.size:
        return []
    return [int(median(run)) for run in np.split(positions, np.flatnonzero(np.diff(positions) > 4) + 1)]


def rule_masks(image, *, strong=False):
    gray = np.asarray(image.convert("L"))
    height, width = gray.shape
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 9)

    def rules(length, horizontal):
        gap = (1, 4) if horizontal else (4, 1)
        span = (1, length) if horizontal else (length, 1)
        closed = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones(gap, np.uint8))
        return cv2.morphologyEx(closed, cv2.MORPH_OPEN, np.ones(span, np.uint8))

    return (rules(max(52, width // 10) if strong else max(24, width // 70), True),
            rules(max(36, min(70, height // 33)) if strong else max(20, height // 100), False))


def cell_grid(horizontal, vertical, xs, ys):
    rows, columns = len(ys) - 1, len(xs) - 1
    parents = list(range(rows * columns))

    def root(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def join(first, second):
        parents[root(second)] = root(first)

    def coverage(mask, axis):
        return np.mean(np.any(mask, axis=axis)) if mask.size else 1

    uncertain = False
    for row, (top, bottom) in enumerate(pairwise(ys)):
        for column, (left, right) in enumerate(pairwise(xs)):
            index = row * columns + column
            if column + 1 < columns:
                score = coverage(vertical[top + 3:bottom - 2, right - 3:right + 4], 1)
                if score < .32:
                    join(index, index + 1)
                elif score < .63:
                    uncertain = True
            if row + 1 < rows:
                score = coverage(horizontal[bottom - 3:bottom + 4, left + 3:right - 2], 0)
                if score < .32:
                    join(index, index + columns)
                elif score < .63:
                    uncertain = True

    groups = defaultdict(list)
    for index in range(rows * columns):
        groups[root(index)].append(divmod(index, columns))
    cells = []
    for slots in groups.values():
        row, column = min(r for r, _ in slots), min(c for _, c in slots)
        last_row, last_col = max(r for r, _ in slots) + 1, max(c for _, c in slots) + 1
        if (last_row - row) * (last_col - column) != len(slots):
            uncertain = True
            cells.extend(Cell(r, c, 1, 1, Rect(xs[c], ys[r], xs[c + 1], ys[r + 1])) for r, c in slots)
        else:
            cells.append(Cell(row, column, last_row - row, last_col - column,
                              Rect(xs[column], ys[row], xs[last_col], ys[last_row])))
    return tuple(sorted(cells, key=lambda cell: (cell.row, cell.column))), uncertain


def detect_grids(image, page):
    if min(image.size) < 64:
        return ()
    factor = min(1, 2300 / max(image.size))
    work = image.resize(tuple(round(size * factor) for size in image.size)) if factor < 1 else image
    horizontal, vertical = rule_masks(work, strong=True)
    kernel = np.ones((5, 5), np.uint8)
    joints = cv2.dilate(horizontal, kernel) & cv2.dilate(vertical, kernel)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(horizontal | vertical, kernel))
    grids = []
    for index in range(1, count):
        left, top, width, height, _ = map(int, stats[index])
        if width < max(85, work.width // 12) or height < 36:
            continue
        right, bottom = left + width, top + height
        belongs = labels[top:bottom, left:right] == index
        h = horizontal[top:bottom, left:right] * belongs
        v = vertical[top:bottom, left:right] * belongs
        cross = joints[top:bottom, left:right] * belongs
        xs = [x + left for x in bands(np.count_nonzero((v > 0) & (cross > 0), axis=0), 7)]
        ys = [y + top for y in bands(np.count_nonzero((h > 0) & (cross > 0), axis=1), 7)]
        if not (3 <= len(xs) <= 71 and 3 <= len(ys) <= 151):
            continue
        if min(np.diff(xs)) < 6 or min(np.diff(ys)) < 6:
            continue
        if (xs[-1] - xs[0]) < width * .68 or (ys[-1] - ys[0]) < height * .65:
            continue
        cells, uncertain = cell_grid(horizontal, vertical, xs, ys)
        if len(cells) < 4:
            continue

        def pixels(rect):
            return Rect(*(round(value / factor) for value in (rect.left, rect.top, rect.right, rect.bottom)))

        grids.append(RuledTable(page, 0, pixels(Rect(xs[0], ys[0], xs[-1], ys[-1])),
                                len(ys) - 1, len(xs) - 1,
                                tuple(replace(cell, bounds=pixels(cell.bounds)) for cell in cells),
                                warnings=("部分框线不完整，请核对合并关系",) if uncertain else ()))
    return tuple(replace(grid, number=i) for i, grid in
                 enumerate(sorted(grids, key=lambda item: (item.bounds.top, item.bounds.left)), 1))


def usable_layer(lines):
    text = "".join(line.text for line in lines if line.text.strip())
    unusual = sum(category(char) in ("Co", "Cn", "Cs") or char == "�" for char in text)
    # Some scanned estimates map Chinese glyphs to repeated carets and other ASCII.
    garbled = sum(line.text.count("^") > 0 for line in lines)
    return (meaningful(lines) and unusual < len(text) * .03
            and (garbled < 5 or garbled < len(lines) * .06))


def pdf_cell_text(text_page, transform, cell):
    box = cell
    corners = [transform.to_page(x, y) for x in (box.left + 2, box.right - 2)
               for y in (box.top + 2, box.bottom - 2)]
    xs, ys = zip(*corners)
    text = text_page.get_text_bounded(min(xs), min(ys), max(xs), max(ys))
    return clean_text(text)


def clean_text(text):
    return searchable_text("\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip()))


def ocr_table(image, table, engine):
    box = table.bounds
    crop = box.crop(image)
    crop.thumbnail((2800, 2800), Image.Resampling.LANCZOS)
    crop = crop.convert("RGB")
    horizontal, vertical = rule_masks(crop)
    mask = cv2.dilate(horizontal | vertical, np.ones((2, 2), np.uint8))
    cleaned = Image.fromarray(cv2.inpaint(np.asarray(crop), mask, 2, cv2.INPAINT_TELEA))
    lines = engine.recognize(cleaned).lines
    by_cell = defaultdict(list)
    sx, sy = box.width / crop.width, box.height / crop.height
    for line in lines:
        local = line.bounds
        bounds = Rect(round(local.left * sx), round(local.top * sy),
                      round(local.right * sx), round(local.bottom * sy)).translated(box.left, box.top)
        candidates = [(overlap.width * overlap.height, index) for index, cell in enumerate(table.cells)
                      if (overlap := bounds.intersection(cell.bounds))]
        if candidates:
            _, index = max(candidates)
            by_cell[index].append(line)
    cells = []
    remaining_rechecks = 24
    for index, cell in enumerate(table.cells):
        held = by_cell[index]
        text = clean_text("\n".join(" ".join(line.text for line in row) for row in group_rows(held)))
        probe = normalize("NFKC", text).replace(" ", "")
        if (remaining_rechecks and len(held) == 1 and 3 <= len(probe) <= 22
                and any(char.isascii() and char.isdigit() for char in probe) and NUMERIC_MARK.search(probe)):
            remaining_rechecks -= 1
            text = reread_number(image, cell, engine, text, held[0].confidence)
        cells.append(replace(cell, text=text))
    return tuple(cells)


def reread_number(image, cell, engine, previous, confidence):
    bounds = cell.bounds
    if bounds.width < 20 or not 12 <= bounds.height <= 180:
        return previous
    inner = Rect(bounds.left + 4, bounds.top + 4, bounds.right - 4, bounds.bottom - 4)
    crop = ImageOps.expand(inner.crop(image), border=16, fill="white")
    scale = min(2, 1250 / crop.width)
    crop = crop.resize((round(crop.width * scale), round(crop.height * scale)), Image.Resampling.LANCZOS)
    result = engine.recognize(crop).lines
    if len(result) == 1:
        candidate = normalize("NFKC", result[0].text).replace(" ", "")
        former = normalize("NFKC", previous).replace(" ", "")
        if (NUMERIC_TEXT.fullmatch(candidate) and result[0].confidence >= .80
                and (not NUMERIC_TEXT.fullmatch(former) or result[0].confidence >= confidence + .025)):
            return result[0].text.strip()
    return previous


def fill_ocr(image, grids, engine):
    return tuple(replace(grid, cells=ocr_table(image, grid, engine), source="ocr",
                         warnings=(*grid.warnings, "请核对扫描件中的数字、单位和合计")) for grid in grids)


def extract_tables(source, pages, *, force_ocr=False, rotation=0, engine=None):
    if rotation not in (0, *TRANSPOSE):
        raise ValueError("表格旋转角度应为 0、90、180 或 270")

    def orient(image):
        return image.transpose(TRANSPOSE[rotation]) if rotation else image

    def original_bounds(grids, size):
        if not rotation:
            return grids
        inverse = (-rotation) % 360
        return tuple(replace(grid, bounds=rotated_bounds(grid.bounds, size, inverse),
                             cells=tuple(replace(cell, bounds=rotated_bounds(cell.bounds, size, inverse))
                                         for cell in grid.cells)) for grid in grids)

    engine = engine or LocalOcr()
    if source.suffix.lower() != ".pdf":
        if tuple(pages) != (1,):
            raise ValueError("单张图片只支持第 1 页")
        image = orient(original_page(source, 1))
        return original_bounds(fill_ocr(image, detect_grids(image, 1), engine), image.size)
    output = []
    with pdfium.PdfDocument(source) as document:
        for number in pages:
            if not 1 <= number <= len(document):
                raise ValueError(f"归档没有第 {number} 页")
            with closing(document[number - 1]) as page:
                with closing(page.render(scale=archive_scale(*page.get_size()), draw_annots=True)) as bitmap:
                    image = bitmap.to_pil().convert("RGB")
                    oriented = orient(image)
                    grids = detect_grids(oriented, number)
                    if not grids:
                        continue
                    if not force_ocr and usable_layer(pdf_text_lines(page, bitmap, image)):
                        with closing(page.get_textpage()) as text_page:
                            transform = bitmap.get_posconv(page)
                            output.extend(replace(grid, source="embedded", cells=tuple(
                                replace(cell, text=pdf_cell_text(text_page, transform, cell.bounds))
                                for cell in grid.cells)) for grid in original_bounds(grids, oriented.size))
                    else:
                        output.extend(original_bounds(fill_ocr(oriented, grids, engine), oriented.size))
    return tuple(output)
