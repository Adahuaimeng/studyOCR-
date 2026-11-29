"""Exercise the v1.2.0 desktop export and Agent CLI contracts."""

from argparse import ArgumentParser
from contextlib import closing
from hashlib import file_digest
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from docx import Document
from PIL import Image, ImageDraw
import pypdfium2 as pdfium

from ocr_core import Rect, Scan, TextKind, TextLine
from offline import MODELS, model_directory
from study import BlockFormat, StructuredBlock, StudyDraft, StudyPage, read_draft, write_draft


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "tests" / "fixtures" / "baseline.json"
CLI = (sys.executable, str(ROOT / "ocr_cli.py"))
CLAUSE = "重复题干文字用来验证自然跨页并保留原句。"
TAIL = "保留最后一句"
FORMULA = r"\dfrac{a^{2}}{b}\geq 0"
BLOCKING_CODES = {"overflow", "overlap", "blank_page", "missing_object", "missing_anchor",
                  "missing_glyph", "paper_size"}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(path):
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def write_json(path, data):
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")


def call(cli, *args, expected_exit=0, profile=None):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    if profile:
        env["LOCALAPPDATA"] = str(profile)
    result = subprocess.run((*cli, *map(str, args)), cwd=ROOT, env=env, capture_output=True, timeout=300)
    require(result.returncode == expected_exit,
            f"{args[0]} exit code {result.returncode}: {result.stderr.decode('utf-8', 'replace')[-1200:]}")
    if expected_exit:
        require(not result.stdout, "Failed CLI call unexpectedly wrote stdout")
    payload = json.loads((result.stderr if expected_exit else result.stdout).decode("utf-8"))
    require(payload["schema_version"] == 1, "Unexpected Agent API version")
    return payload


def check_legacy(manifest, directory):
    verified = []
    for fixture in manifest["legacy"]:
        source = ROOT / fixture["path"]
        initial = call(CLI, "inspect", source, "--no-figures")
        require(sorted(initial) == manifest["inspect_keys"], "Default inspect top-level keys changed")
        page, = initial["pages"]
        require(sorted(page) == manifest["inspect_page_keys"], "Default inspect page keys changed")
        require(page["page_id"] == fixture["page_id"] and page["name"] == fixture["name"],
                f"{source.name}: historic page identity changed")
        require([line["text"] for line in page["lines"]] == fixture["lines"],
                f"{source.name}: historic OCR content or order changed")
        original_lines = page["lines"]
        first = original_lines[0]
        patch = directory / f"{source.stem}-edits.json"
        edited = directory / f"{source.stem}-edited.ocrproj"
        revised = first["text"] + " 已复核"
        write_json(patch, {"schema_version": 1, "edits": [{"line_id": first["line_id"], "text": revised}]})
        call(CLI, "edit", source, "--edits", patch, "--output", edited, "--no-figures")
        reopened, = call(CLI, "inspect", edited, "--no-figures")["pages"]
        require(reopened["page_id"] == page["page_id"] and reopened["scan_area"] == page["scan_area"],
                f"{source.name}: identity or scan region lost after edit")
        updated_lines = reopened["lines"]
        require(updated_lines[0]["text"] == revised and updated_lines[0]["line_id"] != first["line_id"]
                and updated_lines[0]["bounds"] == first["bounds"] and updated_lines[1:] == original_lines[1:],
                f"{source.name}: edit was lost or modified unrelated lines")
        protected = directory / f"{source.stem}-protected.pdf"
        unused = directory / f"{source.stem}-unused.docx"
        sentinel = b"existing file"
        protected.write_bytes(sentinel)
        call(CLI, "export", edited, "--docx", unused, "--pdf", protected, expected_exit=1)
        require(protected.read_bytes() == sentinel and not unused.exists(), "Export overwrote or partially published")
        require(digest(source) == fixture["sha256"], f"{source.name}: source workbook was modified")
        verified.append(source.name)
    return verified


def make_long_draft(path):
    image = Image.new("RGB", (820, 1120), "white")
    draw = ImageDraw.Draw(image)
    draw.ellipse((530, 595, 590, 640), outline="navy", width=3)
    full = Rect(0, 0, *image.size)
    printed = TextKind.PRINTED
    bounds = Rect(70, 100, 742, 135)
    text = "例题原图文字"
    line = TextLine(bounds, text, .98, printed)
    page = StudyPage("合成跨页.png", image, id="baseline-long", scan=Scan(image, full, (line,), 0),
                     handout_title="基线长段测试")
    rich = "例1 " + CLAUSE * 180 + "行内分式 $" + FORMULA + "$ 随后正文。" + CLAUSE * 180 + TAIL
    page.blocks = (
        StructuredBlock(bounds, printed, BlockFormat.INLINE, rich),
        StructuredBlock(Rect(70, 510, 740, 740), printed, BlockFormat.TABLE,
                        "[表头]\n类别|结构\n公式|$x^{2}$\n保留|@crop(670,350,790,600)"),
    )
    write_draft(StudyDraft([page]), path)


