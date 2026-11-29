"""Validate the v1 document interchange JSON and its portable assets."""

from functools import cache
import json
from pathlib import Path
import re


FORMAT = "studyocr.document"
VERSION = 1
MAX_JSON_BYTES = 64 * 1024**2
MAX_ISSUES = 100
SCHEMA_PATH = Path(__file__).with_name("schemas") / "studyocr-document-v1.schema.json"
ASSET_NAME = re.compile(r"assets/[a-zA-Z0-9][a-zA-Z0-9._-]*\.png")


def unique_members(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError("JSON 对象含重复字段")
        data[key] = value
    return data


def reject_nonfinite(value):
    raise ValueError("JSON 含非有限数值")


def read_ir(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_JSON_BYTES + 1)
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("结构交换 JSON 超过 64 MiB")
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_members, parse_constant=reject_nonfinite)


@cache
def schema_validator():
    from jsonschema import Draft202012Validator

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def pointer(path):
    return "/" + "/".join(str(part).replace("~", "~0").replace("/", "~1") for part in path) if path else ""


def check_position(record, size, rotation, where, issue):
    if "bounds" not in record:
        return None
    bounds, original = record["bounds"], record["input_bounds"]
    if bounds is None and original is None:
        return None
    if bounds is None or original is None:
        issue("coordinate_pair", where, "显示坐标和输入坐标应同时存在")
        return None
    width, height = size
    left, top, right, bottom = bounds
    if not (0 <= left < right <= width and 0 <= top < bottom <= height):
        issue("bounds", where + "/bounds", "像素坐标为空或超出显示原页")
        return None
    if rotation == 90:
        expected = [top, width - right, bottom, width - left]
    elif rotation == 180:
        expected = [width - right, height - bottom, width - left, height - top]
    elif rotation == 270:
        expected = [height - bottom, left, height - top, right]
    else:
        expected = list(bounds)
    if original != expected:
        issue("input_bounds", where + "/input_bounds", "输入坐标与显示坐标的旋转关系不一致")
    return right - left, bottom - top


def check_asset(asset, size, rotation, where, root, checked, issue):
    from PIL import Image

    bounds_size = check_position(asset, size, rotation, where, issue)
    reference = asset["path"]
    if not ASSET_NAME.fullmatch(reference):
        issue("asset_path", where + "/path", "裁片路径必须是 assets/ 内的相对 PNG 路径")
        return
    if root is None:
        return
    if reference not in checked:
        checked[reference] = None
        try:
            path = (root / reference).resolve(strict=True)
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError("裁片不在导出目录内")
            with Image.open(path) as image:
                if image.format != "PNG":
                    raise ValueError("裁片格式需要为 PNG")
                actual = image.size
                image.verify()
            checked[reference] = actual
        except (OSError, ValueError, SyntaxError, RuntimeError, Image.DecompressionBombError) as error:
            issue("asset_file", where + "/path", f"无法检查裁片 {reference}：{error}")
    if bounds_size and checked[reference] is not None and checked[reference] != bounds_size:
        issue("asset_size", where, "裁片尺寸与显示原页的框选范围不一致")


def walk_block(block, where, issue):
    yield block, where, True
    for key in ("fragments", "caption_sources", "evidence"):
        for i, item in enumerate(block.get(key, ())):
            yield item, f"{where}/{key}/{i}", False
    if table := block.get("table"):
        columns = len(table["rows"][0])
        for row_index, row in enumerate(table["rows"]):
            row_path = f"{where}/table/rows/{row_index}"
            if len(row) != columns:
                issue("table_width", row_path, "单元格数与首行不一致")
            for index, cell in enumerate(row):
                path = f"{row_path}/{index}"
                if row_index == 0 and cell.get("merge_up"):
                    issue("table_merge", path, "第一行单元格无法向上合并")
                yield cell, path, True
                for j, item in enumerate(cell.get("fragments", ())):
                    yield item, f"{path}/fragments/{j}", False


def semantics(data, root, issue):
    pages, blocks, assets = set(), {}, set()
    links, checked = [], {}
    archive = data["source"]["type"] == "archive"
    for i, page in enumerate(data["pages"], 1):
        where = f"/pages/{i - 1}"
        source_page = page["source_page"]
        if page["number"] != i:
            issue("page_order", where + "/number", "输出页序应从 1 连续编号")
        if archive and source_page in pages:
            issue("source_page", where + "/source_page", "归档原页重复")
        pages.add(source_page)
        size, rotation = page["source_size"], page["rotation"]
        for j, item in enumerate(page["blocks"]):
            path = f"{where}/blocks/{j}"
            key = item["id"]
            if key in blocks:
                issue("duplicate_id", path + "/id", "输出块 ID 重复")
            blocks[key] = i, source_page, item["kind"]
            if item.get("target") or item.get("continued_from"):
                links.append((i, source_page, item, path))
            for record, record_path, has_asset in walk_block(item, path, issue):
                check_position(record, size, rotation, record_path, issue)
                if has_asset and (asset := record.get("asset")):
                    assets.add(asset["path"])
                    check_asset(asset, size, rotation, record_path + "/asset", root, checked, issue)
    for number, source_page, item, path in links:
        if key := item.get("target"):
            target = blocks.get(key)
            if (item["kind"] != "caption" or target is None or target[0] != number
                    or target[2] not in ("figure", "table")):
                issue("caption_target", path + "/target", "题注应关联同一输出页的图形或表格")
        if key := item.get("continued_from"):
            previous = item.get("continued_from_page", source_page - 1)
            target = blocks.get(key)
            if (item["kind"] != "table" or previous < 1 or previous != source_page - 1
                    or (target and (target[1] != previous or target[2] != "table"))
                    or (target is None and previous in pages)):
                issue("continuation_target", path + "/continued_from", "续表关联应指向上一原页的表格")
            elif target is None:
                issue("continuation_outside", path + "/continued_from",
                      f"续表的上一原页 {previous} 未包含在本次导出", severity="warning")
    return len(assets)


def validate_ir(path, *, check_assets=True):
    path = Path(path)
    issues = []
    count = 0

    def issue(code, location, message, *, severity="error"):
        nonlocal count
        if severity == "error":
            count += 1
        if len(issues) < MAX_ISSUES:
            issues.append({"code": code, "path": location, "severity": severity, "message": message})

    pages = assets = 0
    try:
        data = read_ir(path)
    except (OSError, ValueError, UnicodeError, RecursionError) as error:
        issue("input", "", str(error))
    else:
        if isinstance(data, dict) and "schema_version" in data and (
                type(data["schema_version"]) is not int or data["schema_version"] != VERSION):
            issue("version", "/schema_version", "不支持此结构交换版本")
        else:
            try:
                for error in schema_validator().iter_errors(data):
                    issue("schema", pointer(error.absolute_path), error.message[:320])
                    if len(issues) >= MAX_ISSUES:
                        break
            except RecursionError:
                issue("schema", "", "结构交换 JSON 嵌套过深")
            if count == 0:
                pages = len(data["pages"])
                assets = semantics(data, path.parent.resolve() if check_assets else None, issue)
    return {"valid": count == 0, "pages": pages, "assets": assets, "assets_checked": check_assets and pages > 0,
            "issues": issues, "error_count": count}
