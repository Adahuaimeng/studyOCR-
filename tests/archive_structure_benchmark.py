"""Measure order pairs and geometry links on the local two-paper sample set."""

from argparse import ArgumentParser
import json
from pathlib import Path
from statistics import median

from archive_fields import compact
from archive_structure import inspect_structure
from document_archive import read_archive
from ocr_core import Rect


# Points inside the visibly corresponding figure or table. Coordinates are PDF points.
FIGURES = {
    "21": [(2, 1, 430, 135), (3, 2, 306, 670), (4, 3, 186, 615), (4, 4, 430, 163),
           (6, 5, 185, 366), (6, 6, 425, 264), (7, 7, 180, 268), (7, 8, 420, 166),
           (7, 9, 420, 630), (8, 10, 425, 166)],
    "22": [(2, 1, 185, 302), (3, 2, 425, 271), (4, 3, 180, 576), (5, 4, 175, 171),
           (5, 5, 180, 546), (7, 6, 306, 587), (8, 7, 430, 184)],
}
TABLES = {"21": [(4, 1, 185, 227), (5, 2, 427, 378), (8, 3, 181, 445)],
          "22": [(6, 1, 175, 286), (7, 2, 320, 357), (8, 3, 175, 533), (8, 4, 432, 651)]}


def bands(sample, page):
    # The opening abstract, concluding full-width abstract, and artwork are visible on the rendered pages.
    special = {("21", 1): [(.22, .50, 1), (.55, .84, 2)], ("21", 3): [(.13, .72, 2)],
               ("21", 10): [(.13, .55, 2)], ("21", 11): [(.14, .48, 1)],
               ("22", 1): [(.15, .80, 1)], ("22", 7): [(.13, .225, 2), (.85, .93, 2)]}
    return special.get((sample, page), [(.13, .88, 2)])


def reference_pairs(ref, slices, size):
    width, height = ref.rect.width, ref.rect.height
    sx, sy = size[0] / width, size[1] / height
    rows = []
    for group in ref.get_text("dict")["blocks"]:
        for line in group.get("lines", ()):
            spans = line["spans"]
            text = "".join(span["text"] for span in spans)
            x0, y0, x1, y1 = line["bbox"]
            if len(compact(text)) < 17 or x1 - x0 < .14 * width or median(s["size"] for s in spans) < 8.2:
                continue
            rows.append((x0, y0, x1, y1, Rect(round(x0 * sx), round(y0 * sy),
                                               round(x1 * sx), round(y1 * sy))))

    pairs = []
    for low, high, count in slices:
        usable = [row for row in rows if low * height < (row[1] + row[3]) / 2 < high * height]
        lanes = ([row for row in usable if row[2] <= .492 * width],
                 [row for row in usable if row[0] >= .503 * width]) if count == 2 else (usable,)
        anchors = []
        for lane in lanes:
            lane.sort(key=lambda row: row[1])
            picks = [lane[number][4] for number in sorted({round((len(lane) - 1) * q) for q in (.14, .37, .62, .84)})
                     if lane]
            anchors.append(picks)
            pairs.extend(("within", a, b) for a, b in zip(picks, picks[1:]))
        if len(anchors) == 2 and min(map(len, anchors)) >= 2:
            pairs.extend(("between", a, b) for a, b in zip(reversed(anchors[0]), anchors[1]))
    return pairs


def matches(page, box):
    scores = []
    for index, item in enumerate(page.blocks):
        if item.kind not in ("body", "heading", "caption"):
            continue
        overlap = item.bounds.intersection(box)
        if not overlap:
            continue
        score = overlap.width / box.width * overlap.height / min(box.height, item.bounds.height)
        if score >= .42:
            scores.append((score, -abs(item.bounds.center_y - box.center_y), index))
    return max(scores)[-1] if scores else None


def link_check(page, kind, label, x, y):
    caption = [item for item in page.blocks if item.kind == "caption" and item.label == f"{kind}:{label}"]
    if len(caption) != 1:
        return False
    by_id = {item.id: item for item in page.blocks}
    target = by_id.get(caption[0].target)
    return (target is not None and target.kind == kind
            and target.bounds.left <= x <= target.bounds.right and target.bounds.top <= y <= target.bounds.bottom)


def run(samples, archives):
    import pymupdf

    rows, links = [], []
    for sample in FIGURES:
        source = next(samples.rglob(f"{sample}_*.pdf"))
        data = read_archive(archives / f"{sample}.ocrarchive")
        pages = inspect_structure(source, data, range(1, len(data["pages"]) + 1))
        with pymupdf.open(source) as doc:
            for page in pages:
                ref = doc[page.number - 1]
                pairs = reference_pairs(ref, bands(sample, page.number), page.size)
                record = {"sample": sample, "page": page.number,
                          "within": [0, 0], "between": [0, 0], "unmatched": 0}
                for name, first, second in pairs:
                    a, b = matches(page, first), matches(page, second)
                    record[name][0] += int(a is not None and b is not None and a < b)
                    record[name][1] += 1
                    record["unmatched"] += int(a is None or b is None)
                rows.append(record)
            for kind, records in (("figure", FIGURES[sample]), ("table", TABLES[sample])):
                for number, label, x, y in records:
                    page, ref = pages[number - 1], doc[number - 1]
                    ok = link_check(page, kind, label, x * page.size[0] / ref.rect.width,
                                    y * page.size[1] / ref.rect.height)
                    links.append({"sample": sample, "page": number, "kind": kind, "label": label, "matched": ok})
    scores = {name: [sum(record[name][i] for record in rows) for i in range(2)] for name in ("within", "between")}
    return {"pages": len(rows), "reading_order_pairs": [sum(values[i] for values in scores.values()) for i in range(2)],
            "within_column_pairs": scores["within"], "between_column_pairs": scores["between"],
            "links": {kind: [sum(row["matched"] for row in links if row["kind"] == kind),
                             sum(row["kind"] == kind for row in links)] for kind in ("figure", "table")},
            "page_results": rows, "link_results": links}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("sample_root", type=Path)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = run(args.sample_root, args.archives)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    print(json.dumps({key: value for key, value in report.items() if not key.endswith("_results")}))
