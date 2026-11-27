"""Propose question boundaries from the reviewed OCR layout."""

from dataclasses import dataclass, field
from hashlib import sha256
import re
from unicodedata import normalize

from exports import image_regions, local_blocks
from ocr_core import Rect
from page_structure import (
    CAPTION, NUMBERED, SUBQUESTION, classify_row, enclosing_bounds, group_rows, page_layout,
)
from question_regions import Question, QuestionPart, QuestionRole as Role
from study import BlockFormat, Extraction


SECTION = re.compile(r"^(?:[一二三四五六七八九十]+[、.]\s*)?(?:(?:单项|多项)?选择|填空|解答|判断|计算|证明)题(?:$|[\s(:【,，])")
DIAGNOSTIC = re.compile(r"^诊断自测")
TEXTBOOK = re.compile(r"^\d+[.、]\s*\(\s*(?:人教|苏教|北师|沪教|鲁科|湘教)")
NUMBERED_QUESTION = re.compile(r"^第\s*[\d一二三四五六七八九十百]+\s*题(?!\s*图)")
OPTION = re.compile(r"^(?:[A-H]\s*[.、)]|\(\s*[A-H]\s*\))")
MARKER = re.compile(r"(?:[【\[(]\s*(答案|参考答案|解析|分析|解答|详解|解)\s*[】\])]\s*[:：]?|(答案|参考答案|解析|分析|解答|详解|解)\s*[:：])")
CONTINUED = re.compile(r"^(?:[【(\[]\s*)?(?:接上页|续上页|续前页|续上题)")
FIGURE_NUMBER = re.compile(r"^(?:第\s*)?(\d+)\s*题图")
QUESTION_NUMBER = re.compile(r"^(?:第\s*)?(\d+)(?=\s*题|[.、])")


@dataclass
class Candidate:
    label: str
    parts: list[QuestionPart] = field(default_factory=list)

    def freeze(self):
        part = self.parts[0]
        key = sha256(f"{part.page_id}:{part.bounds}".encode()).hexdigest()[:24]
        return Question(key, self.label, tuple(self.parts))


@dataclass
class LaneSpan:
    question: Candidate
    left: int
    right: int
    top: int
    bottom: int


def add_rows(candidate, page, box, value, role):
    # Two explicitly labelled sections may share one OCR line.
    markers = [match for match in MARKER.finditer(value)
               if match.start() == 0 or value[match.start() - 1] in " ]】)；;。"]
    if not markers:
        candidate.parts.append(QuestionPart.from_page(page, box, role))
        return role
    cuts = [(0, role)] if markers[0].start() else []
    cuts.extend((match.start(), Role.ANSWER if "答案" in (match[1] or match[2])
                 else Role.ANALYSIS) for match in markers)
    cuts.append((len(value), role))
    for (start, role), (end, _) in zip(cuts, cuts[1:]):
        left = box.left + round(box.width * start / len(value))
        right = box.left + round(box.width * end / len(value))
        if left < right:
            candidate.parts.append(QuestionPart.from_page(
                page, Rect(left, box.top, right, box.bottom), role))
    return role


def adjacent(previous, page):
    if previous is None:
        return False
    left, right = previous.split_origin, page.split_origin
    if left and right and left.parent_id == right.parent_id:
        return right.index == left.index + 1
    first, second = previous.pdf_origin, page.pdf_origin
    if first or second:
        return bool(first and second and first.document_id == second.document_id
                    and second.page == first.page + 1)
    return True


