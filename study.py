"""Study pages, saved selections, and the portable working draft format."""

from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from hashlib import sha256
import json
from os.path import normcase
from uuid import uuid4
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from PIL import Image

from ocr_core import Rect, Scan, TextKind, TextLine
from ocr_quality import ANGLES, rotated_bounds, rotated_image
from page_preprocess import Preprocessing
from question_regions import Question, question_data, read_questions
from study_notebook import NotebookEntry, notebook_entry_data, read_notebook_entries


MAX_PAGES = 200
MAX_PIXELS = 250_000_000


class Extraction(StrEnum):
    ALL = "全部"
    PRINTED = "仅印刷体"
    HANDWRITTEN = "仅手写体"

    def includes(self, kind: TextKind) -> bool:
        if self == Extraction.ALL:
            return kind != TextKind.OMIT
        return kind == (TextKind.PRINTED if self == Extraction.PRINTED else TextKind.HANDWRITTEN)


class BlockFormat(StrEnum):
    EQUATION = "原生公式"
    TABLE = "可编辑表格"
    INLINE = "正文与行内公式"


@dataclass(frozen=True)
class StructuredBlock:
    bounds: Rect
    kind: TextKind
    format: BlockFormat
    value: str


@dataclass(frozen=True)
class PdfOrigin:
    name: str
    page: int
    total: int
    dpi: float
    document_id: str

    def __post_init__(self):
        if (not isinstance(self.name, str) or not self.name
                or not isinstance(self.document_id, str) or not self.document_id
                or type(self.page) is not int or type(self.total) is not int
                or not 1 <= self.page <= self.total or type(self.dpi) not in (float, int)
                or not 0 < self.dpi <= 300):
            raise ValueError("工作稿中的 PDF 来源无效。")


@dataclass(frozen=True)
class SplitOrigin:
    parent_id: str
    area: Rect
    parent_size: tuple[int, int]
    parent_rotation: int
    index: int

    @property
    def input_bounds(self):
        return rotated_bounds(self.area, self.parent_size, (-self.parent_rotation) % 360)


@dataclass
class StudyPage:
    name: str
    image: Image.Image
    id: str = field(default_factory=lambda: uuid4().hex)
    scan: Scan | None = None
    regions: tuple[Rect, ...] = ()
    blocks: tuple[StructuredBlock, ...] = ()
    rotation: int = 0
    quality: dict | None = None
    figure_exclusions: tuple[Rect, ...] = ()
    figure_captions: tuple[tuple[Rect, Rect], ...] = ()
    duplicate: bool = False
    handout_title: str = ""
    inactive_reviews: tuple[TextLine, ...] = ()
    pdf_origin: PdfOrigin | None = None
    preprocessing: Preprocessing = field(default_factory=Preprocessing)
    split_origin: SplitOrigin | None = None
    split_enabled: bool = False
    input_path_key: str = ""
    capture_at: str = ""

    def __post_init__(self):
        if not self.capture_at:
            self.capture_at = self.image.info.get("capture_at", "")

    @property
    def bounds(self) -> Rect:
        return Rect(0, 0, *self.image.size)

    def export_sheet(self) -> "ExportSheet | None":
        if self.scan is None:
            return None
        return self._sheet(self.scan)

    def _sheet(self, scan):
        return ExportSheet(scan, self.regions, self.blocks, self.figure_exclusions, self.figure_captions,
                           self.id, self.name, self.bounds, self.handout_title, self.rotation, self.name,
                           self.inactive_reviews, pdf_origin=self.pdf_origin, preprocessing=self.preprocessing,
                           split_origin=self.split_origin)

    def photo_sheet(self):
        scan = self.scan
        if scan is None:
            return replace(self._sheet(Scan(self.image, self.bounds, (), 0)), blocks=())
        return self._sheet(replace(scan, image=self.image, area=self.bounds,
                                  lines=translate_lines(scan.lines, scan.area.left, scan.area.top),
                                  suppressed_lines=translate_lines(scan.suppressed_lines, scan.area.left, scan.area.top)))


@dataclass(frozen=True)
class ExportSheet:
    scan: Scan
    regions: tuple[Rect, ...] = ()
    blocks: tuple[StructuredBlock, ...] = ()
    figure_exclusions: tuple[Rect, ...] = ()
    figure_captions: tuple[tuple[Rect, Rect], ...] = ()
    source_id: str | None = None
    source_name: str = ""
    source_extent: Rect | None = None
    handout_title: str = ""
    source_rotation: int = 0
    source_page_name: str = ""
    inactive_reviews: tuple[TextLine, ...] = ()
    pdf_origin: PdfOrigin | None = None
    preprocessing: Preprocessing = field(default_factory=Preprocessing)
    split_origin: SplitOrigin | None = None


