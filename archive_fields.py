"""Rule-based archive field candidates, clause headings and human reviews."""

from dataclasses import asdict, dataclass, replace
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
from unicodedata import normalize

from exports import export_path
from file_publish import publish_files
from ocr_core import Rect


FIELD_LABELS = {
    "amount": "金额", "date": "日期", "currency": "币种", "unit": "单位",
    "buyer": "采购／甲方", "supplier": "供应／乙方",
}

MONEY_LABEL = re.compile(r"签约合同价|(?:本)?合同(?:总金额|总额|总价|金额|价款|价格)|采购合同的总金额|"
                         r"含税总价|成交总价|价税合计|合计金额|总金额|总价款")
MONEY_NUMBER = r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?:\.\d{1,4})?(?!\d)|(?<![\d.,])\d{1,15}(?:\.\d{1,4})?(?!\d)"
CURRENCY_NUMBER = re.compile(rf"(?:[¥￥$€£]|人民币|美元|欧元|港币|英镑|CNY|RMB|USD|EUR|HKD|JPY|GBP)"
                             rf"\s*[:：]?(?P<value>{MONEY_NUMBER})(?P<unit>万元|亿元|元)?", re.I)
NUMBER_UNIT = re.compile(rf"(?P<value>{MONEY_NUMBER})\s*(?P<unit>万元|亿元|元)(?![器件素])")
UPPER = re.compile(r"[壹贰貳叁參肆伍陆陸柒捌玖零〇一二三四五六七八九十百千拾佰仟万萬亿億]+[元圆圓]"
                   r"(?:[零〇壹贰貳叁參肆伍陆陸柒捌玖一二三四五六七八九]?[壹贰貳叁參肆伍陆陸柒捌玖零〇一二三四五六七八九][角分]){0,2}[整正]?")
UPPER_DIGITS = {letter: number for number, letters in enumerate(
    ("零〇", "壹一", "贰貳二", "叁參三", "肆四", "伍五", "陆陸六", "柒七", "捌八", "玖九"))
    for letter in letters}
SMALL_UNITS = {"十": 10, "拾": 10, "百": 100, "佰": 100, "千": 1000, "仟": 1000}
DATE_PATTERN = re.compile(r"(?<!\d)((?:19|20)\d{2})(?:年(\d{1,2})月(\d{1,2})日|"
                          r"([-./])(\d{1,2})\4(\d{1,2}))(?!\d)")
DATE_LABEL = re.compile(r"签[订署定](?:日期|时间)|印发日期|发布日期|计划开工日期|计划竣工日期|"
                        r"开工日期|竣工日期|交货(?:时间|日期)|交付日期|生效日期|截止日期|付款日期")
MONEY_CODES = {
    "人民币": "CNY", "RMB": "CNY", "CNY": "CNY", "美元": "USD", "USD": "USD",
    "欧元": "EUR", "EUR": "EUR", "港币": "HKD", "港元": "HKD", "HKD": "HKD",
    "日元": "JPY", "JPY": "JPY", "英镑": "GBP", "GBP": "GBP",
}
CURRENCY = re.compile(r"人民币|美元|欧元|港币|港元|日元|英镑|(?<![A-Z])(?:RMB|CNY|USD|EUR|HKD|JPY|GBP)(?![A-Z])", re.I)
PURCHASE = r"甲方(?:[（(](?:采购人|采购方|需方)[)）])?|采购(?:人|方|单位)(?:\(甲方\))?|发包(?:人|方)|需方"
SUPPLY = r"乙方(?:[（(](?:成交供应商|供应商|供方)[)）])?|供应商(?:\(乙方\))?|承包(?:人|方)|供方|卖方"
PARTY = re.compile(rf"^(?:(?P<buyer>{PURCHASE})|(?P<supplier>{SUPPLY}))[:：](?P<value>.+)")
PARTY_NEXT = re.compile(rf"(?:(?:{PURCHASE}|{SUPPLY})[:：]|采购计划号[:：]|招标编号[:：]|地址[:：]|"
                        r"住所地[:：]|联系人[:：]|电话[:：])")
