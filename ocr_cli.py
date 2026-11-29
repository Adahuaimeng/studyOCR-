"""Command-line OCR and document handoff for local AI agents."""

from app_version import VERSION
from argparse import ArgumentParser
from contextlib import redirect_stdout
from dataclasses import asdict, replace
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from PIL import Image
from batch_volumes import DEFAULT_VOLUME_PAGES, DEFAULT_VOLUME_PIXELS, publish_batch_volumes
from batch_jobs import pending_indices, probe_folder
from archive_fields import FIELD_LABELS, detect_clauses, detect_fields, load_reviews, review_path
from archive_redaction import create_sharing_copy, read_redaction_plan
from archive_structure_review import load_structure_reviews, reviewed_structure, structure_review_path
from archive_table_export import export_tables
from archive_tables import extract_tables

from document_archive import build_archive, combine_archive_pdf, read_archive, restore_member, search_archive
from document_preview import DocumentExport
from document_source import SourcePage, coordinates as rectangle, ocr_line_id as line_id, source_document
from handout import HandoutOptions, sections_for
from export_audit import document_assets
from exports import image_regions, local_blocks, page_layout, sheet_caption_links
from file_publish import publish_files
from folder_batch import create_job, job_project, job_status, run_job, update_job
from formula_export import confirmed_formulas, latex_source
from illustrations import illustration_role, pixel_area
from layout_review import read_suggestions, review_suggestions, review_target
from ocr_core import LocalOcr, Rect, TextKind, open_image
from ocr_quality import ROTATIONS, quality_result, recognize_page
from page_order import order_suggestion
from page_structure import text_blocks
from question_regions import question_data
from study_notebook import notebook_entry_data
from reconstruction import reconstruction_queue, validate_confirmation
from study import (BlockFormat, Extraction, MAX_PAGES, MAX_PIXELS, StructuredBlock, StudyDraft,
                   StudyPage, apply_scan, read_draft, rotate_page, set_reviewed_lines, source_path_key, write_draft)
from structured_export import TEMPLATES, default_template, export_archive_bundle, export_project_bundle, read_template
from structure_ir import validate_ir


SCHEMA_VERSION = 1
EXTRACTIONS = {"all": Extraction.ALL, "printed": Extraction.PRINTED, "handwritten": Extraction.HANDWRITTEN}
MAX_EDITS_FILE = 8 * 1024 * 1024
MAX_EDIT_TEXT = 8000


def json_text(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n"


def category_counts(lines, mode=Extraction.ALL):
    totals = {kind.value: 0 for kind in TextKind}
    for line in lines:
        totals[line.kind.value] += 1
    included = {kind.value: totals[kind.value] if mode.includes(kind) else 0 for kind in TextKind}
    return {
        "total": totals,
        "included": included,
        "excluded": {key: totals[key] - included[key] for key in totals},
    }


def page_result(page, *, auto_figures):
    scan = page.scan
    source_page = SourcePage(page.id, page.name, page.bounds, page.rotation)
    input_size = page.image.size[::-1] if page.rotation in (90, 270) else page.image.size

    def input_coordinates(bounds):
        return source_page.position(bounds)["input_bounds"]

    data = {
        "page_id": page.id,
        "name": page.name,
        "width": page.image.width,
        "height": page.image.height,
        "scan_area": rectangle(scan.area) if scan else None,
        "ocr_seconds": scan.seconds if scan else None,
        "quality": page.quality,
        "orientation": {"clockwise": page.rotation, "input_size": list(input_size)},
        "input_scan_area": input_coordinates(scan.area) if scan else None,
        "lines": [],
        "figure_regions": [rectangle(region) for region in page.regions],
        "figure_assets": [
            {"bounds": rectangle(region), "role": "figure", "source": "manual", "caption_line_ids": []}
            for region in page.regions
        ],
        "layout": None,
        "blocks": [],
        "structure_review": [],
        "text_counts": category_counts(()),
        "objects": [
            {"bounds": rectangle(block.bounds), "kind": block.kind, "format": block.format, "value": block.value}
            for block in page.blocks
        ],
    }
    if scan:
        def source_coordinates(bounds):
            return rectangle(bounds.translated(scan.area.left, scan.area.top))

        ids = {id(line): line_id(page, index, line) for index, line in enumerate(scan.lines)}
        layout = page_layout(scan)
        paragraphs = text_blocks(layout)
        data["layout"] = {
            "gutter_x": layout.gutter + scan.area.left if layout.gutter is not None else None,
            "bands": [{"columns": len(band.columns)} for band in layout.bands],
        }
        data["blocks"] = [
            {"role": block.role, "bounds": source_coordinates(block.bounds),
             "band": block.band, "column": block.column,
             "line_ids": [ids[id(line)] for line in block.lines]}
            for block in paragraphs
        ]
        data["text_counts"] = category_counts(scan.lines)
        data["lines"] = [{
            "line_id": ids[id(line)], "text": line.text, "kind": line.kind,
            "confidence": line.confidence, "bounds": source_coordinates(line.bounds),
            "input_bounds": input_coordinates(line.bounds.translated(scan.area.left, scan.area.top)),
        } for line in layout.reading_order]
        sheet = page.export_sheet()
        blocks = local_blocks(sheet, Extraction.ALL)
        regions = image_regions(sheet, blocks, auto_figures=auto_figures)
        data["structure_review"] = [
            {"bounds": source_coordinates(item.bounds), "format": item.format.value,
             "kind": item.kind.value, "value": item.value, "reason": item.reason, "method": item.method}
            for item in reconstruction_queue(sheet, regions, blocks)
        ]
        manual_count = len(image_regions(sheet, blocks, auto_figures=False))
        links = sheet_caption_links(sheet, regions, blocks, paragraphs)
        data["figure_regions"] = [source_coordinates(bounds) for bounds in regions]
        data["figure_assets"] = [
            {"bounds": source_coordinates(bounds), "role": illustration_role(scan, bounds),
             "source": "manual" if index < manual_count else "automatic",
             "caption_line_ids": [ids[id(line)] for line in links.get(index, ())]}
            for index, bounds in enumerate(regions)
        ]
        for item, block in zip(data["objects"], page.blocks):
            local = block.bounds.relative_to(scan.area)
            item["line_ids"] = [ids[id(line)] for line in scan.lines
                                if pixel_area(local.intersection(line.bounds)) >= pixel_area(line.bounds) * 0.8]
            block_index = next((i for i, candidate in enumerate(blocks) if candidate.bounds == local), None)
            item["caption_line_ids"] = ([ids[id(line)] for line in links.get(len(regions) + block_index, ())]
                                        if block_index is not None else [])
    return data


def result_for(draft, command, project, *, auto_figures):
    return {
        "schema_version": SCHEMA_VERSION,
        "command": command,
        "project": str(project) if project else None,
        "pages": [page_result(page, auto_figures=auto_figures) for page in draft.pages],
        "collection_count": len(draft.selections),
        "warnings": [{"page": number, "page_id": page.id, **page.quality}
                     for number, page in enumerate(draft.pages, 1)
                     if page.quality and page.quality["status"] not in ("ok", "blank")],
    }


def output_destinations(requested, inputs):
    resolved = {}
    sources = {path.resolve() for path in inputs}
    for key, (path, suffix) in requested.items():
        if path is None:
            continue
        path = path.resolve()
        if path.suffix.lower() != suffix:
            raise ValueError(f"输出文件需要使用 {suffix} 扩展名：{path}")
        if path in sources or path in resolved.values():
            raise ValueError(f"输入和输出必须使用不同的文件名：{path}")
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"输出文件已存在，请选择新文件名：{path}")
        if not path.parent.is_dir():
            raise FileNotFoundError(f"输出目录不存在：{path.parent}")
        resolved[key] = path
    return resolved