@dataclass(frozen=True)
class Selection:
    name: str
    page_id: str
    area: Rect
    lines: tuple[TextLine, ...]
    regions: tuple[Rect, ...]
    blocks: tuple[StructuredBlock, ...]
    figure_exclusions: tuple[Rect, ...] = ()
    figure_captions: tuple[tuple[Rect, Rect], ...] = ()

    def sheet(self, page: StudyPage):
        image = self.area.crop(page.image)
        return ExportSheet(Scan(image, self.area, self.lines, 0), self.regions, self.blocks,
                           self.figure_exclusions, self.figure_captions, page.id, self.name, page.bounds,
                           source_rotation=page.rotation, source_page_name=page.name, pdf_origin=page.pdf_origin,
                           split_origin=page.split_origin)


@dataclass
class StudyDraft:
    pages: list[StudyPage] = field(default_factory=list)
    selections: list[Selection] = field(default_factory=list)
    active_index: int = 0
    export_order: tuple[str, ...] = ()
    questions: tuple[Question, ...] = ()
    notebook_entries: tuple[NotebookEntry, ...] = ()

    def protects_source(self, path):
        key = source_path_key(path)
        return any(page.input_path_key == key for page in self.pages)

    def can_add(self, image):
        loaded_pixels = sum(page.image.width * page.image.height for page in self.pages)
        return (len(self.pages) < MAX_PAGES
                and loaded_pixels + image.width * image.height <= MAX_PIXELS)

    def selection_sheets(self):
        pages = {page.id: page for page in self.pages}
        return tuple(selection.sheet(pages[selection.page_id]) for selection in self.selections)

    def export_pages(self):
        pages = {page.id: page for page in self.pages}
        return tuple(pages[page_id] for page_id in self.export_order if page_id in pages)

    def document_pages(self):
        split = {page.id for page in self.pages if page.split_enabled}
        return tuple(page for page in self.pages
                     if (page.split_origin.parent_id in split if page.split_origin else page.id not in split))

    def document_sheets(self, scope, *, full_photo=False):
        if scope == "collection":
            return self.selection_sheets()
        if scope == "custom":
            pages = self.export_pages()
            if not full_photo and any(page.scan is None for page in pages):
                raise ValueError("自选导出范围含尚未识别的页面。")
        elif scope == "pages":
            pages = (page for page in self.document_pages() if page.scan is not None)
        elif scope == "current":
            pages = (self.pages[self.active_index],) if self.pages and self.pages[self.active_index].scan else ()
        else:
            raise ValueError("未知的文档范围。")
        return tuple(page.photo_sheet() if full_photo else page.export_sheet() for page in pages)


def split_group(draft, page):
    parent_id = page.split_origin.parent_id if page.split_origin else page.id
    parent = next(item for item in draft.pages if item.id == parent_id)
    children = tuple(item for item in draft.pages if item.split_origin and item.split_origin.parent_id == parent_id)
    return parent, tuple(sorted(children, key=lambda item: item.split_origin.index))


def set_split_enabled(draft, parent, children, enabled):
    parent.split_enabled = enabled
    if enabled:
        replacements = {parent.id: tuple(child.id for child in children)}
    else:
        replacements = {child.id: (parent.id,) for child in children}
    draft.export_order = tuple(dict.fromkeys(value for key in draft.export_order
                                             for value in replacements.get(key, (key,))))


def split_page(draft, page, *, vertical, cut):
    # Keep the original and both derived pages so toggling the split never discards edits.
    parent, children = split_group(draft, page)
    if children:
        set_split_enabled(draft, parent, children, True)
        return children
    w, h = parent.image.size
    if not 0 < cut < (w if vertical else h):
        raise ValueError("拆分线需要位于原图内部。")
    if len(draft.pages) + 2 > MAX_PAGES or sum(p.image.width * p.image.height for p in draft.pages) + w * h > MAX_PIXELS:
        raise ValueError("当前工作稿没有足够空间保留原图和两张拆分页。")
    areas = (Rect(0, 0, cut, h), Rect(cut, 0, w, h)) if vertical else (Rect(0, 0, w, cut), Rect(0, cut, w, h))
    labels = ("左页", "右页") if vertical else ("上页", "下页")
    children = tuple(split_child(parent, area, index, label) for index, (area, label) in enumerate(zip(areas, labels)))
    start = next(index for index, item in enumerate(draft.pages) if item.id == parent.id) + 1
    draft.pages[start:start] = children
    set_split_enabled(draft, parent, children, True)
    return children


