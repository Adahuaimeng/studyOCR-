"""Workbook entries for reviewing questions and taking notes."""

from dataclasses import dataclass, replace
from enum import StrEnum
import re
from unicodedata import normalize

from ocr_core import TextKind
from page_structure import group_rows, page_layout
from question_regions import QuestionPart, QuestionRole, part_data, read_parts


class EntryKind(StrEnum):
    QUESTION = "错题"
    NOTE = "手写笔记"


class EntryMode(StrEnum):
    TRANSCRIPT = "转写"
    IMAGE = "保留图像"
    INDEX = "仅建索引"


def search_key(value):
    return normalize("NFKC", value).strip().casefold()


def parse_topics(value):
    topics = {}
    for raw in re.split(r"[,，、;；\n]", value):
        if topic := raw.strip():
            topics.setdefault(search_key(topic), topic)
    return tuple(topics.values())


@dataclass(frozen=True)
class NotebookEntry:
    id: str
    title: str
    kind: EntryKind
    mode: EntryMode
    sources: tuple[QuestionPart, ...]
    subject: str = ""
    chapter: str = ""
    topics: tuple[str, ...] = ()
    transcript: str = ""
    question_id: str = ""

    def matches(self, query="", *, subject="", chapter="", topic="", kind=""):
        if subject and search_key(self.subject) != search_key(subject):
            return False
        if chapter and search_key(self.chapter) != search_key(chapter):
            return False
        if topic and search_key(topic) not in {search_key(value) for value in self.topics}:
            return False
        if kind and self.kind != kind:
            return False
        search = search_key(" ".join((self.title, self.subject, self.chapter, *self.topics, self.transcript)))
        return all(word in search for word in search_key(query).split())


def notebook_entry_data(entry):
    return {"id": entry.id, "title": entry.title, "kind": entry.kind.name.lower(), "mode": entry.mode.name.lower(),
            "sources": [part_data(source) for source in entry.sources], "subject": entry.subject,
            "chapter": entry.chapter, "topics": list(entry.topics), "transcript": entry.transcript,
            "question_id": entry.question_id}


def read_notebook_entries(items, pages):
    if not isinstance(items, list):
        raise ValueError("工作稿中的错题本列表无效")
    entries, ids = [], set()
    for item in items:
        key, title = item["id"], item["title"]
        subject, chapter, transcript, question_id = (item.get(field, "") for field in (
            "subject", "chapter", "transcript", "question_id"))
        topics = item.get("topics", [])
        mode = EntryMode[item["mode"].upper()]
        if (not all(isinstance(value, str) for value in (key, title, subject, chapter, transcript, question_id))
                or not key or ":" in key or key in ids or not title.strip() or not isinstance(topics, list)
                or any(not isinstance(topic, str) or not topic.strip() for topic in topics)
                or (mode != EntryMode.TRANSCRIPT and transcript)
                or (mode == EntryMode.TRANSCRIPT and not transcript.strip())):
            raise ValueError("工作稿中的错题本条目无效")
        entries.append(NotebookEntry(key, title, EntryKind[item["kind"].upper()], mode,
                                     read_parts(item["sources"], pages),
                                     subject, chapter, tuple(topics), transcript, question_id))
        ids.add(key)
    return tuple(entries)


def seed_transcript(entry, pages):
    """Reuse saved OCR in source order and exclude printed lines for a note."""
    rows = []
    seen = set()
    for source in entry.sources:
        page = pages[source.page_id]
        if source.role == QuestionRole.FIGURE or page.scan is None:
            continue
        scan = page.scan
        area = source.display_bounds(page).relative_to(scan.area)
        lines = []
        for line in scan.lines:
            key = (page.id, line)
            if key in seen or line.kind == TextKind.OMIT or (
                entry.kind == EntryKind.NOTE and line.kind == TextKind.PRINTED
            ):
                continue
            overlap = area.intersection(line.bounds)
            if overlap and overlap.width * overlap.height >= line.bounds.width * line.bounds.height * 0.45:
                seen.add(key)
                lines.append(line)
        layout = page_layout(replace(scan, lines=tuple(lines)))
        rows.extend(" ".join(line.text.strip() for line in row)
                    for band in layout.bands for column in band.columns for row in group_rows(column))
    return "\n".join(row for row in rows if row)
