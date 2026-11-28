"""Write one volume at a time from a consistent snapshot of a folder batch."""

from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from document_preview import DocumentExport
from folder_batch import job_snapshot, open_job, transaction
from study import Extraction, MAX_PAGES, MAX_PIXELS, StudyDraft, read_draft, write_draft


DEFAULT_VOLUME_PAGES = 25
DEFAULT_VOLUME_PIXELS = 48_000_000


def group_entries(items, page_limit, pixel_target):
    entries = []
    pixels = 0
    for item in items:
        if item["status"] != "done":
            continue
        size = item["pixels"]
        if type(size) is not int or not 1 <= size <= MAX_PIXELS:
            raise ValueError(f"批任务页的像素记录有误：{item['relative']}")
        if entries and (len(entries) >= page_limit or pixels + size > pixel_target):
            yield entries, pixels
            entries = []
            pixels = 0
        entries.append(item)
        pixels += size
    if entries:
        yield entries, pixels


def volume_pages(db, entries):
    for item in entries:
        artifact = db.execute("SELECT artifact FROM items WHERE id = ?", (item["id"],)).fetchone()[0]
        draft = read_draft(BytesIO(artifact))
        if len(draft.pages) != 1 or draft.pages[0].id != item["page_id"]:
            raise ValueError(f"批任务页记录与图片不一致：{item['relative']}")
        page = draft.pages[0]
        if page.image.width * page.image.height != item["pixels"]:
            raise ValueError(f"批任务页的像素记录有误：{item['relative']}")
        yield page


def write_volume(db, entries, target, *, photo_pdf):
    draft = StudyDraft(list(volume_pages(db, entries)))
    if target.suffix == ".ocrproj":
        write_draft(draft, target)
    else:
        sheets = draft.document_sheets("pages")
        spec = DocumentExport(target.name, sheets, Extraction.ALL, photo_pdf, True, require_all_sources=True)
        if len(sheets) != len(entries):
            raise ValueError(f"{target.name} 缺少识别页，请校验批任务")
        spec.with_content().write(target, inspect_pages=False)


def publish_batch_volumes(job, output, *, file_format="ocrproj", pdf_style="photo", page_limit=DEFAULT_VOLUME_PAGES,
                          pixel_target=DEFAULT_VOLUME_PIXELS):
    if file_format not in ("ocrproj", "docx", "pdf") or pdf_style not in ("photo", "clean"):
        raise ValueError("不支持此分册格式")
    if not 1 <= page_limit <= MAX_PAGES or not 1 <= pixel_target <= MAX_PIXELS:
        raise ValueError(f"每册页数需为 1–{MAX_PAGES}，像素目标需为 1–{MAX_PIXELS}")
    output = Path(output)
    if output.exists() or output.is_symlink():
        raise FileExistsError("分册输出目录已存在，请指定一个新目录")
    output = output.resolve()
    volumes = []
    with TemporaryDirectory(dir=output.parent, prefix=".studyocr-volumes-") as temporary:
        pending = Path(temporary) / "volumes"
        pending.mkdir()
        with open_job(job, readonly=True) as db:
            with transaction(db, write=False):
                snapshot = job_snapshot(db, job)
            # Completed artifacts are immutable. Release the metadata read lock before rendering.
            if not snapshot["counts"]["done"]:
                raise ValueError("尚无可分册的成功页")
            for number, (entries, pixels) in enumerate(group_entries(snapshot["items"], page_limit, pixel_target), 1):
                name = f"volume-{number:03d}.{file_format}"
                write_volume(db, entries, pending / name, photo_pdf=file_format == "pdf" and pdf_style == "photo")
                volumes.append({"number": number, "file": name, "source_pages": len(entries), "pixels": pixels})
                for position, item in enumerate(entries, 1):
                    item["output"] = {"volume": number, "file": name, "source_position": position}
        audit = {"format": "studyocr.batch-volumes", "schema_version": 1, **snapshot,
                 "file_format": file_format, "pdf_style": pdf_style if file_format == "pdf" else None,
                 "pages_per_volume": page_limit, "pixels_per_volume": pixel_target, "volumes": volumes}
        (pending / "manifest.json").write_text(json.dumps(audit, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
                                               encoding="utf-8")
        if output.exists() or output.is_symlink():
            raise FileExistsError("分册输出目录已存在，请指定一个新目录")
        pending.rename(output)
    return {"directory": str(output), "manifest": "manifest.json", "volumes": volumes, "counts": snapshot["counts"]}