def split_child(parent, area, index, label):
    image = area.crop(parent.image)
    origin = SplitOrigin(parent.id, area, parent.image.size, parent.rotation, index)
    page = StudyPage(f"{parent.name} · {label}", image, pdf_origin=parent.pdf_origin, split_origin=origin,
                     input_path_key=parent.input_path_key, capture_at=parent.capture_at)

    def local_regions(regions):
        return tuple(overlap.relative_to(area) for box in regions if (overlap := area.intersection(box)) is not None)

    def contained(box):
        return area.intersection(box) == box

    def lines_from(lines, original, new):
        return tuple(replace(line, bounds=bounds.relative_to(new)) for line in lines
                     if contained(bounds := line.bounds.translated(original.left, original.top)))

    page.regions = local_regions(parent.regions)
    page.figure_exclusions = local_regions(parent.figure_exclusions)
    page.blocks = tuple(replace(block, bounds=block.bounds.relative_to(area)) for block in parent.blocks
                        if contained(block.bounds))
    page.figure_captions = tuple((crop.relative_to(area), line.relative_to(area))
                                 for crop, line in parent.figure_captions if contained(crop) and contained(line))
    page.inactive_reviews = lines_from(parent.inactive_reviews, parent.bounds, area)
    prep = parent.preprocessing
    crop = area.intersection(prep.crop) if prep.crop else None
    page.preprocessing = replace(prep, crop=crop.relative_to(area) if crop else None)
    if (scan := parent.scan) and (intersection := scan.area.intersection(area)):
        scope = intersection.relative_to(area)
        lines = lines_from(scan.lines, scan.area, intersection)
        if lines or page.blocks:
            page.scan = Scan(image if scope == page.bounds else scope.crop(image), scope, lines, 0,
                             lines_from(scan.suppressed_lines, scan.area, intersection))
    return page


def translate_lines(lines, x, y):
    return tuple(replace(line, bounds=line.bounds.translated(x, y)) for line in lines)


def set_reviewed_lines(page, lines):
    """Keep the OCR text that preceded the first explicit edit."""
    scan = page.scan
    before = set(scan.lines)

    def confirmed(line):
        if line in before or line.original_text is not None:
            return line
        sources = [item for item in scan.lines if item.bounds.intersection(line.bounds)]
        exact = next((item for item in sources if item.bounds == line.bounds), None)
        if exact is not None:
            sources = [exact]
        return replace(line, original_text=" ".join(item.text if item.original_text is None
                                                    else item.original_text for item in sources))

    page.scan = replace(scan, lines=tuple(confirmed(line) for line in lines))


def reviewed_line(line):
    # Earlier work drafts recorded manual roles and order but had no original-text field.
    if line.original_text is not None:
        return line
    if line.role is not None or line.review_order is not None:
        return replace(line, original_text="")
    return None


def coverage_area(boxes):
    """Count the union of possibly overlapping review rectangles."""
    edges = sorted({y for box in boxes for y in (box.top, box.bottom)})
    total = 0
    for top, bottom in zip(edges, edges[1:]):
        intervals = sorted((box.left, box.right) for box in boxes if box.top <= top < box.bottom)
        end = 0
        for left, right in intervals:
            total += max(0, right - max(left, end)) * (bottom - top)
            end = max(right, end)
    return total


def apply_scan(page, scan):
    """Replace OCR within the new scope, retaining explicit reviews for reuse."""
    reviews = page.inactive_reviews
    if page.scan is not None:
        area = page.scan.area
        reviews += translate_lines((item for line in page.scan.lines if (item := reviewed_line(line)) is not None),
                                   area.left, area.top)
    if not reviews:
        page.scan = scan
        return
    kept, inactive = [], []
    for line in reviews:
        if line.bounds.intersection(scan.area) == line.bounds:
            kept.append(replace(line, bounds=line.bounds.relative_to(scan.area)))
        else:
            inactive.append(line)
    raw, suppressed = [], []
    for line in scan.lines:
        covered = coverage_area(tuple(box for item in kept if (box := item.bounds.intersection(line.bounds))))
        target = suppressed if covered >= line.bounds.width * line.bounds.height * .65 else raw
        target.append(line)
    page.inactive_reviews = tuple(inactive)
    page.scan = replace(scan, lines=tuple(raw + kept), suppressed_lines=tuple(suppressed))


