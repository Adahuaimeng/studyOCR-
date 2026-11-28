"""Sequential OCR batches with a lossless, incremental local recovery journal."""

from dataclasses import dataclass
from functools import cached_property
import json
from os import walk
from pathlib import Path
import re
from tempfile import mkdtemp

from PIL import Image

from exports import export_path
from ocr_core import open_image
from ocr_quality import quality_result, recognize_page
from study import MAX_PIXELS, apply_scan, image_key, read_draft, restore_scan, rotate_page, scan_data, write_draft


IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp", ".heic", ".heif"})
INPUT_ERRORS = (OSError, ValueError, Image.DecompressionBombError)


def natural_key(value):
    return tuple((1, int(part)) if part.isdecimal() else (0, part.casefold())
                 for part in re.split(r"(\d+)", value))


def folder_images(folder, *, recursive=False):
    folder = Path(folder).resolve(strict=True)
    if not folder.is_dir():
        raise NotADirectoryError(folder)

    def fail(error):
        raise error

    paths = []
    for parent, directories, names in walk(folder, onerror=fail):
        current = Path(parent)
        directories[:] = [name for name in directories if (current / name).resolve() == current / name]
        paths.extend(current / name for name in names if Path(name).suffix.lower() in IMAGE_EXTENSIONS
                     and (current / name).is_file())
        if not recursive:
            break
    return sorted(paths, key=lambda p: tuple((natural_key(part), part) for part in p.relative_to(folder).parts))


def folder_source(root, relative):
    path = root / relative
    if not path.is_relative_to(root) or ".." in path.relative_to(root).parts or path.resolve() != path:
        raise ValueError("图片路径包含链接或超出来源文件夹")
    return path


@dataclass(frozen=True)
class ImageProbe:
    relative: str
    key: tuple | None = None
    duplicate_of: str = ""
    error: str = ""


def probe_folder(folder, *, recursive=False, known_keys=()):
    folder = Path(folder).resolve()
    seen = dict.fromkeys(known_keys, "工作稿中的页面")
    result = []
    for path in folder_images(folder, recursive=recursive):
        relative = path.relative_to(folder).as_posix()
        try:
            image = open_image(folder_source(folder, relative), max_pixels=MAX_PIXELS)
            key = image_key(image)
        except INPUT_ERRORS as error:
            result.append(ImageProbe(relative, error=str(error) or type(error).__name__))
        else:
            duplicate = seen.setdefault(key, relative)
            result.append(ImageProbe(relative, key, duplicate if duplicate != relative else ""))
    return result


def pending_indices(draft, *, failed_only=False):
    failed = lambda page: bool(page.quality and page.quality["status"] == "error")
    active = {page.id for page in draft.document_pages()}
    return [i for i, page in enumerate(draft.pages)
            if page.id in active and (failed(page) or (not failed_only and page.scan is None))]


class BatchJournal:
    def __init__(self, path):
        self.path = Path(path)
        self.base = self.path / "workspace.ocrproj"
        self.options = self.path / "options.json"

    @classmethod
    def begin(cls, directory, draft, *, mode=None):
        directory.mkdir(parents=True, exist_ok=True)
        journal = cls(mkdtemp(prefix="batch-", dir=directory))
        journal.options.write_text(json.dumps({"mode": mode, "page_ids": [page.id for page in draft.pages]}),
                                   encoding="utf-8")
        with export_path(journal.base) as temporary:
            write_draft(draft, temporary)
        return journal

    @classmethod
    def recent(cls, directory):
        found = [cls(path.parent) for path in directory.glob("batch-*/workspace.ocrproj")]
        return sorted(found, key=lambda job: job.path.stat().st_mtime_ns, reverse=True)

    def record(self, index, page, attempt, error=""):
        data = {"id": page.id, "rotation": attempt.rotation if attempt else 0,
                "quality": attempt.quality if attempt else batch_failure(error)}
        if attempt:
            data["scan"] = scan_data(attempt.scan)
        self.write_record(f"page-{index:04d}.json", data)

    def write_record(self, filename, data):
        target = self.path / filename
        with export_path(target) as temporary:
            temporary.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf-8")

    def record_review(self, page):
        if page.id not in self.page_indices:
            return
        index = self.page_indices[page.id]
        self.write_record(f"review-{index:04d}.json",
                          {"id": page.id, "rotation": page.rotation, "quality": page.quality,
                           "scan": scan_data(page.scan) if page.scan else None})

    def recover(self):
        draft = read_draft(self.base)
        for manual, prefix in ((False, "page"), (True, "review")):
            for file in sorted(self.path.glob(f"{prefix}-*.json")):
                index = int(file.stem.split("-")[1])
                data = json.loads(file.read_text(encoding="utf-8"))
                if not 0 <= index < len(draft.pages) or draft.pages[index].id != data["id"]:
                    raise ValueError("恢复记录与工作稿页面不匹配。")
                page = draft.pages[index]
                if manual:
                    rotate_page(draft, page, (data["rotation"] - page.rotation) % 360)
                    page.scan = restore_scan(page.image, data["scan"]) if data["scan"] else None
                elif "scan" in data:
                    rotate_page(draft, page, data["rotation"])
                    apply_scan(page, restore_scan(page.image, data["scan"]))
                page.quality = data["quality"]
        return draft

    @cached_property
    def settings(self):
        return json.loads(self.options.read_text(encoding="utf-8")) if self.options.is_file() else {}

    @cached_property
    def page_indices(self):
        return {page_id: index for index, page_id in enumerate(self.settings.get("page_ids", ()))}

    def recognition_mode(self):
        return self.settings.get("mode")

    def discard(self):
        for prefix in ("page", "review"):
            for path in self.path.glob(f"{prefix}-*.json"):
                path.unlink(missing_ok=True)
        self.base.unlink(missing_ok=True)
        self.options.unlink(missing_ok=True)
        self.path.rmdir()


def batch_failure(error):
    return {**quality_result("error"), "error_detail": str(error)[:2000]}


def run_batch(draft, indices, engine, directory, cancel, report, *, mixed, handwriting):
    mode = "mixed" if mixed else "handwriting" if handwriting else "printed"
    journal = BatchJournal.begin(directory, draft, mode=mode)
    report(("journal", journal))
    for count, index in enumerate(indices, 1):
        if cancel.is_set():
            break
        page = draft.pages[index]
        report(("progress", count, len(indices), page.name))
        try:
            result = recognize_page(engine, page.image, rotation="auto", mixed=mixed, handwriting=handwriting,
                                    preprocessing=page.preprocessing)
        except Exception as error:
            journal.record(index, page, None, str(error))
            report(("page", index, None, str(error)))
        else:
            journal.record(index, page, result)
            report(("page", index, result, ""))
