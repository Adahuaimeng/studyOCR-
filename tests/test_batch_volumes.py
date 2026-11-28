import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from docx import Document
from pypdf import PdfReader

from batch_volumes import group_entries, publish_batch_volumes, write_volume
from folder_batch import create_job, job_status, run_job
from ocr_core import Rect, Scan
from ocr_quality import ScanAttempt, quality_result
from study import read_draft
from tests.test_folder_batch import make_picture, pretend_ocr


class BatchVolumesTest(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.sources = self.root / "inputs"
        self.job = self.root / "queue.ocrbatch"

    def test_manifest_accounts_for_every_item_and_preserves_source_order(self):
        for folder, name, color in (("a", "page2.png", "red"), ("a", "page10.png", "blue"),
                                    ("b", "page2.png", "green"), ("b", "page10.png", "yellow"),
                                    ("c", "copy.png", "red")):
            make_picture(self.sources / folder / name, color)
        (self.sources / "broken.png").write_bytes(b"broken")
        create_job(self.sources, self.job, recursive=True)
        with patch("folder_batch.recognize_page", side_effect=pretend_ocr), patch("study.MAX_PAGES", 2):
            run_job(self.job, object())
        output = self.root / "volumes"
        summary = publish_batch_volumes(self.job, output, page_limit=3, pixel_target=2 * 32 * 40)
        path = output / summary["manifest"]
        before = path.read_bytes()
        manifest = json.loads(before)
        self.assertEqual(manifest["counts"], {"done": 4, "failed": 1, "duplicate": 1, "pending": 0})
        files = [volume["file"] for volume in manifest["volumes"]]
        self.assertEqual(len(files), 2)
        self.assertEqual([[page.name for page in read_draft(output / name).pages] for name in files],
                         [["a/page2.png", "a/page10.png"], ["b/page2.png", "b/page10.png"]])
        success = [row for row in manifest["items"] if row["status"] == "done"]
        self.assertEqual([row["output"]["source_position"] for row in success], [1, 2, 1, 2])
        for row in manifest["items"]:
            self.assertEqual("output" in row, row["status"] == "done")
        with self.assertRaises(FileExistsError):
            publish_batch_volumes(self.job, output)
        self.assertEqual(path.read_bytes(), before)

    def test_photo_keeps_blank_page_and_word_failure_leaves_no_partial_publication(self):
        make_picture(self.sources / "page1.png", "red")
        make_picture(self.sources / "page2.png", "white")
        create_job(self.sources, self.job)

        def recognize(engine, image, **options):
            if image.getpixel((0, 0)) == (255, 255, 255):
                return ScanAttempt(image, Scan(image, Rect(0, 0, *image.size), (), 0), 0,
                                   quality_result("blank"))
            return pretend_ocr(engine, image, **options)

        with patch("folder_batch.recognize_page", side_effect=recognize):
            run_job(self.job, object())
        output = self.root / "word"
        with self.assertRaisesRegex(ValueError, "page2.png"):
            publish_batch_volumes(self.job, output, file_format="docx", page_limit=1)
        self.assertFalse(output.exists())
        out = self.root / "photo"
        result = publish_batch_volumes(self.job, out, file_format="pdf", page_limit=1)
        for volume in result["volumes"]:
            with (out / volume["file"]).open("rb") as stream:
                self.assertEqual(len(PdfReader(stream).pages), 1)
        self.assertEqual(result["counts"]["done"], 2)

    def test_word_and_rebuilt_pdf_use_the_existing_text_export(self):
        make_picture(self.sources / "page.png", "red")
        create_job(self.sources, self.job)
        with patch("folder_batch.recognize_page", side_effect=pretend_ocr):
            run_job(self.job, object())
        docx = publish_batch_volumes(self.job, self.root / "word", file_format="docx")["volumes"][0]["file"]
        text = "\n".join(p.text for p in Document(self.root / "word" / docx).paragraphs)
        self.assertIn("原识别结果", text)
        result = publish_batch_volumes(self.job, self.root / "clean", file_format="pdf", pdf_style="clean")
        self.assertEqual(result["volumes"][0]["source_pages"], 1)

    def test_oversized_source_gets_its_own_volume(self):
        items = [{"status": "done", "pixels": size} for size in (8, 16, 3, 4)]
        grouped = list(group_entries(items, 3, 10))
        self.assertEqual([(len(group), pixels) for group, pixels in grouped], [(1, 8), (1, 16), (2, 7)])

    def test_parallel_completion_leaves_the_export_snapshot_unchanged(self):
        make_picture(self.sources / "page1.png", "red")
        make_picture(self.sources / "page2.png", "blue")
        create_job(self.sources, self.job)

        def stop_at_second(relative):
            if relative == "page2.png":
                raise RuntimeError("interrupt")

        def finish_while_exporting(db, entries, target, **options):
            run_job(self.job, object())
            write_volume(db, entries, target, **options)

        output = self.root / "snapshot"
        with patch("folder_batch.recognize_page", side_effect=pretend_ocr):
            with self.assertRaisesRegex(RuntimeError, "interrupt"):
                run_job(self.job, object(), progress=stop_at_second)
            with patch("batch_volumes.write_volume", side_effect=finish_while_exporting):
                publish_batch_volumes(self.job, output)
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(job_status(self.job)["counts"]["done"], 2)
        self.assertEqual([entry["status"] for entry in manifest["items"]], ["done", "pending"])
        self.assertEqual(manifest["volumes"][0]["source_pages"], 1)