def publish_result(result, destinations, draft=None):
    written = []
    if "project" in destinations:
        written.append((destinations["project"], lambda path: write_draft(draft, path)))
    if "json" in destinations:
        written.append((destinations["json"], lambda path: path.write_text(json_text(result), encoding="utf-8")))
    publish_files(written)
    return result


def recognize(args):
    paths = args.images
    if len(paths) > MAX_PAGES:
        raise ValueError(f"一次最多识别 {MAX_PAGES} 张图片。")
    if args.region and len(paths) != 1:
        raise ValueError("--region 需要与一张图片一同使用。")
    targets = output_destinations({"project": (args.project, ".ocrproj"), "json": (args.json, ".json")}, paths)
    engine = LocalOcr()
    draft = StudyDraft()
    pixels = 0
    for number, path in enumerate(paths, 1):
        if args.progress:
            print(f"OCR {number}/{len(paths)} · {path.name}", file=sys.stderr)
        image = open_image(path, max_pixels=MAX_PIXELS - pixels)
        pixels += image.width * image.height
        page = StudyPage(path.name, image, input_path_key=source_path_key(path))
        area = Rect(*args.region) if args.region else None
        if area and area.intersection(page.bounds) != area:
            raise ValueError("选区必须是转正后图片内宽高均大于零的矩形。")
        draft.pages.append(page)
        apply_recognition(engine, draft, page, args, area)
    data = result_for(draft, "recognize", targets.get("project"), auto_figures=not args.no_figures)
    return publish_result(data, targets, draft)


def apply_recognition(engine, draft, page, args, area=None):
    result = recognize_page(engine, page.image, area, rotation=args.rotation,
                            mixed=args.mode == "mixed", handwriting=args.mode == "handwriting",
                            preprocessing=page.preprocessing)
    rotate_page(draft, page, result.rotation, result.image)
    scan = result.scan
    if args.assume_printed:
        scan = replace(scan, lines=tuple(replace(line, kind=TextKind.PRINTED) for line in scan.lines))
    apply_scan(page, scan)
    page.quality = result.quality


def read_project(path):
    if path.suffix.lower() != ".ocrproj":
        raise ValueError("请输入 .ocrproj 工作稿。")
    return read_draft(path)


def inspect(args):
    targets = output_destinations({"json": (args.json, ".json")}, (args.project,))
    draft = read_project(args.project)
    data = result_for(draft, "inspect", args.project.resolve(), auto_figures=not args.no_figures)
    if args.document_flow:
        pages = {page.id: page for page in draft.document_pages() if page.scan is not None}
        sections = sections_for([page.export_sheet() for page in pages.values()], Extraction.ALL, not args.no_figures)
        data["document_flow"] = [flow_section(section, pages[section.sheet.source_id]) for section in sections]
    if args.source_map:
        sheets = tuple(page.export_sheet() or page.photo_sheet() for page in draft.pages)
        suggestions = {page["page_id"]: page["structure_review"] for page in data["pages"]}
        sources = source_document(sheets, suggestions=suggestions)
        sources["selection_pages"] = source_document(draft.selection_sheets())["pages"]
        sources["export_order"] = list(draft.export_order)
        sources["active_document_order"] = [page.id for page in draft.document_pages()]
        data["source_map"] = sources
    if args.questions:
        data["questions"] = [question_data(question) for question in draft.questions]
    if args.notebook:
        data["notebook"] = [notebook_entry_data(entry) for entry in draft.notebook_entries]
    return publish_result(data, targets)


