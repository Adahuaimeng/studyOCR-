"""Run the ten-batch stage 4.5 acceptance matrix with real local OCR."""

from argparse import ArgumentParser
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter

from docx import Document
from PIL import Image, ImageDraw, ImageEnhance, ImageFont

from batch_jobs import folder_images, pending_indices, run_batch
from document_preview import DocumentExport
from handout import HandoutOptions
from ocr_core import LocalOcr, Rect, Scan, TextKind, TextLine, open_image
from page_preprocess import Preprocessing
from study import (BlockFormat, Extraction, StructuredBlock, StudyDraft, StudyPage, image_key, read_draft,
                   set_reviewed_lines, source_path_key, write_draft)
from tests.baseline import BLOCKING_CODES, pdf_text, require


PRINTED = (
    ("第一章 项目说明", ("统一整理纸质材料", "记录原始来源信息", "核对最终电子文档")),
    ("第二章 归档流程", ("文件按照日期归档", "页面需要逐项核对", "归档结果统一保存")),
    ("第三章 阅读顺序", ("左侧列出计划目标", "安排现场核对任务", "填写工作完成记录",
                     "右侧汇总实际结果", "核实页面排列顺序", "检查说明内容完整")),
    ("第四章 数据清单", ("统计材料数量变化", "核对清单项目名称", "保存整理后的记录")),
    ("第五章 校对记录", ("文字逐项完成校对", "疑难内容保留来源", "整理结果便于检索")),
    ("第六章 工作报告", ("汇总本次工作进展", "反馈文件处理情况", "保存最终工作报告")),
    ("第七章 页面汇总", ("整理第一页的资料", "复核各项处理状态", "导出文档供后续查看")),
)
FOLLOWUP = ("第八章 后续记录", ("第二页记录复核结果", "按照顺序保存材料", "登记处理完成日期"))
GRID = Rect(105, 532, 948, 789)
CONFIRMED = "已经人工确认的段落"


