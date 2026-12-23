"""Read existing export files in the native window without device or network access."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from openpyxl import Workbook, load_workbook
from PIL import Image
from PySide6.QtWidgets import QApplication, QPushButton

from chat_history import exports
from ui import Window
from work_orders.intake import load_chat


class ExportHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.settings = self.root / "settings.json"
        self.settings.write_text(json.dumps({"destination": str(self.root)}))
        self.network = self.enterContext(patch("http.client.HTTPSConnection"))
        self.ask = self.enterContext(patch("work_orders.intake.ask"))

    def tearDown(self):
        self.network.assert_not_called()
        self.ask.assert_not_called()

    def save(self, subdir, group="示例群", count=1):
        path = self.root / subdir / "聊天记录.xlsx"
        path.parent.mkdir(parents=True, exist_ok=True)
        book = Workbook()
        sheet = book.active
        sheet["A1"] = group + " · 聊天记录"
        sheet["A2"] = "本地 OCR"
        sheet["E3"] = "消息内容"
        for number in range(1, count + 1):
            sheet.append([number, "昨天 13:00", "原昵称", "文字", f"第{number}条\n补充", "请核对"])
        if not count:
            sheet["G4"] = "查看画面"
        book.save(path)
        book.close()
        return path

    def window(self):
        host = Window(self.settings)
        host.show()
        self.app.processEvents()
        self.addCleanup(host.close)
        return host

    def test_both_layouts_and_latest_first(self):
        single = self.save("群聊导出_1")
        self.save("群聊导出_2/01 示例群", count=2)
        self.save("群聊导出_2/02 其他群", "其他群")
        self.save("群聊导出_3/整理中-test")
        self.save("无关文件夹")
        os.utime(single, (1900000000, 1900000000))
        entries, failures = exports(self.root)
        self.assertEqual(failures, 0)
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0][1], single)
        self.assertEqual(sorted(item[3] for item in entries), [1, 1, 2])

    def test_history_order_handoff_and_restart(self):
        self.save("群聊导出_1", count=3)
        host = self.window()
        self.assertTrue(host.exports_list.isVisible())
        self.assertEqual(host.history_list.items, [])
        tile = host.exports_list.items[0]
        self.assertIn("3 条", tile.accessibleName())
        tile.click()
        page = host.transcript
        self.assertIs(page.window(), host)
        self.assertEqual(page.messages[0]["sender"], "原昵称")
        self.assertEqual(page.messages[0]["text"], "第1条\n补充")
        page.search.setText("第2条")
        self.assertEqual(len(page.matches), 1)
        page.orders.click()
        self.assertEqual(host.order_page.group.text(), "示例群")
        self.assertEqual(len(host.order_page.imported), 3)
        self.assertEqual(host.order_page.imported[0]["sender"], "原昵称")
        self.assertIn("原昵称", host.order_page.editor.toPlainText())
        host.order_page.back.click()
        self.assertTrue(page.isVisible())
        page.back.click()
        self.assertTrue(host.exports_list.isVisible())
        host.close()
        again = self.window()
        self.assertEqual(len(again.exports_list.items), 1)
        again.set_path(str(self.root / "空目录"))
        self.assertEqual(again.exports_list.items, [])

    def test_photo_checkbox_snapshot_batch_and_local_thumbnail(self):
        path = self.save("群聊导出_1", count=2)
        photo = path.parent / "图片" / "聊天图片" / "微信图片-0001.jpg"
        photo.parent.mkdir(parents=True)
        Image.new("RGB", (44, 35), "olive").save(photo)
        book = load_workbook(path)
        book.active["H3"] = "聊天图片"
        book.active["H4"] = photo.name
        book.active["H5"] = "../" + photo.name
        book.save(path)
        book.close()
        host = self.window()
        self.assertTrue(host.download_photos.isChecked())
        self.assertIn("手机相册", host.engine_tip.text())
        with patch.object(host, "launch") as launch:
            host.snapshot.click()
            self.assertTrue(launch.call_args.args[0].download_photos)
            host.editor.setPlainText("示例群")
            host.start_batch()
            self.assertTrue(launch.call_args.args[0].download_photos)
            self.assertFalse(launch.call_args.args[0].current_only)
        host.exports_list.items[0].click()
        links = [b for b in host.transcript.findChildren(QPushButton)
                 if b.text() == "打开聊天图片"]
        self.assertEqual(len(links), 1)
        self.assertFalse(links[0].icon().isNull())
        with patch("chat_history.QDesktopServices.openUrl") as opened:
            links[0].click()
            self.assertEqual(Path(opened.call_args.args[0].toLocalFile()), photo)

    def test_download_default_and_explicit_opt_out_survive_restart(self):
        fresh = Window(self.root / "new.json")
        self.addCleanup(fresh.close)
        self.assertTrue(fresh.download_photos.isChecked())
        host = self.window()
        with patch.object(host, "launch") as launch:
            host.launch_groups(("示例群",), review_targets=("示例群",))
            self.assertTrue(launch.call_args.args[0].download_photos)
            host.download_photos.click()
            host.snapshot.click()
            self.assertFalse(launch.call_args.args[0].download_photos)
            host.launch_groups(("示例群",))
            self.assertFalse(launch.call_args.args[0].download_photos)
        host.close()
        again = self.window()
        self.assertFalse(again.download_photos.isChecked())
        again.download_photos.click()
        again.close()
        self.assertTrue(self.window().download_photos.isChecked())

    def test_large_transcript_is_readable_without_model_limit(self):
        file = self.save("群聊导出_1", count=501)
        with self.assertRaises(ValueError):
            load_chat(file)
        host = self.window()
        host.exports_list.items[0].click()
        page = host.transcript
        self.assertFalse(page.orders.isEnabled())
        page.next.click()
        self.assertEqual(page.page, 1)
        page.search.setText("第501条")
        self.assertEqual(len(page.matches), 1)
        self.assertEqual(page.page, 0)
        page.search.setText("昨天")
        self.assertEqual(len(page.matches), 501)
        page.search.setText("没有结果")
        self.assertFalse(page.next.isEnabled())

    def test_missing_empty_and_unreadable_exports(self):
        valid = self.save("群聊导出_1", count=0)
        self.save("群聊导出_2").write_bytes(b"bad file")
        entries, failures = exports(self.root)
        self.assertEqual(failures, 1)
        self.assertEqual(entries[0][3], 0)
        host = self.window()
        host.exports_list.items[0].click()
        self.assertFalse(host.transcript.orders.isEnabled())
        host.transcript.back.click()
        valid.unlink()
        host.exports_list.items[0].click()
        self.assertIsNone(host.transcript)
        self.assertEqual(host.exports_list.items, [])