def flow_section(section, page):
    scan = section.sheet.scan
    ids = [line_id(page, i, line) for i, line in enumerate(scan.lines)]

    def source(bounds):
        return rectangle(bounds.translated(scan.area.left, scan.area.top))

    return {
        "page_id": page.id,
        "title": section.title,
        "anchor": section.anchor,
        "blocks": [{
            "role": block.role, "bounds": source(block.bounds), "value": block.value,
            "inlines": [{
                "state": part.state, "text": part.text, "latex": part.latex, "bounds": source(part.bounds),
                "source_text": part.source_text, "ocr_confidence": part.ocr_confidence,
                "line_ids": [ids[i] for i in part.line_indices],
            } for part in block.inlines],
        } for block in section.blocks],
    }


def retry(args):
    targets = output_destinations({"project": (args.output, ".ocrproj"), "json": (args.json, ".json")},
                                  (args.project,))
    draft = read_project(args.project)
    if args.unfinished:
        indices = pending_indices(draft)
    else:
        if not 1 <= args.page <= len(draft.pages):
            raise ValueError("--page 超出工作稿的页码范围。")
        indices = [args.page - 1]
    engine = LocalOcr()
    failed = []
    for number, index in enumerate(indices, 1):
        page = draft.pages[index]
        if args.progress:
            print(f"OCR {number}/{len(indices)} · {page.name}", file=sys.stderr)
        try:
            apply_recognition(engine, draft, page, args)
        except Exception as error:
            if not args.unfinished:
                raise
            page.quality = quality_result("error")
            failed.append({"page": index + 1, "error": str(error)})
    data = result_for(draft, "retry", targets["project"], auto_figures=not args.no_figures)
    if args.unfinished:
        data["retry_summary"] = {"attempted": len(indices), "failed": failed}
    return publish_result(data, targets, draft)


def valid_line_text(text):
    return isinstance(text, str) and 0 < len(text) <= MAX_EDIT_TEXT and bool(text.strip()) and all(
        character in "\t\n\r" or 0x20 <= ord(character) <= 0xD7FF or 0xE000 <= ord(character) <= 0xFFFD
        or 0x10000 <= ord(character) <= 0x10FFFF for character in text
    )


def change_lines(draft, edits_path):
    with edits_path.open("rb") as source:
        raw = source.read(MAX_EDITS_FILE + 1)
    if len(raw) > MAX_EDITS_FILE:
        raise ValueError("校对 JSON 过大。")
    data = json.loads(raw)
    if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
            or data["schema_version"] != SCHEMA_VERSION or not isinstance(data.get("edits"), list)):
        raise ValueError("校对 JSON 需要 schema_version 为 1，并包含 edits 列表。")
    pending = {}
    for entry in data["edits"]:
        if (not isinstance(entry, dict) or not isinstance(entry.get("line_id"), str)
                or not entry.keys() <= {"line_id", "text", "kind"} or len(entry) < 2):
            raise ValueError("每条校对需要 line_id，以及 text 或 kind。")
        key = entry["line_id"]
        if key in pending:
            raise ValueError("校对 JSON 包含重复的 line_id。")
        if "text" in entry and not valid_line_text(entry["text"]):
            raise ValueError(f"校对文字需为 1 到 {MAX_EDIT_TEXT} 个字符的非空正文。")
        changes = {name: entry[name] for name in ("text", "kind") if name in entry}
        if "kind" in changes:
            changes["kind"] = TextKind(changes["kind"])
        pending[key] = changes
    updates = []
    count = 0
    for page in draft.pages:
        if not page.scan:
            continue
        original = page.scan.lines
        lines = list(original)
        for index, line in enumerate(original):
            changes = pending.pop(line_id(page, index, line), None)
            if changes:
                lines[index] = replace(line, **changes)
                count += lines[index] != line
        updates.append((page, tuple(lines)))
    if pending:
        raise ValueError("有 line_id 不在当前工作稿中或已过期，请重新获取识别结果后校对。")
    for page, lines in updates:
        if lines != page.scan.lines:
            set_reviewed_lines(page, lines)
    return count


def edit(args):
    targets = output_destinations({"project": (args.output, ".ocrproj"), "json": (args.json, ".json")},
                                  (args.project, args.edits))
    draft = read_project(args.project)
    count = change_lines(draft, args.edits)
    data = result_for(draft, "edit", targets["project"], auto_figures=not args.no_figures)
    data["changed_lines"] = count
    return publish_result(data, targets, draft)