UNIT = r"平方米|平方厘米|立方米|公里|千克|公斤|毫升|厘米|毫米|万元|亿元|m2|m3|km|kg|㎡|m²|m³|米|升|吨|克|元|套|台|双|包|件|册|张|辆|箱|瓶|卷|批|份|本|把|处|盒|袋"
LABEL_UNIT = re.compile(rf"(?:计量单位|数量单位|金额单位|单位)[:：](?P<value>{UNIT})(?![A-Za-z])")
QUANTITY_UNIT = re.compile(rf"(?<![\dA-Za-z.])\d+(?:\.\d+)?\s*(?P<value>{UNIT})(?![A-Za-z])")
PACK_UNIT = re.compile(r"\d+\s*(?:张|件|册|瓶)\s*[/／]\s*(?P<value>包|盒|箱|袋)")
TABLE_UNIT = re.compile(r"(?<!\S)(?P<value>双|套|台|包|件|册|张|辆|箱|瓶|卷|批|份|本|把)(?!\S)")
MONEY_HEADER_UNIT = re.compile(rf"(?:合同金额|总金额|金额|单价|总价)\((?P<value>{UNIT})\)")
UNIT_ALIASES = {"m2": "平方米", "㎡": "平方米", "m²": "平方米",
                "m3": "立方米", "m³": "立方米", "km": "公里", "kg": "公斤"}

LEGAL_HEADING = re.compile(r"^(第[零一二三四五六七八九十百千0-9]{1,10}[编章节目条款])[:：、. ]*(.*)")
CHINESE_HEADING = re.compile(r"^[（(]?([一二三四五六七八九十百]{1,5})[)、.](.+)")
DECIMAL_HEADING = re.compile(r"^(\d{1,3}(?:\.\d{1,3}){1,3})[、.)]?(?![\d.%])([^\d].+)$")
UNDOTTED_HEADING = re.compile(r"^[一二三四五六七八九十]{1,3}(?:合同组成|合同标的|合同文件|合同期限|合同金额|"
                              r"服务项目|价格形式|价款|包装|结算|保密|付款|履约|交货|争议|违约|验收)")
UPPER_START = re.compile(r"(?:人民币(?:\(大写\)|大写)?|大写)[():：]*")
IGNORABLE_FORMAT = str.maketrans({"⺠": "民"})


@dataclass(frozen=True)
class Field:
    id: str
    kind: str
    label: str
    value: str
    page: int
    bounds: tuple[int, int, int, int]
    evidence: str
    priority: int
    note: str = ""


@dataclass(frozen=True)
class Clause:
    title: str
    level: int
    page: int
    bounds: tuple[int, int, int, int]


def compact(value):
    return "".join(normalize("NFKC", value).translate(IGNORABLE_FORMAT).split())


def decimal_value(value):
    return format(Decimal(value.replace(",", "")).normalize(), "f")


def upper_amount(value):
    integer, fraction = re.split("[元圆圓]", value, maxsplit=1)
    total = segment = digit = 0
    for char in integer:
        if char in UPPER_DIGITS:
            digit = UPPER_DIGITS[char]
        elif char in SMALL_UNITS:
            segment += (digit or 1) * SMALL_UNITS[char]
            digit = 0
        elif char in "万萬":
            total += (segment + digit) * 10000
            segment = digit = 0
        elif char in "亿億":
            total = (total + segment + digit) * 100000000
            segment = digit = 0
    cents = sum(UPPER_DIGITS[match[1]] * (10 if match[2] == "角" else 1)
                for match in re.finditer(r"(.)((?:角|分))", fraction) if match[1] in UPPER_DIGITS)
    return decimal_value(str(Decimal(total + segment + digit) + Decimal(cents) / 100))


def field(kind, label, value, page, rows, priority, note=""):
    boxes = [row["bounds"] for row in rows]
    bounds = (min(box[0] for box in boxes), min(box[1] for box in boxes),
              max(box[2] for box in boxes), max(box[3] for box in boxes))
    evidence = "\n".join(row["text"] for row in rows)
    identifier = sha256(f"{kind}|{page}|{bounds}|{value}".encode()).hexdigest()[:24]
    return Field(identifier, kind, label, value, page, bounds, evidence, priority, note)


def following_row(row, after):
    box, other = row["bounds"], after["bounds"]
    return (other[1] >= box[1] and other[1] - box[3] <= max(18, (box[3] - box[1]) * 1.6)
            and abs(other[0] - box[0]) <= max(45, (box[2] - box[0]) * .25))


