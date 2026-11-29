"""External exporter example. Run with Python 3.10+ and the standard library."""

from argparse import ArgumentParser
from base64 import b64encode
from html import escape
import json
from pathlib import Path
import re


ASSET = re.compile(r"assets/[a-zA-Z0-9][a-zA-Z0-9._-]*\.png")
LIMIT = 64 * 1024**2
CSS = """
body { max-width: 52rem; margin: 3rem auto; padding: 0 1rem; color: #202b32;
       background: #f8fafb; font: 17px/1.65 system-ui, sans-serif }
section { margin: 2.1rem 0; padding: 1.4rem 1.8rem; background: white; border: 1px solid #d4dee5 }
h1, h2, h3, h4, h5, h6 { line-height: 1.35; overflow-wrap: anywhere }
p, figcaption, aside { white-space: pre-wrap; overflow-wrap: anywhere }
figure { margin: 1.2rem 0 }
img { display: block; max-width: 100%; height: auto }
small, figcaption { color: #52636b }
table { border-collapse: collapse; width: 100% }
td, th { text-align: start; border: 1px solid #a9b8c3; padding: .35rem .5rem }
pre { white-space: pre-wrap; overflow-wrap: anywhere }
@media print { body, section { background: white } section { border: 0; break-before: page } }
"""


def read_limit(path):
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("示例导出器的单文件上限为 64 MiB")
    return raw


def image(asset, folder, label):
    reference = asset["path"]
    if not ASSET.fullmatch(reference):
        raise ValueError("裁片必须使用 assets/ 下的相对 PNG 路径")
    path = (folder / reference).resolve(strict=True)
    if not path.is_relative_to(folder):
        raise ValueError("裁片超出文档目录")
    data = read_limit(path)
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("裁片不是 PNG")
    return f'<img alt="{escape(label)}" src="data:image/png;base64,{b64encode(data).decode("ascii")}">'


def math_row(nodes, depth=0):
    if not isinstance(nodes, list) or not nodes or depth > 24:
        raise ValueError("不支持的公式结构")
    built = []
    for node in nodes:
        match node:
            case ["text", str(value)]:
                if not value.isspace():
                    tag = "mn" if value.isdecimal() else "mi" if value.isalpha() else "mo"
                    built.append(f"<{tag}>{escape(value)}</{tag}>")
            case ["group", content]:
                built.append(math_row(content, depth + 1))
            case ["root", content]:
                built.append(f"<msqrt>{math_row(content, depth + 1)}</msqrt>")
            case ["fraction" | "sub" | "sup" as name, first, second]:
                tag = {"fraction": "mfrac", "sub": "msub", "sup": "msup"}[name]
                built.append(f"<{tag}>{math_row(first, depth + 1)}{math_row(second, depth + 1)}</{tag}>")
            case _:
                raise ValueError("不支持的公式节点")
    return "<mrow>" + "".join(built) + "</mrow>"


def fragment_markup(part):
    if not part.get("latex"):
        return escape(part["text"])
    if "math_tree" in part:
        try:
            markup = math_row(part["math_tree"])
        except ValueError:
            pass
        else:
            return f'<math xmlns="http://www.w3.org/1998/Math/MathML">{markup}</math>'
    return f'<code class="latex">{escape(part["latex"])}</code>'


def fragments(record):
    parts = record.get("fragments")
    if not parts:
        return escape(record.get("text", ""))
    return "".join(fragment_markup(part) for part in parts)


def table_markup(table, folder):
    source = table["rows"]
    if not source or not source[0]:
        raise ValueError("表格缺少单元格")
    columns = len(source[0])
    if any(len(row) != columns for row in source) or any(cell.get("merge_up") for cell in source[0]):
        raise ValueError("表格的合并位置无效")
    # Store the number of continuation rows following each cell in its column.
    spans = [[0] * columns for _ in source]
    for index in range(len(source) - 2, -1, -1):
        for column, cell in enumerate(source[index + 1]):
            if cell.get("merge_up"):
                spans[index][column] = 1 + spans[index + 1][column]
    rows = []
    for index, row in enumerate(source):
        tag = "th" if index == 0 and table["header"] else "td"
        cells = []
        for column, cell in enumerate(row):
            if cell.get("merge_up"):
                continue
            value = image(cell["asset"], folder, "单元格裁片") if "asset" in cell else fragments(cell)
            extra = spans[index][column]
            rowspan = f' rowspan="{extra + 1}"' if extra else ""
            cells.append(f"<{tag}{rowspan}>{value}</{tag}>")
        rows.append("<tr>" + "".join(cells) + "</tr>")
    return "<table>" + "".join(rows) + "</table>"


def block_markup(block, folder, page_number):
    kind = block["kind"]
    value = fragments(block)
    anchor = escape(block["id"])
    picture = image(block["asset"], folder, "原页裁片") if "asset" in block else ""
    if "table" in block:
        body = table_markup(block["table"], folder)
        if picture:
            body += f"<details><summary>原表裁片</summary>{picture}</details>"
    elif kind == "heading":
        level = min(6, block.get("level", 1) + 2)
        body = f"<h{level}>{value}</h{level}>"
    elif kind == "footnote":
        body = f"<aside>脚注 · {value}</aside>"
    elif kind == "caption" and block.get("target"):
        destination = escape(block["target"])
        body = f'<p>{value} <a href="#{destination}">查看关联图表</a></p>'
    elif picture:
        body = f"<figure>{picture}<figcaption>{value}</figcaption></figure>"
    elif value:
        body = f"<p>{value}</p>"
    else:
        body = ""
    if captions := block.get("captions"):
        body += "<p>" + "<br>".join(escape(value) for value in captions) + "</p>"
    if bounds := block.get("input_bounds"):
        body += f"<small>原页 {page_number} · 像素 {escape(str(bounds))}</small>"
    return f'<div id="{anchor}">{body}</div>'


def render(document, folder):
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        raise ValueError("示例导出器支持结构交换 v1")
    if document.get("format", "studyocr.document") != "studyocr.document":
        raise ValueError("输入应为 StudyOCR 导出的 document.json")
    title = escape(document["title"])
    pages = []
    for page in document["pages"]:
        number = page["source_page"]
        blocks = "".join(block_markup(block, folder, number) for block in page["blocks"])
        pages.append(f'<section><h2>原页 {number}</h2>{blocks}</section>')
    return (f'<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{title}</title><style>{CSS}</style><body><h1>{title}</h1>' + "".join(pages) + "</body></html>\n")


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("document", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        doc = json.loads(read_limit(args.document).decode("utf-8-sig"))
        if not isinstance(doc, dict):
            raise ValueError("JSON 根必须是对象")
        html = render(doc, args.document.parent.resolve())
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(html)
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