def confirm_objects(args):
    targets = output_destinations({"project": (args.output, ".ocrproj"), "json": (args.json, ".json")},
                                  (args.project, args.objects))
    draft = read_project(args.project)
    with args.objects.open("rb") as source:
        raw = source.read(MAX_EDITS_FILE + 1)
    if len(raw) > MAX_EDITS_FILE:
        raise ValueError("校对 JSON 过大。")
    payload = json.loads(raw)
    if (not isinstance(payload, dict) or type(payload.get("schema_version")) is not int
            or payload["schema_version"] != SCHEMA_VERSION or not isinstance(payload.get("objects"), list)):
        raise ValueError("确认 JSON 需要 schema_version 为 1，并包含 objects 列表。")
    pages = {page.id: page for page in draft.pages}
    pending = []
    known = {(page.id, block.bounds) for page in draft.pages for block in page.blocks}
    for item in payload["objects"]:
        if not isinstance(item, dict) or set(item) != {"page_id", "bounds", "format", "kind", "value"}:
            raise ValueError("每个对象需要 page_id、bounds、format、kind 和 value。")
        page_id, bounds = item["page_id"], item["bounds"]
        page = pages.get(page_id) if isinstance(page_id, str) else None
        if (not page or not page.scan or not isinstance(bounds, list) or len(bounds) != 4
                or any(type(coord) is not int for coord in bounds) or not valid_line_text(item["value"])):
            raise ValueError("对象需要已识别页面、四个整数坐标和可用正文。")
        area = Rect(*bounds)
        if area.intersection(page.scan.area) != area or (page.id, area) in known:
            raise ValueError("对象区域越界，或工作稿中已有相同位置的对象。")
        if not isinstance(item["kind"], str) or not isinstance(item["format"], str):
            raise ValueError("kind 和 format 必须为字符串。")
        block = StructuredBlock(area, TextKind(item["kind"]), BlockFormat(item["format"]), item["value"])
        validate_confirmation(block)
        known.add((page.id, area))
        pending.append((page, block))
    for page, block in pending:
        page.blocks += (block,)
    data = result_for(draft, "confirm-objects", targets["project"], auto_figures=not args.no_figures)
    data["confirmed_objects"] = len(pending)
    return publish_result(data, targets, draft)


def export(args):
    targets = output_destinations({"docx": (args.docx, ".docx"), "pdf": (args.pdf, ".pdf")}, (args.project,))
    if not targets:
        raise ValueError("至少提供 --docx 或 --pdf 中的一项。")
    draft = read_project(args.project)
    if args.layout != "handout" and (args.cover or args.contents or args.title):
        raise ValueError("--cover、--contents 和 --title 需要 --layout handout。")
    if args.pdf_style == "photo" and args.pdf_engine == "word":
        raise ValueError("照片 PDF 使用内置导出。")
    if args.pdf_dpi is not None and (args.pdf_style != "photo" or not args.pdf
                                     or not 72 <= args.pdf_dpi <= 600):
        raise ValueError("--pdf-dpi 需要照片 PDF，且范围为 72–600。")
    title = args.title or "学习讲义"
    options = HandoutOptions(title, args.cover, args.contents) if args.layout == "handout" else None
    written, counts, checks, audits, source_maps = [], {}, {}, {}, {}
    extraction = EXTRACTIONS[args.text_kind]
    for key, target in targets.items():
        custom_photo = args.scope == "custom" and key == "pdf" and args.pdf_style == "photo"
        sheets = draft.document_sheets(args.scope, full_photo=custom_photo)
        spec = DocumentExport(target.name.lower(), sheets, extraction,
                              args.pdf_style == "photo", not args.no_figures,
                              options, args.pdf_engine, args.pdf_dpi).with_content()
        if not spec.sheets:
            raise ValueError(f"当前范围没有可导出的 {key.upper()} 内容。")
        if args.scope == "custom" and len(spec.sheets) != len(sheets):
            included = {sheet.source_id for sheet in spec.sheets}
            omitted = "、".join(sheet.source_name for sheet in sheets if sheet.source_id not in included)
            raise ValueError(f"自选页面中没有符合当前提取类别的内容：{omitted}")

        def write(path, key=key, spec=spec):
            def capture(source):
                source_maps[key] = source

            report = spec.write(path, capture_sources=capture if args.source_map else None)
            if report is not None:
                checks[key] = report.data()
            if args.asset_audit:
                audits[key] = (report.asset_audit if report and report.asset_audit is not None
                               else document_assets(spec))

        written.append((target, write))
        counts[key] = len(spec.sheets)
    publish_files(written)
    data = {
        "schema_version": SCHEMA_VERSION, "command": "export", "project": str(args.project.resolve()),
        "files": {key: str(path) for key, path in targets.items()},
        "sheets": counts,
        "layout_checks": checks,
        "text_counts": category_counts((line for sheet in sheets for line in sheet.scan.lines), extraction),
    }
    if args.asset_audit:
        data["asset_audit"] = audits
    if args.source_map:
        data["source_maps"] = source_maps
    return data


def figures(args):
    draft = read_project(args.project)
    data = result_for(draft, "figures", args.project.resolve(), auto_figures=not args.no_figures)
    if not args.output_dir.is_dir():
        raise FileNotFoundError(f"输出目录不存在：{args.output_dir}")
    written = []
    for number, (page, metadata) in enumerate(zip(draft.pages, data["pages"]), 1):
        for index, asset in enumerate(metadata["figure_assets"], 1):
            path = args.output_dir / f"page-{number:03d}-figure-{index:03d}.png"
            target = output_destinations({"figure": (path, ".png")}, (args.project,))["figure"]
            crop = Rect(*asset["bounds"])
            written.append((target, lambda dest, image=page.image, bounds=crop:
                            bounds.crop(image).save(dest, format="PNG")))
            asset["file"] = str(target)
    publish_files(written)
    data["asset_count"] = len(written)
    return data