def amounts(text, vicinity, page, rows, continuation=None):
    label = MONEY_LABEL.search(text[:80])
    upper_mark = ("大写" in text or "小写" in text or MONEY_LABEL.search(vicinity or ""))
    if not (label or upper_mark):
        return
    context = text[label.end():] if label else text
    if not label and not ("大写" in text or "小写" in text or "金额" in text):
        return
    upper = None
    upper_rows = rows
    upper_prefix = UPPER_START.search(context)
    if upper_prefix:
        balance = context[upper_prefix.end():]
        upper = UPPER.match(balance)
        if not upper and continuation:
            upper = UPPER.match(balance + compact(continuation["text"]))
            if upper and upper.end() > len(balance):
                upper_rows = (*rows, continuation)
    numeric = CURRENCY_NUMBER.search(context) or NUMBER_UNIT.search(context)
    if not numeric and label:
        numeric = re.match(rf"^(?:\((?:元|含税|小写)\))?[:：]?(?:为|是)?(?P<value>{MONEY_NUMBER})(?![%)、])",
                           context)
    chosen = []
    if numeric:
        value = decimal_value(numeric["value"])
        unit = numeric.groupdict().get("unit")
        if unit in ("万元", "亿元"):
            value = decimal_value(str(Decimal(value) * (10000 if unit == "万元" else 100000000)))
        chosen.append((value, rows, "小写"))
    if upper:
        chosen.append((upper_amount(upper[0]), upper_rows, "大写"))
    if not chosen:
        return
    conflict = len({value for value, _, _ in chosen}) > 1
    title = label[0] if label else "金额"
    primary = 9 if label or MONEY_LABEL.search(vicinity or "") else 6
    for value, evidence, representation in chosen:
        yield field("amount", f"{title}（{representation}）", value, page, evidence, primary,
                    "大小写金额不一致，请核对原页" if conflict else "")


def fields_on_line(text, row, previous, after, page):
    rows = (row,)
    neighbor = compact(previous["text"]) if previous and following_row(previous, row) else ""
    continuation = after if after and following_row(row, after) else None
    yield from amounts(text, neighbor, page, rows, continuation)
    for match in DATE_PATTERN.finditer(text):
        year, month, day = match[1], match[2] or match[5], match[3] or match[6]
        try:
            parsed = date(int(year), int(month), int(day)).isoformat()
        except ValueError:
            continue
        context = text[max(0, match.start() - 32):match.start()]
        labels = list(DATE_LABEL.finditer(context))
        label = labels[-1][0] if labels else "日期"
        if label == "日期" and text[match.end():].startswith("印发"):
            label = "印发日期"
        yield field("date", label, parsed, page, rows, 8 if label != "日期" else 4)
    for match in CURRENCY.finditer(text):
        yield field("currency", match[0].upper(), MONEY_CODES[match[0].upper()], page, rows, 7)
    original_spacing = normalize("NFKC", row["text"])
    for pattern, source, rank in ((LABEL_UNIT, text, 8), (MONEY_HEADER_UNIT, text, 7),
                                  (QUANTITY_UNIT, original_spacing, 4), (PACK_UNIT, original_spacing, 4)):
        for match in pattern.finditer(source):
            name = match["value"]
            yield field("unit", "计量单位", UNIT_ALIASES.get(name, name), page, rows, rank)
    if re.match(r"^\d{1,3}", text) and re.search(r"\d{2,}", text):
        for match in TABLE_UNIT.finditer(row["text"]):
            yield field("unit", "单位列", match["value"], page, rows, 5)
    if match := PARTY.match(text):
        name = PARTY_NEXT.split(match["value"], maxsplit=1)[0].split(";", 1)[0].strip(" ,、。.")
        if 2 <= len(name) <= 95 and name not in {"(公章)", "(签章)", "(盖章)"}:
            kind = "buyer" if match["buyer"] else "supplier"
            yield field(kind, FIELD_LABELS[kind], name, page, rows, 8)


