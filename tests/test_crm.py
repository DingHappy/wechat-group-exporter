"""All CRM requests, credentials, group names and measurements are synthetic."""
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox, QPushButton

import api_key
import crm
from crm_ui import CrmSettings
from ui import Window
from work_orders import intake
from work_orders.panel import Generate, OrderDialog
from work_orders.review_store import Review
from work_orders.vitals import draft, reading


class CrmTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.key = self.root / "private" / "wasu.key"
        self.enterContext(patch.object(api_key, "KEY_FILE", self.key))
        self.enterContext(patch.dict(os.environ, WASU_API_KEY="mock-wasu"))
        self.net = self.enterContext(patch("crm.http.client.HTTPSConnection"))
        self.net.return_value.getresponse.return_value.status = 200

    def test_separate_credentials_and_test_connection(self):
        api_key.save_key("test-vision")
        with self.assertRaises(crm.CrmError):
            crm.groups()
        self.net.assert_not_called()
        dialog = CrmSettings(None)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.secret.echoMode(), QLineEdit.Password)
        dialog.secret.setText("dummy-crm")
        self.net.return_value.getresponse.return_value.read.return_value = b'{"data":{"leads":[]}}'
        dialog.test.click()
        self.assertIn("连接成功", dialog.note.text())
        self.assertFalse(api_key.has_saved_key(crm=True))
        dialog.save.click()
        self.assertEqual(crm.configured(), ("bearer", "dummy-crm"))
        self.assertEqual(api_key.configured_key(), "test-vision")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.key.with_name("crm.key").stat().st_mode), 0o600)
        again = CrmSettings(None)
        self.addCleanup(again.deleteLater)
        self.assertFalse(again.secret.text())
        self.assertTrue(again.test.isEnabled())
        api_key.clear_key(crm=True)
        self.assertEqual(api_key.configured_key(), "test-vision")

    def test_exact_name_only_and_scoped_requests(self):
        crm.save("bearer", "fake-read-only")
        name = '示例-一区A101"'
        row = {"id": "25", "service_group_name": name}
        conn = self.net.return_value
        conn.getresponse.return_value.read.side_effect = [
            json.dumps({"data": {"leads": rows}}).encode() for rows in [[row], []]]
        self.assertEqual(crm.lookup(name), 25)
        self.net.assert_called_with(crm.HOST, timeout=8)
        method, path, body, headers = conn.request.call_args_list[0].args
        self.assertEqual((method, path), ("POST", "/v1/graphql"))
        self.assertEqual(headers["Authorization"], "Bearer fake-read-only")
        self.assertNotIn("x-hasura-admin-secret", headers)
        request = json.loads(body)
        self.assertNotIn(name, request["query"])
        self.assertNotIn("mutation", request["query"].lower())
        self.assertEqual(request["variables"]["where"]["service_group_name"], {"_eq": name})
        for other in ("示例-一区A102", "示例一区A101", "示例-一区 a101"):
            with patch.object(crm, "_request", return_value=[row]):
                with self.assertRaises(crm.CrmError):
                    crm.lookup(other)
        with patch.object(crm, "_request", return_value=[]):
            with self.assertRaisesRegex(crm.CrmError, "没有完全同名"):
                crm.lookup(name)

    def test_duplicate_across_pages_and_denied_response(self):
        crm.save("hasura", "fake-credential")
        pages = [[{"id": 1, "service_group_name": "模拟一群"}],
                 [{"id": 4, "service_group_name": "模拟一群"},
                  {"id": 5, "service_group_name": "模拟二群"}], []]
        with patch.object(crm, "_request", side_effect=pages) as calls:
            self.assertEqual(crm.groups(), {"模拟一群": None, "模拟二群": 5})
            self.assertEqual(calls.call_args_list[1].args[1]["id"], {"_gt": 1})
        with patch.object(crm, "_request", side_effect=pages):
            with self.assertRaisesRegex(crm.CrmError, "多个同名"):
                crm.lookup("模拟一群")
        conn = self.net.return_value
        for status in (302, 403, 200):
            conn.getresponse.return_value.status = status
            conn.getresponse.return_value.read.return_value = b'{"errors":[{"message":"fake-credential"}]}'
            with self.assertRaises(crm.CrmError) as error:
                crm.groups()
            self.assertNotIn("fake-credential", str(error.exception))
        self.assertEqual(conn.request.call_count, 3)
        self.assertNotIn("Authorization", conn.request.call_args.args[-1])
        self.assertIn("x-hasura-admin-secret", conn.request.call_args.args[-1])

    def wait_for_groups(self, host):
        deadline = time.monotonic() + 3
        while host.crm_query and time.monotonic() < deadline:
            QTest.qWait(5)
        self.assertIsNone(host.crm_query)

    def test_whole_online_row_toggles_once_including_blank_space_and_id(self):
        crm.save("bearer", "demo-only")
        host = Window(self.root / "groups.json")
        self.addCleanup(host.close)
        host.show()
        with patch("crm.groups", return_value={"示例甲": 11, "短群": 12, "示例丙": 13}):
            host.source_mode.click()
            self.wait_for_groups(host)
        host.entries["示例甲"].check.click()
        host.entries["示例丙"].check.click()
        self.app.processEvents()
        middle = host.entries["短群"]
        changes = []
        middle.check.toggled.connect(changes.append)
        for point in (middle.rect().center(), middle.note.geometry().center(),
                      QPoint(4, 4), middle.check.pos() + QPoint(8, 9),
                      middle.check.pos() + QPoint(31, 9)):
            for checked in (True, False):
                changes.clear()
                QTest.mouseClick(host.windowHandle(), Qt.LeftButton, pos=middle.mapTo(host, point))
                self.assertEqual(changes, [checked])
                self.assertEqual(host.counter.text(), "已选 3 / 3" if checked else "已选 2 / 3")
                self.assertEqual(middle.property("chosen"), checked)
                self.assertEqual(host.all_button.text(), "取消全选" if checked else "全选")
                self.assertTrue(host.start.isEnabled())
        self.assertEqual(host.selected(), ("示例甲", "示例丙"))
        self.net.assert_not_called()

    def test_manual_row_preserves_disabled_state_drag_cancel_and_remove(self):
        host = Window(self.root / "groups.json")
        self.addCleanup(host.close)
        host.show()
        host.editor.setPlainText("模拟群")
        host.add.click()
        self.app.processEvents()
        entry = host.entries["模拟群"]
        window = host.windowHandle()
        mid = entry.mapTo(host, entry.rect().center())
        entry.check.setEnabled(False)
        QTest.mouseClick(window, Qt.LeftButton, pos=mid)
        entry.check.setEnabled(True)
        QTest.mouseClick(window, Qt.RightButton, pos=mid)
        QTest.mousePress(window, Qt.LeftButton, pos=mid)
        QTest.mouseRelease(window, Qt.LeftButton, pos=mid + QPoint(0, entry.height()))
        self.assertTrue(entry.check.isChecked())
        QTest.mouseClick(window, Qt.LeftButton, pos=mid)
        self.assertFalse(host.start.isEnabled())
        QTest.keyClick(entry.check, Qt.Key_Space)
        self.assertTrue(host.start.isEnabled())
        changes = []
        entry.check.toggled.connect(changes.append)
        QTest.mouseClick(window, Qt.LeftButton, pos=entry.mapTo(host, entry.remove.geometry().center()))
        self.assertFalse(host.entries)
        self.assertFalse(changes)

    def test_save_loads_immediately_and_clear_disables_refresh(self):
        host = Window(self.root / "groups.json")
        self.addCleanup(host.close)
        host.show()
        host.source_mode.click()
        self.assertTrue(host.online)
        self.assertIn("保存密钥", host.empty.text())
        self.assertFalse(host.crm_load.isVisible())
        self.net.assert_not_called()

        def save():
            dlg = QApplication.activeModalWidget()
            dlg.secret.setText("example-credential")
            dlg.save.click()

        with patch("crm.groups", return_value={"示例群": 19}) as fetch:
            QTimer.singleShot(0, save)
            host.crm_settings.click()
            self.wait_for_groups(host)
            self.assertEqual(host.online_ids, {"示例群": 19})
            self.assertTrue(host.crm_load.isVisible())
            QTimer.singleShot(0, lambda: QApplication.activeModalWidget().reject())
            host.crm_settings.click()
            self.assertEqual(host.online_ids, {"示例群": 19})
            with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
                QTimer.singleShot(0, lambda: QApplication.activeModalWidget().remove.click())
                host.crm_settings.click()
            self.assertEqual(host.online_ids, {})
            self.assertFalse(host.crm_load.isVisible())
            self.assertFalse(host.start.isEnabled())
            fetch.assert_called_once_with()

    def test_switch_click_keyboard_and_restore_on_next_start(self):
        crm.save("bearer", "demo-only")
        path = self.root / "groups.json"
        host = Window(path)
        self.addCleanup(host.close)
        host.show()
        with patch("crm.groups", return_value={"示例群": 19}) as fetch:
            switch = host.source_mode
            QTest.mouseClick(switch, Qt.LeftButton, pos=QPoint(switch.width()-8, 12))
            self.wait_for_groups(host)
            self.assertTrue(switch.isChecked())
            self.assertTrue(json.loads(path.read_text())["online_groups"])
            fetch.assert_called_once_with()
            host.close()
            restored = Window(path)
            self.addCleanup(restored.close)
            restored.show()
            self.wait_for_groups(restored)
            self.assertTrue(restored.online)
            self.assertEqual(restored.online_ids, {"示例群": 19})
            self.assertFalse(restored.selected())
            QTest.keyClick(restored.source_mode, Qt.Key_Space)
            self.assertFalse(restored.online)
            self.assertFalse(json.loads(path.read_text())["online_groups"])
            restored.close()
            manual = Window(path)
            self.addCleanup(manual.close)
            self.assertFalse(manual.online)
            self.assertEqual(fetch.call_count, 2)

    def test_late_result_cannot_replace_manual_list(self):
        crm.save("bearer", "demo-only")
        host = Window(self.root / "groups.json")
        self.addCleanup(host.close)
        host.show()
        host.editor.setPlainText("手动测试")
        host.add.click()
        done = threading.Event()
        with patch("crm.groups", side_effect=lambda: (done.wait(2), {"线上测试": 42})[1]):
            host.source_mode.click()
            try:
                self.assertIsNotNone(host.crm_query)
                self.assertFalse(host.crm_settings.isEnabled())
                host.source_mode.click()
                self.assertTrue(host.editor.isVisible())
            finally:
                done.set()
                self.wait_for_groups(host)
            self.assertFalse(host.online_ids)
            self.assertEqual(host.selected(), ("手动测试",))
            self.assertIn("手动", host.status.text())

    def test_two_group_lists_stay_separate(self):
        host = Window(self.root / "groups.json")
        self.addCleanup(host.close)
        host.show()
        host.editor.setPlainText("模拟手动")
        host.add.click()
        host.editor.setPlainText("未添加")
        crm.save("bearer", "demo-only")
        with patch("crm.groups", return_value={"示例甲": 16, "示例乙": 18, "同名": None}):
            host.source_mode.click()
            self.wait_for_groups(host)
        self.assertFalse(host.start.isEnabled())
        self.assertFalse(host.editor.isVisible())
        self.assertTrue(host.crm_settings.isVisible())
        self.assertEqual(list(host.entries), ["示例甲", "示例乙"])
        self.assertFalse(host.selected())
        host.crm_search.setText("18")
        self.assertTrue(host.entries["示例甲"].isHidden())
        self.assertFalse(host.all_button.isEnabled())
        host.entries["示例乙"].check.click()
        self.assertEqual(host.selected(), ("示例乙",))
        self.assertTrue(host.start.isEnabled())
        with patch.object(host, "launch") as launch:
            host.start.click()
            self.assertEqual(launch.call_args.args[0].groups, ("示例乙",))
        state = host.state_file.read_text()
        self.assertNotIn("示例乙", state)
        self.assertEqual(json.loads(state)["groups"], [["模拟手动", True]])
        with patch("crm.groups", side_effect=crm.CrmError("读取失败")):
            host.crm_load.click()
            self.wait_for_groups(host)
        self.assertEqual(host.crm_load.text(), "重试")
        self.assertFalse(host.selected())
        self.assertFalse(host.start.isEnabled())
        host.source_mode.click()
        self.assertEqual(host.selected(), ("模拟手动",))
        self.assertEqual(host.editor.toPlainText(), "未添加")
        self.net.assert_not_called()

    def test_generate_only_matches_online_vitals(self):
        rows = intake.from_text("血压122/78，心率80")
        with patch("crm.lookup", return_value=92) as lookup:
            for online in [False, True]:
                worker = Generate("测试客户", rows, local=True, online=online)
                worker.run()
                self.assertFalse(worker.error)
                self.assertEqual(worker.result["vital_signs"][0]["lead_id"], 92 if online else None)
            lookup.assert_called_once_with("测试客户")
            lookup.side_effect = crm.CrmError(crm.NO_MATCH)
            worker = Generate("测试客户", rows, local=True, online=True)
            worker.run()
            self.assertFalse(worker.error)
            self.assertIn("留空", worker.match_note)
            self.assertIsNone(worker.result["vital_signs"][0]["lead_id"])

    def test_history_match_only_fills_missing_and_unconfirmed(self):
        data = intake.local_preview("示例群", intake.from_text("测量"))
        data["vital_signs"] = [draft(1, reading(heart_rate=i), "文字") for i in (68, 72, 74)]
        data["vital_signs"][2]["lead_id"] = 47
        saved = Review.create(self.root, data)
        saved.confirm_vital(0)
        before = saved.file.read_bytes()
        with self.assertRaises(ValueError):
            saved.match_vitals("另一群", 47)
        with self.assertRaises(ValueError):
            saved.match_vitals("示例群", 48)
        panel = OrderDialog(None, self.root, online=True)
        self.addCleanup(panel.deleteLater)
        panel.show_vitals()
        action = next(b for b in panel.vital_list.findChildren(QPushButton) if b.text() == "按群名匹配")
        with patch("crm.lookup", side_effect=crm.CrmError(crm.NO_MATCH)):
            action.click()
        self.assertEqual(before, saved.file.read_bytes())
        with patch("crm.lookup", return_value=47) as lookup:
            action.click()
            lookup.assert_called_once_with("示例群")
        values = Review.load(saved.file).data["vital_signs"]
        self.assertEqual([v["lead_id"] for v in values], [None, 47, 47])
        self.assertEqual(values[0]["preview_status"], "已确认")
