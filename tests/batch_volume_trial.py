"""Windows workload trial. Install psutil separately to collect peak working set."""

from argparse import ArgumentParser
import json
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader

from folder_batch import run_job
from study import read_draft
from tests.test_folder_batch import pretend_ocr


def picture(path, number, *, large=False, rotated=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    size = (3600, 3000) if large else (360, 180)
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    font_size = 74 if large else 20
    font = ImageFont.truetype("arial.ttf", font_size)
    draw.text((20, 25), f"PAGE {number:04d}\nStudyOCR batch test", font=font, fill="black")
    draw.point((0, 0), fill=(number >> 8, number % 256, 110))
    angle = (number % 4) * 90 if rotated else 0
    if angle:
        image = image.rotate(angle, expand=True)
    image.save(path)


def disk_usage(root):
    total = 0
    for path in root.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except FileNotFoundError:
            continue
    return total


def run(root, *args, interrupt=None, simulate=False, check=True):
    import psutil

    out, err = root / "command.json", root / "command.log"
    cmd = [sys.executable, "-X", "utf8", "-m", "tests.batch_volume_trial", "--simulate", *args] if simulate else [
        sys.executable, "-X", "utf8", "-m", "ocr_cli", "batch", *args]
    started = monotonic()
    peak, disk = 0, disk_usage(root)
    killed = False
    disk_due = 0.0
    with out.open("wb") as stdout, err.open("wb") as stderr:
        with subprocess.Popen(cmd, stdout=stdout, stderr=stderr) as child:
            proc = psutil.Process(child.pid)
            while child.poll() is None:
                try:
                    peak = max(peak, proc.memory_info().peak_wset)
                except psutil.NoSuchProcess:
                    break
                now = monotonic()
                if now >= disk_due:
                    disk = max(disk, disk_usage(root))
                    disk_due = now + 0.75
                if interrupt and interrupt.encode("utf-8") in err.read_bytes():
                    child.kill()
                    killed = True
                    break
                if now - started > 900:
                    child.kill()
                    raise TimeoutError(cmd)
                sleep(0.05)
            code = child.wait()
    if check and not killed and code:
        raise RuntimeError(err.read_text(encoding="utf-8", errors="replace"))
    if interrupt:
        assert killed and code != 0
    usage = {"seconds": round(monotonic() - started, 2), "peak_working_set_bytes": peak,
             "peak_sampled_trial_disk_bytes": max(disk, disk_usage(root))}
    return (json.loads(out.read_text(encoding="utf-8")) if code == 0 else None), usage


def verify(root, summary, *, formats):
    manifest = json.loads((root / summary["manifest"]).read_text(encoding="utf-8"))
    successful = [item for item in manifest["items"] if item["status"] == "done"]
    assert len(successful) == manifest["counts"]["done"]
    assert len({item["page_id"] for item in successful}) == len(successful)
    cursor = 0
    for volume in manifest["volumes"]:
        file = root / volume["file"]
        items = successful[cursor:cursor + volume["source_pages"]]
        cursor += len(items)
        assert len(items) == volume["source_pages"]
        assert [i["output"]["source_position"] for i in items] == list(range(1, len(items) + 1))
        assert all(i["output"]["file"] == volume["file"] for i in items)
        if formats == "ocrproj":
            assert [(page.name, page.id) for page in read_draft(file).pages] == [
                (item["relative"], item["page_id"]) for item in items]
        else:
            with file.open("rb") as stream:
                assert len(PdfReader(stream).pages) == len(items)
    assert cursor == len(successful)
    assert all("output" not in item for item in manifest["items"] if item["status"] != "done")
    return {"volumes": len(manifest["volumes"]), "counts": manifest["counts"], "verified_source_pages": cursor}


def trial(root, *, scale):
    root.mkdir()
    inputs = root / "inputs"
    report = {}
    for number in range(1, scale + 1):
        # The first two directories hold different inputs with identical base names.
        name = f"page-{(number - 1) % (scale // 2) + 1:04d}.png"
        path = inputs / ("a" if number <= scale // 2 else "b") / name
        if scale == 100 and number > 96:
            path.write_bytes(b"corrupt image")
        else:
            picture(path, number, large=scale == 100 and number in range(30, 38), rotated=scale == 100)
    job = str(root / "trial.ocrbatch")
    _, report["init"] = run(root, "init", str(inputs), "--recursive", "--mode", "printed",
                            "--rotation", "auto" if scale == 100 else "keep", "--job", job)
    if scale == 100:
        _, report["terminated_run"] = run(root, "run", job, "--progress", interrupt="a/page-0017.png")
        interrupted, _ = run(root, "status", job)
        assert interrupted["counts"] == {"pending": 84, "done": 16, "failed": 0, "duplicate": 0}, interrupted["counts"]
        result, report["resume"] = run(root, "run", job)
        assert result["counts"] == {"pending": 0, "done": 96, "failed": 4, "duplicate": 0}, result["counts"]
        assert [i["page_id"] for i in interrupted["items"][:16]] == [i["page_id"] for i in result["items"][:16]]
        assert all(i["attempts"] == 1 for i in result["items"])
        failed = next(i for i in result["items"] if i["status"] == "failed")
        picture(inputs / failed["relative"], 2000)
        result, report["retry"] = run(root, "run", job, "--failed-only", "--item", str(failed["id"]))
        assert result["counts"]["done"] == 97 and result["counts"]["failed"] == 3
        assert result["items"][failed["id"] - 1]["attempts"] == 2
        assert all(item["message"] for item in result["items"] if item["status"] == "failed")
        report["interrupted"] = interrupted["counts"]
    else:
        result, report["simulated_recognition"] = run(root, job, simulate=True)
        assert result["counts"] == {"pending": 0, "done": scale, "failed": 0, "duplicate": 0}, result["counts"]
    assert len(result["items"]) == scale
    expected = ("ocrproj", "pdf") if scale == 100 else ("ocrproj",)
    for fmt in expected:
        out = root / fmt
        exported, report[f"write_{fmt}"] = run(root, "volumes", job, "--output", str(out), "--format", fmt,
                                               "--pages-per-volume", "45" if scale == 1000 else "25")
        report[fmt] = verify(out, exported, formats=fmt)
        preserved = (out / exported["manifest"]).read_bytes()
        failed, _ = run(root, "volumes", job, "--output", str(out), "--format", fmt, check=False)
        assert failed is None and (out / exported["manifest"]).read_bytes() == preserved
    report["items"] = scale
    report["no_overwrite"] = True
    report["job_bytes"] = Path(job).stat().st_size
    (root / "acceptance.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?")
    parser.add_argument("--scale", type=int, choices=(100, 1000), default=100)
    parser.add_argument("--simulate", type=Path)
    args = parser.parse_args()
    if args.simulate:
        with patch("folder_batch.recognize_page", side_effect=pretend_ocr):
            print(json.dumps(run_job(args.simulate, object())))
    elif args.directory:
        trial(args.directory.resolve(), scale=args.scale)
    else:
        parser.error("provide an unused output directory")
