"""Reviewable reading order and source regions in long archived documents."""

from collections import defaultdict
from contextlib import closing
import ctypes
from dataclasses import dataclass, replace
from hashlib import sha256
import re
from statistics import median

import pypdfium2 as pdfium

from archive_fields import compact
from archive_tables import detect_grids
from document_archive import archive_scale, meaningful, original_page, pdf_text_lines
from ocr_core import Rect, TextLine
from page_structure import enclosing_bounds, find_gutter, group_rows


ROLES = {"heading": "标题", "body": "正文", "footnote": "脚注", "running": "页眉页脚",
         "caption": "题注", "figure": "图形", "table": "表格"}
CAPTION = re.compile(r"^(图|表|续表|Fig\.?|Figure|Table)(\d+(?:[-.]\d+)*)(?!\d)", re.I)
ENGLISH_FIGURE = re.compile(r"^\s*(?:Fig(?:ure)?\.?)\s*\d", re.I)
ENGLISH_CONTINUATION = re.compile(r"^\s*[a-z][A-Za-z-]{1,}\b")
CONTINUED = re.compile(r"^(?:续表|表\d+[（(]?续)|(?:continued[.)]|\bcont\.)$", re.I)
REFERENCE = re.compile(r"^(?:如?所示|中[的为有]|给出|可以看出|说明了|shows?\b|illustrates?\b)", re.I)
HEADING = re.compile(r"^(\d{1,2}(?:[.．]\d{1,2}){0,3})[\s、.．]*([A-Za-z\u3400-\u9fff].{1,59})$")
SECTION_NUMBER = re.compile(r"^\d{1,2}(?:\.\d{1,2}){0,3}$")
NAMED_HEADING = re.compile(r"^(?:引言|摘要|研究背景|结论|总结|参考文献|附录(?:[A-Z一二三])?|"
                              r"Abstract|References|Conclusion|Introduction|Acknowledg\w+)(?:\(References\))?$", re.I)
FOOTNOTE = re.compile(r"^(?:收稿日期|修回日期|录用日期|网络出版(?:时间|日期)|基金项目|"
                      r"通信作者|通讯作者|作者简介|收稿时间|修改时间|审稿日期|资助项目|"
                      r"基金资助|归档日期|Received|Revised|Correspondingauthor)", re.I)


@dataclass(frozen=True)
class StructureBlock:
    id: str
    page: int
    kind: str
    bounds: Rect
    text: str = ""
    column: int | None = None
    level: int = 0
    target: str | None = None
    label: str = ""
    continued_from: str | None = None


@dataclass(frozen=True)
class StructurePage:
    number: int
    size: tuple[int, int]
    gutter: int | None
    blocks: tuple[StructureBlock, ...]
    text_source: str


def block(number, kind, bounds, **values):
    uid = sha256(f"{number}:{kind}:{bounds}".encode()).hexdigest()[:20]
    return StructureBlock(uid, number, kind, bounds, **values)


def as_lines(pieces):
    if not pieces:
        return ()
    reference = median(item.bounds.height for item in pieces if item.bounds.height > 0)
    rows = []
    for row in group_rows(pieces):
        fragments = []
        for part in row:
            if fragments and part.bounds.left - max(p.bounds.right for p in fragments[-1]) < max(9, reference * 1.28):
                fragments[-1].append(part)
            else:
                fragments.append([part])
        for run in fragments:
            bounds = enclosing_bounds(run)
            text = " ".join(dict.fromkeys(p.text.strip() for p in run if p.text.strip()))
            if text:
                rows.append(TextLine(bounds, text, 1.0))
    return tuple(rows)


