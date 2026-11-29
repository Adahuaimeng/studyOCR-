"""Compare fixed local layout candidates on calibration pages only."""

from argparse import ArgumentParser
from importlib.metadata import version
from itertools import combinations
from pathlib import Path
from statistics import median
from time import perf_counter
from types import SimpleNamespace

from ocr_core import LocalOcr, Rect, Scan, TextKind, TextLine
from ocr_quality import recognize_page
from page_structure import page_layout, text_blocks
from tests.archive_structure_benchmark import bands, matches, reference_pairs
from tests.rule_baseline import load, load_page, measure, rates, sha256, verify_inputs, write


MODELS = {"cdla": ("PP-Layout-CDLA", "PP_LAYOUT_CDLA",
                   "25b1f27ec56aa932a48f30cbd6293c358a156280f4b20b0a973bab210c39f62c"),
          "v3": ("PP-DocLayoutV3", "PP_DOC_LAYOUTV3",
                 "250dbad1dfb9e4983fab75e1bf5085cd56ec3f41d5c7d0f8623ec74856e7aa67")}
MODEL_THRESHOLD = 0.50
LABELS = {"text": "paragraph", "title": "heading", "doc_title": "heading", "paragraph_title": "heading",
          "figure_caption": "caption", "table_caption": "caption", "figure_title": "caption",
          "equation": "formula", "display_formula": "formula", "inline_formula": "formula"}
KNOWN_PAGES = {"21": (2, 5, 7), "22": (2, 5, 7)}


def detected_blocks(detector, image, *, native_order=False):
    result = detector(image)
    frame = Rect(0, 0, *image.size)
    records = []
    for raw, label, score in zip(result.boxes or [], result.class_names or [], result.scores or [], strict=True):
        if score < MODEL_THRESHOLD:
            continue
        bounds = Rect(*(round(value) for value in raw)).intersection(frame)
        if bounds:
            records.append(TextLine(bounds, "", score, TextKind.PRINTED, role=LABELS.get(label, label)))
    if native_order:
        return tuple(records)
    return page_layout(Scan(image, frame, tuple(records), 0)).reading_order


def area(box):
    return box.width * box.height


def owning_region(line, regions):
    best = None
    overlap = 0.5
    for index, bounds in enumerate(regions):
        hit = bounds.intersection(line.bounds)
        if hit and (weight := area(hit) / area(line.bounds)) > overlap:
            best, overlap = index, weight
    return best


def reorder_detected(lines, model):
    # Reorder matching OCR lines only. Preserve unmatched slots and every line.
    positive = [block.bounds for block in model if block.role in ("paragraph", "heading", "caption", "formula")]
    matches = [(index, group) for index, line in enumerate(lines)
               if (group := owning_region(line, positive)) is not None]
    ordered = sorted(matches, key=lambda hit: (hit[1], lines[hit[0]].bounds.top, lines[hit[0]].bounds.left))
    result = list(lines)
    for (slot, _), (original, _) in zip(matches, ordered, strict=True):
        result[slot] = lines[original]
    return tuple(result)


def pairs_f1(lines, target, proposed):
    true_regions = [owning_region(line, target) for line in lines]
    predicted = [owning_region(line, proposed) for line in lines]
    expected_pairs, proposed_pairs, matches = 0, 0, 0
    for i, j in combinations(range(len(lines)), 2):
        if true_regions[i] is None or true_regions[j] is None:
            continue
        expected = true_regions[i] == true_regions[j]
        observed = predicted[i] is not None and predicted[i] == predicted[j]
        expected_pairs += int(expected)
        proposed_pairs += int(observed)
        matches += int(expected and observed)
    total = expected_pairs + proposed_pairs
    return {"reference": expected_pairs, "predicted": proposed_pairs, "correct": matches,
            "f1": round(2 * matches / total, 6) if total else None}


def region_record(block, extent):
    return {"label": block.role,
            "bounds": [round(value * 10000 / span) for value, span in zip(
                (block.bounds.left, block.bounds.top, block.bounds.right, block.bounds.bottom), extent * 2)]}


