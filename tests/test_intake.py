import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from openpyxl import Workbook
from PySide6.QtWidgets import QApplication

from work_orders import intake
from work_orders.panel import OrderDialog


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.rows = intake.normalize([
            {"text": t, "sender": "模拟姓名"} for t in
            ["设备巡检通知", "明天请带一个备用灯泡", "[图片：灯具]", "今天水管漏水了", "已收到"]])
        self.item = {"title": "更换灯泡", "service_type": "维修服务", "category": "设备更换",
                         "description": "准备一个灯泡", "source_ids": [2], "when": "明天"}
        self.answer = {"summary": "有两件事", "orders": [self.item, dict(
            self.item, title="跟进漏水", category="反馈", description="核对漏水位置",
            source_ids=[4], context_ids=[5], when="2030年1月2日")]}

    def data(self):
        return intake.prepare("模拟群", self.rows, self.answer, {})

    def test_customer_and_evidence(self):
        data = self.data()
        self.assertEqual(data["customer_name"], "模拟群")
        self.assertEqual([r["customer_name"] for r in data["orders"]], ["模拟群"] * 2)
        self.assertEqual([r["time_mention"] for r in data["orders"]], ["明天", "今天"])
        self.assertEqual(data["orders"][1]["context_ids"], [5])
        self.assertNotIn("模拟姓名", str(data))
        self.assertNotIn("customer_id", str(data))
        self.assertEqual(data["mode"], "preview_only")

    def test_filter_and_duplicate(self):
        self.answer["orders"].extend([self.item.copy(), dict(self.item, source_ids=[3]),
                                      dict(self.item, source_ids=[5])])
        self.assertEqual(len(self.data()["orders"]), 2)
        self.answer["orders"] = []
        self.assertEqual(self.data()["orders"], [])

    def test_invalid_source(self):
        for ids in [[0], [6], ["2"], [False]]:
            self.item["source_ids"] = ids
            with self.assertRaises(ValueError):
                self.data()

    def test_escape(self):
        with tempfile.TemporaryDirectory() as d:
            self.rows[1]["text"] = "<script>hello</script>"
            result = self.data()
            path = intake.write_preview(result, d)
            html = (path / "工单预览.html").read_text()
            self.assertNotIn("<script>hello", html)
            self.assertIn("&lt;script&gt;", html)
            self.assertEqual(json.loads((path / "工单记录.json").read_text()), result)

    def test_input_formats(self):
        self.assertEqual(len(intake.from_text("消息1\n\n消息2")), 2)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "test.xlsx"
            book = Workbook()
            sheet = book.active
            sheet["A1"] = "群名 01 · 聊天记录"
            sheet["E3"] = "消息内容"
            sheet["A4"] = 1
            sheet["C4"] = "测试昵称"
            sheet["E4"] = "明天换灯泡"
            book.save(path)
            group, rows = intake.load_chat(path)
            self.assertEqual(group, "群名 01")
            self.assertNotIn("测试昵称", str(rows))
            second = book.copy_worksheet(sheet)
            second["A1"] = "另一群 · 聊天记录"
            book.save(path)
            book.close()
            with self.assertRaises(ValueError):
                intake.load_chat(path)

    def test_model_payload(self):
        response = {"choices": [{"finish_reason": "stop",
                                  "message": {"content": json.dumps(self.answer)}}]}
        with patch("work_orders.intake.configured_key", return_value="dummy"), patch(
            "work_orders.intake._request", return_value=json.dumps(response)
        ) as api:
            answer, _data = intake.ask(self.rows)
            self.assertEqual(answer, self.answer)
            self.assertNotIn("模拟姓名", str(api.call_args))
            self.assertNotIn("模拟群", str(api.call_args))

    def test_window(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d, patch(
            "work_orders.intake.ask", return_value=(self.answer, {})
        ) as api, patch("work_orders.panel.QDesktopServices.openUrl", return_value=True) as opened:
            panel = OrderDialog(None, d)
            panel.show()
            self.assertFalse(panel.generate.isEnabled())
            panel.group.setText("客户测试群")
            panel.editor.setPlainText("\n".join(row["text"] for row in self.rows))
            self.assertTrue(panel.generate.isEnabled())
            self.assertFalse(api.called)
            panel.generate.click()
            deadline = time.monotonic() + 5
            while panel.worker and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.01)
            opened.assert_not_called()
            self.assertFalse((panel.output / "工单预览.html").exists())
            self.assertEqual(panel.customer.text(), "客户测试群")
            self.assertEqual(len(panel.cards), 2)
            self.assertTrue(panel.review_page.isVisible())
            self.assertTrue((panel.output / "工单记录.json").is_file())
            self.assertNotIn("客户测试群", str(api.call_args))
            self.assertFalse(panel.generate.isEnabled())
            panel.close()


if __name__ == "__main__":
    unittest.main()