def native_lines(page, bitmap, extent):
    """Read PDF glyphs at their baselines so CJK punctuation stays on its line."""
    transform = bitmap.get_posconv(page)
    x, y = ctypes.c_double(), ctypes.c_double()
    xp, yp = ctypes.byref(x), ctypes.byref(y)
    glyphs = []
    with closing(page.get_textpage()) as text:
        for index in range(text.count_chars()):
            code = pdfium.raw.FPDFText_GetUnicode(text, index)
            if code < 33 or code > 0x10ffff or 0xd800 <= code <= 0xdfff:
                continue
            char = chr(code)
            if char.isspace() or not pdfium.raw.FPDFText_GetCharOrigin(text, index, xp, yp):
                continue
            _, baseline = transform.to_bitmap(x.value, y.value)
            left, bottom, right, top = text.get_charbox(index)
            corners = [transform.to_bitmap(xp, yp) for xp in (left, right) for yp in (bottom, top)]
            xs, ys = zip(*corners)
            area = Rect(min(xs), min(ys), max(xs) + 1, max(ys) + 1).intersection(extent)
            if area:
                glyphs.append((baseline, area, char))
    if not glyphs:
        return ()
    reference = median(area.height for _, area, _ in glyphs)
    baselines = []
    for at, area, char in sorted(glyphs, key=lambda item: (item[0], item[1].left)):
        if not baselines or at - baselines[-1][0] > max(2, round(reference * .14)):
            baselines.append((at, []))
        baselines[-1][1].append((area, char))
    lines = []
    for _, glyphs_on_row in baselines:
        parts = []
        for area, char in sorted(set(glyphs_on_row), key=lambda item: (item[0].left, item[0].top,
                                           item[0].right, item[0].bottom, item[1])):
            if not parts or area.left - parts[-1][-1][0].right > max(16, reference * 1.68):
                parts.append([])
            parts[-1].append((area, char))
        for part in parts:
            left, top = min(b.left for b, _ in part), min(b.top for b, _ in part)
            right, bottom = max(b.right for b, _ in part), max(b.bottom for b, _ in part)
            value = []
            prior = None
            for area, char in part:
                if prior and area.left - prior.right > max(3, reference * .19):
                    value.append(" ")
                value.append(char)
                prior = area
            lines.append(TextLine(Rect(left, top, right, bottom), "".join(value), 1.0))
    return tuple(lines)


def projected_box(obj, transform, extent):
    left, bottom, right, top = obj.get_bounds()
    corners = [transform.to_bitmap(x, y) for x in (left, right) for y in (bottom, top)]
    xs, ys = zip(*corners)
    return Rect(min(xs), min(ys), max(xs) + 1, max(ys) + 1).intersection(extent)


def pdf_objects(page, bitmap, extent):
    transform = bitmap.get_posconv(page)
    figures, rules = [], []
    for obj in page.get_objects(max_depth=1):
        if obj.type not in (2, 3, 5):
            continue
        bounds = projected_box(obj, transform, extent)
        if bounds is None:
            continue
        if obj.type in (3, 5) and bounds.width >= extent.width * .1 and bounds.height >= extent.height * .038:
            if bounds.width < extent.width * .96 or bounds.height < extent.height * .8:
                figures.append(bounds)
        elif obj.type == 2 and bounds.width >= extent.width * .16 and bounds.height <= 10:
            if .095 * extent.height <= bounds.center_y <= .94 * extent.height:
                rules.append(bounds)
    return tuple(dict.fromkeys(figures)), tuple(dict.fromkeys(rules))


def caption_id(text):
    value = compact(text)
    match = CAPTION.match(value)
    if not match:
        return None
    heading = match[1].lower()
    remainder = value[match.end():].lstrip(".:：、")
    if (not remainder and heading != "续表") or REFERENCE.match(remainder):
        return None
    return ("table" if heading in ("表", "续表", "table") else "figure"), match[2]


def overlap_x(first, second):
    return max(0, min(first.right, second.right) - max(first.left, second.left))


def horizontal_fit(first, second):
    return overlap_x(first, second) / max(1, min(first.width, second.width))


def near_figure(line, figures, height):
    proposals = []
    box = line.bounds
    for index, target in enumerate(figures):
        gap = box.top - target.bottom
        fit = horizontal_fit(box, target)
        if -.012 * height <= gap <= .079 * height and fit >= .30:
            distance = abs((box.left + box.right) - (target.left + target.right))
            proposals.append((max(0, gap) + distance * .095, -fit, index))
    return min(proposals)[-1] if proposals else None


