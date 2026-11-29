import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

from PIL import Image

from structure_ir import validate_ir


class StructureIrTest(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "document.json"
        crop = self.root / "assets" / "sample.png"
        crop.parent.mkdir()
        Image.new("RGB", (12, 9), "white").save(crop)
        self.position = {"bounds": [2, 3, 14, 12], "input_bounds": [3, 66, 12, 78]}
        self.figure = {"id": "figure", "kind": "figure", "text": "<script>", **self.position,
                       "asset": {"path": "assets/sample.png", **self.position}}
        self.page = {"number": 1, "source_page": 2, "source_name": "sample.pdf", "source_size": [80, 60],
                     "rotation": 90, "blocks": [self.figure]}
        self.data = {"schema_version": 1, "title": "示例", "source": {"type": "project", "name": "example"},
                     "template": "notes", "pages": [self.page]}

    def validate(self, **options):
        self.path.write_text(json.dumps(self.data), encoding="utf-8")
        return validate_ir(self.path, **options)

    def test_legacy_bundle_tolerates_unknown_fields(self):
        self.data["vendor"] = {"flag": True}
        self.figure["fragments"] = [{"text": "名称", "asset": {"unrelated": True}}]
        result = self.validate()
        self.assertTrue(result["valid"], result)
        self.assertEqual((result["pages"], result["assets"]), (1, 1))

    def test_checks_relationship_rotation_and_asset_geometry(self):
        self.figure["input_bounds"] = self.position["bounds"]
        self.figure["asset"].update(bounds=[2, 3, 15, 12], input_bounds=[3, 65, 12, 78])
        self.page["blocks"].append({"id": "caption", "kind": "caption", "text": "标题", "target": "missing",
                                    **self.position})
        result = self.validate()
        self.assertFalse(result["valid"])
        self.assertEqual({i["code"] for i in result["issues"]}, {"input_bounds", "asset_size", "caption_target"})
        (self.root / "assets" / "sample.png").unlink()
        self.assertIn("asset_file", {i["code"] for i in self.validate()["issues"]})
        self.assertFalse(self.validate(check_assets=False)["assets_checked"])
        self.figure["asset"]["path"] = "assets/../sample.png"
        self.assertFalse(self.validate(check_assets=False)["valid"])

    def test_continuation_accepts_an_excluded_previous_page(self):
        self.data["source"].update(type="archive", original_sha256="0" * 64)
        self.figure.update(kind="table", continued_from="earlier", continued_from_page=1)
        result = self.validate()
        self.assertTrue(result["valid"])
        self.assertEqual([(i["code"], i["severity"]) for i in result["issues"]],
                         [("continuation_outside", "warning")])
        self.data["pages"].append(dict(self.page, number=2, source_page=1, blocks=[]))
        result = self.validate()
        self.assertFalse(result["valid"])
        self.assertEqual(result["issues"][0]["code"], "continuation_target")

    def test_cli_rejects_future_version_and_duplicate_keys(self):
        self.data["schema_version"] = 2
        self.validate()
        command = [sys.executable, "-X", "utf8", "-m", "ocr_cli", "validate-ir", str(self.path), "--json-only"]
        result = subprocess.run(command, capture_output=True, encoding="utf-8", check=False)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["issues"][0]["code"], "version")
        self.path.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
        self.assertEqual(validate_ir(self.path)["issues"][0]["code"], "input")
        deep = [["text", "x"]]
        for _ in range(170):
            deep = [["root", deep]]
        self.data["schema_version"] = 1
        self.figure["fragments"] = [{"text": "x", "latex": "x", "math_tree": deep}]
        result = self.validate(check_assets=False)
        self.assertFalse(result["valid"])
        self.assertEqual(result["issues"][0]["code"], "schema")

    def test_external_exporter_runs_in_isolation(self):
        self.data["format"] = "studyocr.document"
        self.page["blocks"].append({"id": "merged", "kind": "table", "text": "", **self.position,
                                    "table": {"header": True, "rows": [
                                        [{"text": "组别"}, {"text": "数值"}],
                                        [{"text": "", "merge_up": True}, {"text": "甲"}],
                                        [{"text": "", "merge_up": True}, {"text": "乙"}],
                                        [{"text": "另组"}, {"text": "分数", "fragments": [
                                            {"text": "", "latex": r"\frac{1}{2}", "math_tree": [
                                                ["fraction", [["text", "1"]], [["text", "2"]]]]},
                                            {"text": "", "latex": "<旧稿>"},
                                        ]}],
                                    ]}})
        self.data["pages"].append(dict(self.page, number=2, source_page=1, blocks=[]))
        self.assertTrue(self.validate()["valid"])
        example = Path(__file__).resolve().parents[1] / "examples" / "ir_to_html.py"
        script = shutil.copy(example, self.root)
        target = self.root / "preview.html"
        command = [sys.executable, "-I", script, str(self.path), "--output", str(target)]
        subprocess.run(command, cwd=self.root, check=True, capture_output=True)
        markup = target.read_text(encoding="utf-8")
        self.assertLess(markup.index("<h2>原页 2"), markup.index("<h2>原页 1"))
        self.assertIn("&lt;script&gt;", markup)
        self.assertIn("data:image/png;base64,", markup)
        self.assertIn('<th rowspan="3">组别</th>', markup)
        self.assertIn("<tr><td>甲</td></tr><tr><td>乙</td></tr>", markup)
        self.assertIn("<mfrac><mrow><mn>1</mn></mrow><mrow><mn>2</mn></mrow></mfrac>", markup)
        self.assertIn('<code class="latex">&lt;旧稿&gt;</code>', markup)