def expand_review_scope(page, bounds):
    scan = page.scan
    if scan is None:
        page.scan = Scan(page.image, page.bounds, (), 0)
    elif bounds.intersection(scan.area) != bounds:
        x, y = scan.area.left, scan.area.top
        page.scan = replace(scan, image=page.image, area=page.bounds,
                            lines=translate_lines(scan.lines, x, y) + page.inactive_reviews,
                            suppressed_lines=translate_lines(scan.suppressed_lines, x, y))
        page.inactive_reviews = ()


def rotate_page(draft, page, angle, image=None):
    if not angle:
        return
    size = page.image.size
    image = rotated_image(page.image, angle) if image is None else image

    def transform(bounds):
        return rotated_bounds(bounds, size, angle)

    def transform_lines(lines, old, new):
        return tuple(replace(line, bounds=transform(
            line.bounds.translated(old.left, old.top)
        ).relative_to(new)) for line in lines)

    def transform_blocks(blocks):
        from structured import rotate_cell_crops

        return tuple(replace(block, bounds=transform(block.bounds),
                             value=rotate_cell_crops(block.value, angle)
                             if block.format == BlockFormat.TABLE else block.value) for block in blocks)

    page.image = image
    page.rotation = (page.rotation + angle) % 360
    page.quality = None
    page.regions = tuple(transform(bounds) for bounds in page.regions)
    page.figure_exclusions = tuple(transform(bounds) for bounds in page.figure_exclusions)
    page.figure_captions = tuple((transform(crop), transform(line)) for crop, line in page.figure_captions)
    page.blocks = transform_blocks(page.blocks)
    if page.preprocessing.crop:
        page.preprocessing = replace(page.preprocessing, crop=transform(page.preprocessing.crop))
    page.inactive_reviews = tuple(replace(line, bounds=transform(line.bounds)) for line in page.inactive_reviews)
    if page.scan:
        scan = page.scan
        area = transform(scan.area)
        page.scan = replace(scan, image=image if area == page.bounds else area.crop(image), area=area,
                            lines=transform_lines(scan.lines, scan.area, area),
                            suppressed_lines=transform_lines(scan.suppressed_lines, scan.area, area))
    for index, selection in enumerate(draft.selections):
        if selection.page_id == page.id:
            area = transform(selection.area)
            draft.selections[index] = replace(
                selection, area=area, lines=transform_lines(selection.lines, selection.area, area),
                regions=tuple(transform(region) for region in selection.regions),
                figure_exclusions=tuple(transform(region) for region in selection.figure_exclusions),
                figure_captions=tuple((transform(crop), transform(line))
                                      for crop, line in selection.figure_captions),
                blocks=transform_blocks(selection.blocks),
            )


def collect_selection(page: StudyPage, area: Rect, title: str, *, image_only=False):
    lines = []
    if page.scan and not image_only:
        origin = page.scan.area
        for line in page.scan.lines:
            source = line.bounds.translated(origin.left, origin.top)
            if source.intersection(area) == source:
                lines.append(replace(line, bounds=source.relative_to(area)))
    blocks = () if image_only else tuple(
        block for block in page.blocks if block.bounds.intersection(area) == block.bounds
    )
    has_content = any(line.kind != TextKind.OMIT for line in lines) or bool(blocks)
    regions = (area,) if image_only or not has_content else page.regions
    bindings = tuple((crop, line) for crop, line in page.figure_captions
                     if area.intersection(line) == line and area.intersection(crop)) if not image_only else ()
    return Selection(title, page.id, area, tuple(lines), regions, blocks, page.figure_exclusions, bindings)


def _rect(box):
    return [box.left, box.top, box.right, box.bottom]


def _line(line):
    return [_rect(line.bounds), line.text, line.confidence, line.kind.value]


def _block(block):
    return [_rect(block.bounds), block.kind.value, block.format.value, block.value]


def image_key(image):
    return image.mode, image.size, sha256(image.tobytes()).digest()