def detect_fields(data):
    results = {}
    for page_number, page in enumerate(data["pages"], 1):
        lines = page["lines"]
        for index, row in enumerate(lines):
            text = compact(row["text"])
            previous = lines[index - 1] if index else None
            following = lines[index + 1] if index + 1 < len(lines) else None
            for item in fields_on_line(text, row, previous, following, page_number):
                existing = results.get(item.id)
                if existing is None or (item.priority, bool(item.note)) > (existing.priority, bool(existing.note)):
                    results[item.id] = item
    candidates = list(results.values())
    amount_pages = {}
    for item in candidates:
        if item.kind == "amount":
            amount_pages.setdefault(item.page, []).append(item)
    for monetary in amount_pages.values():
        for item in monetary:
            opposite = "小写" if "大写" in item.label else "大写"
            height = item.bounds[3] - item.bounds[1]
            if any(opposite in other.label and item.value != other.value
                   and abs(other.bounds[1] - item.bounds[1]) <= 4 * max(height, other.bounds[3] - other.bounds[1])
                   for other in monetary):
                results[item.id] = replace(item, note="附近大小写金额不一致，请核对原页")
        conflicted = {item.value for item in monetary if results[item.id].note}
        for item in monetary:
            if item.value in conflicted and not results[item.id].note:
                results[item.id] = replace(item, note="同页金额有冲突，请核对原页")
    order = {kind: index for index, kind in enumerate(FIELD_LABELS)}
    return sorted(results.values(), key=lambda item: (order[item.kind], -item.priority, item.page, item.bounds[1]))


def detect_clauses(data):
    clauses = []
    for number, page in enumerate(data["pages"], 1):
        for row in page["lines"]:
            text = compact(row["text"])
            if not 3 <= len(text) <= 120:
                continue
            if match := LEGAL_HEADING.match(text):
                level = 2 if match[1][-1] in "条款" else 1
            elif CHINESE_HEADING.match(text) or (len(text) <= 38 and UNDOTTED_HEADING.match(text)):
                level = 2
            elif (match := DECIMAL_HEADING.match(text)) and match[2][0] not in "元万元%％年月日":
                level = 3
            else:
                continue
            clauses.append(Clause(text, level, number, tuple(row["bounds"])))
    return clauses


def review_path(archive):
    return archive.with_suffix(".ocrfields.json")


def review_identity(data):
    return {"original": data["original"]["sha256"], "searchable": data["searchable"]["sha256"]}


def review_value(value):
    value = value.strip()
    if not value or len(value) > 300 or any(ord(char) < 32 for char in value):
        raise ValueError("请填写 1 至 300 字的单行字段值")
    return value


def load_reviews(path, data):
    if not path.exists():
        return {}
    if path.stat().st_size > 8 * 1024**2:
        raise ValueError("字段复核文件过大")
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
        if records["version"] != 1 or records["archive"] != review_identity(data):
            raise ValueError("字段复核文件与当前归档不匹配")
        result = {}
        for record in records["confirmed"]:
            item = Field(**record)
            if (not re.fullmatch(r"[0-9a-f]{24}", item.id) or item.id in result
                    or item.kind not in FIELD_LABELS or type(item.page) is not int
                    or not 1 <= item.page <= len(data["pages"]) or not isinstance(item.evidence, str)
                    or not isinstance(item.label, str) or not isinstance(item.note, str)
                    or type(item.priority) is not int or len(item.bounds) != 4
                    or any(type(value) is not int for value in item.bounds)):
                raise ValueError("字段复核条目无效")
            box = Rect(*item.bounds)
            if box.intersection(Rect(0, 0, *data["pages"][item.page - 1]["size"])) != box:
                raise ValueError("字段复核坐标越界")
            result[item.id] = replace(item, value=review_value(item.value), bounds=tuple(item.bounds))
        return result
    except (KeyError, TypeError, AttributeError, UnicodeError) as error:
        raise ValueError("无法读取字段复核文件") from error


def save_reviews(path, data, confirmed, *, prior):
    payload = {"version": 1, "archive": review_identity(data), "confirmed": [asdict(item) for item in confirmed.values()]}
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if path.is_symlink():
        raise ValueError("请将字段复核保存为同目录内的普通文件")
    if load_reviews(path, data) != prior:
        raise ValueError("字段复核文件已被其他窗口修改，请重新打开归档")
    if path.exists():
        with export_path(path) as temporary:
            temporary.write_text(content, encoding="utf-8")
    else:
        publish_files(((path, lambda target: target.write_text(content, encoding="utf-8")),))
