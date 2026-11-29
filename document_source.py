"""Source coordinates and versioned provenance shared by document outputs."""

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from hashlib import sha256
import json

from exports import photo_content
from ocr_core import Rect
from ocr_quality import rotated_bounds
from page_structure import page_layout
from study import reviewed_line


def coordinates(bounds):
    return [bounds.left, bounds.top, bounds.right, bounds.bottom]


def ocr_line_id(page, index, line):
    """Keep the existing Agent v1 identity for an OCR row."""
    data = json.dumps((page.id, index, coordinates(page.scan.area), coordinates(line.bounds), line.kind, line.text),
                      ensure_ascii=True, separators=(",", ":"))
    return sha256(data.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class SourcePage:
    page_id: str | None
    name: str
    extent: Rect
    rotation: int

    @classmethod
    def from_sheet(cls, sheet):
        return cls(sheet.source_id, sheet.source_page_name or sheet.source_name,
                   sheet.source_extent or Rect(0, 0, sheet.scan.area.right, sheet.scan.area.bottom),
                   sheet.source_rotation)

    def position(self, bounds):
        original = rotated_bounds(bounds, (self.extent.width, self.extent.height), (-self.rotation) % 360)
        return {"bounds": coordinates(bounds), "input_bounds": coordinates(original)}

    def region_id(self, category, original_bounds, ordinal=0):
        identity = json.dumps([self.page_id or self.name, category, original_bounds, ordinal],
                              ensure_ascii=True, separators=(",", ":"))
        return category + "-" + sha256(identity.encode("ascii")).hexdigest()[:24]


def source_document(sheets, *, sections=None, audit=None, photo_mode=None, suggestions=None):
    """Map working-draft or output order without changing the Agent JSON v1 contract."""
    pages = []
    assets = defaultdict(list)
    for item in (audit or {}).get("assets", ()):
        assets[item["source_order"]].append(item)
    entries = ((section.sheet, section) for section in sections) if sections is not None else (
        (sheet, None) for sheet in sheets)
    for number, (sheet, section) in enumerate(entries, 1):
        pages.append(sheet_source(sheet, number, section, assets[number], photo_mode,
                                  (suggestions or {}).get(sheet.source_id, ())))
    return {"source_map_version": 1, "pages": pages}


def sheet_source(sheet, number, section, assets, photo_mode, suggestions):
    page = SourcePage.from_sheet(sheet)
    area = sheet.scan.area
    occurrences = Counter()

    def region(category, bounds):
        coords = page.position(bounds)
        key = category, tuple(coords["input_bounds"])
        ordinal = occurrences[key]
        occurrences[key] += 1
        return {"block_id": page.region_id(category, coords["input_bounds"], ordinal), **coords}

    def absolute(bounds):
        return bounds.translated(area.left, area.top)

    def line_data(line, bounds, *, category="line"):
        confirmed = reviewed_line(line)
        return {**region(category, bounds), "text": line.text, "kind": line.kind.value,
                "role": line.role, "reading_order": line.review_order, "ocr_confidence": line.confidence,
                "state": "confirmed" if confirmed else "recognized",
                "ocr_text": (line.original_text or None) if confirmed else line.text}

    ordered_lines = page_layout(sheet.scan).reading_order
    records = {id(line): line_data(line, absolute(line.bounds)) for line in ordered_lines}
    objects = {id(block): {**region("object", block.bounds), "state": "confirmed", "role": block.format.value,
                          "text": block.value, "kind": block.kind.value,
                          "in_scope": block.bounds.intersection(area) == block.bounds} for block in sheet.blocks}
    data = {"source_id": page.page_id, "source_name": page.name, "sheet_name": sheet.source_name,
            "source_order": number, "clockwise": page.rotation, **page.position(area),
            "lines": list(records.values()), "objects": list(objects.values()),
            "inactive_confirmations": [line_data(line, line.bounds) for line in sheet.inactive_reviews],
            "suppressed_ocr": [line_data(line, absolute(line.bounds), category="suppressed")
                               for line in sheet.scan.suppressed_lines],
            "suggestions": [{**item, **region("suggestion", Rect(*item["bounds"])), "state": "suggested"}
                            for item in suggestions],
            "assets": [asset_source(page, item) for item in assets]}
    if sheet.pdf_origin is not None:
        data["pdf_origin"] = asdict(sheet.pdf_origin)
    if sheet.preprocessing.enabled:
        crop = sheet.preprocessing.crop
        data["preprocessing"] = {"angle": sheet.preprocessing.angle, "remove_shadow": sheet.preprocessing.shadow,
                                 "crop": page.position(crop) if crop else None}
    if origin := sheet.split_origin:
        data["split_origin"] = {"parent_source_id": origin.parent_id, "parent_input_bounds": coordinates(origin.input_bounds),
                                "parent_display_bounds_at_split": coordinates(origin.area),
                                "parent_display_size_at_split": list(origin.parent_size),
                                "parent_clockwise_at_split": origin.parent_rotation, "part": origin.index + 1}
    if section is not None:
        data["section"] = {"title": section.title, "anchor": section.anchor,
                           **(page.position(absolute(section.title_bounds)) if section.title_bounds else {})}
        raw_ids = [records[id(line)]["block_id"] for line in sheet.scan.lines]
        data["rendered_blocks"] = [
            {**region("layout", absolute(block.bounds)), "role": block.role, "anchor": block.anchor,
             "line_block_ids": list(dict.fromkeys(raw_ids[index] for part in block.inlines
                                                  for index in part.line_indices)),
             "confirmed_object_ids": [objects[id(item)]["block_id"] for item in sheet.blocks
                                      if item.bounds.intersection(absolute(block.bounds)) == item.bounds],
             "asset_ids": [item["asset_id"] for item in data["assets"]
                           if absolute(block.bounds).intersection(Rect(*item["bounds"])) == Rect(*item["bounds"])]}
            for block in section.blocks]
    elif photo_mode is not None:
        lines, _ = photo_content(sheet, photo_mode, ordered_lines)
        data["output_page"] = number
        data["search_line_block_ids"] = [records[id(line)]["block_id"] for line in lines]
        data["search_object_block_ids"] = [objects[id(item)]["block_id"] for item in sheet.blocks
                                           if photo_mode.includes(item.kind) and objects[id(item)]["in_scope"]]
    return data


def asset_source(page, item):
    position = page.position(Rect(*item["bounds"]))
    parts = [page.position(Rect(*bounds))["input_bounds"] for bounds in item["parts"]]
    return {**item, **position, "input_parts": parts,
            "source_asset_id": page.region_id("asset", [item["role"], position["input_bounds"], sorted(parts)])}