def source_path_key(path):
    # Compare on reopen without putting an absolute local path in the work draft.
    return sha256(normcase(str(path.resolve())).encode("utf-8")).hexdigest()


def scan_data(scan):
    value = {"area": _rect(scan.area), "lines": [_line(line) for line in scan.lines], "seconds": scan.seconds}
    value.update(line_metadata(scan.lines))
    if scan.suppressed_lines:
        value["suppressed_lines"] = [_line(line) for line in scan.suppressed_lines]
    return value


def line_metadata(lines):
    data = {}
    if roles := [[index, line.role, line.review_order] for index, line in enumerate(lines)
                 if line.role is not None or line.review_order is not None]:
        data["review"] = roles
    if confirmations := [[index, line.original_text] for index, line in enumerate(lines)
                         if line.original_text is not None]:
        data["confirmed_lines"] = confirmations
    return data


def write_draft(draft, path):
    manifest = {"version": 1, "active": draft.active_index, "pages": [], "selections": []}
    if draft.export_order:
        manifest["export_order"] = list(draft.export_order)
    if draft.questions:
        manifest["questions"] = [question_data(question) for question in draft.questions]
    if draft.notebook_entries:
        manifest["notebook"] = [notebook_entry_data(entry) for entry in draft.notebook_entries]
    images = {}
    with ZipFile(path, "w", compression=ZIP_DEFLATED, compresslevel=4) as archive:
        for index, page in enumerate(draft.pages):
            item = {"id": page.id, "name": page.name,
                    "regions": [_rect(b) for b in page.regions],
                    "blocks": [_block(b) for b in page.blocks]}
            if page.rotation:
                item["rotation"] = page.rotation
            if page.duplicate:
                item["duplicate"] = True
            if page.handout_title:
                item["handout_title"] = page.handout_title
            if page.quality is not None:
                item["quality"] = page.quality
            if page.figure_exclusions:
                item["figure_exclusions"] = [_rect(b) for b in page.figure_exclusions]
            if page.figure_captions:
                item["figure_captions"] = [[_rect(crop), _rect(line)] for crop, line in page.figure_captions]
            if page.scan is not None:
                item["scan"] = scan_data(page.scan)
            if page.inactive_reviews:
                item["inactive_reviews"] = {"lines": [_line(line) for line in page.inactive_reviews],
                                            **line_metadata(page.inactive_reviews)}
            if page.pdf_origin is not None:
                item["pdf_origin"] = asdict(page.pdf_origin)
            if page.input_path_key:
                item["input_path_key"] = page.input_path_key
            if page.capture_at:
                item["capture_at"] = page.capture_at
            if page.preprocessing.enabled:
                item["preprocessing"] = {"angle": page.preprocessing.angle, "shadow": page.preprocessing.shadow,
                                         "crop": _rect(page.preprocessing.crop) if page.preprocessing.crop else None}
            if page.split_enabled:
                item["split_enabled"] = True
            if origin := page.split_origin:
                item["split_origin"] = {"parent_id": origin.parent_id, "area": _rect(origin.area),
                                        "parent_size": origin.parent_size, "parent_rotation": origin.parent_rotation,
                                        "index": origin.index}
            key = image_key(page.image)
            previous = images.get(key)
            if previous is not None:
                item["image_ref"] = previous
            else:
                images[key] = index
                with archive.open(f"images/{index}.png", "w") as target:
                    page.image.save(target, format="PNG", compress_level=3)
            manifest["pages"].append(item)
        for selection in draft.selections:
            manifest["selections"].append({
                "name": selection.name, "page": selection.page_id, "area": _rect(selection.area),
                "lines": [_line(x) for x in selection.lines],
                "regions": [_rect(x) for x in selection.regions],
                "blocks": [_block(x) for x in selection.blocks],
                "figure_exclusions": [_rect(x) for x in selection.figure_exclusions],
                "figure_captions": [[_rect(crop), _rect(line)] for crop, line in selection.figure_captions],
                **line_metadata(selection.lines),
            })
        archive.writestr("draft.json", json.dumps(manifest, ensure_ascii=False, allow_nan=False))


def _validate_rect(values, extent):
    if len(values) != 4 or any(type(v) is not int for v in values):
        raise ValueError("工作稿中的区域坐标无效")
    bounds = Rect(*values)
    if bounds.intersection(extent) != bounds:
        raise ValueError("工作稿中的区域超出图片范围")
    return bounds


