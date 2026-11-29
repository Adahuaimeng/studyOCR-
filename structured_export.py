"""Portable Markdown and JSON built from the same ordered source blocks."""

from collections import Counter
from dataclasses import asdict, dataclass
import json
from itertools import groupby
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from archive_fields import compact
from archive_structure import FOOTNOTE
from archive_structure_review import reviewed_structure
from document_archive import original_page, selected_archive_pages
from document_source import SourcePage, coordinates
from formula_export import latex_markup
from handout import sections_for
from question_regions import QuestionRole
from structure_ir import FORMAT, VERSION
from study import reviewed_line
from study_notebook import EntryMode
from structured import cell_crop_bounds, cell_fragments, formula_nodes, table_data


TEMPLATES = {"research": "论文阅读", "notes": "笔记整理", "report": "报告归档"}
DEFAULTS = {"research": (True, True, False), "notes": (False, False, False), "report": (True, True, True)}
LIST_START = re.compile(r"^(?:[-•●▪]\s+|\d{1,3}[.)、]\s*|[（(]\d{1,3}[）)])")
ARCHIVE_MATH = re.compile(r"[=＝≠≥≤≈∫∑√]|[A-Za-zα-ω][₀-₉²³⁴]+")


@dataclass(frozen=True)
class ExportTemplate:
    preset: str
    title: str = ""
    page_headings: bool = True
    source_markers: bool = True
    include_running: bool = False

    def __post_init__(self):
        if (not isinstance(self.preset, str) or self.preset not in TEMPLATES or not isinstance(self.title, str)
                or len(self.title) > 160
                or any(ord(char) < 32 for char in self.title)
                or any(type(value) is not bool for value in (self.page_headings, self.source_markers,
                                                             self.include_running))):
            raise ValueError("模板配置无效")


def default_template(preset):
    if preset not in DEFAULTS:
        raise ValueError("未知的导出模板")
    return ExportTemplate(preset, "", *DEFAULTS[preset])


def read_template(path):
    with path.open("rb") as stream:
        raw = stream.read(16 * 1024 + 1)
    if len(raw) > 16 * 1024:
        raise ValueError("模板文件过大")
    try:
        data = json.loads(raw)
        if type(data["version"]) is not int or data.pop("version") != 1:
            raise ValueError("不支持此模板版本")
        template = default_template(data["preset"])
        return ExportTemplate(**{**asdict(template), **data})
    except (TypeError, KeyError, UnicodeError, RecursionError) as error:
        raise ValueError("模板 JSON 格式无效") from error


def asset(root, number, name, image, bounds, position):
    if bounds.left < 0 or bounds.top < 0 or bounds.right > image.width or bounds.bottom > image.height:
        raise ValueError(f"第 {number} 页有超出原图的裁片")
    path = f"assets/p{number:04d}-{name}.png"
    bounds.crop(image).save(root / path)
    return {"path": path, **position}


def math_fields(value):
    latex = latex_markup(value)
    fields = {"latex": latex}
    try:
        tree = formula_nodes(latex)
    except ValueError:
        return fields
    pending = [(tree, 0)]
    while pending:
        nodes, depth = pending.pop()
        if depth > 24:
            return fields
        pending.extend((child, depth + 1) for node in nodes for child in node[1:] if isinstance(child, tuple))
    fields["math_tree"] = tree
    return fields


def fragments(pieces, position):
    return [{"text": piece.text, **(math_fields(piece.latex) if piece.latex else {}),
             **({"state": piece.state, "source_text": piece.source_text} if piece.state != "text" else {}),
             **position(piece.bounds)}
            for piece in pieces]


def table_record(item, crop, index):
    rows, header = table_data(item.value)
    cells = []
    for row, values in enumerate(rows, 1):
        records = []
        for col, value in enumerate(values, 1):
            if box := cell_crop_bounds(value, item.bounds):
                entry = {"text": "", "asset": crop(box, f"b{index}-r{row}c{col}")}
            elif value == "^":
                entry = {"text": "", "merge_up": True}
            else:
                entry = {"text": value, "fragments": [
                    {"text": text, **(math_fields(text) if math else {})}
                    for math, text in cell_fragments(value)]}
            records.append(entry)
        cells.append(records)
    return {"header": header, "rows": cells}