def formulas(args):
    targets = output_destinations({"latex": (args.latex, ".tex"), "json": (args.json, ".json")}, (args.project,))
    draft = read_project(args.project)
    entries = confirmed_formulas(draft.document_sheets(args.scope), EXTRACTIONS[args.text_kind])
    content = latex_source(entries)
    result = {"schema_version": SCHEMA_VERSION, "command": "formulas", "formula_count": len(entries),
              "files": {key: str(path) for key, path in targets.items()}}
    records = [(targets["latex"], lambda path: path.write_text(content, encoding="utf-8"))]
    if "json" in targets:
        records.append((targets["json"], lambda path: path.write_text(json_text(result), encoding="utf-8")))
    publish_files(records)
    return result


def bundle_template(args, default):
    return read_template(args.template) if args.template else default_template(args.preset or default)


def validate_ir_command(args):
    return {"schema_version": SCHEMA_VERSION, "command": "validate-ir",
            **validate_ir(args.document, check_assets=not args.json_only)}


def layout_review_command(args):
    draft = read_project(args.project)
    if not 1 <= args.page <= len(draft.pages):
        raise ValueError("版面建议页码超出工作稿范围")
    page = draft.pages[args.page - 1]
    target = review_target(page)
    if args.suggestions:
        source = read_suggestions(args.suggestions)
        entries = review_suggestions(page, source)
        target["review"] = {"provider": source.provider, "items": [
            {**asdict(row.suggestion), "status": row.status, "current_role": row.current_role} for row in entries
        ]}
    return {"schema_version": SCHEMA_VERSION, "command": "layout-review", "target": target}


def batch_command(args):
    action = args.batch_action
    if action == "preflight":
        entries = probe_folder(args.folder, recursive=args.recursive)
        data = {"items": [{"relative": item.relative,
                           "status": "failed" if item.error else "duplicate" if item.duplicate_of else "ready",
                           "size": item.key[1] if item.key else None,
                           "duplicate_of": item.duplicate_of or None, "message": item.error}
                          for item in entries]}
    elif action == "init":
        output = output_destinations({"job": (args.job, ".ocrbatch")}, (args.folder,))["job"]
        data = create_job(args.folder, output, recursive=args.recursive, keep_duplicates=args.keep_duplicates,
                          mode=args.mode, rotation=args.rotation)
    elif action == "run":
        progress = (lambda relative: print(f"OCR · {relative}", file=sys.stderr)) if args.progress else None
        data = run_job(args.job, LocalOcr(), failed_only=args.failed_only, item_ids=args.item, progress=progress)
    elif action == "update":
        data = update_job(args.job)
    elif action == "project":
        inputs = (args.job, args.base) if args.base else (args.job,)
        target = output_destinations({"project": (args.output, ".ocrproj")}, inputs)["project"]
        data = job_project(args.job, target, base=args.base)
    elif action == "volumes":
        data = publish_batch_volumes(args.job, args.output, file_format=args.format, pdf_style=args.pdf_style,
                                     page_limit=args.pages_per_volume, pixel_target=args.pixels_per_volume)
    else:
        data = job_status(args.job)
    return {"schema_version": SCHEMA_VERSION, "command": "batch", "action": action, **data}


def project_bundle_command(args):
    draft = read_project(args.project)
    result = export_project_bundle(args.output, bundle_template(args, "notes"), draft, scope=args.scope,
                                   mode=EXTRACTIONS[args.text_kind], auto_figures=not args.no_figures,
                                   name=args.project.name)
    return {"schema_version": SCHEMA_VERSION, "command": "bundle", **result}


def add_bundle_options(parser):
    config = parser.add_mutually_exclusive_group()
    config.add_argument("--preset", choices=TEMPLATES)
    config.add_argument("--template", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="新的导出目录")


def page_order_command(args):
    draft = read_project(args.project)
    pages = draft.document_pages()
    report = order_suggestion(pages)
    return {"schema_version": SCHEMA_VERSION, "command": "page-order",
            "pages": [{**asdict(item), "number": index, "name": page.name} for index, (item, page)
                      in enumerate(zip(report.evidence, pages), 1)],
            "orders": report.orders, "recommended": report.recommended, "conflicts": report.conflicts,
            "current_custom_order": tuple(page_id for page_id in draft.export_order
                                          if any(page.id == page_id for page in pages))}


def archive_table_command(args, result):
    data = read_archive(args.archive)
    pages = tuple(dict.fromkeys(args.page or (1,)))
    if any(not 1 <= page <= len(data["pages"]) for page in pages):
        raise ValueError("表格页码超出归档范围")
    if args.table is not None and (len(pages) != 1 or args.table < 1):
        raise ValueError("--table 需要一页及从 1 起算的表序号")
    destinations = output_destinations({"xlsx": (args.xlsx, ".xlsx"), "csv": (args.csv, ".csv")},
                                       (args.archive,))
    with TemporaryDirectory(prefix="studyocr-tables-") as directory:
        source = Path(directory) / ("original" + Path(data["original"]["name"]).suffix)
        restore_member(args.archive, source, original=True)
        tables = extract_tables(source, pages, force_ocr=args.ocr, rotation=args.rotation)
    if args.table is not None:
        tables = tuple(table for table in tables if table.number == args.table)
        if not tables:
            raise ValueError("所选页没有该表序号")
    if destinations:
        export_tables(tables, xlsx=destinations.get("xlsx"), csv_path=destinations.get("csv"))
    result["tables"] = [
        {**asdict(table), "bounds": rectangle(table.bounds), "cells": [
            {**asdict(cell), "row": cell.row + 1, "column": cell.column + 1, "bounds": rectangle(cell.bounds)}
            for cell in table.cells]} for table in tables]
    result["files"] = {key: str(path) for key, path in destinations.items()}