def after_caption(line, rules, height):
    top = line.bounds
    nearby = sorted((rule for rule in rules if -.005 * height <= rule.center_y - top.bottom <= .40 * height
                     and horizontal_fit(top, rule) >= .32), key=lambda rule: rule.center_y)
    for start in nearby:
        if start.center_y - top.bottom > height * .066:
            break
        related = [r for r in nearby if r.center_y - start.center_y > height * .008
                   and horizontal_fit(r, start) >= .84 and .79 <= r.width / start.width <= 1.22]
        if len(related) >= 2:
            end = related[1]
            if end.center_y - related[0].center_y < .032 * height and len(related) >= 3:
                end = related[2]
            return Rect(min(start.left, end.left), start.top, max(start.right, end.right), end.bottom)
    return None


def caption_lines(group, lines, asset, consumed, *, wrap_english):
    """Include nearby centered or clearly wrapped figure-caption lines."""
    result = []
    for index, first in enumerate(group):
        result.append(first)
        limit = group[index + 1].bounds.top if index + 1 < len(group) else float("inf")
        box = first.bounds
        center = (asset.left + asset.right) / 2
        matches = [
            line for line in lines if line not in consumed and len(compact(line.text)) > 3
            and 0 <= line.bounds.top - box.bottom <= max(12, box.height * .83)
            and line.bounds.bottom <= limit + 1
            and horizontal_fit(line.bounds, asset) >= .75
            and abs((line.bounds.left + line.bounds.right) / 2 - center) <= max(45, asset.width * .14)
            and line.bounds.width <= box.width * .86
            and box.height * .70 <= line.bounds.height <= box.height * 1.26
        ]
        if len(matches) == 1:
            result.append(matches[0])
            consumed.add(matches[0])
        if wrap_english and ENGLISH_FIGURE.match(first.text):
            extend_english_caption(result, first, lines, asset, limit, consumed)
    return result


def extend_english_caption(result, first, lines, asset, limit, consumed):
    anchor = first.bounds
    while result[-1].bounds.top - anchor.top < anchor.height * 4:
        previous = result[-1]
        if previous.text.rstrip().endswith((".", "!", "?", "。", "！", "？")):
            break
        box = previous.bounds
        matches = []
        for line in lines:
            candidate = line.bounds
            if (line in consumed or not ENGLISH_CONTINUATION.match(line.text)
                    or caption_id(line.text) or not 0 <= candidate.top - box.bottom <= max(16, box.height)
                    or candidate.bottom > limit + 1 or horizontal_fit(candidate, asset) < .75
                    or not .75 <= candidate.height / anchor.height <= 1.26
                    or candidate.width > max(anchor.width * 1.22, asset.width)):
                continue
            centered = abs((candidate.left + candidate.right) / 2 - (anchor.left + anchor.right) / 2)
            if centered <= max(16, asset.width * .11) or abs(candidate.left - anchor.left) <= anchor.height:
                matches.append(line)
        if len(matches) != 1:
            break
        result.append(matches[0])
        consumed.add(matches[0])


def inside(inner, outer):
    overlap = inner.intersection(outer)
    return overlap and overlap.height * overlap.width >= inner.height * inner.width * .50


def heading_level(line):
    value = line.text.strip()
    if NAMED_HEADING.fullmatch(compact(value)):
        return 1
    if len(value) > 90 or any(char in value for char in "。；，()（）%") or value.endswith((".", ";", ",")):
        return 0
    number = re.sub(r"(?<=\d)\s*[.．]\s*(?=\d)", ".", value)
    match = HEADING.fullmatch(number)
    if match:
        title = match[2]
        words = re.search(r"[\u3400-\u9fff]{2}", compact(title)) or re.match(r"^[A-Z][a-z]{2,}\b", title)
        if words and not re.match(r"^(?:年代|年)", title):
            return 1 + match[1].count(".")
    return 0


def lane(bounds, gutter, width):
    if gutter is None or (bounds.left < gutter - width * .026 and bounds.right > gutter + width * .026):
        return None
    return 1 if bounds.left + bounds.right < 2 * gutter else 2


def reading_sequence(blocks, gutter):
    running, footnotes, flow = [], [], []
    for item in blocks:
        (running if item.kind == "running" else footnotes if item.kind == "footnote" else flow).append(item)
    key = lambda item: (item.bounds.top, item.bounds.left)
    flow.sort(key=key)
    if gutter is not None:
        result, run = [], []
        for item in flow:
            if item.column is None:
                result.extend(sorted(run, key=lambda part: (part.column, *key(part))))
                result.append(item)
                run.clear()
            else:
                run.append(item)
        flow = result + sorted(run, key=lambda part: (part.column, *key(part)))
    leading = [item for item in running if item.bounds.top < 0.5 * max(1, max(
        (block.bounds.bottom for block in blocks), default=1))]
    return tuple(sorted(leading, key=key) + flow + sorted(footnotes, key=key)
                 + sorted((item for item in running if item not in leading), key=key))


