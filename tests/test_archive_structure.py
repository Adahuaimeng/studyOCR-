from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from reportlab.pdfgen.canvas import Canvas

from archive_structure import StructurePage, block, inspect_structure, mark_continuations
from archive_structure_review import (apply_structure_review, decision, load_structure_reviews,
                                      reviewed_structure, save_structure_reviews)
from document_archive import build_archive
from ocr_core import Rect


def layout_pdf(path):
    pdf = Canvas(str(path), pagesize=(560, 760))
    pdf.setFont("Helvetica-Bold", 20)
    pdf.drawString(45, 645, "A Long Document Layout Test")
    pdf.setFont("Helvetica", 11)
    pdf.drawString(45, 610, "1 Introduction to document structure")
    for index in range(6):
        y = 585 - index * 19
        pdf.drawString(45, y, f"Left column paragraph line {index + 1}")
        pdf.drawString(321, y, f"Right column paragraph line {index + 1}")
    pdf.beginForm("plot", 0, 0, 150, 78)
    pdf.rect(1, 1, 148, 75)
    pdf.line(8, 9, 135, 65)
    pdf.endForm()
    pdf.saveState()
    pdf.translate(325, 358)
    pdf.doForm("plot")
    pdf.restoreState()
    pdf.drawString(330, 342, "Fig. 1 Sample plot")
    pdf.drawString(47, 334, "Table 1 Measurements")
    for y in (316, 299, 244):
        pdf.line(45, y, 240, y)
    pdf.drawString(60, 304, "Sample            Total")
    pdf.drawString(60, 282, "Known             12")
    pdf.drawString(45, 88, "Received: 2026-01-01")
    pdf.showPage()
    pdf.save()


class ArchiveStructureTest(TestCase):
    def test_source_layout_geometry_and_saved_order(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "layout.pdf"
            layout_pdf(pdf)
            data = build_archive(pdf, root / "layout.ocrarchive")
            page, = inspect_structure(pdf, data, (1,))
            self.assertIsNotNone(page.gutter)
            left = next(i for i, item in enumerate(page.blocks) if item.text == "Left column paragraph line 6")
            right = next(i for i, item in enumerate(page.blocks) if item.text == "Right column paragraph line 1")
            self.assertLess(left, right)
            blocks = {item.id: item for item in page.blocks}
            for kind in ("figure", "table"):
                caption = next(item for item in page.blocks if item.label == f"{kind}:1")
                self.assertEqual(blocks[caption.target].kind, kind)
            self.assertTrue(any("Received" in item.text for item in page.blocks if item.kind == "footnote"))
            path = root / "layout.ocrstructure.json"
            first, second, *rest = page.blocks
            reviewed = (second, first, *rest)
            changes = {1: tuple(decision(item) for item in reviewed)}
            save_structure_reviews(path, data, changes, original={})
            restored, = reviewed_structure(pdf, data, (1,), load_structure_reviews(path, data))
            self.assertEqual(restored.blocks, reviewed)
            with self.assertRaisesRegex(ValueError, "结构候选"):
                apply_structure_review(replace(page, blocks=page.blocks[1:]), changes[1])
            with self.assertRaisesRegex(ValueError, "其他窗口"):
                save_structure_reviews(path, data, {}, original={})

    def test_continued_table_uses_adjacent_source_page(self):
        header = "序号|名称|金额"
        first = block(1, "table", Rect(40, 500, 590, 965), text=header)
        second = block(2, "table", Rect(40, 35, 590, 485), text=header)
        other = block(2, "table", Rect(40, 550, 590, 985), text=header)
        pages = (StructurePage(1, (650, 1000), None, (first,), "embedded"),
                 StructurePage(2, (650, 1000), None, (second, other), "embedded"))
        _, result = mark_continuations(pages)
        self.assertEqual([item.continued_from for item in result.blocks], [first.id, None])
        reviewed_items = tuple(decision(item) for item in (second, other))
        cleared = apply_structure_review(result, reviewed_items, pages[0])
        self.assertIsNone(cleared.blocks[0].continued_from)