def _load_lines(values, area, metadata):
    extent = Rect(0, 0, area.width, area.height)
    lines = [TextLine(_validate_rect(bounds, extent), str(value), float(score), TextKind(kind))
             for bounds, value, score, kind in values]
    from page_structure import ROLE_NAMES
    for index, role, order in metadata.get("review", ()):
        if (type(index) is not int or not 0 <= index < len(lines)
                or role is not None and role not in ROLE_NAMES
                or order is not None and (type(order) is not int or order < 0)):
            raise ValueError("工作稿中的文字角色或阅读顺序无效")
        lines[index] = replace(lines[index], role=role, review_order=order)
    for index, original in metadata.get("confirmed_lines", ()):
        if type(index) is not int or not 0 <= index < len(lines) or not isinstance(original, str):
            raise ValueError("工作稿中的人工确认记录无效")
        lines[index] = replace(lines[index], original_text=original)
    return tuple(lines)


def restore_scan(image, saved):
    extent = Rect(0, 0, *image.size)
    area = _validate_rect(saved["area"], extent)
    return Scan(image if area == extent else area.crop(image), area,
                _load_lines(saved["lines"], area, saved), float(saved["seconds"]),
                _load_lines(saved.get("suppressed_lines", ()), area, {}))


def _load_blocks(values, extent):
    from structured import validate_block

    blocks = tuple(StructuredBlock(_validate_rect(bounds, extent), TextKind(kind),
                                   BlockFormat(fmt), str(value))
                   for bounds, kind, fmt, value in values)
    for block in blocks:
        validate_block(block)
    return blocks


def _load_split_origin(data):
    parent, size, angle, index = data["parent_id"], data["parent_size"], data["parent_rotation"], data["index"]
    if (not isinstance(parent, str) or not parent or len(size) != 2
            or any(type(side) is not int or side <= 0 for side in size)
            or type(angle) is not int or angle not in ANGLES or type(index) is not int or index not in (0, 1)):
        raise ValueError("工作稿中的拆分来源无效。")
    return SplitOrigin(parent, _validate_rect(data["area"], Rect(0, 0, *size)), tuple(size), angle, index)


def _check_splits(pages, by_id):
    def input_size(size, angle):
        return size[::-1] if angle in (90, 270) else size

    groups = {}
    for page in pages:
        if origin := page.split_origin:
            parent = by_id.get(origin.parent_id)
            if (parent is None or parent.split_origin or page.split_enabled
                    or input_size(parent.image.size, parent.rotation) != input_size(origin.parent_size, origin.parent_rotation)
                    or input_size(page.image.size, page.rotation) != (origin.area.width, origin.area.height)):
                raise ValueError("工作稿中的拆分页与原页不匹配。")
            groups.setdefault(parent.id, []).append(origin)
    if any(page.split_enabled and page.id not in groups for page in pages):
        raise ValueError("工作稿缺少拆分页。")
    for origins in groups.values():
        if len(origins) != 2 or {origin.index for origin in origins} != {0, 1}:
            raise ValueError("工作稿的拆分页需要成对。")
        first, second = origins
        width, height = first.parent_size
        if (first.parent_size != second.parent_size or first.parent_rotation != second.parent_rotation
                or first.area.intersection(second.area)
                or first.area.width * first.area.height + second.area.width * second.area.height != width * height):
            raise ValueError("工作稿的拆分区域无效。")


