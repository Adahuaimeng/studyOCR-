"""Durable folder queues. Each committed item and its audit event are published together."""

from contextlib import closing, contextmanager
from hashlib import file_digest
from io import BytesIO
from os import fstat
from pathlib import Path
import sqlite3

from batch_jobs import INPUT_ERRORS, folder_images, folder_source
from file_publish import publish_files
from ocr_core import open_image
from ocr_quality import recognize_page
from study import (MAX_PAGES, MAX_PIXELS, StudyDraft, StudyPage, apply_scan, image_key, read_draft,
                   rotate_page, source_path_key, write_draft)


JOB_VERSION = 1


def fingerprint(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def sql_open(path, mode="rw"):
    uri = Path(path).resolve(strict=True).as_uri()
    db = sqlite3.connect(f"{uri}?mode={mode}", uri=True, timeout=1, isolation_level=None)
    db.row_factory = sqlite3.Row
    return db


@contextmanager
def open_job(path, *, readonly=False):
    try:
        with closing(sql_open(path, "ro" if readonly else "rw")) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] != JOB_VERSION:
                raise ValueError("批任务版本不受支持")
            # Read the settings before exposing a database as a valid job.
            if db.execute("SELECT COUNT(*) FROM settings").fetchone()[0] != 1:
                raise ValueError("批任务缺少设置")
            yield db
    except sqlite3.OperationalError as error:
        if error.sqlite_errorcode in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise ValueError("此批任务正在运行，请稍后重试") from error
        raise ValueError(f"无法读取或写入批任务：{error}") from error


@contextmanager
def transaction(db, *, write=True):
    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    try:
        yield
    except BaseException:
        db.rollback()
        raise
    else:
        db.commit()


def add_event(db, item, action, detail=""):
    db.execute("INSERT INTO events (item, action, detail) VALUES (?, ?, ?)", (item, action, detail))


def enqueue(db, paths, folder):
    for path in paths:
        relative = path.relative_to(folder).as_posix()
        cursor = db.execute("INSERT OR IGNORE INTO items (relative) VALUES (?)", (relative,))
        if cursor.rowcount:
            add_event(db, cursor.lastrowid, "queued")


def create_job(folder, path, *, recursive=False, keep_duplicates=False, mode="mixed", rotation="auto"):
    folder = Path(folder).resolve(strict=True)
    paths = folder_images(folder, recursive=recursive)
    if not paths:
        raise ValueError("文件夹中没有受支持的图片")

    def initialize(temporary):
        with closing(sql_open(temporary)) as db:
            db.executescript("""
                CREATE TABLE settings (folder TEXT, recursive INTEGER, keep_duplicates INTEGER,
                                       mode TEXT, rotation TEXT);
                CREATE TABLE items (
                    id INTEGER PRIMARY KEY, relative TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
                    source_sha TEXT, observed_sha TEXT, pixels INTEGER, image_key TEXT,
                    duplicate_of INTEGER, message TEXT NOT NULL DEFAULT '', page_id TEXT, artifact BLOB
                );
                CREATE TABLE events (
                    sequence INTEGER PRIMARY KEY, item INTEGER NOT NULL, action TEXT NOT NULL,
                    detail TEXT NOT NULL, time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
            """)
            with transaction(db):
                db.execute("PRAGMA user_version = 1")
                db.execute("INSERT INTO settings VALUES (?, ?, ?, ?, ?)",
                           (str(folder), recursive, keep_duplicates, mode, rotation))
                enqueue(db, paths, folder)

    publish_files([(Path(path), initialize)])
    return job_status(path)


def job_status(path):
    with open_job(path, readonly=True) as db, transaction(db, write=False):
        options = dict(db.execute("SELECT * FROM settings").fetchone())
        entries = [dict(row) for row in db.execute("""
            SELECT id, relative, status, attempts, source_sha, observed_sha,
                   pixels, duplicate_of, message, page_id
            FROM items ORDER BY id
        """)]
        events = [dict(row) for row in db.execute("SELECT * FROM events ORDER BY sequence")]
    counts = dict.fromkeys(("pending", "done", "failed", "duplicate"), 0)
    for entry in entries:
        counts[entry["status"]] += 1
    return {"job": str(Path(path).resolve()), "settings": options, "counts": counts, "items": entries, "events": events}


def update_job(path):
    with open_job(path) as db, transaction(db):
        options = db.execute("SELECT * FROM settings").fetchone()
        folder = Path(options["folder"])
        enqueue(db, folder_images(folder, recursive=bool(options["recursive"])), folder)
        completed = db.execute("""
            SELECT id, relative, source_sha, observed_sha FROM items WHERE source_sha IS NOT NULL
                AND status IN ('done', 'duplicate')
        """).fetchall()
        for row in completed:
            try:
                current = fingerprint(folder_source(folder, row["relative"]))
            except (OSError, ValueError) as error:
                current, detail = "", f"无法重新读取输入：{error}"
            else:
                detail = "来源内容已变化，保留先前识别" if current != row["source_sha"] else "来源内容已恢复"
            if current != row["observed_sha"]:
                db.execute("UPDATE items SET observed_sha = ? WHERE id = ?", (current, row["id"]))
                add_event(db, row["id"], "source_changed", detail)
    return job_status(path)