def project_document(root, sheets, mode, auto_figures, source_numbers, template):
    sections = sections_for(sheets, mode, auto_figures)
    if len(sections) != len(sheets):
        raise ValueError("所选范围有缺少可导出内容的页面，请核对识别范围或提取类别")
    for number, section in enumerate(sections, 1):
        sheet = section.sheet
        page = SourcePage.from_sheet(sheet)
        area = sheet.scan.area

        def position(box):
            return page.position(box.translated(area.left, area.top))

        def crop(box, name):
            return asset(root, number, name, sheet.scan.image, box, position(box))

        blocks = []
        lines_by_text = {}
        for line in sheet.scan.lines:
            lines_by_text.setdefault(line.text.strip(), []).append(line)
        if section.titled:
            info = position(section.title_bounds) if section.title_bounds else {"bounds": None, "input_bounds": None}
            blocks.append({"id": f"{number}-heading", "kind": "heading", "level": 1, "text": section.title, **info})
        for index, item in enumerate(section.blocks, 1):
            role = {"paragraph": "body", "picture": "figure", "equation": "formula",
                    "formula": "formula_review"}.get(item.role, item.role)
            if role == "body" and item.bounds.top > sheet.scan.image.height * .60 and FOOTNOTE.match(compact(item.value)):
                role = "footnote"
            info = {"id": f"{number}-{index}", "kind": role, "text": item.value, **position(item.bounds)}
            if item.captions:
                info["captions"] = list(item.captions)
                info["caption_sources"] = []
                for value in item.captions:
                    candidates = lines_by_text.get(value, ())
                    if candidates:
                        line = min(candidates, key=lambda line: (
                            abs(line.bounds.center_y - item.bounds.center_y)
                            + abs(line.bounds.left - item.bounds.left)))
                        info["caption_sources"].append({"text": value, **position(line.bounds)})
            if item.inlines:
                info["fragments"] = fragments(item.inlines, position)
                ids = dict.fromkeys(i for piece in item.inlines for i in piece.line_indices)
                info["evidence"] = [{"text": line.original_text if line.original_text is not None else line.text,
                                     "current_text": line.text, "state": "confirmed" if reviewed_line(line) else "recognized",
                                     **position(line.bounds)}
                                    for i in ids for line in (sheet.scan.lines[i],)]
            info["state"] = ("confirmed" if item.manual_role or item.review_order is not None
                             or role in ("formula", "inline", "table") else
                             "recognized" if role == "body" else "candidate")
            if role == "heading":
                info["level"] = 1
            if role == "table":
                info["table"] = table_record(item, crop, index)
                info["asset"] = crop(item.bounds, f"b{index}-table")
            elif role in ("figure", "formula_review") or item.formula_reviews:
                info["asset"] = crop(item.bounds, f"b{index}")
            blocks.append(info)
        if template.include_running:
            leading, trailing = [], []
            omitted = set(section.omitted_margins)
            for index, line in enumerate(sheet.scan.lines, 1):
                if line.bounds in omitted and mode.includes(line.kind):
                    item = {"id": f"{number}-margin-{index}", "kind": "running", "text": line.text,
                            **position(line.bounds)}
                    (leading if line.bounds.center_y < sheet.scan.image.height / 2 else trailing).append(item)
            blocks = leading + blocks + trailing
        occurrences = Counter()
        for item in blocks:
            key = tuple(item["input_bounds"]) if item["input_bounds"] is not None else (
                "authored", *page.position(area)["input_bounds"])
            item["source_block_id"] = page.region_id("source", key, occurrences[key])
            occurrences[key] += 1
        metadata = {"number": number, "source_page": sheet.pdf_origin.page if sheet.pdf_origin else
                    source_numbers.get(sheet.source_id, number), "source_name": page.name,
                    "source_id": page.page_id, "source_size": [page.extent.width, page.extent.height],
                    "rotation": page.rotation, "blocks": blocks}
        if sheet.pdf_origin:
            metadata["pdf_origin"] = asdict(sheet.pdf_origin)
        if sheet.split_origin:
            metadata["split_origin"] = {"parent_source_id": sheet.split_origin.parent_id,
                                        "parent_input_bounds": coordinates(sheet.split_origin.input_bounds)}
        yield metadata


