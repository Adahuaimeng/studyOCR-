from io import BytesIO
import os
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from PIL import Image

import scanner_capture
from folder_watch import FolderWatch, open_settled_file


def png(color):
    buffer = BytesIO()
    Image.new("RGB", (16, 20), color).save(buffer, format="PNG")
    return buffer.getvalue()


class FolderWatchTest(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def test_baseline_and_changed_files_wait_for_stability_then_import_once(self):
        photo = self.folder / "scan.png"
        photo.write_bytes(png("red"))
        watch = FolderWatch(self.folder)
        self.assertTrue(watch.poll(1000, now=0).started)
        self.assertIsNone(watch.poll(1000, now=5).image)
        photo.write_bytes(png("green"))
        self.assertIsNone(watch.poll(1000, now=6).image)
        self.assertIsNone(watch.poll(1000, now=7.9).image)
        record = watch.poll(1000, now=8)
        self.assertEqual(record.image.getpixel((0, 0)), (0, 128, 0))
        self.assertEqual(record.relative, "scan.png")
        self.assertIsNone(watch.poll(1000, now=15).image)

    def test_partial_and_corrupt_files_can_be_retried_after_content_changes(self):
        watch = FolderWatch(self.folder)
        watch.poll(1000, now=0)
        path = self.folder / "partial.png"
        data = png("blue")
        path.write_bytes(data[:24])
        self.assertFalse(watch.poll(1000, now=1).error)
        self.assertTrue(watch.poll(1000, now=3).error)
        self.assertFalse(watch.poll(1000, now=4).error)
        path.write_bytes(data)
        self.assertIsNone(watch.poll(1000, now=5).image)
        self.assertEqual(watch.poll(1000, now=7).image.size, (16, 20))

    def test_recursive_natural_order_and_capacity(self):
        sub = self.folder / "camera"
        sub.mkdir()
        top = FolderWatch(self.folder)
        nested = FolderWatch(self.folder, recursive=True)
        top.poll(1000, now=0)
        nested.poll(1000, now=0)
        (sub / "page10.png").write_bytes(png("red"))
        (sub / "page2.png").write_bytes(png("blue"))
        (sub / "file.tmp").write_bytes(png("green"))
        top.poll(1000, now=1)
        nested.poll(1000, now=1)
        self.assertIsNone(top.poll(1000, now=4).image)
        first = nested.poll(300, now=4)
        self.assertEqual(first.relative, "camera/page2.png")
        self.assertTrue(first.error)
        second = nested.poll(1000, now=4.1)
        self.assertEqual(second.relative, "camera/page10.png")
        self.assertIsNotNone(second.image)

    @skipUnless(os.name == "nt", "Windows share modes")
    def test_windows_writer_handle_blocks_even_a_decodable_image(self):
        watch = FolderWatch(self.folder)
        watch.poll(1000, now=0)
        path = self.folder / "active.png"
        with path.open("wb") as writer:
            writer.write(png("white"))
            writer.flush()
            watch.poll(1000, now=1)
            result = watch.poll(1000, now=10)
            self.assertIsNone(result.image)
            self.assertFalse(result.error)
            with self.assertRaises(BlockingIOError):
                open_settled_file(path)
        after_close = watch.poll(1000, now=11)
        if after_close.image is None:
            after_close = watch.poll(1000, now=13)
        self.assertIsNotNone(after_close.image)
        self.assertIsNone(watch.poll(1000, now=15).image)


@skipUnless(os.name == "nt", "Windows WIA")
class ScannerTest(TestCase):
    def test_success_returns_detached_image_and_removes_temporary_file(self):
        captured = []

        def transfer(target):
            target.write_bytes(png("blue"))
            captured.append(target)
            return CompletedProcess([], 0)

        with patch("scanner_capture.run_wia", side_effect=transfer):
            image = scanner_capture.scan_page(1000)
        self.assertEqual(image.getpixel((0, 0)), (0, 0, 255))
        self.assertFalse(captured[0].parent.exists())

    def test_cancel_no_device_and_missing_output(self):
        with patch("scanner_capture.run_wia", return_value=CompletedProcess([], 2)):
            self.assertIsNone(scanner_capture.scan_page(1000))
        with patch("scanner_capture.run_wia", return_value=CompletedProcess([], 3)):
            with self.assertRaisesRegex(ValueError, "没有检测到"):
                scanner_capture.scan_page(1000)
        with patch("scanner_capture.run_wia", return_value=CompletedProcess([], 0)):
            with self.assertRaisesRegex(ValueError, "没有返回图像"):
                scanner_capture.scan_page(1000)

    def test_multiple_frames_are_reported(self):
        def transfer(target):
            first = Image.new("RGB", (12, 15), "white")
            second = Image.new("RGB", (12, 15), "blue")
            first.save(target, format="TIFF", save_all=True, append_images=[second])
            return CompletedProcess([], 0)

        with patch("scanner_capture.run_wia", side_effect=transfer):
            with self.assertRaisesRegex(ValueError, "多页"):
                scanner_capture.scan_page(1000)
