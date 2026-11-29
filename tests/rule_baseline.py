"""Freeze inputs, capture local rule predictions and score separately against annotation v1."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from hashlib import file_digest, sha256 as bytes_hash
from importlib.metadata import version
import json
from pathlib import Path
import platform
import re
import subprocess
from time import perf_counter
from unicodedata import normalize


TASKS = ("text", "layout", "table")
COHORTS = ("synthetic", "public", "private")
SPLITS = ("calibration", "holdout")
MAX_COORD = 10000
IOU_THRESHOLD = .5
INPUT_FIELDS = {"id", "document_group", "cohort", "split", "stratum", "usage", "sha256",
                "tasks", "path", "page", "crop", "mode"}


def load(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not data.get("dataset_version"):
        raise ValueError("需使用评测数据 schema_version 1")
    return data


def write(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def sha256(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def rectangle(bounds):
    if (not isinstance(bounds, list) or len(bounds) != 4
            or any(type(v) is not int or not 0 <= v <= MAX_COORD for v in bounds)
            or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]):
        raise ValueError(f"无效评测坐标：{bounds}")


def input_plan(data):
    result = {"schema_version": 1, "dataset_version": data["dataset_version"],
              "samples": [{k: v for k, v in item.items() if k in INPUT_FIELDS} for item in data["samples"]]}
    canonical = json.dumps(result, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return {**result, "input_sha256": bytes_hash(canonical.encode("ascii")).hexdigest()}


def verify_inputs(data, root):
    root = root.resolve(strict=True)
    if not isinstance(data["samples"], list) or not data["samples"]:
        raise ValueError("冻结计划至少需要一个样本")
    paths, page_counts, groups, hashes, ids = {}, {}, {}, {}, set()
    for item in data["samples"]:
        key, group, digest = item["id"], item["document_group"], item["sha256"]
        split = (item["cohort"], item["split"])
        tasks = item["tasks"]
        if key in ids or not key or not group or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(f"样本 ID 重复或记录无效：{key}")
        ids.add(key)
        if (split[0] not in COHORTS or split[1] not in SPLITS or not item["usage"] or not item["stratum"]
                or not tasks or set(tasks) - set(TASKS) or len(set(tasks)) != len(tasks)):
            raise ValueError(f"样本分组、许可或任务无效：{key}")
        if groups.setdefault(group, split) != split or hashes.setdefault(digest, (group, split)) != (group, split):
            raise ValueError(f"同一原件及其变体须留在同一数据组：{key}")
        relative = Path(item["path"])
        path = (root / relative).resolve(strict=True)
        if (relative.is_absolute() or not path.is_relative_to(root) or ".." in relative.parts
                or not path.is_file() or type(item["page"]) is not int or item["page"] < 1):
            raise ValueError(f"来源路径或页码无效：{key}")
        if "crop" in item:
            rectangle(item["crop"])
        if path not in paths:
            paths[path] = sha256(path)
        if paths[path] != digest:
            raise ValueError(f"原件 SHA-256 与冻结清单不一致：{key}")
        if path not in page_counts:
            if path.suffix.lower() == ".pdf":
                import pypdfium2

                with pypdfium2.PdfDocument(path) as pdf:
                    page_counts[path] = len(pdf)
            else:
                page_counts[path] = 1
        if item["page"] > page_counts[path]:
            raise ValueError(f"参考页码超出原件范围：{key}")


def scoring_text(text):
    # Keep case, punctuation, superscripts and leading zeros.
    return "".join(normalize("NFC", text).split())


def edits(reference, value):
    previous = list(range(len(value) + 1))
    for row, a in enumerate(reference, 1):
        current = [row]
        for col, b in enumerate(value, 1):
            current.append(min(previous[col] + 1, current[-1] + 1, previous[col - 1] + int(a != b)))
        previous = current
    return previous[-1]


def iou(a, b):
    x = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    y = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return x * y / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - x * y)


def matches(reference, prediction):
    for entry in (*reference, *prediction):
        rectangle(entry["bounds"])
    candidates = []
    for i, target in enumerate(reference):
        for j, other in enumerate(prediction):
            overlap = iou(target["bounds"], other["bounds"])
            if overlap >= IOU_THRESHOLD:
                candidates.append((-overlap, i, j))
    matched, seen = {}, set()
    for _, i, j in sorted(candidates):
        if i not in matched and j not in seen:
            matched[i] = j
            seen.add(j)
    return matched


def grid_cells(entry, *, reference=False):
    # An incomplete prediction stays in the denominator.
    rows, columns = entry["rows"], entry["columns"]
    if type(rows) is not int or type(columns) is not int or not 1 <= rows <= 200 or not 1 <= columns <= 200:
        raise ValueError("表格行列无效")
    result, covered = set(), set()
    for cell in entry["cells"]:
        row, col, height, width = cell
        if (any(type(v) is not int for v in cell) or height < 1 or width < 1
                or not 0 <= row < row + height <= rows or not 0 <= col < col + width <= columns):
            raise ValueError("表格单元格跨度无效")
        area = {(r, c) for r in range(row, row + height) for c in range(col, col + width)}
        if covered & area:
            raise ValueError("表格单元格重叠")
        covered.update(area)
        result.add(tuple(cell))
    if reference and len(covered) != rows * columns:
        raise ValueError("参考表格必须覆盖完整网格")
    return result


def measure(sample, prediction, *, agreement=False):
    result = Counter()
    reference = sample["reference"]
    for task in sample["tasks"]:
        if task not in reference:
            raise ValueError(f"缺少已声明的参考标注：{sample['id']} {task}")
        if agreement and task not in prediction:
            result[f"{task}.unrated"] += 1
            continue
        result[f"{task}.items"] += 1
        target = reference[task]
        if task == "text":
            gold = scoring_text(target)
            result["text.characters"] += len(gold)
            result["text.edits"] += edits(gold, scoring_text(prediction.get(task, "")))
        elif task == "layout":
            blocks = target["blocks"]
            indexed = {b["id"]: i for i, b in enumerate(blocks)}
            if len(indexed) != len(blocks):
                raise ValueError("参考块 ID 重复")
            proposed = prediction.get(task, [])
            matched = matches(blocks, proposed)
            if any(not re.fullmatch(r"[a-z][a-z0-9_]*", b["label"]) for b in (*blocks, *proposed)):
                raise ValueError("版面类别应使用小写 ASCII 标识")
            for block in blocks:
                result[f"layout.class.{block['label']}.reference"] += 1
            for block in proposed:
                result[f"layout.class.{block['label']}.predicted"] += 1
            for i, j in matched.items():
                if blocks[i]["label"] == proposed[j]["label"]:
                    result["layout.correct"] += 1
                    result[f"layout.class.{blocks[i]['label']}.correct"] += 1
            result["layout.reference"] += len(blocks)
            result["layout.predicted"] += len(proposed)
            result["layout.geometric_matches"] += len(matched)
            pairs = [tuple(pair) for pair in target["order"]]
            if (len({frozenset(pair) for pair in pairs}) != len(pairs)
                    or any(len(pair) != 2 or pair[0] == pair[1] for pair in pairs)):
                raise ValueError("阅读顺序对重复或引用同一块")
            result["layout.order_pairs"] += len(pairs)
            for first, second in pairs:
                a, b = matched.get(indexed[first]), matched.get(indexed[second])
                result["layout.order_comparable"] += int(a is not None and b is not None)
                result["layout.order_correct"] += int(a is not None and b is not None and a < b)
        else:
            proposed = prediction.get(task, [])
            expected_cells = [grid_cells(table, reference=True) for table in target]
            detected_cells = [grid_cells(table) for table in proposed]
            matched = matches(target, proposed)
            result["table.reference"] += len(target)
            result["table.detected"] += len(matched)
            result["table.predicted"] += len(proposed)
            result["table.reference_cells"] += sum(map(len, expected_cells))
            result["table.predicted_cells"] += sum(map(len, detected_cells))
            for i, j in matched.items():
                first, second = expected_cells[i], detected_cells[j]
                result["table.correct_cells"] += len(first & second)
                result["table.exact_grid"] += int(first == second and target[i]["rows"] == proposed[j]["rows"]
                                                 and target[i]["columns"] == proposed[j]["columns"])
    return result


def rates(counts):
    def ratio(numerator, denominator):
        return round(numerator / denominator, 6) if denominator else None

    def fraction(numerator, denominator):
        return ratio(counts[numerator], counts[denominator])

    labels = {key.split(".")[2] for key in counts if key.startswith("layout.class.")}
    return {"cer": fraction("text.edits", "text.characters"),
            "layout_f1": ratio(2 * counts["layout.correct"], counts["layout.reference"] + counts["layout.predicted"]),
            "layout_class_f1": {label: ratio(2 * counts[f"layout.class.{label}.correct"],
                                            counts[f"layout.class.{label}.reference"]
                                            + counts[f"layout.class.{label}.predicted"]) for label in sorted(labels)},
            "order_accuracy": fraction("layout.order_correct", "layout.order_pairs"),
            "order_coverage": fraction("layout.order_comparable", "layout.order_pairs"),
            "table_recall": fraction("table.detected", "table.reference"),
            "table_precision": fraction("table.detected", "table.predicted"),
            "table_exact_grid": fraction("table.exact_grid", "table.reference"),
            "table_cell_f1": ratio(2 * counts["table.correct_cells"],
                                   counts["table.reference_cells"] + counts["table.predicted_cells"])}


def score(data, predictions, *, agreement=False):
    groups, rows = defaultdict(Counter), []
    known = {sample["id"] for sample in data["samples"]}
    if set(predictions) - known:
        raise ValueError("预测结果含未知样本 ID")
    for sample in data["samples"]:
        ident = sample["id"]
        proposed = predictions.get(ident, {})
        metrics = measure(sample, proposed, agreement=agreement)
        metrics["samples"] = 1
        metrics["missing_predictions"] = int(bool(proposed.get("error")) or not set(sample["tasks"]) <= proposed.keys())
        group = f"{sample['cohort']}/{sample['split']}/{sample['stratum']}"
        groups[group].update(metrics)
        rows.append({"id": ident, "group": group, "counts": dict(metrics), "rates": rates(metrics)})
    return {"groups": {name: {"counts": dict(counts), "rates": rates(counts)} for name, counts in groups.items()},
            "samples": rows}


def load_page(path, page):
    from ocr_core import open_image

    if path.suffix.lower() == ".pdf":
        from contextlib import closing
        import pypdfium2

        with pypdfium2.PdfDocument(path) as pdf, closing(pdf[page - 1]) as pdf_page:
            with closing(pdf_page.render(scale=min(200 / 72, 2800 / max(pdf_page.get_size())))) as bitmap:
                return bitmap.to_pil().convert("RGB")
    if page != 1:
        raise ValueError("图片评测仅使用第一页")
    return open_image(path, max_pixels=40_000_000)


def capture_one(root, sample, engine):
    from archive_tables import detect_grids
    from ocr_quality import recognize_page
    from page_structure import page_layout, text_blocks

    image = load_page(root / sample["path"], sample["page"])
    if crop := sample.get("crop"):
        x, y = image.size
        image = image.crop(tuple(round(v * d / MAX_COORD) for v, d in zip(crop, (x, y, x, y))))

    def bounds(rect):
        x, y = image.size
        return [round(v * MAX_COORD / d) for v, d in zip((rect.left, rect.top, rect.right, rect.bottom),
                                                       (x, y, x, y))]

    asked = sample["tasks"]
    result = {}
    if "text" in asked or "layout" in asked:
        mode = sample.get("mode", "mixed")
        if mode not in ("mixed", "general", "handwriting"):
            raise ValueError("无效 OCR 模式")
        attempt = recognize_page(engine, image, rotation="keep", mixed=mode == "mixed",
                                 handwriting=mode == "handwriting")
        layout = page_layout(attempt.scan)
        if "text" in asked:
            result["text"] = "\n".join(line.text for line in layout.reading_order)
        if "layout" in asked:
            result["layout"] = [{"label": block.role, "bounds": bounds(block.bounds)} for block in text_blocks(layout)]
    if "table" in asked:
        result["table"] = [{"bounds": bounds(grid.bounds), "rows": grid.rows, "columns": grid.columns,
                            "cells": [[c.row, c.column, c.rowspan, c.colspan] for c in grid.cells]}
                           for grid in detect_grids(image, sample["page"])]
    return result


def model_profile():
    from offline import MODELS, model_directory

    directory = model_directory()
    return {"python": platform.python_version(), "system": platform.system(), "machine": platform.machine(),
            "git": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
            "harness_sha256": sha256(Path(__file__)),
            "dependencies": {name: version(name) for name in ("rapidocr", "onnxruntime", "pillow", "pypdfium2",
                                                             "numpy", "opencv-python-headless")},
            "models": {name: sha256(directory / name) for name in MODELS if (directory / name).is_file()}}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "capture", "score"))
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--predictions", type=Path)
    parser.add_argument("--agreement", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = load(args.dataset)
    verify_inputs(data, args.root)
    plan = input_plan(data)
    if args.action == "plan":
        result = plan
    elif args.action == "capture":
        from ocr_core import LocalOcr

        start = perf_counter()
        engine, observations = LocalOcr(), {}
        for sample in plan["samples"]:
            began = perf_counter()
            try:
                result = capture_one(args.root, sample, engine)
            except (ValueError, OSError, RuntimeError, IndexError) as error:
                result = {"error": type(error).__name__}
            observations[sample["id"]] = {**result, "seconds": round(perf_counter() - began, 4)}
        result = {"schema_version": 1, "dataset_version": data["dataset_version"],
                  "input_sha256": plan["input_sha256"], "profile": model_profile(),
                  "total_seconds": round(perf_counter() - start, 4), "predictions": observations}
    else:
        if not args.predictions:
            parser.error("score 需要 --predictions")
        captured = load(args.predictions)
        if (captured["dataset_version"] != data["dataset_version"]
                or captured["input_sha256"] != plan["input_sha256"]):
            raise ValueError("预测的输入计划与参考不一致")
        result = {"schema_version": 1, "dataset_version": data["dataset_version"],
                  "manifest_sha256": sha256(args.dataset), "predictions_sha256": sha256(args.predictions),
                  "agreement": args.agreement, **score(data, captured["predictions"], agreement=args.agreement)}
    write(args.output, result)


if __name__ == "__main__":
    main()
