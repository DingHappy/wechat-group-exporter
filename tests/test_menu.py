"""Use synthetic menus only. No server, phone, or personal files."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
from openpyxl import Workbook
from PySide6.QtWidgets import QApplication, QPushButton

from report import Recognizer
from work_orders import intake
from work_orders.panel import OrderDialog
from work_orders.review_store import PENDING, Review

MENU = "3月8号 周六\n清蒸鱼\n山药汤\n炒菠菜\n\n主食：馒头两个\n辅食：玉米、芋头"


class MenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = self.enterContext(patch("work_orders.intake.ask", side_effect=AssertionError))
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def tearDown(self):
        self.api.assert_not_called()

    def check_order(self, data):
        self.assertEqual(len(data["orders"]), 1)
        order = data["orders"][0]
        self.assertEqual(order["customer_name"], "模拟服务群")
        self.assertEqual(order["service_type"], "助餐服务")
        self.assertEqual(order["time_mention"], "3月8号 周六")
        self.assertEqual(order["work_description"].splitlines(),
                         ["菜品　清蒸鱼、山药汤、炒菠菜", "主食　馒头两个", "辅食　玉米、芋头"])
        self.assertEqual(order["source_ids"], [1])
        self.assertEqual(order["preview_status"], PENDING)
        self.assertNotIn("午餐", str(order))
        self.assertNotIn("送达", str(order))

    def test_paste_and_reopen(self):
        dlg = OrderDialog(None, self.directory)
        dlg.group.setText("模拟服务群")
        dlg.editor.setPlainText(MENU.replace("\n", "\\\n"))
        self.assertEqual(dlg.generate.text(), "本地生成备餐工单")
        dlg.generate.click()
        self.assertIsNone(dlg.worker)
        self.check_order(Review.load(dlg.review.file).data)
        self.assertEqual(dlg.review.data["messages"][0]["text"], MENU)
        dlg.close()
        again = OrderDialog(None, self.directory)
        self.check_order(again.review.data)
        self.assertEqual(len(again.cards), 1)
        again.close()

    def test_excel_import(self):
        book = Workbook()
        sheet = book.active
        sheet["A1"] = "模拟服务群 · 聊天记录"
        sheet["E3"] = "消息内容"
        sheet.append([1, "昨天", "模拟用户", "文字", MENU])
        book.save(self.directory / "聊天记录.xlsx")
        book.close()
        dlg = OrderDialog(None, self.directory, self.directory)
        self.assertEqual(dlg.generate.text(), "本地生成备餐工单")
        dlg.generate.click()
        self.check_order(dlg.review.data)
        self.assertEqual(dlg.cards[1].requester.text(), "模拟用户")
        dlg.close()

    def test_pick_just_one_menu_in_export_history(self):
        from ui import Window

        batch = self.directory / "群聊导出_20260102_123456"
        batch.mkdir()
        book = Workbook()
        sheet = book.active
        sheet["A1"] = "模拟服务群 · 聊天记录"
        sheet["E3"] = "消息内容"
        sheet.append([1, "昨天", "模拟成员", "文字", "收到"])
        sheet.append([2, "昨天", "模拟用户", "文字", MENU])
        sheet.append([3, "昨天", "模拟成员", "文字", "明天多加一个馒头"])
        book.save(batch / "聊天记录.xlsx")
        book.close()
        window = Window(self.directory / "test.json")
        window.set_path(str(self.directory))
        window.show()
        window.exports_tab.click()
        window.exports_list.items[0].click()
        page = window.transcript
        buttons = [b for b in page.chat.findChildren(QPushButton) if b.text() == "备餐工单…"]
        self.assertEqual(len(buttons), 1)
        buttons[0].click()
        dialog = window.order_page
        self.assertEqual(dialog.generate.text(), "本地生成备餐工单")
        self.assertEqual(len(dialog.imported), 1)
        self.assertEqual(dialog.imported[0]["text"], MENU)
        dialog.generate.click()
        self.check_order(dialog.review.data)
        self.assertEqual(len(dialog.review.data["messages"]), 1)
        self.assertEqual(dialog.review.order(1)["requester_name"], "模拟用户")
        dialog.back.click()
        self.assertTrue(window.history_tab.isChecked())
        self.assertEqual(len(window.history_list.items), 1)
        window.close()

    def test_ocr_lines_and_old_flat_export(self):
        lines = [s for s in MENU.splitlines() if s]
        reader = Mock()
        reader.line.side_effect = [(line, 0.95) for line in lines]
        pixels = np.full((len(lines)*36, 50, 3), 255, dtype=np.uint8)
        for i in range(len(lines)):
            pixels[i*36:i*36+15, 5:20] = 0
        text, _ = Recognizer.scan(reader, pixels)
        self.assertEqual(text.splitlines(), lines)
        self.check_order(intake.menu_preview("模拟服务群", intake.from_text(text)))
        flat = intake.from_text("".join(lines))
        data = intake.menu_preview("模拟服务群", flat)
        self.assertEqual(len(data["orders"]), 1)
        self.assertIn("清蒸鱼山药汤炒菠菜", data["orders"][0]["work_description"])

    def test_mixed_orders_merge_dishes_and_keep_changes_separate(self):
        rows = intake.normalize([{"text": MENU, "sender": "菜单发布人"},
                                 {"text": "明天多加一个馒头", "sender": "小周"},
                                 {"text": "收到", "sender": "值班客服"}])
        parts = [dict(title=name, service_type="助餐服务", category="菜单",
                      description=name, source_ids=[1]) for name in ["清蒸鱼", "炒菠菜"]]
        extra = dict(title="加量", service_type="助餐服务", category="调整", description="多加一个馒头",
                     when="明天", source_ids=[2], context_ids=[3])
        data = intake.prepare("模拟服务群", rows, {"summary": "菜单和调整", "orders": parts + [extra]}, {})
        self.assertEqual(len(data["orders"]), 2)
        self.assertEqual(data["orders"][0]["source_ids"], [1])
        self.assertIn("山药汤", data["orders"][0]["work_description"])
        self.assertNotIn("多加", data["orders"][0]["work_description"])
        self.assertEqual(data["orders"][1]["time_mention"], "明天")
        self.assertEqual(data["orders"][1]["context_ids"], [3])
        self.assertEqual([o["requester_name"] for o in data["orders"]], ["菜单发布人", "小周"])

    def test_no_menu_for_cancelled_incomplete_or_mixed_text(self):
        for text in ("收到", "[图片]菜单", MENU.split("\n主食")[0], MENU + "\n这份取消",
                     MENU + "\n明天多带一份", MENU + "\n" + MENU, "例如\n" + MENU):
            self.assertIsNone(intake.menu_preview("模拟服务群", intake.from_text(text)))
        rows = intake.normalize([{"text": MENU}, {"text": "这份菜单取消"}])
        data = intake.prepare("模拟服务群", rows, {"summary": "已取消", "orders": []}, {})
        self.assertEqual(data["orders"], [])


if __name__ == "__main__":
    unittest.main()