def print_page(heading, markers, *, index=0, columns=False, table=False):
    font = Path(os.environ["WINDIR"]) / "Fonts" / "msyh.ttc"
    title = ImageFont.truetype(str(font), 62)
    body = ImageFont.truetype(str(font), 37)
    paper = Image.new("RGB", (1080, 1320), (255 - index % 7, 255 - index % 7, 255 - index % 7))
    draw = ImageDraw.Draw(paper)
    draw.text((80, 120), heading, font=title, fill="black")
    for row, text in enumerate(markers):
        left = 580 if columns and row >= 3 else 85 + 9 * (index % 3)
        top = 285 + (row % 3) * 86
        draw.text((left, top), text, font=body, fill="black")
    if table:
        draw.rectangle((GRID.left, GRID.top, GRID.right, GRID.bottom), outline="black", width=4)
        for x in (385, 667):
            draw.line((x, GRID.top, x, GRID.bottom), fill="black", width=3)
        for y in (617, 702):
            draw.line((GRID.left, y, GRID.right, y), fill="black", width=3)
        for i, value in enumerate(("名称", "数量", "单位", "文档", "12", "份", "照片", "25", "张")):
            draw.text((GRID.left + 22 + (i % 3) * 281, GRID.top + 15 + (i // 3) * 85),
                      value, font=body, fill="black")
    return paper


def make_batches(root, samples):
    batches = []
    for index, (heading, markers) in enumerate(PRINTED):
        folder = root / f"print-{index + 1}"
        folder.mkdir()
        print_page(heading, markers, index=index, columns=index == 2, table=index == 3).save(folder / "1.png")
        expected = [(heading, markers)]
        if index == 6:
            print_page(*FOLLOWUP, index=7).save(folder / "2.png")
            expected.append(FOLLOWUP)
        batches.append((folder, expected, GRID if index == 3 else None))
    low = root / "low-light"
    low.mkdir()
    if samples:
        spread = open_image(samples / "带书脊阴影.jpg")
        cut = round(spread.width * .5075)
        for i, box in enumerate((Rect(0, 0, cut, spread.height), Rect(cut, 0, spread.width, spread.height)), 1):
            crop = box.crop(spread)
            crop.thumbnail((1300, 1300))
            ImageEnhance.Brightness(crop).enhance(.72).save(low / f"{i}.png")
    else:
        ImageEnhance.Brightness(print_page(*PRINTED[0])).enhance(.45).save(low / "1.png")
    mixed = root / "mixed-direction"
    mixed.mkdir()
    print_page(*PRINTED[1]).rotate(90, expand=True).save(mixed / "1.png")
    (mixed / "2.jpg").write_bytes(b"not an image")
    print_page(*PRINTED[2]).rotate(180, expand=True).save(mixed / "3.png")
    duplicates = root / "duplicate-blank"
    duplicates.mkdir()
    print_page(*PRINTED[4]).save(duplicates / "1.png")
    copyfile(duplicates / "1.png", duplicates / "2.png")
    Image.new("RGB", (1080, 1320), "white").save(duplicates / "3.png")
    return batches + [(low, None, None), (duplicates, None, None), (mixed, None, None)]


def import_inputs(folder):
    draft, failures, keys = StudyDraft(), {}, set()
    paths = folder_images(folder)
    before = {path: sha256(path.read_bytes()).digest() for path in paths}
    for path in paths:
        try:
            image = open_image(path)
        except (OSError, ValueError) as error:
            failures[path.name] = str(error).replace(repr(str(path)), path.name).replace(str(path), path.name)
            continue
        key = image_key(image)
        draft.pages.append(StudyPage(path.name, image, duplicate=key in keys, input_path_key=source_path_key(path)))
        keys.add(key)
    require(len(paths) == len(draft.pages) + len(failures), "Input was omitted without status")
    return draft, failures, before


def run_and_recover(draft, indices, engine, directory, *, stop=False):
    cancel = Event()
    journal = None

    def report(event):
        nonlocal journal
        if event[0] == "journal":
            journal = event[1]
        elif event[0] == "page" and stop:
            cancel.set()

    run_batch(draft, indices, engine, directory, cancel, report, mixed=True, handwriting=False)
    return journal.recover()


def structure_failures(word, report, sources, expected, grid):
    normalize = lambda value: "".join(value.split())
    doc = Document(word)
    headings = [normalize(p.text) for p in doc.paragraphs if p.style.name.startswith("Heading")]
    body = normalize("\n".join(p.text for p in doc.paragraphs))
    failures, previous = [], -1
    for title, markers in expected:
        if normalize(title) not in headings:
            failures.append(f"标题未进入导航 · {title}")
        for marker in markers:
            pos = body.find(normalize(marker), previous + 1)
            if pos < 0:
                failures.append(f"正文缺失或顺序异常 · {marker}")
            else:
                previous = pos
    if grid is not None:
        crop = any(box.width * box.height >= grid.width * grid.height * .72
                   for page in sources["pages"] for asset in page["assets"]
                   if (box := grid.intersection(Rect(*asset["bounds"]))) is not None)
        if not crop and not doc.tables:
            failures.append("必要表格未保留")
    failures.extend(issue["code"] for issue in report.issues if issue["code"] in BLOCKING_CODES)
    return failures


def run_case(folder, expected, grid, engine, scratch):
    draft, invalid, originals = import_inputs(folder)
    ids = [page.id for page in draft.pages]
    inputs = [page.name for page in draft.pages]
    if folder.name == "low-light":
        for page in draft.pages:
            page.preprocessing = Preprocessing(shadow=True)
    start = perf_counter()
    use_resume = folder.name == "duplicate-blank"
    if use_resume:
        first = draft.pages[0]
        line = TextLine(Rect(95, 285, 440, 327), "文字逐项完成校对", .99, TextKind.PRINTED)
        first.scan = Scan(first.image, first.bounds, (line,), 0)
        set_reviewed_lines(first, (replace(line, text=CONFIRMED),))
        draft = run_and_recover(draft, range(len(ids)), engine, scratch, stop=True)
        require(draft.pages[1].scan is None and draft.pages[2].scan is None, "Stop did not preserve pending work")
        indices = pending_indices(draft)
        require(indices == [1, 2], "Resume would rerun or skip an unexpected page")
    else:
        indices = pending_indices(draft)
    draft = run_and_recover(draft, indices, engine, scratch)
    draft_path = scratch / f"{folder.name}.ocrproj"
    write_draft(draft, draft_path)
    draft = read_draft(draft_path)
    require([page.id for page in draft.pages] == ids and all(page.quality for page in draft.pages),
            "Page identity or status lost after save and reopen")
    if use_resume:
        require(any(line.text == CONFIRMED for line in draft.pages[0].scan.lines)
                and draft.pages[1].duplicate and draft.pages[2].quality["status"] == "blank",
                "Confirmation, duplicate flag or blank status was lost")
    if invalid:
        require(list(invalid) == ["2.jpg"] and [p.rotation for p in draft.pages] == [90, 180],
                f"Fault isolation or mixed rotation failed: {[p.rotation for p in draft.pages]}")
    if folder.name == "low-light":
        require(all(page.scan and page.scan.lines for page in draft.pages), "Low-light OCR produced no text")
    require(all(draft.protects_source(path) for path in originals if path.name in inputs), "Source protection was lost")
    faults = []
    photo, word = (scratch / f"{folder.name}{ext}" for ext in (".pdf", ".docx"))
    photos = tuple(page.photo_sheet() for page in draft.document_pages())
    DocumentExport(photo.name, photos, Extraction.ALL, True, True).write(photo)
    require(len(pdf_text(photo)) == len(ids), "Photo export omitted a page or changed page count")
    if expected:
        sheets = draft.document_sheets("pages")
        sources = []
        try:
            report = DocumentExport(word.name, sheets, Extraction.ALL, False, True,
                                    HandoutOptions("批次验收"), require_all_sources=True).with_content().write(
                                        word, capture_sources=sources.append)
        except ValueError as error:
            faults = [str(error)]
        else:
            require([page["source_id"] for page in sources[0]["pages"]] == ids, "Word source order changed")
            faults = structure_failures(word, report, sources[0], expected, grid)
    require(all(sha256(path.read_bytes()).digest() == digest for path, digest in originals.items()),
            "An input was changed")
    return {"batch": folder.name, "input_pages": inputs, "invalid_inputs": invalid,
            "statuses": [page.quality["status"] for page in draft.pages],
            "structure_failures": faults if expected else None, "seconds": round(perf_counter() - start, 2)}


def save_examples(scratch, output, sample):
    word = output / "示例-A4讲义.docx"
    if sample == "print-4":
        # The release example also demonstrates explicit table confirmation. Scoring already used raw OCR.
        draft = read_draft(scratch / "print-4.ocrproj")
        draft.pages[0].blocks += (StructuredBlock(GRID, TextKind.PRINTED, BlockFormat.TABLE,
                                                "[表头]\n名称|数量|单位\n文档|12|份\n照片|25|张"),)
        DocumentExport(word.name, draft.document_sheets("pages"), Extraction.ALL, False, True,
                       HandoutOptions("批次验收")).write(word)
        require(len(Document(word).tables) == 1, "Editable table missing from representative Word")
    else:
        copyfile(scratch / f"{sample}.docx", word)
    copyfile(scratch / f"{sample}.pdf", output / "示例-可搜照片.pdf")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New directory for the acceptance report and saved examples")
    parser.add_argument("--samples", type=Path, help="Optional local sample directory with 带书脊阴影.jpg")
    args = parser.parse_args()
    args.output.mkdir()
    results = []
    engine = LocalOcr()
    with TemporaryDirectory(prefix="studyocr45-") as folder:
        scratch = Path(folder)
        for case in make_batches(scratch, args.samples):
            data = run_case(*case, engine, scratch)
            results.append(data)
            print(json.dumps(data, ensure_ascii=False), flush=True)
        printed = [result for result in results if result["structure_failures"] is not None]
        passed = [result["batch"] for result in printed if not result["structure_failures"]]
        sample = "print-4" if "print-4" in passed else next(iter(passed), None)
        if sample:
            save_examples(scratch, args.output, sample)
    report = {"batches": results, "representative_case": sample,
              "representative_table_confirmed": sample == "print-4",
              "clear_printed": {"passed": len(passed), "total": len(printed), "rate": len(passed) / len(printed)}}
    (args.output / "验收结果.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    require(len(results) == 10 and report["clear_printed"]["rate"] >= .85,
            "Stage gate failed: expected ten batches and at least 85% clear-printed structure usability")


if __name__ == "__main__":
    main()
