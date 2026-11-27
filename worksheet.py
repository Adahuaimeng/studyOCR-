"""Build question content for student and teacher editions from shared sources."""

from dataclasses import dataclass
from io import BytesIO
import re
from unicodedata import normalize

from ocr_core import TextKind
from ocr_quality import rotated_bounds
from page_structure import page_layout
from question_detection import MARKER
from question_regions import QuestionPart, QuestionRole as Role
from study_notebook import EntryKind


PRIVATE_ROLES = {Role.ANSWER, Role.ANALYSIS}
OLD_NUMBER = re.compile(r"^\s*(?:第\s*[\d一二三四五六七八九十百]+\s*题[\s.．:：、]*"
                        r"|\d+\s*[.．、](?!\d)\s*|(?:典例|例题?|练习|训练)\s*\d+[\s.．:：、]*)")


@dataclass(frozen=True)
class WorksheetSource:
    label: str
    parts: tuple[QuestionPart, ...]


@dataclass(frozen=True)
class Content:
    role: Role
    text: str = ""
    png: bytes = b""
    size: tuple[int, int] = (0, 0)


@dataclass(frozen=True)
class WorksheetIssue:
    number: int
    source: QuestionPart
    message: str


@dataclass(frozen=True)
class Worksheet:
    student: tuple[tuple[Content, ...], ...]
    teacher: tuple[tuple[Content, ...], ...]
    issues: tuple[WorksheetIssue, ...]


def worksheet_sources(draft, *, notebook=False):
    if notebook:
        return tuple(WorksheetSource(entry.title, entry.sources) for entry in draft.notebook_entries
                     if entry.kind == EntryKind.QUESTION)
    return tuple(WorksheetSource(question.label, question.parts) for question in draft.questions)


def original_location(part, pages):
    """Resolve parent and split page selections into the same pixel coordinates."""
    page, box = pages[part.page_id], part.bounds
    while origin := page.split_origin:
        box = box.translated(origin.area.left, origin.area.top)
        box = rotated_bounds(box, origin.parent_size, -origin.parent_rotation % 360)
        page = pages[origin.parent_id]
    if page.input_path_key:
        return (page.input_path_key, page.pdf_origin.page if page.pdf_origin else None), box
    if page.pdf_origin:
        return (page.pdf_origin.document_id, page.pdf_origin.page), box
    return (page.id, None), box


def crop_content(page, area, role):
    crop = area.crop(page.image).convert("RGB")
    crop.info.clear()
    crop.thumbnail((1800, 1800))
    stream = BytesIO()
    crop.save(stream, format="PNG")
    return Content(role, png=stream.getvalue(), size=crop.size)


def overlap_fraction(box, area):
    overlap = box.intersection(area)
    return (overlap.width * overlap.height) / (box.width * box.height) if overlap else 0


def begins_solution(text):
    normalized = normalize("NFKC", text).lstrip()
    return any(match.start() == 0 or normalized[match.start() - 1] in " ]】)；;。"
               for match in MARKER.finditer(normalized))