def semantic_rows(lines, size, excluded):
    width, height = size
    useful = [line for line in lines if not any(inside(line.bounds, item) for item in excluded)]
    candidates = [line for line in useful if .10 * height <= line.bounds.top <= .90 * height]
    gutter = find_gutter(candidates, width) or find_gutter(useful, width)
    return useful, gutter


def join_heading_numbers(lines, gutter, width):
    joined, suppressed = {}, set()
    for number in lines:
        if not SECTION_NUMBER.fullmatch(compact(number.text)):
            continue
        box = number.bounds
        matches = [part for part in lines if part is not number and part not in joined
                   and 0 <= part.bounds.left - box.right <= max(42, box.height * 3)
                   and abs(part.bounds.center_y - box.center_y) < max(12, box.height * .58)
                   and lane(part.bounds, gutter, width) == lane(box, gutter, width)]
        for title in sorted(matches, key=lambda item: item.bounds.left):
            combined = TextLine(enclosing_bounds((number, title)), number.text + " " + title.text, 1.0)
            if heading_level(combined):
                joined[title] = combined
                suppressed.add(number)
                break
    return [joined.get(line, line) for line in lines if line not in suppressed]


def table_headers(grid, lines):
    if grid is None:
        return ""
    top = [cell for cell in grid.cells if cell.row == 0]
    fields = ["".join(compact(line.text) for line in lines if inside(line.bounds, cell.bounds)) for cell in top]
    words = [part for part in fields if len(part) > 1]
    return "|".join(words) if len(words) >= 3 else ""


def infer_page(number, image, lines, figures=(), rules=(), *, source="embedded", wrap_english=True):
    width, height = image.size
    table_areas = {}
    caption_proposals = []
    for line in lines:
        if not (caption := caption_id(line.text)):
            continue
        kind, label = caption
        if kind == "figure":
            asset = near_figure(line, figures, height)
            area = figures[asset] if asset is not None else None
        else:
            area = table_areas.get(label) or after_caption(line, rules, height)
            if area:
                table_areas[label] = area
        caption_proposals.append((line, kind, label, area))

    tables = [block(number, "table", area, label=label) for label, area in table_areas.items()]
    if not tables:
        for grid in detect_grids(image, number):
            if not any(inside(grid.bounds, figure) for figure in figures):
                headers = table_headers(grid, lines)
                tables.append(block(number, "table", grid.bounds, text=headers))
    visuals = [block(number, "figure", area) for area in figures] + tables
    areas = {item.bounds: item for item in visuals}
    grouped_captions = defaultdict(list)
    consumed = set()
    for line, kind, label, area in caption_proposals:
        if area is None and kind == "table":
            closest = min((item for item in tables if horizontal_fit(item.bounds, line.bounds) >= .35
                           and -.01 * height < item.bounds.top - line.bounds.bottom < .06 * height),
                          key=lambda item: abs(item.bounds.top - line.bounds.bottom), default=None)
            area = closest.bounds if closest else None
        if area is not None or (kind == "table" and CONTINUED.search(compact(line.text))):
            grouped_captions[kind, label, area].append(line)
            consumed.add(line)

    captions = []
    for (kind, label, area), group in grouped_captions.items():
        group.sort(key=lambda l: l.bounds.top)
        target = areas[area].id if area else None
        if kind == "figure" and area:
            group = caption_lines(group, lines, area, consumed, wrap_english=wrap_english)
        captions.append(block(number, "caption", enclosing_bounds(group), target=target,
                              label=f"{kind}:{label}", text="\n".join(line.text for line in group)))

    numbers = {item.target: item.label.split(":", 1)[1] for item in captions if item.target}
    visuals = [replace(item, label=numbers.get(item.id, item.label)) for item in visuals]
    useful, gutter = semantic_rows([line for line in lines if line not in consumed], image.size, tuple(areas))
    result = list(visuals) + captions
    foot_anchors = []
    typical = median([line.bounds.height for line in useful if len(compact(line.text)) >= 10] or [24])
    for line in sorted(join_heading_numbers(useful, gutter, width), key=lambda l: (l.bounds.top, l.bounds.left)):
        value = compact(line.text)
        bounds = line.bounds
        column = lane(bounds, gutter, width)
        level = 0
        if bounds.top < height * .097 or (bounds.top > height * .91 and re.fullmatch(r"[\d.\-—–]+", value)):
            kind = "running"
        elif bounds.top > height * .60 and (FOOTNOTE.match(value) or any(
                0 <= bounds.top - previous.bottom <= max(20, previous.height * 1.0)
                and horizontal_fit(bounds, previous) >= .55 for previous in foot_anchors[-2:])):
            kind = "footnote"
            foot_anchors.append(bounds)
        elif number == 1 and bounds.top < height * .29 and bounds.width > width * .35 and bounds.height > typical * 1.45:
            kind, level = "heading", 1
        elif bounds.height >= typical * .76 and (level := heading_level(line)):
            kind = "heading"
        else:
            kind = "body"
        result.append(block(number, kind, bounds, text=line.text, column=column, level=level))
    result = [item if item.kind in ("body", "heading", "footnote", "running")
              else replace(item, column=lane(item.bounds, gutter, width)) for item in result]
    unique = {item.id: item for item in result}
    return StructurePage(number, image.size, gutter, reading_sequence(unique.values(), gutter), source)


