"""Persist structure review decisions tied to the archive and source blocks."""

from dataclasses import replace
import json
import re

from archive_fields import review_identity
from archive_structure import ROLES, inspect_structure
from exports import export_path
from file_publish import publish_files


LIMIT = 8 * 1024**2
ID = re.compile(r"[0-9a-f]{20}")


def structure_review_path(archive):
    return archive.with_suffix(".ocrstructure.json")


def decision(item):
    return {"id": item.id, "kind": item.kind, "level": item.level,
            "target": item.target, "continued_from": item.continued_from}


def load_structure_reviews(path, data):
    if not path.exists():
        return {}
    if path.stat().st_size > LIMIT:
        raise ValueError("结构复核文件过大")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload["version"] != 1 or payload["archive"] != review_identity(data):
            raise ValueError("结构复核文件与当前归档不匹配")
        pages = {}
        for key, decisions in payload["pages"].items():
            number = int(key)
            if str(number) != key or not 1 <= number <= len(data["pages"]):
                raise ValueError("结构复核页码无效")
            have = set()
            for item in decisions:
                if (set(item) != {"id", "kind", "level", "target", "continued_from"}
                        or not ID.fullmatch(item["id"]) or item["id"] in have or item["kind"] not in ROLES
                        or type(item["level"]) is not int or not 0 <= item["level"] <= 4
                        or any(value is not None and not ID.fullmatch(value) for value in
                               (item["target"], item["continued_from"]))):
                    raise ValueError("结构复核条目无效")
                have.add(item["id"])
            pages[number] = tuple(decisions)
        return pages
    except (KeyError, TypeError, AttributeError, UnicodeError, RecursionError) as error:
        raise ValueError("无法读取结构复核文件") from error


def apply_structure_review(page, decisions, previous=None):
    if decisions is None:
        return page
    originals = {item.id: item for item in page.blocks}
    if set(originals) != {item["id"] for item in decisions}:
        raise ValueError(f"第 {page.number} 页的结构候选已变化，需要重新复核")
    current = {item["id"]: item["kind"] for item in decisions}
    prior_tables = {item.id for item in previous.blocks if item.kind == "table"} if previous else set()
    result = []
    for record in decisions:
        original = originals[record["id"]]
        kind, level = record["kind"], record["level"]
        target, continued = record["target"], record["continued_from"]
        if ((kind == "heading") != (level > 0)
                or (target and (kind != "caption" or current.get(target) not in ("figure", "table")))
                or (continued and (kind != "table" or continued not in prior_tables))):
            raise ValueError(f"第 {page.number} 页的结构关联已失效，需要重新复核")
        result.append(replace(original, kind=kind, level=level, target=target, continued_from=continued))
    return replace(page, blocks=tuple(result))


def save_structure_reviews(path, data, reviews, *, original):
    if path.is_symlink():
        raise ValueError("请将结构复核保存为同目录内的普通文件")
    if load_structure_reviews(path, data) != original:
        raise ValueError("结构复核文件已被其他窗口修改，请重新打开归档")
    payload = json.dumps({"version": 1, "archive": review_identity(data), "pages": reviews},
                         ensure_ascii=False, indent=2)
    if len(payload.encode("utf-8")) > LIMIT:
        raise ValueError("结构复核文件过大")
    if path.exists():
        with export_path(path) as pending:
            pending.write_text(payload, encoding="utf-8")
    else:
        publish_files(((path, lambda target: target.write_text(payload, encoding="utf-8")),))


def reviewed_structure(source, data, pages, reviews):
    requested = tuple(sorted(set(pages)))
    needed = set(requested)
    while True:
        prior = {page - 1 for page in needed if page > 1 and any(
            item["continued_from"] for item in reviews.get(page, ()))}
        if prior <= needed:
            break
        needed.update(prior)
    inferred = inspect_structure(source, data, needed)
    changed = {page.number for page in inferred if page.number in reviews and
               {item.id for item in page.blocks} != {item["id"] for item in reviews[page.number]}}
    # Exact legacy matches preserve decisions for pages reviewed before caption wrapping changed.
    legacy = {}
    if changed:
        legacy = {page.number: page for page in inspect_structure(source, data, changed, wrap_english=False)
                  if {item.id for item in page.blocks} == {item["id"] for item in reviews[page.number]}}
    available = {}
    for page in inferred:
        page = legacy.get(page.number, page)
        available[page.number] = apply_structure_review(
            page, reviews.get(page.number), available.get(page.number - 1))
    return tuple(available[number] for number in requested)
