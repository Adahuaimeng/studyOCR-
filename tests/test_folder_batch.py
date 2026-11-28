from dataclasses import replace
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from batch_jobs import BatchJournal, probe_folder
from folder_batch import create_job, job_project, job_status, run_job, update_job
from ocr_core import Rect, Scan, TextKind, TextLine
from ocr_quality import ScanAttempt, quality_result
from study import StudyDraft, StudyPage, read_draft, set_reviewed_lines, write_draft


def make_picture(path, color):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 40), color).save(path)


def pretend_ocr(engine, image, **options):
    bounds = Rect(0, 0, *image.size)
    line = TextLine(Rect(1, 1, 18, 12), "原识别结果", 0.8, TextKind.PRINTED)
    return ScanAttempt(image, Scan(image, bounds, (line,), 0), 0, quality_result("ok"))


class FolderBatchTest(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.sources = self.root / "images"
        self.job = self.root / "queue.ocrbatch"

    def test_preflight_distinguishes_same_names_duplicates_and_bad_inputs(self):
        make_picture(self.sources / "first" / "page.png", "white")
        make_picture(self.sources / "second" / "page.png", "black")
        make_picture(self.sources / "third" / "duplicate.bmp", "white")
        (self.sources / "bad.jpg").write_bytes(b"bad image")
        self.assertEqual(len(probe_folder(self.sources)), 1)
        items = probe_folder(self.sources, recursive=True)
        self.assertEqual([item.relative for item in items],
                         ["bad.jpg", "first/page.png", "second/page.png", "third/duplicate.bmp"])
        self.assertTrue(items[0].error)
        self.assertFalse(items[2].duplicate_of)
        self.assertEqual(items[3].duplicate_of, "first/page.png")
        create_job(self.sources, self.job, recursive=True)
        with patch("folder_batch.recognize_page", side_effect=pretend_ocr) as recognize:
            result = run_job(self.job, object())
        self.assertEqual(result["counts"], {"pending": 0, "done": 2, "duplicate": 1, "failed": 1})
        self.assertEqual(recognize.call_count, 2)
        self.assertEqual(result["items"][3]["duplicate_of"], result["items"][1]["id"])
        with self.assertRaises(FileExistsError):
            create_job(self.sources, self.job, recursive=True)
        self.assertEqual(job_status(self.job), result)
        kept = self.root / "keep.ocrbatch"
        create_job(self.sources, kept, recursive=True, keep_duplicates=True)
        with patch("folder_batch.recognize_page", side_effect=pretend_ocr):
            result = run_job(kept, object())
        self.assertEqual(result["counts"]["done"], 3)
        self.assertEqual(result["items"][3]["duplicate_of"], result["items"][1]["id"])
        target = self.root / "keep.ocrproj"
        job_project(kept, target)
        self.assertTrue(read_draft(target).pages[-1].duplicate)

    def test_retry_incremental_merge_preserves_reviews_and_completed_inputs(self):
        make_picture(self.sources / "page1.png", "red")
        (self.sources / "page2.png").write_bytes(b"broken")
        (self.sources / "page3.png").write_bytes(b"broken")
        create_job(self.sources, self.job)
        initial = self.root / "initial.ocrproj"
        reviewed = self.root / "reviewed.ocrproj"
        merged = self.root / "merged.ocrproj"
        with patch("folder_batch.recognize_page", side_effect=pretend_ocr) as recognize:
            run_job(self.job, object())
            job_project(self.job, initial)
            draft = read_draft(initial)
            page = draft.pages[0]
            set_reviewed_lines(page, (replace(page.scan.lines[0], text="人工已核对"),))
            write_draft(draft, reviewed)
            # A replacement at a used path is reported. The original result remains committed.
            make_picture(self.sources / "page1.png", "green")
            make_picture(self.sources / "page2.png", "blue")
            make_picture(self.sources / "page4.png", "gray")
            audit = update_job(self.job)
            self.assertEqual(audit, update_job(self.job))
            self.assertEqual(audit["items"][0]["status"], "done")
            self.assertNotEqual(audit["items"][0]["source_sha"], audit["items"][0]["observed_sha"])
            self.assertIn("source_changed", [event["action"] for event in audit["events"]])
            run_job(self.job, object())
            result = run_job(self.job, object(), failed_only=True, item_ids=(2,))
            self.assertEqual(recognize.call_count, 3)
        self.assertEqual([item["attempts"] for item in result["items"]], [1, 2, 1, 1])
        self.assertEqual(job_project(self.job, merged, base=reviewed)["added"], 2)
        pages = read_draft(merged).pages
        self.assertEqual([page.name for page in pages], ["page1.png", "page2.png", "page4.png"])
        self.assertEqual(pages[0].id, page.id)
        self.assertEqual(pages[0].scan.lines[0].text, "人工已核对")
        self.assertEqual(pages[0].scan.lines[0].original_text, "原识别结果")
        with self.assertRaises(FileExistsError):
            job_project(self.job, merged, base=reviewed)

    def test_hard_process_exit_keeps_committed_page(self):
        for number, color in enumerate(("red", "green", "blue"), 1):
            make_picture(self.sources / f"page{number}.png", color)
        create_job(self.sources, self.job)
        script = """
from pathlib import Path
import os
import sys
from unittest.mock import patch
from folder_batch import run_job
from tests.test_folder_batch import pretend_ocr
def progress(name):
    if name == 'page2.png':
        os._exit(19)
with patch('folder_batch.recognize_page', side_effect=pretend_ocr):
    run_job(Path(sys.argv[1]), object(), progress=progress)
"""
        child = subprocess.run([sys.executable, "-c", script, str(self.job)], check=False, timeout=20)
        self.assertEqual(child.returncode, 19)
        interrupted = job_status(self.job)
        self.assertEqual([item["status"] for item in interrupted["items"]], ["done", "pending", "pending"])
        with patch("folder_batch.recognize_page", side_effect=pretend_ocr) as recognize:
            resumed = run_job(self.job, object())
        self.assertEqual(recognize.call_count, 2)
        self.assertEqual([item["attempts"] for item in resumed["items"]], [1, 1, 1])
        self.assertEqual(interrupted["items"][0]["page_id"], resumed["items"][0]["page_id"])

    def test_concurrent_retry_cannot_claim_a_running_page(self):
        make_picture(self.sources / "page.png", "red")
        create_job(self.sources, self.job)
        started, release = Event(), Event()
        completed = []

        def recognize(*args, **kwargs):
            started.set()
            if not release.wait(10):
                raise TimeoutError()
            return pretend_ocr(*args, **kwargs)

        with patch("folder_batch.recognize_page", side_effect=recognize):
            worker = Thread(target=lambda: completed.append(run_job(self.job, object())))
            worker.start()
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(job_status(self.job)["counts"]["pending"], 1)
                with self.assertRaisesRegex(ValueError, "正在运行"):
                    run_job(self.job, object())
            finally:
                release.set()
                worker.join(15)
        self.assertEqual(completed[0]["items"][0]["attempts"], 1)

    def test_desktop_recovery_restores_failure_detail_and_mode(self):
        make_picture(self.sources / "page.png", "blue")
        with Image.open(self.sources / "page.png") as source:
            page = StudyPage("page.png", source.copy())
        journal = BatchJournal.begin(self.root / "recovery", StudyDraft([page]), mode="handwriting")
        journal.record(0, page, None, "人为构造的故障")
        self.assertEqual(journal.recognition_mode(), "handwriting")
        self.assertEqual(journal.recover().pages[0].quality["error_detail"], "人为构造的故障")
        attempt = pretend_ocr(None, page.image)
        journal.record(0, page, attempt)
        recovered = journal.recover().pages[0]
        set_reviewed_lines(recovered, (replace(recovered.scan.lines[0], text="人工校正后退出"),))
        journal.record_review(recovered)
        reopened = BatchJournal(journal.path).recover().pages[0]
        self.assertEqual(reopened.scan.lines[0].text, "人工校正后退出")
        self.assertEqual(reopened.scan.lines[0].original_text, "原识别结果")
        journal.discard()
        self.assertFalse(journal.path.exists())
