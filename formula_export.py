"""Extract confirmed math fragments for reuse as UTF-8 LaTeX."""

from dataclasses import dataclass
import re

from ocr_quality import rotated_bounds
from structured import cell_fragments, inline_fragments, table_rows
from study import BlockFormat, Extraction


LATEX_SYMBOLS = {
    "α": r"\alpha ", "β": r"\beta ", "γ": r"\gamma ", "θ": r"\theta ",
    "λ": r"\lambda ", "μ": r"\mu ", "π": r"\pi ", "σ": r"\sigma ",
    "φ": r"\phi ", "ω": r"\omega ", "∞": r"\infty ", "≤": r"\leq ",
    "≥": r"\geq ", "≠": r"\neq ", "≈": r"\approx ", "±": r"\pm ",
    "×": r"\times ", "÷": r"\div ", "·": r"\cdot ", "−": "-",
    "∈": r"\in ", "∉": r"\notin ", "∪": r"\cup ", "∩": r"\cap ",
    "∑": r"\sum ", "∫": r"\int ", "√": r"\surd ",
    "%": r"\%", "#": r"\#", "&": r"\&", "$": r"\$",
}
LATEX_TRANSLATION = str.maketrans(LATEX_SYMBOLS)
SUPERS = "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻"
SUBS = "₀₁₂₃₄₅₆₇₈₉₊₋"


@dataclass(frozen=True)
class ConfirmedFormula:
    page: int
    bounds: tuple[int, int, int, int]
    latex: str


def math_fragments(block):
    if block.format == BlockFormat.EQUATION:
        return (block.value.strip().removeprefix("$").removesuffix("$"),)
    if block.format == BlockFormat.INLINE:
        return tuple(value for math, value in inline_fragments(block.value) if math)
    return tuple(value for row in table_rows(block.value) for cell in row
                 for math, value in cell_fragments(cell) if math)


def latex_markup(value):
    value = value.strip()
    for symbols, operation in ((SUPERS, "^"), (SUBS, "_")):
        digits = str.maketrans(symbols, "0123456789+-")
        value = re.sub(rf"(?<=[\w)\}}])[{symbols}]+",
                       lambda match: operation + "{" + match[0].translate(digits) + "}", value)
    return value.translate(LATEX_TRANSLATION)


def confirmed_formulas(sheets, mode=Extraction.ALL):
    result = []
    for number, sheet in enumerate(sheets, 1):
        extent = sheet.source_extent or sheet.scan.area
        for block in sorted(sheet.blocks, key=lambda item: (item.bounds.top, item.bounds.left)):
            if not mode.includes(block.kind) or block.bounds.intersection(sheet.scan.area) != block.bounds:
                continue
            bounds = rotated_bounds(block.bounds, (extent.width, extent.height), -sheet.source_rotation % 360)
            coords = (bounds.left, bounds.top, bounds.right, bounds.bottom)
            result.extend(ConfirmedFormula(number, coords, latex_markup(value))
                          for value in math_fragments(block))
    return tuple(result)


def latex_source(formulas):
    if not formulas:
        raise ValueError("当前范围没有已确认的公式")
    lines = ["% StudyOCR 确认公式，UTF-8 LaTeX 片段。", "% 可引入支持 amsmath 的 LaTeX 正文。", ""]
    for formula in formulas:
        coords = ", ".join(map(str, formula.bounds))
        lines.extend((f"% 第 {formula.page} 页，来源区域 [{coords}]", r"\[", formula.latex, r"\]", ""))
    return "\n".join(lines)