def pdf_text(path, *, footer=False):
    pages = []
    with pdfium.PdfDocument(path) as pdf:
        for index in range(len(pdf)):
            with closing(pdf[index]) as page, closing(page.get_textpage()) as text:
                pages.append(text.get_text_bounded(top=38) if footer else text.get_text_range())
    return pages


def check_exports(directory):
    project = directory / "long.ocrproj"
    make_long_draft(project)
    plain = call(CLI, "inspect", project, "--no-figures")
    rich = call(CLI, "inspect", project, "--no-figures", "--document-flow")
    section, = rich.pop("document_flow")
    require(rich == plain, "Opt-in flow changed the default schema")
    formulas = [part for block in section["blocks"] for part in block["inlines"] if part["state"] == "confirmed"]
    source = plain["pages"][0]["lines"][0]
    require(len(formulas) == 1 and formulas[0]["latex"] == FORMULA and formulas[0]["bounds"] == source["bounds"]
            and formulas[0]["line_ids"] == [source["line_id"]], "Confirmed inline formula lost its original line")

    word, clean = directory / "long.docx", directory / "long.pdf"
    exported = call(CLI, "export", project, "--no-figures", "--docx", word, "--pdf", clean,
                    "--layout", "handout", "--cover", "--contents", "--asset-audit")
    doc = Document(word)
    whole_paragraph = any(p.text.count(CLAUSE) == 360 and TAIL in p.text and p._p.xpath(".//m:oMath")
                          for p in doc.paragraphs)
    require(whole_paragraph, "Word paragraph lost text or its editable inline formula")
    tables = doc.tables
    require(len(tables) == 1 and tables[0]._tbl.xpath(".//m:oMath")
            and tables[0]._tbl.xpath(".//w:drawing") and tables[0]._tbl.xpath(".//w:tblHeader"),
            "Word table lost its header, cell formula or source image")
    for format in ("docx", "pdf"):
        errors = BLOCKING_CODES.intersection(i["code"] for i in exported["layout_checks"][format]["issues"])
        require(not errors, f"Blocking {format} layout issues: {sorted(errors)}")

    pages = pdf_text(clean)
    body = "".join(re.sub(r"(?m)^[ \t]*\d+[ \t\r]*$", "", page) for page in pages[2:])
    normalized = re.sub(r"\s+", "", body)
    require(len(pages) >= 6 and TAIL in normalized and normalized.count(CLAUSE) == 360,
            "PDF pagination lost or duplicated long paragraph text")
    footers = [text.strip() for text in pdf_text(clean, footer=True)]
    require(footers[:3] == ["", "", "1"], f"Unexpected front matter and body footers: {footers[:3]}")
    audits = exported["asset_audit"]
    for key in ("docx", "pdf"):
        asset, = [item for item in audits[key]["assets"] if item["role"] == "table_cell"]
        require(asset["source_id"] == "baseline-long" and asset["row"] == 3 and asset["column"] == 2
                and audits[key]["replacements"][0]["retained_cells"] == [asset["asset_id"]],
                f"{key}: cell image provenance is missing")
    photo = directory / "photo.pdf"
    call(CLI, "export", ROOT / "tests/fixtures/v1.0.0.ocrproj", "--pdf", photo, "--pdf-style", "photo")
    photo_text, = pdf_text(photo)
    require("Record" in photo_text and "001" in photo_text, "Photo PDF lacks a searchable text layer")
    return {"body_pdf_pages": len(pages) - 2, "editable_formulas": len(doc._element.xpath(".//m:oMath")),
            "native_tables": len(tables), "table_cell_crop": asset["bounds"]}


