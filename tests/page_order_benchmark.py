"""Reconstruct deliberately shuffled batches using existing pages from the workspace."""

from argparse import ArgumentParser
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
import random

from PIL import Image
import pypdfium2 as pdfium

from ocr_core import LocalOcr, Rect, open_image
from page_order import apply_suggestion, order_suggestion, split_order
from pdf_import import render_scan
from study import PdfOrigin, StudyDraft, StudyPage, write_draft


def pictures(root, sample, indices, scale=1):
    path = next(root.rglob(f"{sample}_*.pdf"))
    with pdfium.PdfDocument(path) as doc:
        images = []
        for number in indices:
            with closing(doc[number - 1]) as page:
                images.append(render_scan(page, scale))
        return path, len(doc), images


def normal(root, sample, indices, names):
    _, _, images = pictures(root, sample, indices)
    return [StudyPage(names(i), img) for i, img in zip(indices, images)]


def native(root, sample, indices):
    path, count, images = pictures(root, sample, indices)
    return [StudyPage(f"{path.stem} · 第 {i} 页", img,
                      pdf_origin=PdfOrigin(path.name, i, count, 72, sample))
            for i, img in zip(indices, images)]


def photographed(root, sample, count, offset=False):
    _, _, images = pictures(root, sample, range(1, count + 1))
    start = datetime(2026, 11, 28, 9)
    pages = []
    stems = ("橙", "树", "雨", "光", "岸", "风", "石", "云", "舟", "泉")
    for number, img in enumerate(images):
        captured = start + timedelta(seconds=number * 17)
        tags = Image.Exif()
        if offset:
            captured = captured.replace(tzinfo=timezone.utc).astimezone(timezone(timedelta(hours=8 - number % 2)))
            tag = captured.strftime("%z")
            tags[36881] = tag[:3] + ":" + tag[3:]
        tags[36867] = captured.strftime("%Y:%m:%d %H:%M:%S")
        photo = BytesIO()
        img.save(photo, format="JPEG", exif=tags, quality=87)
        photo.seek(0)
        pages.append(StudyPage(stems[number] + ".jpg", open_image(photo)))
    return pages


def printed(root, indices, engine):
    _, _, images = pictures(root, "21", indices, scale=200 / 72)
    pages = []
    for number, img in zip(indices, images):
        width, height = img.size
        crop = Rect(round(width * .36), round(height * .90), round(width * .64), round(height * .96))
        page = StudyPage(f"论文页{'甲乙丙丁戊己庚辛壬癸子'[number - 1]}.jpg", img)
        page.scan = engine.recognize(img, crop)
        pages.append(page)
    return pages


def run(root, project=None):
    listings = [
        ("filename_trailing", normal(root, "21", range(1, 8), lambda i: f"扫描_{i:03}.jpg")),
        ("filename_leading", normal(root, "22", range(1, 10), lambda i: f"{i:03}_论文页面.jpg")),
        ("filename_explicit", normal(root, "16", range(1, 12), lambda i: f"清单 第{i}页.jpg")),
        ("filename_plain", normal(root, "05", range(1, 10), lambda i: f"{i}.jpg")),
        ("pdf_native", native(root, "22", range(1, 10))),
        ("pdf_two_sources", native(root, "16", range(1, 7)) + native(root, "21", range(1, 6))),
        ("exif_local", photographed(root, "18", 9)),
        ("exif_offset", photographed(root, "17", 8, offset=True)),
    ]
    ocr = printed(root, range(1, 12), LocalOcr())
    listings.append(("printed_footer_ocr", ocr[1:]))
    conflict = [replace(page, name=f"扫描_{len(ocr) - index:03}.jpg") for index, page in enumerate(ocr)]
    listings.append(("printed_vs_filename", conflict))

    results = []
    for index, (case, pages) in enumerate(listings):
        source = list(pages)
        random.Random(7294 + index).shuffle(source)
        if case == "pdf_two_sources":
            first_sources = list(dict.fromkeys(page.pdf_origin.document_id for page in source))
            pages = sorted(pages, key=lambda page: (first_sources.index(page.pdf_origin.document_id),
                                                   page.pdf_origin.page))
        expected = tuple(page.id for page in pages)
        report = order_suggestion(source)
        proposal = report.orders.get(report.recommended, ())
        matched = proposal == expected
        import_order = tuple(page.id for page in source)
        excluded = expected[len(expected) // 2]
        subset = set(expected) - {excluded}
        reorder = tuple(key for key in apply_suggestion(import_order, subset, tuple(
            part for part in (proposal or import_order) if part in subset)) if key in subset)
        manual = reorder[1:2] + reorder[:1] + reorder[2:]
        cut = split_order(manual, (manual[len(manual) // 2],))
        assert set(manual) == subset and len(cut) == 2 and cut[0] + cut[1] == manual
        results.append({"case": case, "pages": len(source), "matched": matched,
                        "method": report.recommended, "conflicts": len(report.conflicts),
                        "subset_and_manual_swap": True, "volumes": list(map(len, cut))})
        if project and case == "filename_trailing":
            write_draft(StudyDraft(source, export_order=expected), project)
    sparse = order_suggestion((StudyPage("A.jpg", Image.new("RGB", (20, 20))),
                               StudyPage("B.jpg", Image.new("RGB", (20, 20)))))
    assert not sparse.recommended and sparse.conflicts
    return {"batches": len(results), "passed": sum(result["matched"] for result in results),
            "pages": sum(result["pages"] for result in results), "no_evidence_case_flagged": True,
            "batches_results": results}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("sample_root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--project", type=Path)
    args = parser.parse_args()
    report = run(args.sample_root, args.project)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False))