def mark_continuations(pages):
    result = []
    previous = None
    for page in pages:
        if previous is None or page.number != previous.number + 1:
            result.append(page)
        else:
            notes = {block.target for block in page.blocks if block.kind == "caption"
                     and CONTINUED.search(compact(block.text)) and block.target}
            before = [item for item in previous.blocks if item.kind == "table"]
            after = []
            for item in page.blocks:
                if item.kind == "table":
                    matching = [past for past in before if
                                (item.id in notes and item.label and item.label == past.label)
                                or (item.text and item.text == past.text
                                    and item.bounds.top < page.size[1] * .38
                                    and past.bounds.bottom > previous.size[1] * .64
                                    and abs(item.bounds.width / page.size[0] -
                                            past.bounds.width / previous.size[0]) < .045)]
                    if len(matching) == 1:
                        item = replace(item, continued_from=matching[0].id)
                after.append(item)
            result.append(replace(page, blocks=tuple(after)))
        previous = page
    return tuple(result)


def inspect_structure(source, data, numbers, *, wrap_english=True):
    requested = tuple(sorted(set(numbers)))
    total = len(data["pages"])
    if not requested or not all(1 <= number <= total for number in requested):
        raise ValueError("结构页码超出归档范围")
    needed = sorted(set(requested) | {number - 1 for number in requested if number > 1})

    def indexed(number):
        return tuple(TextLine(Rect(*line["bounds"]), line["text"], 1.0)
                     for line in data["pages"][number - 1]["lines"])

    if source.suffix.lower() != ".pdf":
        return (infer_page(1, original_page(source, 1), indexed(1), source="archive"),)
    output = []
    with pdfium.PdfDocument(source) as document:
        if len(document) != total:
            raise ValueError("原件页数与归档索引不一致")
        for number in needed:
            with closing(document[number - 1]) as page, closing(
                    page.render(scale=archive_scale(*page.get_size()), draw_annots=False)) as bitmap:
                image = bitmap.to_pil()
                extent = Rect(0, 0, *image.size)
                if list(image.size) != data["pages"][number - 1]["size"]:
                    raise ValueError(f"第 {number} 页尺寸与归档索引不一致")
                raw = pdf_text_lines(page, bitmap, image)
                native = data["pages"][number - 1]["text_source"] == "embedded" and meaningful(raw)
                figures, rules = pdf_objects(page, bitmap, extent)
                lines = (native_lines(page, bitmap, extent) if page.get_rotation() in (0, 180) else as_lines(raw)
                         ) if native else indexed(number)
                output.append(infer_page(number, image, lines or as_lines(raw),
                                         figures, rules, source="embedded" if native else "archive",
                                         wrap_english=wrap_english))
    return tuple(page for page in mark_continuations(output) if page.number in requested)
