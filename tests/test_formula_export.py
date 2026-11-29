from pathlib import Path
from tempfile import TemporaryDirectory
import json
import subprocess
import sys
import unittest
from zipfile import ZipFile

from PIL import Image

from exports import save_docx_sheets
from formula_export import confirmed_formulas, latex_source
from ocr_core import Rect, Scan, TextKind, TextLine
from structured_export import math_fields
from study import BlockFormat, Extraction, StructuredBlock, StudyDraft, StudyPage, rotate_page, write_draft
from tests.formula_trial import category, grade


def fixture():
    image = Image.new("RGB", (450, 550), "white")
    bounds = Rect(0, 0, 450, 550)
    raw = TextLine(Rect(20, 320, 120, 340), "y=√x", .98, TextKind.PRINTED)
    page = StudyPage("公式页", image, scan=Scan(image, bounds, (raw,), 0), blocks=(
        StructuredBlock(Rect(20, 20, 170, 80), TextKind.PRINTED,
                        BlockFormat.EQUATION, r"\frac{1}{2}"),
        StructuredBlock(Rect(20, 100, 300, 142), TextKind.HANDWRITTEN,
                        BlockFormat.INLINE, r"结果 $x^{2}$ 或 $\sqrt{y}$"),
        StructuredBlock(Rect(20, 165, 170, 225), TextKind.PRINTED,
                        BlockFormat.TABLE, "量|式\n甲|$x₁≤θ$"),
        StructuredBlock(Rect(20, 250, 160, 285), TextKind.OMIT,
                        BlockFormat.EQUATION, "OMIT=1"),
    ))
    return page


class FormulaExportTest(unittest.TestCase):
    def test_confirmed_equations_inline_and_table_export_to_omml_and_latex(self):
        page = fixture()
        sheet = page.export_sheet()
        formulas = confirmed_formulas((sheet,))
        self.assertEqual([formula.latex for formula in formulas],
                         [r"\frac{1}{2}", "x^{2}", r"\sqrt{y}", r"x_{1}\leq \theta "])
        self.assertEqual(len(confirmed_formulas((sheet,), Extraction.HANDWRITTEN)), 2)
        rendered = latex_source(formulas)
        self.assertEqual(rendered.count(r"\["), 4)
        self.assertNotIn("√", rendered)
        self.assertNotIn("OMIT", rendered)
        with TemporaryDirectory() as folder:
            target = Path(folder) / "formulas.docx"
            save_docx_sheets((sheet,), target, auto_figures=False)
            with ZipFile(target) as archive:
                content = archive.read("word/document.xml").decode("utf-8")
                for tag in ("m:f", "m:sSup", "m:rad"):
                    self.assertIn(f"<{tag}>", content)
                self.assertEqual(content.count("<m:oMath>"), 4)

    def test_agent_uses_custom_order_and_never_replaces_existing_tex(self):
        page = fixture()
        second = fixture()
        second.blocks = (StructuredBlock(Rect(10, 10, 140, 44), TextKind.PRINTED,
                                         BlockFormat.EQUATION, "x²=9"),)
        draft = StudyDraft([page, second], export_order=(second.id, page.id))
        original_bounds = next(iter(confirmed_formulas((page.export_sheet(),)))).bounds
        rotate_page(draft, page, 90)
        fraction = next(formula for formula in confirmed_formulas((page.export_sheet(),))
                        if r"\frac" in formula.latex)
        self.assertEqual(fraction.bounds, original_bounds)
        with TemporaryDirectory() as folder:
            source, target = (Path(folder) / name for name in ("draft.ocrproj", "result.tex"))
            write_draft(draft, source)
            command = [sys.executable, "-X", "utf8", "-m", "ocr_cli", "formulas", str(source),
                       "--scope", "custom", "--latex", str(target)]
            report = json.loads(subprocess.check_output(command))
            self.assertEqual(report["formula_count"], 5)
            content = target.read_text(encoding="utf-8")
            self.assertLess(content.index("x^{2}=9"), content.index(r"\frac"))
            repeated = subprocess.run(command, capture_output=True)
            self.assertNotEqual(repeated.returncode, 0)
            self.assertEqual(target.read_text(encoding="utf-8"), content)

    def test_scoring_distinguishes_a_correct_command_boundary_from_wrong_structure(self):
        self.assertEqual(grade(r"\sin x^{2}", r"\sin   x^2"), "native")
        self.assertEqual(grade(r"\frac{1}{2}", r"{\dfrac{1}{2}}"), "native")
        self.assertEqual(grade(r"\frac{1}{2}", r"\frac{2}{1}"), "incorrect")
        self.assertEqual(grade(r"\sum_{n=0}^{5}n", "∑_{n=0}^{5}n"), "native")
        self.assertEqual(category(r"\sum_{n=0}^{5}n"), "large_operator")
        self.assertEqual(grade("x=1", ""), "review")

    def test_word_sum_keeps_editable_symbol_and_both_limits(self):
        long_chain = "x" + "^{2}" * 70
        self.assertEqual(math_fields(long_chain), {"latex": long_chain})
        page = fixture()
        page.blocks = (StructuredBlock(Rect(20, 20, 170, 80), TextKind.PRINTED, BlockFormat.EQUATION,
                                       r"\sum _{n=0} ^{5}n"),)
        with TemporaryDirectory() as folder:
            target = Path(folder) / "sum.docx"
            save_docx_sheets((page.export_sheet(),), target, auto_figures=False)
            with ZipFile(target) as archive:
                content = archive.read("word/document.xml").decode("utf-8")
            self.assertIn("<m:sSup>", content)
            self.assertIn("<m:sSub>", content)
            self.assertIn("<m:t>∑</m:t>", content)