def prepare_worksheet(draft, sources):
    if not sources or any(not item.parts for item in sources):
        raise ValueError("请至少选入一道有来源区域的题")
    pages = {page.id: page for page in draft.pages}
    exclusions = {}
    all_sources = (*worksheet_sources(draft), *worksheet_sources(draft, notebook=True), *sources)
    for part in {part for source in all_sources for part in source.parts if part.role in PRIVATE_ROLES}:
        key, box = original_location(part, pages)
        exclusions.setdefault(key, []).append(box)

    content_pages, picture_evidence = {}, {}
    for page_id in {part.page_id for item in sources for part in item.parts}:
        page = pages[page_id]
        scan = page.scan
        lines = page_layout(scan).reading_order if scan else ()
        content_pages[page_id] = [(line, line.bounds.translated(scan.area.left, scan.area.top))
                                  for line in lines]
        picture_evidence[page_id] = list(content_pages[page_id])
        picture_evidence[page_id].extend((line, line.bounds) for line in page.inactive_reviews)
        if scan:
            picture_evidence[page_id].extend(
                (line, line.bounds.translated(scan.area.left, scan.area.top))
                for line in scan.suppressed_lines)

    student, teacher, issues = [], [], []
    for number, item in enumerate(sources, 1):
        safe, full = [], []
        student_seen, teacher_seen = set(), set()
        visible_areas = {}
        transcribed_areas = {}
        for region in item.parts:
            bounds = region.display_bounds(pages[region.page_id])
            if region.worksheet_text:
                transcribed_areas.setdefault(region.page_id, []).append(bounds)
            elif region.role not in PRIVATE_ROLES:
                visible_areas.setdefault(region.page_id, []).append(bounds)
        numbered = False
        visible_stem = False
        for part in item.parts:
            page = pages[part.page_id]
            area = part.display_bounds(page)
            plain_number = not numbered and part.role == Role.STEM
            numbered = numbered or plain_number
            if part.worksheet_text:
                # An independently transcribed region contributes no OCR text or pixels.
                values = part.worksheet_text.splitlines()
                if plain_number:
                    values[0] = OLD_NUMBER.sub("", values[0], count=1)
                contents = tuple(Content(part.role, text=value.strip()) for value in values if value.strip())
                full.extend(contents)
                if any(begins_solution(value) for value in values):
                    issues.append(WorksheetIssue(number, part, "练习用正文含答案或解析标记，请核对后修改。"))
                else:
                    safe.extend(contents)
                    visible_stem |= bool(contents) and part.role == Role.STEM
                continue
            key, source_box = original_location(part, pages)
            hidden = exclusions.get(key, ())
            private = part.role in PRIVATE_ROLES
            candidates = [(line, bounds) for line, bounds in content_pages[page.id]
                          if overlap_fraction(bounds, area) >= 0.12]
            if part.role == Role.FIGURE:
                graphic = crop_content(page, area, part.role)
                full.append(graphic)
                if any(source_box.intersection(box) for box in hidden) or any(
                    line.kind in (TextKind.HANDWRITTEN, TextKind.OMIT) or begins_solution(line.text)
                    for line, bounds in picture_evidence[page.id] if bounds.intersection(area)
                ):
                    issues.append(WorksheetIssue(number, part, "图表碰到答案区或有待核对的字迹，请调整图表框。"))
                else:
                    safe.append(graphic)
                continue

            full_lines = []
            for line, bounds in candidates:
                if line.kind == TextKind.OMIT or not line.text.strip():
                    continue
                if not private and any(box.intersection(bounds) == bounds
                                       for box in transcribed_areas.get(page.id, ())):
                    continue
                occurrence = (page.id, line)
                value = line.text.strip()
                if plain_number and not full_lines:
                    value = OLD_NUMBER.sub("", value, count=1)
                if occurrence not in teacher_seen and overlap_fraction(bounds, area) >= 0.45:
                    teacher_seen.add(occurrence)
                    full_lines.append(value)
                if private or occurrence in student_seen:
                    continue
                _, root_line = original_location(QuestionPart.from_page(page, bounds, part.role), pages)
                touches = next((box for box in hidden if root_line.intersection(box)), None)
                if touches is not None and any(box.intersection(root_line) == root_line for box in hidden):
                    continue
                if touches is not None or line.kind == TextKind.HANDWRITTEN or begins_solution(value):
                    issues.append(WorksheetIssue(number, part, "文字与答案或手写痕迹交叠，请拆开或重新标注。"))
                    continue
                if area.intersection(bounds) != bounds:
                    if (overlap_fraction(bounds, area) >= 0.45
                            and not any(box.intersection(bounds) == bounds for box in visible_areas.get(page.id, ()))):
                        issues.append(WorksheetIssue(number, part, "框选只覆盖了部分文字行，请调整分区边界。"))
                    continue
                student_seen.add(occurrence)
                if value.strip():
                    safe.append(Content(part.role, text=value))
                    visible_stem |= part.role == Role.STEM
            full.extend(Content(part.role, text=value) for value in full_lines if value)
            already_read = any((page.id, line) in teacher_seen for line, _ in candidates)
            private_ink = private and any(line.kind == TextKind.HANDWRITTEN or area.intersection(box) != box
                                           for line, box in candidates)
            if not already_read or private_ink:
                full.append(crop_content(page, area, part.role))
        if not visible_stem:
            issues.append(WorksheetIssue(number, item.parts[0], "题干没有可用的安全文字，请先确认题干 OCR。"))
        student.append(tuple(safe))
        teacher.append(tuple(full))
    return Worksheet(tuple(student), tuple(teacher), tuple(dict.fromkeys(issues)))
