"""Write archive table candidates as editable worksheets or a flat CSV."""

import csv
from decimal import Decimal
from functools import cache
from pathlib import Path
import re
from unicodedata import normalize

from xlsxwriter import Workbook

from file_publish import publish_files


NUMBER = re.compile(r"(?P<currency>[¥$€£])?(?P<sign>[+-]?)(?P<whole>\d{1,3}(?:,\d{3})+|\d+)"
                    r"(?:\.(?P<fraction>\d+))?(?P<percent>%)?", re.ASCII)
IDENTIFIER = re.compile(r"编号|编码|代码|账号|证件号|序列号|\b(?:code|id)\b", re.I)


def numeric_cell(text):
    normalized = normalize("NFKC", text).strip().replace("−", "-")
    match = NUMBER.fullmatch(normalized)
    if not match:
        return None
    whole, fraction = match["whole"].replace(",", ""), match["fraction"] or ""
    if (len(whole) > 1 and whole.startswith("0")) or len((whole + fraction).lstrip("0")) > 15:
        return None
    if len(fraction) > 15 or (match["currency"] and match["percent"]):
        return None
    value = Decimal(match["sign"] + whole + ("." + fraction if fraction else ""))
    pattern = ("+" if match["sign"] == "+" else "") + ("#,##0" if "," in match["whole"] else "0")
    if fraction:
        pattern += "." + "0" * len(fraction)
    if match["currency"]:
        pattern = f'"{match["currency"]}"' + pattern
    if match["percent"]:
        return value / 100, pattern + "%"
    return value, pattern


def write_workbook(path, tables):
    with Workbook(str(path), {"strings_to_formulas": False, "strings_to_urls": False}) as book:
        @cache
        def style(pattern="@", header=False):
            return book.add_format({"num_format": pattern, "text_wrap": True, "valign": "top",
                                    "border": 1, "border_color": "#BEC9D4",
                                    **({"bold": True, "bg_color": "#E6EFF7"} if header else {})})

        for table in tables:
            sheet = book.add_worksheet(f"第{table.page}页-表{table.number}")
            headers = [cell for cell in table.cells if cell.row == 0 and cell.text]
            first_is_header = len(headers) >= 2 and all(numeric_cell(cell.text) is None for cell in headers)
            identifier_columns = {cell.column for cell in table.cells if cell.row < 3 and cell.colspan == 1
                                  and IDENTIFIER.search(cell.text)}
            if first_is_header:
                sheet.freeze_panes(1, 0)
            sheet.set_column(0, table.columns - 1, 15)
            sheet_rows = {}
            for cell in table.cells:
                value = numeric_cell(cell.text) if cell.column not in identifier_columns else None
                header = first_is_header and cell.row == 0
                fmt = style(value[1] if value else "@", header)
                row, col = cell.row, cell.column
                if cell.rowspan > 1 or cell.colspan > 1:
                    sheet.merge_range(row, col, row + cell.rowspan - 1, col + cell.colspan - 1, "", fmt)
                if value:
                    sheet.write_number(row, col, value[0], fmt)
                elif cell.text:
                    if sheet.write_string(row, col, cell.text, fmt) != 0:
                        raise ValueError("单元格内容超出 XLSX 支持的长度")
                else:
                    sheet.write_blank(row, col, None, fmt)
                if cell.text and cell.rowspan == 1:
                    length = sum(2 if ord(char) > 255 else 1 for char in cell.text)
                    lines = max(cell.text.count("\n") + 1, (length + 14 * cell.colspan - 1) // (14 * cell.colspan))
                    if lines > 1:
                        # Keep row heights at least as tall as the longest cell in that row.
                        height = min(400, 15 * lines)
                        previous = sheet_rows.get(row, 15)
                        if height > previous:
                            sheet.set_row(row, height)
                            sheet_rows[row] = height


def csv_text(text):
    if text and (text[0] in "\t\r\n" or text.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))):
        if not numeric_cell(text):
            return "'" + text
    return text


def write_csv(path, table):
    rows = [[""] * table.columns for _ in range(table.rows)]
    for cell in table.cells:
        rows[cell.row][cell.column] = csv_text(cell.text)
    with path.open("w", encoding="utf-8-sig", newline="") as output:
        csv.writer(output).writerows(rows)


def export_tables(tables, *, xlsx=None, csv_path=None):
    if not tables:
        raise ValueError("没有可导出的有框表格")
    if csv_path and len(tables) != 1:
        raise ValueError("CSV 每次导出一张表，请指定表序号")
    outputs = []
    if xlsx:
        outputs.append((Path(xlsx), lambda pending: write_workbook(pending, tables)))
    if csv_path:
        outputs.append((Path(csv_path), lambda pending: write_csv(pending, tables[0])))
    publish_files(outputs)