def read_batch_image(folder, relative):
    path = folder_source(folder, relative)
    with path.open("rb") as stream:
        before = fstat(stream.fileno())
        digest = file_digest(stream, "sha256").hexdigest()
        stream.seek(0)
        image = open_image(stream, max_pixels=MAX_PIXELS)
        after = path.stat()
    if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
        raise ValueError("读取时文件被替换，可在写入完成后重试")
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("读取时文件仍在变化，可在写入完成后重试")
    return path, digest, image


def recognize_item(db, row, options, engine):
    folder = Path(options["folder"])
    path, digest, image = read_batch_image(folder, row["relative"])
    pixels = image.width * image.height
    key = f"{image.width}x{image.height}:{image_key(image)[2].hex()}"
    match = db.execute("SELECT id FROM items WHERE status = 'done' AND image_key = ? ORDER BY id LIMIT 1",
                       (key,)).fetchone()
    duplicate_of = match["id"] if match else None
    if match and not options["keep_duplicates"]:
        return {"status": "duplicate", "duplicate_of": duplicate_of, "source_sha": digest,
                "observed_sha": digest, "pixels": pixels, "image_key": key, "message": "已保留相同像素的页面"}
    count, total = db.execute("SELECT COUNT(*), COALESCE(SUM(pixels), 0) FROM items WHERE status = 'done'").fetchone()
    if count >= MAX_PAGES or total + pixels > MAX_PIXELS:
        raise ValueError("工作稿将超过页数或像素上限，请另建批任务分批处理")
    page = StudyPage(row["relative"], image, duplicate=match is not None, input_path_key=source_path_key(path))
    draft = StudyDraft([page])
    result = recognize_page(engine, image, rotation=options["rotation"], mixed=options["mode"] == "mixed",
                            handwriting=options["mode"] == "handwriting", preprocessing=page.preprocessing)
    rotate_page(draft, page, result.rotation, result.image)
    apply_scan(page, result.scan)
    page.quality = result.quality
    artifact = BytesIO()
    write_draft(draft, artifact)
    return {"status": "done", "duplicate_of": duplicate_of, "source_sha": digest, "observed_sha": digest,
            "pixels": pixels, "image_key": key, "page_id": page.id, "artifact": artifact.getvalue(), "message": ""}


def run_job(path, engine, *, failed_only=False, item_ids=(), progress=None):
    status = "failed" if failed_only else "pending"
    if item_ids and not failed_only:
        raise ValueError("按编号选择时请同时使用 --failed-only")
    with open_job(path) as db:
        options = db.execute("SELECT * FROM settings").fetchone()
        queue = db.execute("SELECT id, attempts FROM items WHERE status = ? ORDER BY id", (status,)).fetchall()
        if item_ids:
            selected = set(item_ids)
            if selected - {row["id"] for row in queue}:
                raise ValueError("所选编号不在失败队列中")
            queue = [row for row in queue if row["id"] in selected]
        for queued in queue:
            with transaction(db):
                row = db.execute("SELECT id, relative FROM items WHERE id = ? AND status = ? AND attempts = ?",
                                 (queued["id"], status, queued["attempts"])).fetchone()
                if row is None:
                    continue
                if progress:
                    progress(row["relative"])
                try:
                    result = recognize_item(db, row, options, engine)
                except sqlite3.Error:
                    raise
                except Exception as error:
                    result = {"status": "failed", "message": str(error)[:2000] or type(error).__name__}
                assignments = ", ".join(f"{field} = ?" for field in result)
                db.execute(f"UPDATE items SET attempts = attempts + 1, {assignments} WHERE id = ?",
                           (*result.values(), row["id"]))
                add_event(db, row["id"], result["status"], result["message"])
    return job_status(path)


def job_project(path, target, *, base=None):
    target = Path(target)
    if target.suffix.lower() != ".ocrproj":
        raise ValueError("工作稿输出请使用 .ocrproj")
    draft = read_draft(base) if base else StudyDraft()
    existing = {page.id for page in draft.pages}
    added = 0
    with open_job(path, readonly=True) as db, transaction(db, write=False):
        rows = db.execute("SELECT page_id, artifact FROM items WHERE status = 'done' ORDER BY id")
        for page_id, artifact in rows:
            if page_id in existing:
                continue
            page = read_draft(BytesIO(artifact)).pages[0]
            if not draft.can_add(page.image):
                raise ValueError("合并后的工作稿超过页数或像素上限")
            draft.pages.append(page)
            added += 1
    if not draft.pages:
        raise ValueError("尚无可导出的成功页")
    publish_files([(target, lambda temporary: write_draft(draft, temporary))])
    return {"project": str(target.resolve()), "pages": len(draft.pages), "added": added}
