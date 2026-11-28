from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from archive_fields import detect_clauses, detect_fields, load_reviews, save_reviews, upper_amount
from document_archive import meaningful
from ocr_core import Rect, TextLine


def archive_data(*pages):
    return {"original": {"sha256": "a" * 64}, "searchable": {"sha256": "b" * 64},
            "pages": [{"size": [620, 890], "lines": [
                {"bounds": [40, index * 27, 400, index * 27 + 22], "text": text}
                for index, text in enumerate(lines, 1)
            ]} for lines in pages]}


class ArchiveFieldsTest(unittest.TestCase):
    def test_fields_do_not_turn_part_ids_or_placeholders_into_amounts_and_dates(self):
        data = archive_data(("合同编号：20260903001　合同金额（元）：249,800.00",
                             "签订日期：２０２６年１１月２８日",
                             "签订日期：年月日　截止日期：2025-02-29",
                             "按合同已有的价格变更合同价款：（2）合同中没有适用。",
                             "计量单位：套", "甲方（采购人）：区教育中心 联系人：某某",
                             "1 复印纸 A3/75G 232袋 42.4 9836.8", "规格：500张/包"))
        fields = detect_fields(data)
        amounts = [f for f in fields if f.kind == "amount"]
        self.assertEqual([f.value for f in amounts], ["249800"])
        self.assertEqual(amounts[0].bounds, (40, 27, 400, 49))
        self.assertEqual([f.value for f in fields if f.kind == "date"], ["2026-11-28"])
        self.assertEqual([f.value for f in fields if f.kind == "buyer"], ["区教育中心"])
        self.assertFalse(any(f.kind == "currency" for f in fields))
        self.assertIn("套", [f.value for f in fields if f.kind == "unit"])
        by_evidence = {(f.value, f.evidence) for f in fields if f.kind == "unit"}
        self.assertIn(("袋", "1 复印纸 A3/75G 232袋 42.4 9836.8"), by_evidence)
        self.assertIn(("包", "规格：500张/包"), by_evidence)

    def test_amount_conflicts_preserve_versions_and_multirow_uppercase_evidence(self):
        data = archive_data(("合同金额（元）：1500000", "人民币大写：壹万伍仟元整",
                             "合同价款：人民币（大写）：叁拾柒", "万伍仟玖佰肆拾肆元柒角二分，小写：375944.72元",
                             "小写：¥1.2万元", "合同总金额：USD 1,250.50", "计量单位：平方米"))
        fields = detect_fields(data)
        amounts = [f for f in fields if f.kind == "amount"]
        conflicts = {f.value for f in amounts if f.note}
        self.assertTrue({"1500000", "15000"} <= conflicts)
        multirow = next(f for f in amounts if f.value == "375944.72" and "大写" in f.label)
        self.assertIn("\n", multirow.evidence)
        self.assertEqual(multirow.bounds, (40, 81, 400, 130))
        self.assertEqual(upper_amount("壹亿零叁万元零伍分"), "100030000.05")
        self.assertIn("USD", [f.value for f in fields if f.kind == "currency"])
        self.assertIn("1250.5", [f.value for f in amounts])
        self.assertIn("12000", [f.value for f in amounts])

    def test_clause_navigation_keeps_order_and_skips_decimal_price_as_heading(self):
        data = archive_data(("第一章 合同", "第一条 交付方式", "300.00元包邮", "三合同期限"),
                            ("1.2 支付条件", "附件日期：年月日"))
        clauses = detect_clauses(data)
        self.assertEqual([(item.page, item.level) for item in clauses], [(1, 1), (1, 2), (1, 2), (2, 3)])

    def test_sidecar_reopens_with_source_and_rejects_stale_writes(self):
        data = archive_data(("合同金额（元）：123.00",))
        item = next(f for f in detect_fields(data) if f.kind == "amount")
        edited = replace(item, value="123.01")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "test.ocrfields.json"
            save_reviews(path, data, {item.id: edited}, prior={})
            saved = load_reviews(path, data)
            self.assertEqual(saved, {item.id: edited})
            with self.assertRaisesRegex(ValueError, "其他窗口"):
                save_reviews(path, data, {}, prior={})
            with self.assertRaisesRegex(ValueError, "不匹配"):
                load_reviews(path, {**data, "searchable": {"sha256": "c" * 64}})
            save_reviews(path, data, {}, prior=saved)
            self.assertEqual(load_reviews(path, data), {})

    def test_watermark_only_text_layer_is_not_used_for_document_content(self):
        watermark = tuple(TextLine(Rect(1, 10, 400, 50), "政府采购网政府采购网政府采购网", 1.0)
                          for _ in range(18))
        self.assertFalse(meaningful(watermark))
        self.assertTrue(meaningful((TextLine(Rect(1, 1, 405, 30), "供应方确认采购合同附件，填写签订日期和金额", 1.0),)))
