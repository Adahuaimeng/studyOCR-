from csv import reader
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree
from zipfile import ZipFile

from reportlab.pdfgen.canvas import Canvas

from archive_table_export import export_tables
from archive_tables import extract_tables


def sample_pdf(path):
    pdf = Canvas(str(path), pagesize=(500, 400))
    for index in (1, 2):
        left, middle, right = 60, 200, 420
        top, split, bottom = 315, 265, 165
        pdf.rect(left, bottom, right - left, top - bottom)
        pdf.line(left, split, right, split)
        pdf.line(left, 215, right, 215)
        pdf.line(middle, bottom, middle, split)
        pdf.drawString(70, 290, f"Merged header page {index}")
        pdf.drawString(70, 240, "0042")
        pdf.drawString(215, 240, "-1,250.50")
        pdf.drawString(70, 190, "=2+2")
        pdf.drawString(215, 190, "United states / kg")
        pdf.showPage()
    pdf.save()


class ArchiveTablesTest(unittest.TestCase):
    def test_real_pdf_page_order_spans_and_source_boxes(self):
        with TemporaryDirectory() as root:
            pdf = Path(root) / "table.pdf"
            sample_pdf(pdf)
            tables = extract_tables(pdf, (2, 1))
            self.assertEqual([table.page for table in tables], [2, 1])
            second, first = tables
            self.assertEqual(first.cells[0].text, "Merged header page 1")
            self.assertEqual(second.cells[0].text, "Merged header page 2")
            self.assertEqual((first.cells[0].rowspan, first.cells[0].colspan), (1, 2))
            self.assertEqual((first.rows, first.columns), (3, 2))
            self.assertEqual(len(first.cells), 5)
            self.assertGreater(first.cells[0].bounds.width, first.cells[1].bounds.width)
            turned, = extract_tables(pdf, (1,), rotation=180)
            rotated_cell = next(cell for cell in turned.cells if cell.text == "0042")
            intersection = rotated_cell.bounds.intersection(first.cells[1].bounds)
            self.assertGreater(intersection.width * intersection.height,
                               .98 * first.cells[1].bounds.width * first.cells[1].bounds.height)

    def test_spreadsheet_keeps_merges_and_types_and_csv_keeps_literal_values(self):
        with TemporaryDirectory() as root:
            folder = Path(root)
            pdf, xlsx, csv = (folder / f"table.{suffix}" for suffix in ("pdf", "xlsx", "csv"))
            sample_pdf(pdf)
            table, = extract_tables(pdf, (1,))
            export_tables((table,), xlsx=xlsx, csv_path=csv)
            with ZipFile(xlsx) as z:
                sheet = ElementTree.fromstring(z.read("xl/worksheets/sheet1.xml"))
                ns = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
                self.assertEqual(sheet.find(".//x:mergeCell", ns).get("ref"), "A1:B1")
                cells = {cell.get("r"): cell for cell in sheet.findall(".//x:c", ns)}
                self.assertEqual(cells["A2"].get("t"), "s")
                self.assertEqual(Decimal(cells["B2"].find("x:v", ns).text), Decimal("-1250.50"))
                self.assertIsNone(cells["A3"].find("x:f", ns))
                self.assertIn("0042", z.read("xl/sharedStrings.xml").decode())
            with csv.open(encoding="utf-8-sig", newline="") as f:
                rows = list(reader(f))
            self.assertEqual(rows, [["Merged header page 1", ""], ["0042", "-1,250.50"],
                                    ["'=2+2", "United states / kg"]])
            with self.assertRaises(FileExistsError):
                export_tables((table,), xlsx=xlsx, csv_path=folder / "other.csv")
            self.assertFalse((folder / "other.csv").exists())
