"""Recommend page order from independent, inspectable evidence."""

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
from unicodedata import normalize


PRINTED = re.compile(r"^(?:第)?(\d{1,4})页(?:(?:[／/]|[,，]?)共?\d{1,4}页?)?$|^page(\d{1,4})(?:of\d{1,4})?$", re.I)
FILE_MARK = re.compile(r"^(.*?)(?:第\s*(\d{1,5})\s*页|(?:page|页)[ _-]*(\d{1,5}))$", re.I)
FILE_END = re.compile(r"^(.*?)(\d{1,6})$")
FILE_START = re.compile(r"^(\d{1,5})(?:[_ .-]+)\D.+$")
ARTICLE_PAGE = re.compile(r"^\d{5,10}[-—–](\d{1,4})$")
METHODS = {"pdf": "PDF 原始页码", "printed": "识别页码", "filename": "文件名编号", "capture": "拍摄时间"}


@dataclass(frozen=True)
class PageEvidence:
    id: str
    pdf: int | None
    printed: int | None
    filename: int | None
    capture: str
    ambiguous: bool


@dataclass(frozen=True)
class OrderSuggestion:
    evidence: tuple[PageEvidence, ...]
    orders: dict[str, tuple[str, ...]]
    recommended: str | None
    conflicts: tuple[str, ...]


def filename_number(name):
    stem = normalize("NFKC", Path(name.split(" · ", 1)[0]).stem).strip().casefold()
    if match := FILE_MARK.fullmatch(stem):
        return match[1].rstrip(" _-.·"), int(match[2] or match[3])
    if match := FILE_START.fullmatch(stem):
        return "$leading", int(match[1])
    if match := FILE_END.fullmatch(stem):
        if match[1].endswith(tuple("0123456789")):
            return None
        return match[1].rstrip(" _-.·"), int(match[2])
    return None


def printed_number(page):
    if not page.scan or page.split_origin:
        return None, False
    width, height = page.image.size
    raw = set()
    for line in page.scan.lines:
        bounds = line.bounds.translated(page.scan.area.left, page.scan.area.top)
        text = "".join(normalize("NFKC", line.text).split())
        if bounds.center_y < .13 * height or bounds.center_y > .87 * height:
            if match := PRINTED.fullmatch(text):
                raw.add(int(match[1] or match[2]))
            elif (bounds.center_y > .92 * height and .36 * width < (bounds.left + bounds.right) / 2 < .64 * width
                  and (number := re.fullmatch(r"[\-—–]?(\d{1,4})[\-—–]?", text) or ARTICLE_PAGE.fullmatch(text))):
                raw.add(int(number[1]))
    return (next(iter(raw)), False) if len(raw) == 1 else (None, bool(raw))


def capture_values(pages):
    values = {page.id: datetime.fromisoformat(page.capture_at) for page in pages if page.capture_at}
    mixed_offsets = len({value.tzinfo is not None for value in values.values()}) > 1
    if mixed_offsets:
        return {}, True
    return {key: value.astimezone(timezone.utc) if value.tzinfo else value for key, value in values.items()}, False


def order_suggestion(pages):
    pages = tuple(pages)
    first = {page.id: i for i, page in enumerate(pages)}
    raw = [(page, printed_number(page), None if page.pdf_origin and page.pdf_origin.total > 1
            else filename_number(page.name)) for page in pages]
    evidence = tuple(PageEvidence(page.id, page.pdf_origin.page if page.pdf_origin else None,
                                  printed[0], named[1] if named else None, page.capture_at, printed[1])
                     for page, printed, named in raw)
    groups = {}
    pdf = {}
    for page in pages:
        if origin := page.pdf_origin:
            group = groups.setdefault(origin.document_id, len(groups))
            if origin.total > 1:
                pdf[page.id] = (group, origin.page, page.split_origin.index if page.split_origin else 0)
    prefix = {named[0] for _, _, named in raw if named}
    filename = {page.id: named[1] for page, _, named in raw if named} if len(prefix) <= 1 else {}
    by_id = {page.id: page for page in pages}
    printed = {item.id: (groups[by_id[item.id].pdf_origin.document_id], item.printed)
               if len(pdf) == len(first) else item.printed
               for item in evidence if item.printed is not None}
    captured, mixed = capture_values(pages)
    signals = {"pdf": pdf, "printed": printed, "filename": filename, "capture": captured}
    conflicts = []
    if mixed:
        conflicts.append("部分照片缺少时区，无法直接比较全部拍摄时间。")
    if any(item.ambiguous for item in evidence):
        conflicts.append("有页面识别出多个不同的页码。")
    for key, values in signals.items():
        if len(set(values.values())) < len(values):
            conflicts.append(f"{METHODS[key]}有重复，请核对这些页面。")
    if any(page.duplicate for page in pages):
        conflicts.append("工作稿标记了重复图片，请核对是否保留。")
    orders = {key: tuple(sorted(first, key=lambda item: (values[item], first[item])))
              for key, values in signals.items() if len(first) >= 2 and len(values) == len(first)}
    # Duplicate keys keep import order for review and should never beat a unique complete signal.
    recommended = next((key for key in orders if len(set(signals[key].values())) == len(first)), next(iter(orders), None))
    if recommended:
        winner = orders[recommended]
        for key, values in signals.items():
            in_order = [values[item] for item in winner if item in values]
            if key != recommended and any(a > b for a, b in zip(in_order, in_order[1:])):
                conflicts.append(f"{METHODS[key]}与{METHODS[recommended]}给出的顺序不同。")
    elif len(first) > 1:
        conflicts.append("没有一种线索覆盖全部页面，请按可见线索手动调整。")
    return OrderSuggestion(evidence, orders, recommended, tuple(conflicts))


def split_order(order, starts):
    order = tuple(order)
    starts = set(starts)
    if not order or len(set(order)) != len(order) or starts.difference(order):
        raise ValueError("分册设置与所选页面不一致。")
    groups = []
    for key in order:
        if not groups or key in starts:
            groups.append([])
        groups[-1].append(key)
    return tuple(tuple(group) for group in groups)


def apply_suggestion(order, selected, proposed):
    proposed = tuple(proposed)
    if len(proposed) != len(selected) or set(proposed) != selected:
        raise ValueError("排序建议与当前选页不一致。")
    sequence = iter(proposed)
    return tuple(next(sequence) if key in selected else key for key in order)