def archive_command(args):
    result = {"schema_version": SCHEMA_VERSION, "command": "archive", "action": args.action}
    if args.action == "create":
        def progress(page, total):
            print(f"archive-page {page} {total}", file=sys.stderr, flush=True)

        data = build_archive(args.source, args.output, progress=progress if args.progress else None)
        result.update(output=str(args.output.resolve()), pages=len(data["pages"]),
                      original_sha256=data["original"]["sha256"],
                      text_sources=[page["text_source"] for page in data["pages"]])
    elif args.action == "search":
        hits = search_archive(read_archive(args.archive), args.query)
        result["hits"] = [{"page": hit.page, "text": hit.text, "bounds": rectangle(hit.bounds)} for hit in hits]
    elif args.action == "fields":
        data = read_archive(args.archive)
        confirmed = load_reviews(review_path(args.archive), data)
        result["candidates"] = [asdict(item) for item in detect_fields(data) if not args.kind or item.kind == args.kind]
        result["confirmed"] = [asdict(item) for item in confirmed.values() if not args.kind or item.kind == args.kind]
    elif args.action == "clauses":
        result["clauses"] = [asdict(item) for item in detect_clauses(read_archive(args.archive))]
    elif args.action == "tables":
        archive_table_command(args, result)
    elif args.action == "combine":
        result.update(combine_archive_pdf(args.archive, args.page, args.output))
    elif args.action == "bundle":
        data = read_archive(args.archive)
        pages = tuple(range(1, len(data["pages"]) + 1)) if args.all else tuple(args.page or (1,))
        reviews = {} if args.automatic else load_structure_reviews(structure_review_path(args.archive), data)
        template = bundle_template(args, "research")
        with TemporaryDirectory(prefix="studyocr-structure-") as directory:
            source = Path(directory) / ("original" + Path(data["original"]["name"]).suffix)
            restore_member(args.archive, source, original=True)
            result.update(export_archive_bundle(args.output, template, source, data, pages, reviews))
    elif args.action == "structure":
        data = read_archive(args.archive)
        numbers = tuple(range(1, len(data["pages"]) + 1)) if args.all else tuple(args.page or (1,))
        reviews = {} if args.automatic else load_structure_reviews(structure_review_path(args.archive), data)
        with TemporaryDirectory(prefix="studyocr-structure-") as directory:
            source = Path(directory) / ("original" + Path(data["original"]["name"]).suffix)
            restore_member(args.archive, source, original=True)
            pages = reviewed_structure(source, data, numbers, reviews)
        result["pages"] = [
            {"number": page.number, "size": page.size, "gutter": page.gutter, "text_source": page.text_source,
             "reviewed": page.number in reviews,
             "blocks": [{**asdict(item), "bounds": rectangle(item.bounds)} for item in page.blocks]}
            for page in pages]
    elif args.action == "redact":
        data = read_archive(args.archive)
        marks = read_redaction_plan(args.regions, data)
        if args.output.is_symlink():
            raise FileExistsError("目标已存在，请为分享副本使用新的文件名")
        output = output_destinations({"pdf": (args.output, ".pdf")}, (args.archive, args.regions))["pdf"]
        with TemporaryDirectory(prefix="studyocr-redaction-") as directory:
            source = Path(directory) / ("original" + Path(data["original"]["name"]).suffix)
            restore_member(args.archive, source, original=True)
            result.update(create_sharing_copy(source, data, marks, output), output=str(output))
    else:
        restore_member(args.archive, args.output, original=args.action == "original")
        result["output"] = str(args.output.resolve())
    return result