def archive_document(root, source, data, pages, reviews, template):
    ordered = selected_archive_pages(data, pages)
    analyzed = {page.number: page for page in reviewed_structure(source, data, ordered, reviews)}
    for number, source_page in enumerate(ordered, 1):
        page = analyzed[source_page]
        blocks = []
        image = None
        for index, item in enumerate(page.blocks, 1):
            if item.kind == "running" and not template.include_running:
                continue
            bounds = coordinates(item.bounds)
            kind = item.kind
            if kind == "body":
                if LIST_START.match(item.text) and not ARCHIVE_MATH.search(item.text):
                    kind = "list_item"
                elif (len(item.text) <= 120 and ARCHIVE_MATH.search(item.text)
                      and not re.search(r"[\u3400-\u9fff]", item.text)):
                    kind = "formula_review"
            record = {"id": item.id, "kind": kind, "text": item.text,
                      "bounds": bounds, "input_bounds": bounds, "column": item.column, "source_block_id": item.id,
                      "state": "recognized" if kind in ("body", "running", "list_item") else "candidate"}
            for key in ("level", "target", "continued_from", "label"):
                if value := getattr(item, key):
                    record[key] = value
            if item.continued_from:
                record["continued_from_page"] = page.number - 1
            if kind in ("figure", "table", "formula_review"):
                if image is None:
                    image = original_page(source, page.number)
                record["asset"] = asset(root, number, f"b{index}", image, item.bounds,
                                        {"bounds": bounds, "input_bounds": bounds})
            blocks.append(record)
        yield {"number": number, "source_page": page.number, "source_name": data["original"]["name"],
               "source_size": list(page.size), "rotation": 0, "blocks": blocks, "text_source": page.text_source,
               "reviewed": page.number in reviews}


def notebook_document(root, draft):
    pages = {page.id: (index, page) for index, page in enumerate(draft.pages, 1)}
    number = 0
    for entry in draft.notebook_entries:
        for group, (key, parts) in enumerate(groupby(entry.sources, key=lambda part: part.page_id)):
            number += 1
            source_number, source = pages[key]
            source_page = source.pdf_origin.page if source.pdf_origin else source_number
            page = SourcePage(source.id, source.name, source.bounds, source.rotation)
            blocks = []
            occurrences = Counter()
            if group == 0:
                blocks.append({"id": f"n{number}-heading", "kind": "heading", "level": 1, "text": entry.title,
                               "bounds": None, "input_bounds": None})
                if entry.transcript:
                    blocks.append({"id": f"n{number}-transcript", "kind": "body", "text": entry.transcript,
                                   "bounds": None, "input_bounds": None})
            for index, part in enumerate(parts, 1):
                box = part.display_bounds(source)
                position = page.position(box)
                item = {"id": f"n{number}-r{index}", "kind": "reference", "text": "", "role": part.role.value,
                        "source_page": source_page, "source_block_id": page.region_id(
                            "source", [entry.id, part.role.value, position["input_bounds"]],
                            occurrences[(part.role, part.bounds)]), **position}
                occurrences[(part.role, part.bounds)] += 1
                if entry.mode == EntryMode.IMAGE or (entry.mode == EntryMode.TRANSCRIPT and part.role == QuestionRole.FIGURE):
                    item["kind"] = "figure"
                    item["asset"] = asset(root, number, f"n{index}", source.image, box, position)
                blocks.append(item)
            for item in blocks:
                item["state"] = "confirmed"
                if "source_block_id" not in item:
                    item["source_block_id"] = page.region_id("source", [entry.id, item["kind"]])
            yield {"number": number, "source_page": source_page,
                   "source_name": source.name, "source_id": source.id, "source_size": list(source.image.size),
                   "rotation": source.rotation, "blocks": blocks,
                   "notebook": {"id": entry.id, "kind": entry.kind.name.lower(), "mode": entry.mode.name.lower(),
                                "subject": entry.subject, "chapter": entry.chapter, "topics": list(entry.topics)}}


def escape(text):
    return re.sub(r"([\\\x60*_{}\[\]<>~$!#|&])", r"\\\1", text).replace("\r", "")


def math_text(value, display=False):
    delimiter = "$$" if display else "$"
    return f"{delimiter}{value}{delimiter}"


def inline_text(record, *, table_cell=False):
    if parts := record.get("fragments"):
        display = []
        for part in parts:
            latex = part.get("latex")
            if latex:
                display.append(math_text(latex.replace("|", r"\vert ") if table_cell else latex))
            else:
                display.append(escape(part["text"]))
        return "".join(display)
    return escape(record.get("text", ""))


def image_ref(record, label):
    return f"![{label}]({record['path']})"


def table_text(table):
    rows = [[image_ref(cell["asset"], "单元格原图") if "asset" in cell else inline_text(cell, table_cell=True) for cell in row]
            for row in table["rows"]]
    if not table["header"]:
        rows.insert(0, [""] * len(rows[0]))
    rows.insert(1, ["---"] * len(rows[0]))
    return "\n".join("| " + " | ".join(value.replace("\n", "<br>") for value in row) + " |" for row in rows)