def collect_page(page, candidates, previous):
    scan = page.scan
    if scan is None:
        return None
    layout = page_layout(scan)
    spans, captions = [], []
    section = False
    for band_index, band in enumerate(layout.bands):
        following = [line.bounds.top for other in layout.bands[band_index + 1:]
                     for lane in other.columns for line in lane]
        band_bottom = scan.area.top + min(following, default=scan.area.height)
        for column_index, column in enumerate(band.columns):
            rows = group_rows(line for line in column if Extraction.ALL.includes(line.kind))
            if not rows:
                continue
            values = [normalize("NFKC", " ".join(line.text.strip() for line in row)).strip() for row in rows]
            column_box = enclosing_bounds(column)
            left, right = scan.area.left, scan.area.right
            if layout.gutter is not None:
                gutter = left + layout.gutter
                if (len(band.columns) == 2 and column_index == 0) or column_box.right <= layout.gutter:
                    right = gutter
                elif len(band.columns) == 2 or column_box.left >= layout.gutter:
                    left = gutter
            active, span, role = None, None, Role.STEM
            for index, (row, value) in enumerate(zip(rows, values)):
                if not value:
                    continue
                local = enclosing_bounds(row)
                box = local.translated(scan.area.left, scan.area.top)
                override = next((line.role for line in row if line.role), None)
                has_options = any(OPTION.match(text) for text in values[index + 1:index + 4])
                semantic = override or classify_row(value, in_question=active is not None, has_options=has_options)
                is_section = bool(SECTION.match(value) or DIAGNOSTIC.match(value))
                question = not CAPTION.match(value) and (semantic == "question" or (
                    override is None and (NUMBERED_QUESTION.match(value) or TEXTBOOK.match(value)
                                          or section and NUMBERED.match(value))))
                closed = not question and (is_section or semantic in ("heading", "callout_label") or
                                           (semantic == "list_item" and NUMBERED.match(value)))
                if question or closed:
                    if span:
                        span.bottom = box.top
                    active, span = None, None
                    if closed:
                        if is_section or semantic in ("heading", "callout_label"):
                            section = is_section
                        previous = None
                continuation = MARKER.match(value) or OPTION.match(value) or SUBQUESTION.match(value) or CONTINUED.match(value)
                if question:
                    active = Candidate(value[:65])
                    candidates.append(active)
                    role = Role.STEM
                elif not closed and active is None and index == 0 and continuation and previous is not None:
                    active = previous
                    role = Role.STEM
                if active is None:
                    continue
                if span is None:
                    span = LaneSpan(active, left, right, box.top, band_bottom)
                    spans.append(span)
                if CAPTION.match(value) or semantic == "caption":
                    captions.append((box, value))
                elif semantic == "option" or OPTION.match(value):
                    role = add_rows(active, page, box, value, Role.OPTION)
                else:
                    part_role = Role.STEM if semantic == "subquestion" or SUBQUESTION.match(value) else role
                    role = add_rows(active, page, box, value, part_role)
            previous = active
    attach_figures(page, spans, captions)
    return previous


def attach_figures(page, spans, captions):
    if not spans:
        return
    scan = page.scan
    sheet = page.export_sheet()
    blocks = local_blocks(sheet, Extraction.ALL)
    box_list = [*image_regions(sheet, blocks, auto_figures=True, review_regions=[]),
                *(block.bounds for block in blocks if block.format == BlockFormat.TABLE)]
    for local in dict.fromkeys(box_list):
        box = local.translated(scan.area.left, scan.area.top)
        matches = [span for span in spans if span.top <= box.center_y < span.bottom
                   and min(span.right, box.right) - max(span.left, box.left) >= box.width * 0.78
                   and span.question.parts]
        if len(matches) != 1:
            continue
        owner = matches[0].question
        number = QUESTION_NUMBER.match(owner.label)
        nearby = [FIGURE_NUMBER.match(text) for caption, text in captions
                  if 0 <= caption.top - box.bottom <= max(caption.height * 2, 12)
                  and min(box.right, caption.right) > max(box.left, caption.left)]
        if number and any(match and match[1] != number[1] for match in nearby):
            continue
        part = QuestionPart.from_page(page, box, Role.FIGURE)
        at = next((i for i, other in enumerate(owner.parts)
                   if i and other.page_id == page.id and other.display_bounds(page).top > box.top),
                  len(owner.parts))
        owner.parts.insert(at, part)


def propose_questions(pages):
    candidates, prior, previous = [], None, None
    for page in pages:
        previous = collect_page(page, candidates, previous if adjacent(prior, page) else None)
        prior = page
    return tuple(candidate.freeze() for candidate in candidates if candidate.parts)


def refresh_questions(current, proposals, page_ids):
    retained = [question for question in current if question.manual]
    rank = {page_id: index for index, page_id in enumerate(page_ids)}
    positions, positioned = {}, []
    for index, proposal in enumerate(proposals):
        anchor = proposal.parts[0]
        page_rank = rank[anchor.page_id]
        owner = next((question for question in retained if question.id == proposal.id
                      or any(part.role == Role.STEM and covers_anchor(part, anchor)
                             for part in question.parts)), None)
        if owner is None:
            positions[proposal.id] = (page_rank, index)
            positioned.append((page_rank, index, 0, proposal))
        else:
            positions.setdefault(owner.id, (page_rank, index))
    old_indices = {question.id: index for index, question in enumerate(current)}
    for question in retained:
        anchor = question.parts[0]
        page_rank = rank.get(anchor.page_id, len(rank))
        old_index = old_indices[question.id]
        if question.id in positions:
            page_rank, index = positions[question.id]
        else:
            neighbors = [positions[item.id][1] for item in current[:old_index]
                         if item.id in positions and positions[item.id][0] == page_rank]
            index = max(neighbors) + 0.5 if neighbors else len(proposals)
        positioned.append((page_rank, index, old_index, question))
    return tuple(item[-1] for item in sorted(positioned, key=lambda item: item[:3]))


def covers_anchor(part, anchor):
    overlap = part.bounds.intersection(anchor.bounds) if part.page_id == anchor.page_id else None
    return overlap is not None and overlap.width * overlap.height >= anchor.bounds.width * anchor.bounds.height * 0.6