def build_parser():
    parser = ArgumentParser(description="本地 OCR 与文档交接工具")
    parser.add_argument("--version", action="version", version=f"StudyOCR {VERSION}")
    commands = parser.add_subparsers(dest="action", required=True)
    batch = commands.add_parser("batch", help="预检文件夹、续跑任务及导出批次审计")
    batch.set_defaults(run=batch_command)
    jobs = batch.add_subparsers(dest="batch_action", required=True)
    preview = jobs.add_parser("preflight", help="检查图片可读性和重复项")
    initialize = jobs.add_parser("init", help="为文件夹建立新的 .ocrbatch 任务")
    for command in (preview, initialize):
        command.add_argument("folder", type=Path)
        command.add_argument("--recursive", action="store_true", help="包含子文件夹")
    initialize.add_argument("--job", type=Path, required=True)
    initialize.add_argument("--keep-duplicates", action="store_true")
    initialize.add_argument("--mode", choices=("mixed", "printed", "handwriting"), default="mixed")
    initialize.add_argument("--rotation", choices=ROTATIONS, default="auto")
    execute = jobs.add_parser("run", help="处理待办页或重试失败页")
    execute.add_argument("--failed-only", action="store_true")
    execute.add_argument("--item", type=int, action="append", default=[], help="重试指定失败编号，可重复")
    execute.add_argument("--progress", action="store_true")
    status = jobs.add_parser("status", help="输出完整状态和逐项审计 JSON")
    update = jobs.add_parser("update", help="将文件夹新增图片追加到队列")
    project = jobs.add_parser("project", help="将成功页另存为工作稿")
    project.add_argument("--output", type=Path, required=True)
    project.add_argument("--base", type=Path, help="保留已校对的旧工作稿，只追加本批新成功页")
    volumes = jobs.add_parser("volumes", help="将成功页按册导出，并保存逐页审计清单")
    volumes.add_argument("--output", type=Path, required=True, help="新的输出目录")
    volumes.add_argument("--format", choices=("ocrproj", "docx", "pdf"), default="ocrproj")
    volumes.add_argument("--pdf-style", choices=("photo", "clean"), default="photo")
    volumes.add_argument("--pages-per-volume", type=int, default=DEFAULT_VOLUME_PAGES)
    volumes.add_argument("--pixels-per-volume", type=int, default=DEFAULT_VOLUME_PIXELS)
    for command in (execute, status, update, project, volumes):
        command.add_argument("job", type=Path)
    ir = commands.add_parser("validate-ir", help="校验结构交换 JSON 与相对路径裁片")
    ir.add_argument("document", type=Path)
    ir.add_argument("--json-only", action="store_true", help="校验数据和路径格式，跳过读取 PNG")
    ir.set_defaults(run=validate_ir_command)
    layout_review = commands.add_parser("layout-review", help="导出本地版面建议目标或校验建议文件")
    layout_review.add_argument("project", type=Path)
    layout_review.add_argument("--page", type=int, default=1)
    layout_review.add_argument("--suggestions", type=Path)
    layout_review.set_defaults(run=layout_review_command)
    order = commands.add_parser("page-order", help="检查工作稿的页序建议和线索冲突")
    order.add_argument("project", type=Path)
    order.set_defaults(run=page_order_command)
    bundle = commands.add_parser("bundle", help="从工作稿导出 Markdown、JSON 和裁片目录")
    bundle.add_argument("project", type=Path)
    bundle.add_argument("--scope", choices=("current", "collection", "pages", "custom", "notebook"), default="pages")
    bundle.add_argument("--text-kind", choices=EXTRACTIONS, default="all")
    bundle.add_argument("--no-figures", action="store_true")
    add_bundle_options(bundle)
    bundle.set_defaults(run=project_bundle_command)
    scan = commands.add_parser("recognize", help="识别图片并输出 JSON，可另存工作稿")
    scan.add_argument("images", type=Path, nargs="+")
    scan.add_argument("--region", type=int, nargs=4, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"))
    scan.add_argument("--project", type=Path)
    retry_page = commands.add_parser("retry", help="指定方向重试工作稿中的一页")
    retry_page.add_argument("project", type=Path)
    target_pages = retry_page.add_mutually_exclusive_group(required=True)
    target_pages.add_argument("--page", type=int)
    target_pages.add_argument("--unfinished", action="store_true", help="只重试未识别页及失败页")
    retry_page.add_argument("--output", required=True, type=Path)
    for tool, default in ((scan, "keep"), (retry_page, "auto")):
        tool.add_argument("--mode", choices=("mixed", "general", "handwriting"), default="mixed")
        tool.add_argument("--rotation", choices=ROTATIONS, default=default,
                          help="相对当前图像的方向。数字表示顺时针角度")
        tool.add_argument("--assume-printed", action="store_true", help="明确将本次识别结果全部标为印刷体")
        tool.add_argument("--progress", action="store_true", help="进度单独写入标准错误")
    read = commands.add_parser("inspect", help="从已有工作稿提取 JSON")
    read.add_argument("project", type=Path)
    read.add_argument("--document-flow", action="store_true", help="附加 A4 讲义文档流和行内公式")
    read.add_argument("--source-map", action="store_true", help="附加工作稿页、确认记录和原图坐标")
    read.add_argument("--questions", action="store_true", help="附加工作稿中已保存的题目分区")
    read.add_argument("--notebook", action="store_true", help="附加错题本、手写笔记的标签、转写及原图区域")
    change = commands.add_parser("edit", help="按 line_id 校对文字或类别，另存工作稿")
    change.add_argument("project", type=Path)
    change.add_argument("--edits", type=Path, required=True)
    change.add_argument("--output", type=Path, required=True)
    docs = commands.add_parser("export", help="从已有工作稿导出 Word 或 PDF")
    docs.add_argument("project", type=Path)
    docs.add_argument("--docx", type=Path)
    docs.add_argument("--pdf", type=Path)
    docs.add_argument("--text-kind", choices=EXTRACTIONS, default="all")
    docs.add_argument("--pdf-style", choices=("clean", "photo"), default="clean")
    docs.add_argument("--layout", choices=("original", "handout"), default="original")
    docs.add_argument("--pdf-engine", choices=("native", "word"), default="native")
    docs.add_argument("--pdf-dpi", type=int, help="照片 PDF 分享版目标 DPI，默认保真")
    docs.add_argument("--title")
    docs.add_argument("--cover", action="store_true")
    docs.add_argument("--contents", action="store_true")
    docs.add_argument("--scope", choices=("pages", "collection", "custom"), default="pages")
    docs.add_argument("--asset-audit", action="store_true", help="附加实际导出的裁切与表格替换清单")
    docs.add_argument("--source-map", action="store_true", help="附加各输出的来源和顺序")
    confirm = commands.add_parser("confirm-objects", help="保存人工核对过的原生公式和表格")
    confirm.add_argument("project", type=Path)
    confirm.add_argument("--objects", type=Path, required=True)
    confirm.add_argument("--output", type=Path, required=True)
    assets = commands.add_parser("figures", help="将保留的图表或公式截图导出为 PNG")
    assets.add_argument("project", type=Path)
    assets.add_argument("--output-dir", type=Path, required=True)
    equations = commands.add_parser("formulas", help="将已确认的公式导出为 UTF-8 LaTeX 片段")
    equations.add_argument("project", type=Path)
    equations.add_argument("--latex", type=Path, required=True)
    equations.add_argument("--json", type=Path)
    equations.add_argument("--scope", choices=("current", "pages", "collection", "custom"), default="pages")
    equations.add_argument("--text-kind", choices=EXTRACTIONS, default="all")
    equations.set_defaults(run=formulas)
    archive = commands.add_parser("archive", help="归档原件、可搜索 PDF 与页坐标")
    actions = archive.add_subparsers(dest="action", required=True)
    create_archive = actions.add_parser("create", help="从 PDF 或单张照片建立归档")
    create_archive.add_argument("source", type=Path)
    create_archive.add_argument("--output", type=Path, required=True)
    create_archive.add_argument("--progress", action="store_true")
    archive_search = actions.add_parser("search", help="搜索归档并返回原页坐标")
    archive_search.add_argument("archive", type=Path)
    archive_search.add_argument("query")
    archive_fields = actions.add_parser("fields", help="列出字段候选及同目录的人工确认结果")
    archive_fields.add_argument("archive", type=Path)
    archive_fields.add_argument("--kind", choices=FIELD_LABELS)
    archive_clauses = actions.add_parser("clauses", help="列出条款标题和原页坐标")
    archive_clauses.add_argument("archive", type=Path)
    archive_tables = actions.add_parser("tables", help="识别有框表格，附原页坐标，可导出 XLSX 或 CSV")
    archive_tables.add_argument("archive", type=Path)
    archive_tables.add_argument("--page", action="append", type=int, help="原页页码，可多次指定，默认第 1 页")
    archive_tables.add_argument("--table", type=int, help="单页内从 1 起算的表序号")
    archive_tables.add_argument("--rotation", type=int, choices=(0, 90, 180, 270), default=0)
    archive_tables.add_argument("--ocr", action="store_true", help="重新读取图像文字")
    archive_tables.add_argument("--xlsx", type=Path)
    archive_tables.add_argument("--csv", type=Path)
    structure = actions.add_parser("structure", help="读取归档的原页结构与人工复核")
    structure.add_argument("archive", type=Path)
    selection = structure.add_mutually_exclusive_group()
    selection.add_argument("--page", action="append", type=int, help="从 1 起算，可多次指定，默认第 1 页")
    selection.add_argument("--all", action="store_true", help="分析整份归档")
    structure.add_argument("--automatic", action="store_true", help="读取自动结果")
    archive_bundle = actions.add_parser("bundle", help="从归档导出 Markdown、JSON 和裁片目录")
    archive_bundle.add_argument("archive", type=Path)
    selection = archive_bundle.add_mutually_exclusive_group()
    selection.add_argument("--page", action="append", type=int, help="可按导出顺序多次指定，默认第 1 页")
    selection.add_argument("--all", action="store_true")
    archive_bundle.add_argument("--automatic", action="store_true", help="使用自动结构候选")
    add_bundle_options(archive_bundle)
    combine = actions.add_parser("combine", help="按指定原页序生成可搜索合册 PDF")
    combine.add_argument("archive", type=Path)
    combine.add_argument("--page", action="append", type=int, required=True, help="按导出顺序指定页码，可重复此选项")
    combine.add_argument("--output", type=Path, required=True)
    redact = actions.add_parser("redact", help="用指定像素框另存不可搜索的纯图像脱敏 PDF")
    redact.add_argument("archive", type=Path)
    redact.add_argument("--regions", type=Path, required=True, help="绑定原件 SHA-256 的 JSON 区域清单")
    redact.add_argument("--output", type=Path, required=True)
    for action, label in (("original", "恢复原件"), ("pdf", "另存可搜索 PDF")):
        extract = actions.add_parser(action, help=label)
        extract.add_argument("archive", type=Path)
        extract.add_argument("--output", type=Path, required=True)
    archive.set_defaults(run=archive_command)
    for tool, run in ((scan, recognize), (retry_page, retry), (read, inspect), (change, edit),
                      (docs, export), (assets, figures), (confirm, confirm_objects)):
        tool.add_argument("--no-figures", action="store_true", help="跳过图表的自动检测")
        tool.set_defaults(run=run)
        if tool not in (docs, assets):
            tool.add_argument("--json", type=Path, help="同时将 JSON 保存到指定文件")
    return parser


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    args = build_parser().parse_args(argv)
    try:
        with redirect_stdout(sys.stderr):
            result = args.run(args)
            output = json_text(result)
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        print(json_text({"schema_version": SCHEMA_VERSION, "error": str(error)}).rstrip(), file=sys.stderr)
        return 1
    except Exception as error:
        print(json_text({"schema_version": SCHEMA_VERSION, "error": f"OCR 或文档处理失败：{error}"}).rstrip(),
              file=sys.stderr)
        return 1
    sys.stdout.write(output)
    return int(args.action == "validate-ir" and not result["valid"])


if __name__ == "__main__":
    raise SystemExit(main())
