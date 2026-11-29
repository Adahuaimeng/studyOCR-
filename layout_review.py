"""Import local role suggestions for explicit, provenance-bound review."""

from dataclasses import dataclass, replace
from hashlib import sha256
import json
import re

from document_source import coordinates, ocr_line_id
from ocr_core import TextKind
from page_structure import page_layout, text_blocks
from study import image_key, reviewed_line


FORMAT = "studyocr.layout-suggestions"
VERSION = 1
ROLES = ("heading", "paragraph", "caption")
MAX_BYTES = 1_048_576
MAX_ITEMS = 500
HASH = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Suggestion:
    line_id: str
    role: str
    confidence: float | None


@dataclass(frozen=True)
class SuggestionFile:
    page_id: str
    page_token: str
    provider: str
    items: tuple[Suggestion, ...]


@dataclass(frozen=True)
class ReviewItem:
    suggestion: Suggestion
    status: str
    index: int | None
    current_role: str | None


def page_token(page):
    if page.scan is None:
        raise ValueError("请先识别本页")
    mode, size, pixels = image_key(page.image)
    identity = json.dumps((page.id, page.rotation, mode, size, coordinates(page.scan.area), pixels.hex()),
                          ensure_ascii=True, separators=(",", ":"))
    return sha256(identity.encode("ascii")).hexdigest()


def role_by_line(page):
    return {id(line): block.role for block in text_blocks(page_layout(page.scan)) for line in block.lines}


def protected_line(page, line):
    if reviewed_line(line) or line.kind == TextKind.OMIT:
        return True
    area = page.scan.area
    bounds = line.bounds.translated(area.left, area.top)
    return (any(bounds.intersection(block.bounds) for block in page.blocks)
            or any(bounds.intersection(caption) for _, caption in page.figure_captions))


def review_target(page):
    page_key = page_token(page)
    roles = role_by_line(page)
    area = page.scan.area
    return {"format": FORMAT, "schema_version": VERSION, "page_id": page.id, "page_token": page_key,
            "scan_area": coordinates(area), "rotation": page.rotation, "source_size": list(page.image.size),
            "allowed_roles": list(ROLES),
            "lines": [{"line_id": ocr_line_id(page, i, line), "text": line.text,
                       "current_role": roles.get(id(line)), "protected": protected_line(page, line),
                       "bounds": coordinates(line.bounds.translated(area.left, area.top))}
                      for i, line in enumerate(page.scan.lines)]}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("建议 JSON 含有重复字段")
        result[key] = value
    return result


def read_suggestions(path):
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("建议文件超过 1 MiB")
    try:
        doc = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_object)
    except (UnicodeError, RecursionError) as error:
        raise ValueError("建议文件需要使用 UTF-8 JSON") from error
    if (not isinstance(doc, dict) or doc.get("format") != FORMAT or type(doc.get("schema_version")) is not int
            or doc["schema_version"] != VERSION):
        raise ValueError("需要使用版面建议 v1 文件")
    page_id, token, provider = (doc.get(key) for key in ("page_id", "page_token", "provider"))
    if (not isinstance(page_id, str) or not 1 <= len(page_id) <= 160
            or not isinstance(token, str) or not HASH.fullmatch(token)
            or not isinstance(provider, str) or not 1 <= len(provider.strip()) <= 100
            or any(ord(char) < 32 for char in provider)):
        raise ValueError("建议缺少有效的页身份、校验码或来源")
    rows = doc.get("items")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ITEMS:
        raise ValueError("每页需包含 1–500 条建议")
    items, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("建议条目需要是对象")
        line_id, role, confidence = (row.get(key) for key in ("line_id", "role", "confidence"))
        if not isinstance(line_id, str) or not HASH.fullmatch(line_id) or line_id in seen:
            raise ValueError("建议的行 ID 无效或重复")
        if role not in ROLES:
            raise ValueError("建议角色必须为标题、正文或题注")
        if confidence is not None and (type(confidence) not in (int, float) or not 0 <= confidence <= 1):
            raise ValueError("建议置信度必须在 0–1 之间")
        seen.add(line_id)
        items.append(Suggestion(line_id, role, confidence))
    return SuggestionFile(page_id, token, provider.strip(), tuple(items))


def review_suggestions(page, source):
    if page.id != source.page_id or page_token(page) != source.page_token:
        raise ValueError("建议文件与当前页、图像方向或识别范围不匹配")
    ids = {ocr_line_id(page, i, line): i for i, line in enumerate(page.scan.lines)}
    roles = role_by_line(page)
    result = []
    for row in source.items:
        index = ids.get(row.line_id)
        if index is None:
            result.append(ReviewItem(row, "stale", None, None))
            continue
        line = page.scan.lines[index]
        current = roles.get(id(line))
        if protected_line(page, line):
            status = "protected"
        elif current == row.role:
            status = "unchanged"
        else:
            status = "ready"
        result.append(ReviewItem(row, status, index, current))
    return tuple(result)


def lines_for_confirmation(page, source, selected):
    entries = [item for item in review_suggestions(page, source)
               if item.status == "ready" and item.suggestion.line_id in selected]
    result = list(page.scan.lines)
    for item in entries:
        result[item.index] = replace(result[item.index], role=item.suggestion.role)
    return tuple(result), len(entries)