def recognize(cli, case, folder, label, profile):
    images = [ROOT / item["path"] for item in case["inputs"]]
    project = folder / f"{label}.ocrproj"
    start = perf_counter()
    data = call(cli, "recognize", *images, "--rotation", "auto", "--mode", "mixed", "--project", project,
                profile=profile)
    elapsed = perf_counter() - start
    pages = data["pages"]
    rotations = [p["orientation"]["clockwise"] for p in pages]
    lines = [len(p["lines"]) for p in pages]
    require([page["name"] for page in pages] == [entry.name for entry in images], f"{label}: input order changed")
    expected = case.get("rotations")
    require(expected is None or rotations == expected, f"{label}: rotation {rotations} != {expected}")
    expected = case.get("line_counts")
    require(expected is None or lines == expected, f"{label}: OCR line counts {lines} != {expected}")
    require(all(lines) and all(p["quality"]["status"] not in ("error", "blank", "no_text") for p in pages),
            f"{label}: a sample yielded no useful recognition")
    if "line_kinds" in case:
        kinds = [sorted({line["kind"] for line in p["lines"]}) for p in pages]
        require(kinds == case["line_kinds"], f"{label}: recognized categories changed to {kinds}")
    require([p.id for p in read_draft(project).pages] == [p["page_id"] for p in pages],
            f"{label}: saved work draft changed page order")
    return {"rotations": rotations, "line_counts": lines, "seconds_to_saved_project": round(elapsed, 2),
            "probe_seconds": round(sum(p["quality"]["probe_seconds"] for p in pages), 2),
            "ocr_seconds": round(sum(p["ocr_seconds"] for p in pages), 2)}


def check_batch_export(case, folder):
    word, pdf = folder / "batch.docx", folder / "batch.pdf"
    result = call(CLI, "export", folder / "batch-cold.ocrproj", "--layout", "handout", "--cover",
                  "--contents", "--asset-audit", "--docx", word, "--pdf", pdf)
    for format in ("docx", "pdf"):
        errors = BLOCKING_CODES.intersection(issue["code"] for issue in result["layout_checks"][format]["issues"])
        require(not errors, f"Five-page input: {format} layout issues {sorted(errors)}")
        require(result["sheets"][format] == len(case["inputs"]), f"{format}: source page omitted")
    pages = pdf_text(pdf)
    assets = [item for item in result["asset_audit"]["pdf"]["assets"] if item["role"] == "picture"]
    require(len(pages) == case["handout_pdf_pages"] and len(assets) == case["handout_picture_assets"],
            f"Five-page handout: PDF pages {len(pages)}, pictures {len(assets)}")
    require(len("".join(pages[2:])) > 1000, "Five-page handout lost searchable text")
    require(len(Document(word).inline_shapes) == len(assets), "Word picture count differs from the handout")
    return {"pages": len(pages), "picture_assets": len(assets)}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--real", action="store_true", help="Run OCR on all nine public photos")
    parser.add_argument("--warm", action="store_true", help="Repeat five photos with the same direction cache")
    parser.add_argument("--portable", type=Path, help="Compare with the v1.2.0 packaged ocr-cli.exe")
    parser.add_argument("--report", type=Path, help="Write a new JSON report")
    args = parser.parse_args()
    report_path = args.report.resolve() if args.report else None
    if report_path and (report_path.exists() or not report_path.parent.is_dir()):
        parser.error("Report path must be a new file in an existing directory")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    run_ocr = args.real or args.warm or args.portable
    fixtures = list(manifest["legacy"])
    if run_ocr:
        fixtures.extend(item for case in manifest["real"] for item in case["inputs"])
    for fixture in fixtures:
        path = ROOT / fixture["path"]
        if not path.is_file():
            parser.error(f"Fixture missing: {fixture['path']}. See tests/README.md.")
        require(digest(path) == fixture["sha256"], f"Fixture changed: {fixture['path']}")
    report = {"baseline": manifest["source_tag"], "baseline_commit": manifest["source_commit"],
              "python": platform.python_version(), "system": platform.system(), "architecture": platform.machine(),
              "processor": platform.processor(), "logical_processors": os.cpu_count(),
              "dependency_versions": {name: version(name) for name in ("rapidocr", "onnxruntime", "pypdfium2")},
              "real_ocr": {}}
    with TemporaryDirectory(prefix="studyocr-baseline-") as temporary:
        folder = Path(temporary)
        report["historic_workbooks"] = check_legacy(manifest, folder)
        report["exports"] = check_exports(folder)
        if run_ocr:
            results = report["real_ocr"]
            batch, basic = manifest["real"]
            profile = folder / "cold-profile"
            results["batch_cold"] = recognize(CLI, batch, folder, "batch-cold", profile)
            if args.warm:
                results["batch_warm"] = recognize(CLI, batch, folder, "batch-warm", profile)
            results["basic_cold"] = recognize(CLI, basic, folder, "basic-cold", folder / "basic-profile")
            if args.portable:
                results["portable_cold"] = recognize((str(args.portable.resolve()),), batch, folder,
                                                      "portable-cold", folder / "portable-profile")
            report["batch_export"] = check_batch_export(batch, folder)
            models = model_directory()
            report["source_models_sha256"] = {name: digest(models / name) for name in MODELS[:2]}
    if report_path:
        write_json(report_path, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
