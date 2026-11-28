"""Compare detected tables against a separate PDF vector-line reference.

Optional development dependencies are PyMuPDF and apted.
Run with python -m tests.archive_table_benchmark SAMPLE_ROOT --output result.json.
"""

from argparse import ArgumentParser
from collections import defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
from statistics import mean
from unicodedata import normalize

from archive_tables import extract_tables


@dataclass
class Node:
    label: tuple
    children: tuple = ()


def structure(rows, cells):
    return Node(("table",), tuple(Node(("tr",), tuple(Node(("td", rs, cs))
                for r, _, rs, cs in cells if r == row)) for row in range(rows)))


def box(bounds):
    return bounds.left, bounds.top, bounds.right, bounds.bottom


def iou(first, second):
    x0, y0, x1, y1 = first
    a0, b0, a1, b1 = second
    intersection = max(0, min(x1, a1) - max(x0, a0)) * max(0, min(y1, b1) - max(y0, b0))
    return intersection / max(1, (x1 - x0) * (y1 - y0) + (a1 - a0) * (b1 - b0) - intersection)


def axes(cells, first, last):
    positions = sorted(float(cell[i]) for cell in cells for i in (first, last))
    points = []
    for at in positions:
        if not points or at - points[-1] > 1.4:
            points.append(at)
    return points


def normalized(text):
    return "".join(normalize("NFKC", text or "").split())


def reference(table, page):
    xs, ys = axes(table.cells, 0, 2), axes(table.cells, 1, 3)
    cells = []
    texts = []
    glyphs = [(char["origin"], char["bbox"], char["c"])
              for block in page.get_text("rawdict")["blocks"] for line in block.get("lines", ())
              for span in line["spans"] for char in span["chars"]]

    def edge(points, pos):
        return min(range(len(points)), key=lambda i: abs(points[i] - pos))

    for row, data in enumerate(table.rows):
        for col, bounds in enumerate(data.cells):
            if bounds is None:
                continue
            left, top, right, bottom = bounds
            cells.append((row, col, edge(ys, bottom) - edge(ys, top), edge(xs, right) - edge(xs, left)))
            # The reference table reader sometimes moves decimal points to the next line.
            # Sort independent PDF glyphs by baseline and x position inside the reference cell.
            content = [(y, x, value) for (x, y), (a, b, c, d), value in glyphs
                       if left < (a + c) / 2 < right and top < (b + d) / 2 < bottom]
            lines = []
            for y, x, value in sorted(content):
                if not lines or y - lines[-1][0] > 2.0:
                    lines.append((y, []))
                lines[-1][1].append((x, value))
            if value := normalized("".join(char for _, line in lines for _, char in sorted(line))):
                texts.append((bounds, value))
    return structure(table.row_count, cells), 1 + table.row_count + len(cells), texts


def run(root):
    import pymupdf
    from apted import APTED, Config

    class TableTree(Config):
        def rename(self, first, second):
            return int(first.label != second.label)

    manifest = json.loads(next(root.rglob("_tables.json")).read_text(encoding="utf-8-sig"))
    grouped = defaultdict(list)
    # These three PDFs have both original vector rules and a usable text layer.
    for record in manifest:
        if record["文件"] in {"03", "10", "16"} and record["_bbox"]:
            grouped[record["文件"]].append(record)
    results = []
    for key, records in grouped.items():
        path = next(root.rglob(f"{key}_*.pdf"))
        predictions = defaultdict(list)
        for table in extract_tables(path, sorted({item["页码"] for item in records})):
            predictions[table.page].append(table)
        with pymupdf.open(path) as doc:
            for number in sorted({item["页码"] for item in records}):
                page = doc[number - 1]
                vector = page.find_tables().tables
                scale = min(200 / 72, 2800 / max(page.rect.width, page.rect.height))
                for record in (r for r in records if r["页码"] == number):
                    expected = max(vector, key=lambda table: iou(table.bbox, record["_bbox"]), default=None)
                    if expected is None or iou(expected.bbox, record["_bbox"]) < .7:
                        continue
                    # The manifest's 16/1 entry is a cover with writing lines and no visible outer grid.
                    if (key, number) == ("16", 1):
                        continue
                    tree, count, texts = reference(expected, page)
                    expected_box = tuple(coordinate * scale for coordinate in expected.bbox)
                    candidates = predictions[number]
                    found = max(candidates, key=lambda item: iou(box(item.bounds), expected_box), default=None)
                    overlap = iou(box(found.bounds), expected_box) if found else 0
                    score = correct = 0
                    if overlap >= .5:
                        candidates.remove(found)
                        cells = [(c.row, c.column, c.rowspan, c.colspan) for c in found.cells]
                        other = structure(found.rows, cells)
                        distance = APTED(tree, other, TableTree()).compute_edit_distance()
                        score = 1 - distance / max(count, 1 + found.rows + len(cells))
                        for bounds, value in texts:
                            pixels = tuple(point * scale for point in bounds)
                            for cell in found.cells:
                                if normalized(cell.text) == value and iou(pixels, box(cell.bounds)) >= .7:
                                    correct += 1
                                    break
                    results.append({"sample": key, "page": number, "table": record["序号"],
                                    "overlap": round(overlap, 4), "teds_structure": round(score, 4),
                                    "correct_nonempty_cells": correct, "reference_nonempty_cells": len(texts)})
    return {"tables": len(results), "detected_at_iou_0_5": sum(item["overlap"] >= .5 for item in results),
            "mean_teds_structure": mean(item["teds_structure"] for item in results),
            "correct_nonempty_cells": sum(item["correct_nonempty_cells"] for item in results),
            "reference_nonempty_cells": sum(item["reference_nonempty_cells"] for item in results),
            "results": results}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("sample_root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run(args.sample_root)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(result, output, ensure_ascii=False, indent=2)
    print(json.dumps({key: value for key, value in result.items() if key != "results"}))
