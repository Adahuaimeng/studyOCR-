from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

from PIL import Image

from layout_review import lines_for_confirmation, read_suggestions, review_suggestions, review_target
from ocr_core import Rect, Scan, TextKind, TextLine
from structured_export import default_template, export_project_bundle
from study import (BlockFormat, Extraction, StructuredBlock, StudyDraft, StudyPage, read_draft,
                   set_reviewed_lines, write_draft)


class LayoutReviewTest(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "suggestions.json"
        image = Image.new("RGB", (160, 180), "white")
        self.page = StudyPage("sample.png", image)
        area = Rect(10, 15, 150, 165)
        self.page.scan = Scan(area.crop(image), area, (
            TextLine(Rect(4, 8, 115, 22), "识别标题", 0.75, TextKind.PRINTED),
            TextLine(Rect(4, 55, 120, 70), "人工校订", 1, TextKind.PRINTED, original_text="原文字"),
            TextLine(Rect(4, 100, 110, 118), "现有公式", 1, TextKind.PRINTED),
        ), 0)
        self.page.blocks = (StructuredBlock(Rect(10, 114, 132, 136), TextKind.PRINTED, BlockFormat.EQUATION, "x=1"),)
        self.target = review_target(self.page)
        self.data = {key: self.target[key] for key in ("format", "schema_version", "page_id", "page_token")}
        self.data.update(provider="开发测试候选", items=[
            {"line_id": row["line_id"], "role": "heading", "confidence": 0.95} for row in self.target["lines"]
        ])

    def save_suggestions(self):
        self.path.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        return read_suggestions(self.path)

    def test_only_explicit_unprotected_selection_changes_role_and_reopens(self):
        candidate = self.save_suggestions()
        entries = review_suggestions(self.page, candidate)
        self.assertEqual([item.status for item in entries], ["ready", "protected", "protected"])
        original = self.page.scan
        self.assertEqual(lines_for_confirmation(self.page, candidate, set()), (original.lines, 0))
        lines, count = lines_for_confirmation(self.page, candidate, {item.line_id for item in candidate.items})
        self.assertEqual(count, 1)
        self.assertIs(self.page.scan, original)
        set_reviewed_lines(self.page, lines)
        output = self.root / "checked.ocrproj"
        write_draft(StudyDraft([self.page]), output)
        draft = read_draft(output)
        reopened = draft.pages[0]
        self.assertEqual(reopened.scan.lines[0].role, "heading")
        self.assertEqual(reopened.scan.lines[0].original_text, "识别标题")
        self.assertEqual(reopened.scan.lines[1:], original.lines[1:])
        self.assertEqual(reopened.blocks, self.page.blocks)
        self.assertEqual(review_suggestions(reopened, candidate)[0].status, "protected")
        bundle = self.root / "bundle"
        export_project_bundle(bundle, default_template("notes"), draft, scope="pages", mode=Extraction.ALL,
                              auto_figures=False, name=output.name)
        blocks = json.loads((bundle / "document.json").read_text(encoding="utf-8"))["pages"][0]["blocks"]
        heading = next(block for block in blocks if block["kind"] == "heading")
        self.assertEqual((heading["text"], heading["bounds"]), ("识别标题", [14, 23, 125, 37]))

    def test_stale_line_cannot_apply_even_with_same_page_identity(self):
        candidate = self.save_suggestions()
        text = replace(self.page.scan.lines[0], text="重新识别的文字")
        self.page.scan = replace(self.page.scan, lines=(text, *self.page.scan.lines[1:]))
        self.assertEqual(review_suggestions(self.page, candidate)[0].status, "stale")
        self.assertEqual(lines_for_confirmation(self.page, candidate, {candidate.items[0].line_id})[1], 0)

    def test_page_rotation_scope_and_source_pixels_are_checked(self):
        candidate = self.save_suggestions()
        for change in ({"rotation": 180}, {"scan": replace(self.page.scan, area=self.page.bounds)},
                       {"image": Image.new("RGB", self.page.image.size, "black")}):
            with self.subTest(change=tuple(change)):
                with self.assertRaisesRegex(ValueError, "不匹配"):
                    review_suggestions(replace(self.page, **change), candidate)

    def test_malformed_role_and_nonfinite_confidence_are_rejected(self):
        self.data["items"][0]["role"] = "delete"
        with self.assertRaisesRegex(ValueError, "角色"):
            self.save_suggestions()
        self.data["items"][0].update(role="heading", confidence=float("nan"))
        with self.assertRaisesRegex(ValueError, "置信度"):
            self.save_suggestions()
        self.data["items"][0]["confidence"] = .5
        self.data["items"].append(dict(self.data["items"][0]))
        with self.assertRaisesRegex(ValueError, "重复"):
            self.save_suggestions()

    def test_cli_is_read_only_and_uses_existing_line_identifiers(self):
        project = self.root / "input.ocrproj"
        write_draft(StudyDraft([self.page]), project)
        before = project.read_bytes()
        self.save_suggestions()
        cli = [sys.executable, "-X", "utf8", "-m", "ocr_cli"]
        export = subprocess.run([*cli, "layout-review", str(project), "--suggestions", str(self.path)],
                                check=True, capture_output=True, encoding="utf-8")
        inspect = subprocess.run([*cli, "inspect", str(project), "--no-figures"],
                                 check=True, capture_output=True, encoding="utf-8")
        match = json.loads(export.stdout)["target"]
        expected = json.loads(inspect.stdout)["pages"][0]["lines"]
        self.assertEqual({row["line_id"] for row in match["lines"]}, {row["line_id"] for row in expected})
        self.assertEqual(match["lines"][0]["bounds"], [14, 23, 125, 37])
        self.assertEqual(match["review"]["items"][0]["status"], "ready")
        self.assertEqual(project.read_bytes(), before)
