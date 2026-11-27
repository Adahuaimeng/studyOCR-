"""Choose an output from a single working-draft scope."""

from dataclasses import dataclass
from enum import StrEnum

from document_preview import DocumentExport
from handout import HandoutOptions
from ocr_core import TextKind
from study import ExportSheet, Extraction, StudyPage


class QuickPreset(StrEnum):
    PHOTO = "保留扫描外观"
    EDITABLE = "编辑文字"
    HANDOUT = "整理成讲义"


@dataclass(frozen=True)
class QuickScope:
    pages: tuple[StudyPage, ...]
    label: str
    selection_sheets: tuple[ExportSheet, ...] = ()

    @property
    def pending(self):
        if self.selection_sheets:
            return ()
        return tuple(page for page in self.pages if page.scan is None or page_failed(page))

    @property
    def page_count(self):
        return len(self.selection_sheets or self.pages)

    def recommendation(self):
        if any(block.kind != TextKind.OMIT for item in self.selection_sheets or self.pages for block in item.blocks):
            return QuickPreset.HANDOUT, "已保留表格或公式，适合整理成可编辑讲义"
        if self.pages and not self.selection_sheets and all(page.pdf_origin is not None for page in self.pages):
            return QuickPreset.PHOTO, "来自扫描 PDF，适合保留原页外观和搜索层"
        if self.page_count > 1 or self.selection_sheets:
            return QuickPreset.HANDOUT, "多页材料可以按当前页序合成一份讲义"
        if self.pages and (scan := self.pages[0].scan):
            text = [line for line in scan.lines if line.kind != TextKind.OMIT]
            if not text or sum(line.kind == TextKind.HANDWRITTEN for line in text) * 2 >= len(text):
                return QuickPreset.PHOTO, "正文较少或以手写为主，保留外观便于核对"
        return QuickPreset.EDITABLE, "单页内容可在右侧对照原图编辑"

    def review_summary(self):
        pending = self.pending
        failed = sum(page_failed(page) for page in pending)
        sheets = self.selection_sheets or tuple(page.export_sheet() for page in self.pages if page.scan is not None)
        blank = sum(not any(item.kind != TextKind.OMIT for item in (*sheet.blocks, *sheet.scan.lines))
                    for sheet in sheets)
        partial = 0 if self.selection_sheets else sum(
            page.scan is not None and page.scan.area != page.bounds for page in self.pages)
        review = sum(needs_quick_review(line) for sheet in sheets for line in sheet.scan.lines)
        parts = [f"{self.label} {self.page_count} 页"]
        if len(pending) > failed:
            parts.append(f"{len(pending) - failed} 页待识别")
        if failed:
            parts.append(f"{failed} 页识别失败")
        if blank:
            parts.append(f"{blank} 页暂无正文")
        if partial:
            parts.append(f"{partial} 页仅识别选区")
        if review:
            parts.append(f"{review} 行待复核")
        return " · ".join(parts)

    def document(self, preset, *, auto_figures, cover=False, contents=False):
        photo = preset == QuickPreset.PHOTO
        if not photo and self.pending:
            names = "、".join(page.name for page in self.pending[:4])
            raise ValueError(f"{names} 等 {len(self.pending)} 页尚未识别成功。可查看待复核页，或先预览照片版。")
        sheets = self.selection_sheets or tuple(page.photo_sheet() if photo else page.export_sheet()
                                                for page in self.pages)
        if not sheets:
            raise ValueError("请先导入要处理的图片或扫描 PDF。")
        suffix = ".pdf" if photo else ".docx"
        title = f"{self.label}_{preset}"
        handout = HandoutOptions(title, cover, contents) if preset == QuickPreset.HANDOUT else None
        return DocumentExport(title + suffix, sheets, Extraction.ALL, photo, auto_figures, handout,
                              require_all_sources=True)


def page_failed(page):
    return bool(page.quality and page.quality.get("status") == "error")


def needs_quick_review(line):
    return (line.original_text is None and line.kind != TextKind.OMIT
            and (line.kind == TextKind.REVIEW or line.confidence < 0.78))


def quick_scope(draft, scope):
    if scope == "custom" and draft.export_order:
        return QuickScope(draft.export_pages(), "自选页面")
    if scope == "collection":
        sheets = draft.selection_sheets()
        ids = {sheet.source_id for sheet in sheets}
        return QuickScope(tuple(page for page in draft.pages if page.id in ids), "错题集", sheets)
    return QuickScope(draft.document_pages(), "工作稿")