def read_draft(path):
    try:
        with ZipFile(path) as archive:
            if archive.getinfo("draft.json").file_size > 32 * 1024 * 1024:
                raise ValueError("工作稿数据过大")
            manifest = json.loads(archive.read("draft.json"))
            if manifest["version"] != 1:
                raise ValueError("工作稿版本不受支持")
            entries = manifest["pages"]
            if not 1 <= len(entries) <= MAX_PAGES:
                raise ValueError("工作稿页数无效")
            pages = []
            by_id = {}
            total_pixels = 0
            for index, item in enumerate(entries):
                reference = item.get("image_ref", index)
                if type(reference) is not int or not 0 <= reference <= index:
                    raise ValueError("工作稿中的图片引用无效")
                if reference < index:
                    image = pages[reference].image
                    total_pixels += image.width * image.height
                    if total_pixels > MAX_PIXELS:
                        raise ValueError("工作稿图片总像素过大")
                else:
                    member = f"images/{index}.png"
                    if archive.getinfo(member).file_size > 128 * 1024 * 1024:
                        raise ValueError("工作稿中的图片过大")
                    with archive.open(member) as source, Image.open(source) as image_file:
                        total_pixels += image_file.width * image_file.height
                        if total_pixels > MAX_PIXELS:
                            raise ValueError("工作稿图片总像素过大")
                        image = image_file.convert("RGB")
                page = StudyPage(str(item["name"]), image, str(item["id"]))
                key = item.get("input_path_key", "")
                if not isinstance(key, str) or key and (len(key) != 64 or any(c not in "0123456789abcdef" for c in key)):
                    raise ValueError("工作稿中的原件来源标识无效。")
                page.input_path_key = key
                captured = item.get("capture_at", "")
                if not isinstance(captured, str) or len(captured) > 40:
                    raise ValueError("工作稿中的拍摄时间无效。")
                if captured:
                    page.capture_at = datetime.fromisoformat(captured).isoformat()
                if "pdf_origin" in item:
                    page.pdf_origin = PdfOrigin(**item["pdf_origin"])
                page.split_enabled = item.get("split_enabled") is True
                if "split_origin" in item:
                    page.split_origin = _load_split_origin(item["split_origin"])
                page.duplicate = item.get("duplicate") is True
                title = item.get("handout_title", "")
                if not isinstance(title, str) or len(title) > 100 or any(ord(c) < 32 for c in title):
                    raise ValueError("工作稿中的讲义标题无效")
                page.handout_title = title.strip()
                rotation = item.get("rotation", 0)
                if type(rotation) is not int or rotation not in ANGLES:
                    raise ValueError("工作稿旋转角度无效")
                page.rotation = rotation
                quality = item.get("quality")
                if isinstance(quality, dict) and all(isinstance(quality.get(key), str)
                                                      for key in ("status", "reason", "action")):
                    page.quality = quality
                if page.id in by_id:
                    raise ValueError("工作稿中的页面编号重复")
                extent = page.bounds
                if "preprocessing" in item:
                    settings = item["preprocessing"]
                    crop = _validate_rect(settings["crop"], extent) if settings["crop"] is not None else None
                    page.preprocessing = Preprocessing(settings["angle"], settings["shadow"], crop)
                page.regions = tuple(_validate_rect(x, extent) for x in item["regions"])
                page.figure_exclusions = tuple(_validate_rect(x, extent)
                                               for x in item.get("figure_exclusions", ()))
                page.figure_captions = tuple((_validate_rect(crop, extent), _validate_rect(line, extent))
                                             for crop, line in item.get("figure_captions", ()))
                page.blocks = _load_blocks(item["blocks"], extent)
                if "scan" in item:
                    page.scan = restore_scan(image, item["scan"])
                if "inactive_reviews" in item:
                    reviews = item["inactive_reviews"]
                    page.inactive_reviews = _load_lines(reviews["lines"], extent, reviews)
                    if any(line.original_text is None for line in page.inactive_reviews):
                        raise ValueError("工作稿中的选区外确认记录无效")
                pages.append(page)
                by_id[page.id] = page
            _check_splits(pages, by_id)
            selections = []
            for item in manifest["selections"]:
                page = by_id[item["page"]]
                area = _validate_rect(item["area"], page.bounds)
                selections.append(Selection(
                    str(item["name"]), page.id, area, _load_lines(item["lines"], area, item),
                    tuple(_validate_rect(x, page.bounds) for x in item["regions"]),
                    _load_blocks(item["blocks"], page.bounds),
                    tuple(_validate_rect(x, page.bounds) for x in item.get("figure_exclusions", ())),
                    tuple((_validate_rect(crop, page.bounds), _validate_rect(line, page.bounds))
                          for crop, line in item.get("figure_captions", ())),
                ))
            active = int(manifest["active"])
            if not 0 <= active < len(pages):
                raise ValueError("工作稿页码无效")
            order = manifest.get("export_order", [])
            if (not isinstance(order, list) or any(not isinstance(key, str) or key not in by_id for key in order)
                    or len(set(order)) != len(order)):
                raise ValueError("工作稿的自选导出顺序无效")
            questions = read_questions(manifest.get("questions", []), by_id)
            notebook = read_notebook_entries(manifest.get("notebook", []), by_id)
            return StudyDraft(pages, selections, active, tuple(order), questions, notebook)
    except (BadZipFile, KeyError, TypeError, IndexError, AttributeError) as error:
        raise ValueError("无法读取工作稿或工作稿结构已损坏") from error