def rendered(block):
    kind = block["kind"]
    value = inline_text(block)
    picture = image_ref(block["asset"], {"figure": "原图", "table": "原表", "formula_review": "公式原图"}.get(
        kind, "原图裁片")) if "asset" in block else ""
    if kind == "heading":
        return "#" * min(6, block.get("level", 1) + 1) + " " + value
    if kind == "formula" and block.get("fragments") and block["fragments"][0].get("latex"):
        return math_text(block["fragments"][0]["latex"], display=True)
    if kind == "formula_review":
        return picture or value
    if kind == "list_item":
        value = escape(block["text"])
        value = re.sub(r"^(\d+)([.)])", r"\1\\\2", value)
        return "- " + value.lstrip("-•●▪ ")
    if kind == "footnote":
        return "> **脚注** " + value.replace("\n", "\n> ")
    if kind == "reference":
        box = ", ".join(map(str, block["input_bounds"]))
        return f"> 来源位置 · 原页 {block['source_page']} · 像素 [{box}]"
    captions = "\n".join(escape(caption) for caption in block.get("captions", ()))
    if "table" in block:
        original = f"[原表裁片]({block['asset']['path']})"
        return "\n\n".join(part for part in (table_text(block["table"]), original, captions) if part)
    return "\n\n".join(part for part in (value, picture, captions) if part)


def block_runs(blocks):
    group = []
    for item in blocks:
        if group:
            previous = group[-1]
            join = (item["kind"] == previous["kind"] == "body" and "column" in item
                    and item["column"] == previous.get("column")
                    and 0 < item["bounds"][1] - previous["bounds"][1]
                    and item["bounds"][1] - previous["bounds"][3] < (previous["bounds"][3] - previous["bounds"][1]) * .8
                    and abs(item["bounds"][0] - previous["bounds"][0]) < 28)
            if not join:
                yield group
                group = []
        group.append(item)
    if group:
        yield group


def markdown(data, template):
    lines = [f"# {escape(data['title'])}"]
    for page in data["pages"]:
        if template.page_headings:
            lines.append(f"## 第 {page['source_page']} 页")
        for group in block_runs(page["blocks"]):
            if content := "\n".join(filter(None, (rendered(item) for item in group))):
                if template.source_markers and group[0]["input_bounds"] and group[0]["kind"] != "reference":
                    boxes = [item["input_bounds"] for item in group]
                    box = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                           max(b[2] for b in boxes), max(b[3] for b in boxes))
                    bounds = ", ".join(map(str, box))
                    content += f"\n\n> 原页 {page['source_page']} · 像素 [{bounds}]"
                lines.append(content)
    return "\n\n".join(lines) + "\n"


def save_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def publish_bundle(target, template, title, source, page_builder):
    target = Path(target)
    if target.exists() or target.is_symlink():
        raise FileExistsError("导出目录已存在，请使用新目录名")
    with TemporaryDirectory(dir=target.parent, prefix=".studyocr-export-") as temporary:
        pending = Path(temporary) / "bundle"
        pending.mkdir()
        (pending / "assets").mkdir()
        pages = list(page_builder(pending))
        if not pages or not any(page["blocks"] for page in pages):
            raise ValueError("所选范围没有可导出的结构内容")
        data = {"format": FORMAT, "schema_version": VERSION, "title": template.title.strip() or title,
                "source": source, "template": template.preset, "pages": pages}
        (pending / "document.md").write_text(markdown(data, template), encoding="utf-8", newline="\n")
        save_json(pending / "document.json", data)
        save_json(pending / "template.json", {"version": 1, **asdict(template)})
        if os.name == "nt":
            pending.rename(target)
        else:
            target.mkdir()
            try:
                pending.rename(target)
            except OSError:
                target.rmdir()
                raise
    return {"directory": str(target.resolve()), "markdown": "document.md", "structured": "document.json",
            "template": "template.json", "pages": len(pages),
            "assets": sum(1 for _ in (target / "assets").iterdir())}


def export_project_bundle(target, template, draft, *, scope, mode, auto_figures, name):
    if scope == "notebook":
        return publish_bundle(target, template, Path(name).stem, {"type": "project", "name": name, "scope": scope},
                              lambda root: notebook_document(root, draft))
    sheets = draft.document_sheets(scope)
    source_numbers = {page.id: index for index, page in enumerate(draft.pages, 1)}
    return publish_bundle(target, template, Path(name).stem, {"type": "project", "name": name, "scope": scope},
                          lambda root: project_document(root, sheets, mode, auto_figures, source_numbers, template))


def export_archive_bundle(target, template, source, data, pages, reviews):
    name = data["original"]["name"]
    return publish_bundle(target, template, Path(name).stem,
                          {"type": "archive", "name": name, "original_sha256": data["original"]["sha256"]},
                          lambda root: archive_document(root, source, data, pages, reviews, template))
