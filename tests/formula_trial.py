"""Compare local rule and image-model formula candidates on isolated crops."""

import argparse
from collections import Counter
from dataclasses import asdict, dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
from time import perf_counter
from xml.etree import ElementTree


INK = "{http://www.w3.org/2003/InkML}"
COUNT = 60
DECODE_LIMIT = 96
SIZING = re.compile(r"\\(?:left|right)\s*\.|\\(?:left|right|big[lrm]?|Big[lrm]?|bigg[lrm]?|Bigg[lrm]?)(?![A-Za-z])")
TOKEN = re.compile(r"\\[A-Za-z]+|\\.|[^\s]")
ALIASES = {r"\dfrac": r"\frac", r"\tfrac": r"\frac", r"\le": r"\leq",
           r"\ge": r"\geq", r"\ne": r"\neq"}


@dataclass(frozen=True)
class Sample:
    id: str
    medium: str
    category: str
    expected: str
    image: str


def category(latex):
    flags = (
        ("large_operator", r"\\(?:sum|int|prod|lim)(?![A-Za-z])"),
        ("fraction", r"\\(?:[dt]?)frac\b"),
        ("radical", r"\\sqrt\b"),
        ("script", r"[_^]"),
        ("function", r"\\(?:cos|sin|tan|ln|log)\b|[a-zA-Z]\("),
    )
    for name, pattern in flags:
        if re.search(pattern, latex):
            return name
    return "other"


