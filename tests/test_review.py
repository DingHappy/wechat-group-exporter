import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from work_orders import intake
from work_orders.review_store import CONFIRMED, FILENAME, PENDING, Review, history
from work_orders.panel import OrderDialog


class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.messages = intake.from_text("巡检安排\n明天带一个灯泡\n今天水管漏水了\n已收到")
        item = {"title": "更换灯泡", "category": "设备更换", "service_type": "维修", "when": "明天",
                    "description": "一个备用灯泡", "source_ids": [2]}
        self.answer = {"summary": "有两件事", "orders": [item, dict(
            item, title="管道漏水", category="反馈", description="核对漏水",
            source_ids=[3], context_ids=[4], when="今天")]}
        self.data = intake.prepare("测试群", self.messages, self.answer, {})
        self.api = patch("work_orders.intake.ask", side_effect=AssertionError("不能调用")).start()
        self.opened = patch("work_orders.panel.QDesktopServices.openUrl").start()
        self.addCleanup(patch.stopall)

    def tearDown(self):
        self.api.assert_not_called()
        self.opened.assert_not_called()

    def panel(self):
        dialog = OrderDialog(None, self.root)
        dialog.show()
        self.app.processEvents()
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_confirm_edit_delete_undo_reopen(self):
        file = Review.create(self.root, self.data).file
        dialog = self.panel()
        self.assertEqual(dialog.chat_count.text(), "4")
        self.assertEqual(dialog.orders_tab.text(), "工单  2")
        self.assertEqual(dialog.vitals_tab.text(), "体温、血压与心率  0")
        dialog.vitals_tab.click()
        self.assertEqual(dialog.orders_tab.text(), "工单  2")
        dialog.orders_tab.click()
        self.assertTrue(dialog.review_page.isVisible())
        self.assertLess(dialog.chat_list.mapTo(dialog, dialog.chat_list.rect().center()).x(),
                        dialog.order_list.mapTo(dialog, dialog.order_list.rect().center()).x())
        QTest.mouseClick(dialog.cards[1].confirm, Qt.LeftButton)
        self.assertEqual(Review.load(file).order(1)["preview_status"], CONFIRMED)
        self.assertEqual(dialog.progress.value(), 1)
        dialog.cards[1].edit.click()
        self.assertFalse(dialog.new.isEnabled())
        self.assertFalse(dialog.history_box.isEnabled())
        self.assertTrue(dialog.chat_list.isVisible())
        dialog.form.controls["title"].setText("更换两个灯泡")
        dialog.form.controls["work_description"].setPlainText("修改\n两个灯泡")
        dialog.form.save.click()
        self.assertEqual(dialog.review.order(1)["preview_status"], PENDING)
        self.assertNotIn("confirmed_at", dialog.review.order(1))
        dialog.cards[2].confirm.click()
        with patch("work_orders.panel.ask", return_value=False):
            dialog.cards[2].remove.click()
            self.assertEqual(len(dialog.cards), 2)
        with patch("work_orders.panel.ask", return_value=True):
            dialog.cards[1].remove.click()
            self.assertEqual(list(dialog.cards), [2])
            self.assertEqual(len(dialog.bubbles), 4)
            self.assertEqual(dialog.links[2], [])
            dialog.cards[2].remove.click()
            self.assertEqual(len(dialog.cards), 0)
            self.assertEqual(dialog.orders_tab.text(), "工单  0")
            self.assertTrue(dialog.undo.isVisible())
            dialog.undo.click()
            self.assertEqual(list(dialog.cards), [2])
            self.assertEqual(dialog.orders_tab.text(), "工单  1")
            self.assertEqual(dialog.progress.value(), 1)
            dialog.undo.click()
            self.assertEqual(list(dialog.cards), [1, 2])
            dialog.cards[2].remove.click()
        dialog.close()
        again = self.panel()
        self.assertEqual(list(again.cards), [1])
        self.assertEqual(again.review.order(1)["title"], "更换两个灯泡")
        self.assertEqual(again.review.order(1)["work_description"], "修改\n两个灯泡")
        self.assertEqual(again.review.data["messages"], self.messages)
        self.assertEqual(again.review.order(1)["source_ids"], [2])
        self.assertEqual(again.review.data["mode"], "preview_only")
        if os.name == "posix":
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.assertFalse((file.parent / "工单预览.html").exists())
        again.close()

    def test_progress_keeps_reply_evidence_and_locates_exact_message(self):
        data = intake.local_preview("示例群", intake.normalize([
            {"sender": sender, "time": "09:20", "text": text}
            for sender, text in [("小周", "明天菜做淡一些"), ("客服", "收到"),
                                 ("客服", "明天让师傅少放点盐")]
        ]))
        saved = Review.create(self.root, data)
        panel = self.panel()
        self.assertEqual([m["id"] for m in panel.review.progress(1)], [2, 3])
        labels = [w.text() for w in panel.cards[1].findChildren(QLabel)]
        for value in ("后续进展", "客服", "09:20", "收到", "明天让师傅少放点盐"):
            self.assertIn(value, labels)
        jump = next(b for b in panel.cards[1].findChildren(QPushButton) if b.text() == "消息 03")
        jump.click()
        self.assertEqual(panel.last_ref, 3)
        self.assertTrue(panel.bubbles[3][1].property("active"))
        self.assertFalse(panel.bubbles[2][1].property("active"))
        self.assertIn("后续进展", panel.info.text())
        self.assertEqual(panel.links[3], [(1, False)])
        panel.cards[1].edit.click()
        panel.form.controls["follow_up"].setPlainText("稍后核对")
        panel.form.save.click()
        loaded = Review.load(saved.file)
        self.assertEqual(loaded.progress(1), data["messages"][1:])
        self.assertEqual(loaded.order(1)["preview_status"], PENDING)
        panel.close()

    def test_legacy_progress_only_shows_later_text_in_original_order(self):
        self.data["messages"] += [
            dict(id=5, text="[图文或其他] 照片", sender="甲", time=""),
            dict(id=6, text="我会联系维修人员", sender="乙", time=""),
        ]
        self.data["orders"][1]["context_ids"] = [6, 1, 4, 5, 4]
        saved = Review.create(self.root, self.data)
        self.assertEqual([m["id"] for m in Review.load(saved.file).progress(2)], [4, 6])

    def test_legacy_history_and_invalid_record(self):
        legacy = intake.write_preview(self.data, self.root)
        copy = dict(self.data, orders=[], customer_name="第二群")
        fresh = Review.create(self.root, copy)
        broken = self.root / "工单预览_bad"
        broken.mkdir()
        (broken / FILENAME).write_text("{")
        panel = self.panel()
        self.assertEqual(panel.history_box.count(), 2)
        self.assertEqual(panel.failures, 1)
        panel.open_history(panel.history_box.findData(str(legacy / FILENAME)))
        self.assertEqual(panel.customer.text(), "测试群")
        panel.cards[1].confirm.click()
        panel.search.setText("灯泡")
        panel.open_history(panel.history_box.findData(str(fresh.file)))
        self.assertEqual(panel.customer.text(), "第二群")
        self.assertFalse(panel.cards)
        panel.new.click()
        self.assertTrue(panel.generate.isVisible())
        panel.load_file(legacy / FILENAME)
        self.assertEqual(panel.review.order(1)["preview_status"], CONFIRMED)
        self.assertEqual(len(history(self.root)[0]), 2)
        panel.cards[1].confirm.click()
        self.assertEqual(panel.review.order(1)["preview_status"], PENDING)
        panel.close()

    def test_invalid_fields_and_cancel(self):
        file = Review.create(self.root, self.data).file
        panel = self.panel()
        panel.cards[2].confirm.click()
        panel.cards[2].edit.click()
        panel.form.save.click()
        self.assertEqual(panel.review.order(2)["preview_status"], CONFIRMED)
        panel.cards[2].edit.click()
        panel.form.controls["title"].clear()
        panel.form.save.click()
        self.assertTrue(panel.form.isVisible())
        self.assertIn("标题", panel.form.notice.text())
        with patch("work_orders.panel.ask", return_value=False):
            panel.close()
            self.assertTrue(panel.isVisible())
        panel.form.cancel.click()
        self.assertEqual(Review.load(file).order(2)["title"], "管道漏水")
        panel.close()

    def test_write_error_and_conflict(self):
        item = Review.create(self.root, self.data)
        panel = self.panel()
        with patch("work_orders.review_store.atomic_write", side_effect=OSError):
            panel.cards[1].confirm.click()
            self.assertEqual(panel.review.order(1)["preview_status"], PENDING)
            self.assertEqual(Review.load(item.file).order(1)["preview_status"], PENDING)
            panel.cards[2].edit.click()
            panel.form.controls["title"].setText("内容待保存")
            panel.form.save.click()
            self.assertTrue(panel.form.isVisible())
            self.assertEqual(panel.form.controls["title"].text(), "内容待保存")
        panel.form.save.click()
        self.assertEqual(Review.load(item.file).order(2)["title"], "内容待保存")
        os.utime(item.file, (1000, 1000))
        with self.assertRaises(ValueError):
            item.delete(1)
        self.assertEqual(len(Review.load(item.file).data["orders"]), 2)
        panel.close()

    def test_save_retry_without_charge(self):
        panel = self.panel()
        panel.group.setText("测试群")
        panel.editor.setPlainText("\n".join(m["text"] for m in self.messages))
        with patch("work_orders.intake.ask", return_value=(self.answer, {})) as api:
            with patch("work_orders.review_store.atomic_write", side_effect=OSError):
                panel.generate.click()
                deadline = time.monotonic() + 5
                while panel.worker and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(.005)
                self.assertEqual(panel.generate.text(), "重试本地保存")
                self.assertFalse(panel.history_box.isEnabled())
            panel.generate.click()
            self.assertTrue(panel.review_page.isVisible())
            self.assertEqual(len(panel.cards), 2)
            self.assertEqual(api.call_count, 1)
        panel.close()

    def test_evidence_links_search_and_shared_source(self):
        self.data["orders"][1]["source_ids"] = [2, 3]
        Review.create(self.root, self.data)
        panel = self.panel()
        panel.cards[2].locate.click()
        self.assertEqual(panel.focused, 2)
        for mid in (2, 3, 4):
            self.assertTrue(panel.bubbles[mid][1].property("active"))
        panel.bubbles[2][0].findChild(QPushButton, "ref").click()
        self.assertEqual(panel.focused, 1)
        panel.bubbles[2][0].findChild(QPushButton, "ref").click()
        self.assertEqual(panel.focused, 2)
        panel.search.setText("天")
        self.assertTrue(panel.bubbles[2][1].property("active"))
        self.assertFalse(panel.bubbles[3][1].property("active"))
        QTest.keyClick(panel.search, Qt.Key_Return)
        self.assertTrue(panel.bubbles[3][1].property("active"))
        self.assertTrue(panel.isVisible())
        panel.search.setText("不存在")
        self.assertIn("没有找到", panel.info.text())
        panel.close()

    def test_main_history_opens_in_same_window(self):
        from ui import Window

        original = Review.create(self.root, self.data)
        settings = self.root / "settings.json"
        settings.write_text(json.dumps({"destination": str(self.root)}))
        host = Window(settings)
        host.show()
        self.app.processEvents()
        self.assertTrue(host.history_list.isVisible())
        tile = host.history_list.items[0]
        self.assertGreaterEqual(tile.height(), 70)
        self.assertIn("2 张待核实", tile.accessibleName())
        QTest.mouseClick(tile, Qt.LeftButton)
        self.app.processEvents()
        self.assertIs(host.order_page.window(), host)
        self.assertFalse(host.home.isVisible())
        self.assertTrue(host.order_page.review_page.isVisible())
        self.assertEqual(host.order_page.review.file, original.file)
        host.order_page.cards[1].confirm.click()
        host.order_page.back.click()
        self.app.processEvents()
        self.assertIsNone(host.order_page)
        self.assertTrue(host.home.isVisible())
        self.assertIn("1 张待核实", host.history_list.items[0].accessibleName())
        host.editor.setPlainText("模拟群")
        host.add.click()
        self.assertTrue(host.scroller.isVisible())
        self.assertFalse(host.history_list.isVisible())
        host.history_tab.click()
        host.history_list.items[0].click()
        self.assertEqual(host.order_page.progress.value(), 1)
        host.order_page.dismiss.click()
        self.assertEqual(host.selected(), ("模拟群",))
        host.close()

    def test_nickname_roundtrip_search_edit_and_reconfirm(self):
        self.messages[1]["sender"] = "小夏"
        self.messages[2]["sender"] = "小冬"
        self.messages[3]["sender"] = "接单人"
        data = intake.prepare("原客户群", self.messages, self.answer, {})
        file = Review.create(self.root, data).file
        panel = self.panel()
        self.assertEqual(panel.customer.text(), "原客户群")
        self.assertEqual(panel.cards[2].requester.text(), "小冬")
        panel.search.setText("小冬")
        self.assertTrue(panel.bubbles[3][1].property("active"))
        self.assertFalse(panel.bubbles[4][1].property("active"))
        panel.cards[2].confirm.click()
        panel.cards[2].edit.click()
        field = panel.form.controls["requester_name"]
        self.assertEqual(field.text(), "小冬")
        field.setText("冬冬")
        panel.form.save.click()
        panel.close()
        again = Review.load(file)
        self.assertEqual(again.order(2)["requester_name"], "冬冬")
        self.assertEqual(again.order(2)["preview_status"], PENDING)
        self.assertEqual(again.order(2)["customer_name"], "原客户群")
        self.assertEqual(again.order(1)["requester_name"], "小夏")
        self.assertEqual(again.data["messages"][2]["sender"], "小冬")

    def test_legacy_order_does_not_guess_or_rewrite_name_on_open(self):
        file = Review.create(self.root, self.data).file
        original = json.loads(file.read_text(encoding="utf-8"))
        for order in original["orders"]:
            del order["requester_name"]
        original["messages"][1]["sender"] = "成员1"
        file.write_text(json.dumps(original), encoding="utf-8")
        before = file.read_bytes()
        panel = self.panel()
        self.assertEqual(panel.cards[1].requester.text(), "待核实")
        self.assertEqual(file.read_bytes(), before)
        panel.cards[1].edit.click()
        panel.form.controls["requester_name"].setText("补录昵称")
        panel.form.save.click()
        panel.close()
        self.assertEqual(Review.load(file).order(1)["requester_name"], "补录昵称")

    def test_large_batch_keeps_last_source_visible(self):
        self.data["messages"] += [
            {"sender": "成员9", "id": i, "time": "12:00", "text": "保洁服务" * 12 + "。"}
            for i in range(5, 501)
        ]
        self.data["orders"][1]["source_ids"] = [500]
        Review.create(self.root, self.data)
        panel = self.panel()
        panel.resize(850, 555)
        for _ in range(5):
            self.app.processEvents()
        panel.cards[2].locate.click()
        for _ in range(3):
            self.app.processEvents()
        bubble = panel.bubbles[500][1]
        self.assertGreaterEqual(bubble.height(), bubble.heightForWidth(bubble.width()))
        self.assertTrue(bubble.property("active"))
        bar = panel.chat_list.verticalScrollBar()
        self.assertLessEqual(bar.maximum() - bar.value(), 10)
        panel.close()

    def test_invalid_history(self):
        record = Review.create(self.root, self.data)
        for key, value in [("preview_status", "已派单"), ("index", True),
                           ("customer_name", "其他群"), ("source_ids", [90])]:
            broken = json.loads(record.file.read_text())
            broken["orders"][0][key] = value
            copy = self.root / "bad.json"
            copy.write_text(json.dumps(broken))
            with self.assertRaises(ValueError):
                Review.load(copy)


if __name__ == "__main__":
    unittest.main()