def calibration(sample, root, ocr, predict):
    image = load_page(root / sample["path"], sample["page"])
    attempt = recognize_page(ocr, image, rotation="keep")
    layout = page_layout(attempt.scan)
    rule = text_blocks(layout)
    started = perf_counter()
    model = predict(image)
    model_seconds = perf_counter() - started
    item = dict(sample, tasks=["layout"])
    expected = [Rect(*(round(v * span / 10000) for v, span in zip(block["bounds"], image.size * 2)))
                for block in item["reference"]["layout"]["blocks"]]
    result = {"id": item["id"], "model_seconds": round(model_seconds, 4)}
    for name, blocks in (("rule", rule), ("candidate", model)):
        values = measure(item, {"layout": [region_record(block, image.size) for block in blocks]})
        result[name] = {"counts": dict(values), "rates": rates(values),
                        "grouping": pairs_f1(layout.reading_order, expected, [block.bounds for block in blocks])}
    return result


def order_scores(lines, pairs):
    proxy = SimpleNamespace(blocks=[SimpleNamespace(kind="body", bounds=line.bounds) for line in lines])
    counts = {"pairs": len(pairs), "correct": 0, "comparable": 0}
    for _, first, second in pairs:
        a, b = matches(proxy, first), matches(proxy, second)
        counts["comparable"] += int(a is not None and b is not None)
        counts["correct"] += int(a is not None and b is not None and a < b)
    return counts


def papers(root, ocr, predict):
    import pymupdf

    rows = []
    for ident, pages in KNOWN_PAGES.items():
        [path] = list(root.rglob(f"{ident}_*.pdf"))
        with pymupdf.open(path) as pdf:
            for number in pages:
                image = load_page(path, number)
                start = perf_counter()
                attempt = recognize_page(ocr, image, rotation="keep")
                original = page_layout(attempt.scan).reading_order
                rule_seconds = perf_counter() - start
                start = perf_counter()
                reordered = reorder_detected(original, predict(image))
                elapsed = perf_counter() - start
                pairs = reference_pairs(pdf[number - 1], bands(ident, number), image.size)
                rows.append({"document": ident, "page": number, "rule_seconds": round(rule_seconds, 4),
                             "model_seconds": round(elapsed, 4), "ocr_lines": len(original),
                             "changed_line_order": original != reordered,
                             "rule": order_scores(original, pairs), "candidate": order_scores(reordered, pairs)})
    return rows


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--candidate", choices=MODELS, default="cdla")
    parser.add_argument("--dataset", type=Path, default=Path("tests/fixtures/rule_baseline_v1.json"))
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--known-papers", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    name, model_type, model_sha = MODELS[args.candidate]
    if sha256(args.model) != model_sha:
        raise ValueError("模型 SHA-256 与试验固定版本不匹配")
    data = load(args.dataset)
    if any(sample["split"] != "calibration" for sample in data["samples"]):
        raise ValueError("本试验入口只读取校准集")
    verify_inputs(data, args.root)
    from rapid_layout import EngineType, ModelType, RapidLayout
    import psutil

    start = perf_counter()
    detector = RapidLayout(model_type=ModelType[model_type], engine_type=EngineType.ONNXRUNTIME,
                           model_dir_or_path=str(args.model), conf_thresh=MODEL_THRESHOLD)
    init_seconds = perf_counter() - start
    ocr = LocalOcr()
    native_order = args.candidate == "v3"

    def predict(image):
        return detected_blocks(detector, image, native_order=native_order)

    fixture = [calibration(sample, args.root, ocr, predict) for sample in data["samples"] if "layout" in sample["tasks"]]
    rows = papers(args.known_papers, ocr, predict) if args.known_papers else []
    memory = psutil.Process().memory_info()
    timings = sorted(row["model_seconds"] for row in (*fixture, *rows))
    write(args.output, {"model": name, "engine": "onnxruntime_cpu",
                        "native_order": native_order, "model_sha256": model_sha, "weights_bytes": args.model.stat().st_size,
                        "dependencies": {name: version(name) for name in ("rapid-layout", "onnxruntime")},
                        "threshold": MODEL_THRESHOLD, "detector_init_seconds": round(init_seconds, 4),
                        "model_seconds_median": median(timings) if timings else None,
                        "model_seconds_max": max(timings) if timings else None,
                        "process_peak_working_set_bytes": getattr(memory, "peak_wset", None),
                        "synthetic": fixture, "known_pdf_pages": rows})


if __name__ == "__main__":
    main()