def print_samples():
    for number in range(1, COUNT // 6 + 1):
        yield rf"x+{number}={number + 3}"
        yield rf"\frac{{x+{number}}}{{{number + 2}}}=y"
        yield rf"z=\sqrt{{x+{number}}}"
        yield rf"a_{{{number}}}=x^{{{number + 1}}}"
        yield rf"f(x)=\sin({number}x)+\cos(x)"
        yield rf"\sum_{{k=1}}^{{{number + 2}}} k^{{2}}"


def print_image(latex, number):
    from matplotlib.font_manager import FontProperties
    from matplotlib.mathtext import math_to_image
    from PIL import Image, ImageOps

    fonts = ("stix", "cm", "dejavuserif")
    size = (22, 27, 33)[number // len(fonts) % 3]
    stream = BytesIO()
    math_to_image("$" + latex + "$", stream, prop=FontProperties(size=size, math_fontfamily=fonts[number % 3]),
                  dpi=220, format="png")
    with Image.open(stream) as raster:
        return ImageOps.expand(raster.convert("RGB"), border=15, fill="white")


def ink_image(traces):
    from PIL import Image, ImageDraw

    points = [point for trace in traces for point in trace]
    left, top = min(x for x, _ in points), min(y for _, y in points)
    width, height = max(x for x, _ in points) - left, max(y for _, y in points) - top
    scale = min(620 / max(width, 1), 125 / max(height, 1))
    ink = max(2, min(5, round(4 * scale ** 0.4)))
    padding = 18
    image = Image.new("RGB", (round(width * scale) + 2 * padding, round(height * scale) + 2 * padding), "white")
    draw = ImageDraw.Draw(image)
    for trace in traces:
        positions = [(round((x - left) * scale) + padding, round((y - top) * scale) + padding) for x, y in trace]
        draw.line(positions, fill="black", width=ink, joint="curve")
        for x, y in (positions[0], positions[-1]):
            radius = ink // 2
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill="black")
    return image


def real_ink(archive_path):
    with tarfile.open(archive_path) as archive:
        members = [member for member in archive if member.isfile() and "/test/" in member.name
                   and member.name.endswith(".inkml")]
        members.sort(key=lambda member: sha256(Path(member.name).stem.encode("ascii")).digest())
        count = 0
        for member in members:
            with archive.extractfile(member) as source:
                root = ElementTree.fromstring(source.read())
            labels = {node.get("type"): node.text for node in root.findall(INK + "annotation")}
            key = labels.get("sampleId") or ""
            if (labels.get("inkCreationMethod") != "human" or not labels.get("normalizedLabel")
                    or not re.fullmatch(r"[0-9a-f]{16}", key)):
                continue
            traces = [tuple(tuple(map(float, point.split()[:2])) for point in trace.text.split(",") if point.strip())
                      for trace in root.findall(INK + "trace") if trace.text]
            traces = [trace for trace in traces if trace]
            if not traces:
                continue
            yield key, labels["normalizedLabel"], ink_image(traces)
            count += 1
            if count == COUNT:
                return
        raise ValueError(f"手写测试集需要至少 {COUNT} 个有效人工样本")


def prepare(archive, folder):
    folder.mkdir(parents=True)
    images = folder / "images"
    images.mkdir()
    samples = []

    def add(key, medium, latex, image):
        path = images / f"{medium}-{key}.png"
        image.save(path)
        samples.append(Sample(key, medium, category(latex), latex, str(path.resolve())))

    for number, latex in enumerate(print_samples(), 1):
        add(f"{number:03}", "printed", latex, print_image(latex, number))
    for key, latex, image in real_ink(archive):
        add(key, "handwritten", latex, image)
    (folder / "samples.json").write_text(json.dumps([asdict(sample) for sample in samples], ensure_ascii=False),
                                         encoding="utf-8")


def candidate_worker(folder, weights):
    from importlib.metadata import version
    import numpy as np
    import yaml
    from rapid_latex_ocr import LaTeXOCR
    from rapid_latex_ocr.main import DEFAULT_CONFIG

    np.random.seed(54)
    config = yaml.safe_load(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    config["max_seq_len"] = DECODE_LIMIT
    config_path = folder / "candidate.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    model = LaTeXOCR(config_path=config_path, image_resizer_path=weights / "image_resizer.onnx",
                    encoder_path=weights / "encoder.onnx",
                    decoder_path=weights / "decoder.onnx", tokenizer_json=weights / "tokenizer.json")
    samples = json.loads((folder / "samples.json").read_text(encoding="utf-8"))
    with (folder / "candidate.jsonl").open("x", encoding="utf-8") as output:
        for sample in samples:
            start = perf_counter()
            latex, _ = model(Path(sample["image"]).read_bytes())
            output.write(json.dumps({"latex": latex, "seconds": perf_counter() - start}, ensure_ascii=False) + "\n")
            output.flush()
    print(f"candidate: rapid-latex-ocr {version('rapid-latex-ocr')}, onnxruntime {version('onnxruntime')}")


def proposal_rules(folder):
    from ocr_core import LocalOcr, open_image
    from reconstruction import selection_proposal
    from study import BlockFormat

    samples = [Sample(**item) for item in json.loads((folder / "samples.json").read_text(encoding="utf-8"))]
    engine = LocalOcr()
    with (folder / "rules.jsonl").open("x", encoding="utf-8") as output:
        for sample in samples:
            start = perf_counter()
            scan = engine.recognize(open_image(Path(sample.image)), handwriting=sample.medium == "handwritten")
            draft = selection_proposal(scan, scan.area)
            latex = draft.value if draft and draft.format == BlockFormat.EQUATION else ""
            output.write(json.dumps({"latex": latex, "seconds": perf_counter() - start}, ensure_ascii=False) + "\n")
            output.flush()


def simplified(latex):
    from formula_export import latex_markup

    latex = latex.strip().removeprefix("$").removesuffix("$").strip()
    latex = SIZING.sub("", latex_markup(latex))
    latex = re.sub(r"([_^])([a-zA-Z0-9]|\\[a-zA-Z]+)", r"\1{\2}", latex)
    tokens = [ALIASES.get(token, token) for token in TOKEN.findall(latex)]
    return "".join(token + (" " if token.startswith("\\") and token[1:].isalpha()
                            and following[0:1].isascii() and following[0:1].isalpha() else "")
                   for token, following in zip(tokens, [*tokens[1:], ""]))


def structural_key(nodes):
    result = []
    for kind, *values in nodes:
        if kind == "group":
            result.extend(structural_key(values[0]))
        elif kind == "text":
            if not values[0].isspace():
                result.append((kind, values[0]))
        else:
            result.append((kind, *(structural_key(value) for value in values)))
    return tuple(result)


def native_key(latex):
    from structured import formula_nodes

    try:
        return structural_key(formula_nodes(latex))
    except ValueError:
        return ()


def grade(expected, candidate):
    expected, candidate = simplified(expected), simplified(candidate)
    if not candidate:
        return "review"
    gold_key, seen_key = native_key(expected), native_key(candidate)
    if candidate == expected or (gold_key and gold_key == seen_key):
        return "native" if seen_key else "display_only"
    if seen_key:
        return "incorrect"
    from matplotlib.mathtext import MathTextParser
    try:
        MathTextParser("path").parse("$" + candidate + "$")
    except ValueError:
        return "review"
    return "incorrect"


def score(folder):
    samples = json.loads((folder / "samples.json").read_text(encoding="utf-8"))
    runs = {}
    for filename in ("rules", "candidate"):
        runs[filename] = [json.loads(line) for line in (folder / f"{filename}.jsonl").read_text(
            encoding="utf-8").splitlines()]
        if len(runs[filename]) != len(samples):
            raise ValueError(f"{filename} 推理结果行数与样本数不一致")
    details = []
    groups = {}
    for index, sample in enumerate(samples):
        sample["category"] = category(sample["expected"])
        grades = {}
        for method, rows in runs.items():
            result = rows[index]
            state = grade(sample["expected"], result["latex"])
            grades[method] = {**result, "grade": state}
            for kind in ("all", sample["category"]):
                bucket = groups.setdefault((sample["medium"], kind, method), Counter())
                bucket.update({state: 1, "total": 1, "seconds": result["seconds"]})
        details.append({key: val for key, val in sample.items() if key != "image"} | {"recognition": grades})
    data = [{"medium": medium, "category": kind, "method": method,
             **{key: row[key] for key in ("native", "display_only", "review", "incorrect", "total")},
             "usable": (row["native"] + row["display_only"]) / row["total"],
             "seconds": round(row["seconds"], 3)}
            for (medium, kind, method), row in sorted(groups.items())]
    (folder / "report.json").write_text(json.dumps({"groups": data, "samples": details},
                                                   indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps([row for row in data if row["category"] == "all"], indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "rules", "candidate", "score"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--mathwriting", type=Path)
    parser.add_argument("--weights", type=Path)
    args = parser.parse_args(argv)
    if args.action == "prepare":
        if args.mathwriting is None:
            parser.error("prepare 需要 --mathwriting")
        prepare(args.mathwriting, args.folder)
    elif args.action == "candidate":
        if args.weights is None:
            parser.error("candidate 需要 --weights")
        candidate_worker(args.folder, args.weights)
    else:
        {"rules": proposal_rules, "score": score}[args.action](args.folder)


if __name__ == "__main__":
    main()
