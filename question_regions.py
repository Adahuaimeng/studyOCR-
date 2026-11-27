"""Source regions for a question, independent of display rotation and OCR."""

from dataclasses import dataclass, replace
from enum import StrEnum
from uuid import uuid4

from ocr_core import Rect
from ocr_quality import rotated_bounds


class QuestionRole(StrEnum):
    STEM = "stem"
    OPTION = "option"
    ANSWER = "answer"
    ANALYSIS = "analysis"
    FIGURE = "figure"


ROLE_LABELS = dict(zip(QuestionRole, ("题干", "选项", "答案", "解析", "图表")))
WORKSHEET_TEXT_ROLES = frozenset((QuestionRole.STEM, QuestionRole.OPTION))
MAX_WORKSHEET_TEXT = 4000


@dataclass(frozen=True)
class QuestionPart:
    page_id: str
    bounds: Rect
    role: QuestionRole
    worksheet_text: str = ""

    def with_worksheet_text(self, value):
        value = value.strip()
        if len(value) > MAX_WORKSHEET_TEXT or (value and self.role not in WORKSHEET_TEXT_ROLES):
            raise ValueError("练习用正文仅用于题干、选项，最多 4000 字")
        return replace(self, worksheet_text=value)

    @classmethod
    def from_page(cls, page, bounds, role):
        if bounds.intersection(page.bounds) != bounds:
            raise ValueError("题目区域必须位于原图内")
        return cls(page.id, rotated_bounds(bounds, page.image.size, -page.rotation % 360), role)

    def display_bounds(self, page):
        size = page.image.size
        if page.rotation in (90, 270):
            size = size[::-1]
        return rotated_bounds(self.bounds, size, page.rotation)


@dataclass(frozen=True)
class Question:
    id: str
    label: str
    parts: tuple[QuestionPart, ...]
    manual: bool = False

    def edited(self, parts):
        return replace(self, parts=tuple(parts), manual=True)

    def split(self, index):
        if not 0 < index < len(self.parts):
            raise ValueError("请选择要拆为新题的区域")
        return (self.edited(self.parts[:index]),
                Question(uuid4().hex, self.label + "（拆分）", self.parts[index:], True))

    def merge(self, other):
        return self.edited(dict.fromkeys((*self.parts, *other.parts)))


def part_data(part):
    data = {"page_id": part.page_id, "bounds": [part.bounds.left, part.bounds.top,
                                              part.bounds.right, part.bounds.bottom],
            "role": part.role.value}
    if part.worksheet_text:
        data["worksheet_text"] = part.worksheet_text
    return data


def question_data(question):
    return {"id": question.id, "label": question.label, "manual": question.manual,
            "parts": [part_data(part) for part in question.parts]}


def read_parts(entries, pages):
    if not isinstance(entries, list) or not entries:
        raise ValueError("工作稿中的原图区域列表无效")
    parts = []
    for entry in entries:
        coords = entry["bounds"]
        if len(coords) != 4 or any(type(value) is not int for value in coords):
            raise ValueError("工作稿中的原图区域无效")
        part = QuestionPart(entry["page_id"], Rect(*coords), QuestionRole(entry["role"]))
        value = entry.get("worksheet_text", "")
        if not isinstance(value, str):
            raise ValueError("工作稿中的练习用正文无效")
        part = part.with_worksheet_text(value)
        page = pages[part.page_id]
        box = part.display_bounds(page)
        if box.intersection(page.bounds) != box:
            raise ValueError("工作稿中的区域超出原图")
        parts.append(part)
    return tuple(parts)


def read_questions(items, pages):
    if not isinstance(items, list):
        raise ValueError("工作稿中的题目列表无效")
    questions = []
    ids = set()
    for item in items:
        key, label, manual = item["id"], item["label"], item["manual"]
        if (not isinstance(key, str) or not key or ":" in key or key in ids or not isinstance(label, str)
                or type(manual) is not bool):
            raise ValueError("工作稿中的题目信息无效")
        questions.append(Question(key, label, read_parts(item["parts"], pages), manual))
        ids.add(key)
    return tuple(questions)
