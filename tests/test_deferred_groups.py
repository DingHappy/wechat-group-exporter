"""Exercise the automatic pass and manual retry without a phone or remote API."""

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PIL import Image
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from batch import Job, run_job
from phone import CHAT, MAIN, SEARCH, SIZE, TOOLS, GroupNeedsReview, Phone
from ui import PendingGroups, Window, Worker


class SimulatedDevice(Phone):
    """Mock Android input/output only. Run the real search and title checks."""

    def __init__(self):
        super().__init__("unused", self.read_lines, threading.Event())
        self.activity = MAIN
        self.screen = Image.new("RGB", SIZE, "white")
        self.screen.paste("black", TOOLS)
        self.screen_size = SIZE
        self.searches = []
        self.title = ""
        self.manual_open = Mock(return_value=False)
        self.confirm_chat = Mock(return_value=False)
        self.connect = Mock(return_value="device")

    def _focus(self):
        return self.activity

    def _wait(self, delay=0):
        super()._wait()

    def _capture(self, activity):
        self._require(activity)
        return self.screen

    def _has_export_ime(self):
        return True

    def _enter_full_name(self, name):
        self.searches.append(name)

    def _shell(self, *args):
        assert args[0] == "input"
        if args[1:] == ("keyevent", "4"):
            self.activity = MAIN
        elif args[1] == "tap" and self.activity == MAIN:
            self.activity = SEARCH
        else:
            assert args[1] == "tap" and self.activity == SEARCH
            name = self.searches[-1]
            self.title = "无法辨认" if name == "标题不清" else name
            self.activity = CHAT
        return ""

    def read_lines(self, image):
        if self.activity == SEARCH and image.width == SIZE[0]:
            name = self.searches[-1]
            count = {"搜不到": 0, "重名": 2}.get(name, 1)
            return [("群聊", 45, 410, 128, 456)] + [
                (name + "(8)", 210, 515 + n * 158, 965, 588 + n * 158) for n in range(count)
            ]
        return [({MAIN: "微信", CHAT: self.title + "(8)", SEARCH: "搜索"}[self.activity],
                 51, 20, 170, 60)]


class DeferredGroupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.device = SimulatedDevice()
        self.events = []
        self.writer = Mock(return_value={"rows": 1})
        self.enterContext(patch("capture.latest", side_effect=lambda p, im, *args: im))
        self.enterContext(patch("http.client.HTTPSConnection", side_effect=AssertionError))

    def export(self, names, **options):
        self.events.clear()
        run_job(Job(names, self.root, 1, **options), self.device, self.device.stop,
                lambda *e: self.events.append(e), self.writer)
        self.assertFalse(list(self.root.rglob(".pages-*")))
        return [(event, name) for event, name, msg in self.events if event in
                ("saved", "partial", "error", "stopped", "deferred", "end")]

    def test_auto_pass_continues_from_search_and_unverified_chat(self):
        names = ("正常甲", "搜不到", "重名", "标题不清", "正常乙")
        self.assertEqual(self.export(names), [
            ("saved", names[0]), ("deferred", names[1]), ("deferred", names[2]),
            ("deferred", names[3]), ("saved", names[4]), ("end", "")])
        self.device.manual_open.assert_not_called()
        self.device.confirm_chat.assert_not_called()
        self.assertEqual(self.device.searches, list(names))
        self.assertEqual([c.args[0].name for c in self.writer.call_args_list],
                         ["01 正常甲", "05 正常乙"])
        self.assertIn("多个", next(msg for ev, n, msg in self.events
                                if ev == "deferred" and n == "重名"))

    def test_retry_uses_only_selected_names_and_fresh_phone_state(self):
        names = ("正常甲", "搜不到", "重名", "正常乙")
        self.device.title = names[-1]
        self.device.activity = CHAT

        def wrong_group(name):
            self.device.activity = CHAT
            self.device.title = names[-1]
            return True

        self.device.manual_open.side_effect = wrong_group
        self.assertEqual(self.export((names[1],), review_targets=names)[0],
                         ("deferred", names[1]))
        self.device.manual_open.assert_called_once_with(names[1])
        self.device.confirm_chat.assert_not_called()
        self.writer.assert_not_called()
        self.device.title = names[1]
        self.assertEqual(self.export((names[1],), review_targets=names)[0], ("saved", names[1]))
        self.assertEqual(self.writer.call_count, 1)
        self.assertEqual(self.device._target, names[1])
        self.assertEqual(self.device.searches, [names[1]])
        self.device.manual_open.assert_called_once_with(names[1])
        with self.assertRaises(ValueError):
            self.export(("不在范围",), review_targets=names)

    def test_retry_searches_missing_rows_and_continues_after_skip(self):
        names = ("正常甲", "搜不到", "正常乙", "重名")
        self.assertEqual(self.export(names[1:], review_targets=names), [
            ("deferred", "搜不到"), ("saved", "正常乙"),
            ("deferred", "重名"), ("end", "")])
        self.assertEqual(self.device.searches, list(names[1:]))
        self.assertEqual([a.args[0] for a in self.device.manual_open.call_args_list],
                         ["搜不到", "重名"])
        self.device.confirm_chat.assert_not_called()
        self.assertEqual(self.writer.call_count, 1)

    def test_retry_manual_fallback_rechecks_fresh_title_after_failed_search(self):
        def open_manually(name):
            self.assertEqual(self.device.searches, [name])
            self.device.activity = CHAT
            self.device.title = name
            return True

        self.device.manual_open.side_effect = open_manually
        for name in ("搜不到", "标题不清"):
            self.device.searches.clear()
            self.device.manual_open.reset_mock()
            self.assertEqual(self.export((name,), review_targets=(name,))[0], ("saved", name))
            self.device.manual_open.assert_called_once_with(name)
            self.assertEqual(self.device._target, name)
        self.device.confirm_chat.assert_not_called()

    def test_retry_device_failure_and_stop_do_not_prompt(self):
        with patch.object(self.device, "_navigate", side_effect=RuntimeError("USB 已断开")):
            self.assertEqual(self.export(("甲",), review_targets=("甲",))[0], ("error", "甲"))
        self.device.stop.set()
        with self.assertRaises(InterruptedError):
            self.device.open_group("甲")
        self.device.manual_open.assert_not_called()

    def test_single_group_still_prompts_and_skip_in_retry_remains_pending(self):
        self.assertEqual(self.export(("搜不到",))[0], ("error", "搜不到"))
        self.device.manual_open.assert_called_once_with("搜不到")
        self.assertEqual(self.export(("搜不到",), review_targets=("甲", "搜不到"))[0],
                         ("deferred", "搜不到"))
        self.assertFalse(list(self.root.iterdir()))
        self.writer.assert_not_called()

    def test_no_input_helper_or_results_does_not_prompt(self):
        self.device._has_export_ime = lambda: False
        self.assertEqual(self.export(("模拟甲", "模拟乙")),
                         [("deferred", "模拟甲"), ("deferred", "模拟乙"), ("end", "")])
        self.device.manual_open.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    def test_stop_is_not_a_deferred_or_failed_group(self):
        def stop(name):
            self.device.stop.set()
            raise GroupNeedsReview("等候中")

        self.device.open_group = Mock(side_effect=stop)
        self.assertEqual(self.export(("甲", "乙")), [("stopped", "甲"), ("end", "")])
        self.device.open_group.assert_called_once_with("甲")

    def test_device_failure_does_not_enter_manual_queue(self):
        self.device.open_group = Mock(side_effect=RuntimeError("ADB 操作失败"))
        self.assertEqual(self.export(("甲", "乙")),
                         [("error", "甲"), ("error", "乙"), ("end", "")])


class PendingUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.names = ("模拟甲", "模拟乙", "模拟丙")
        config = root / "config.json"
        config.write_text(json.dumps({"destination": str(root),
                                      "groups": [[n, True] for n in self.names]}))
        self.enterContext(patch.object(Worker, "start"))
        self.host = Window(config)
        self.addCleanup(self.host.close)
        self.host.show()
        self.host.start.click()
        self.host.on_event("saved", self.names[0], "已保存")
        for name in self.names[1:]:
            self.host.on_event("deferred", name, "需要手动打开")
        self.host.on_event("end", "", "任务结束")
        self.assertFalse(self.host.pending_button.isEnabled())
        self.host.finished()
        self.app.processEvents()

    def test_choose_subset_keep_original_selection_and_do_not_rerun_success(self):
        host = self.host
        self.assertTrue(host.nav_results.isChecked() and host.results_page.isVisible())
        self.assertEqual([g.name for g in host.results_page.groups], list(self.names))
        self.assertEqual(host.pending_button.text(), "待处理 2")
        self.assertTrue(host.pending_button.isVisible() and host.pending_button.isEnabled())
        self.assertEqual((host.progress.value(), host.success, host.error_groups), (3, 1, 0))
        self.assertFalse(host.messages)
        seen = []

        def choose():
            dialog = host.findChildren(PendingGroups)[-1]
            seen.append(dialog.selected())
            for check in dialog.checks.values():
                check.click()
            seen.append(dialog.proceed.isEnabled())
            dialog.checks[self.names[2]].click()
            dialog.proceed.click()

        QTimer.singleShot(0, choose)
        host.pending_button.click()
        self.assertEqual(seen, [self.names[1:], False])
        self.assertEqual(host.worker.job.groups, self.names[2:])
        self.assertEqual(host.worker.job.review_targets, self.names)
        self.assertEqual(host.selected(), self.names)
        host.on_event("saved", self.names[2], "已保存")
        host.on_event("end", "", "任务结束")
        host.finished()
        self.assertEqual(list(host.pending_groups), [self.names[1]])
        self.assertEqual(host.pending_button.text(), "待处理 1")
        host.discard(self.names[1])
        self.assertTrue(host.pending_button.isHidden())

    def test_later_keeps_queue_and_new_batch_resets_it(self):
        host = self.host
        QTimer.singleShot(0, lambda: host.findChildren(PendingGroups)[-1].reject())
        host.pending_button.click()
        self.assertIsNone(host.worker)
        self.assertEqual(tuple(host.pending_groups), self.names[1:])
        host.start.click()
        self.assertFalse(host.pending_groups)
        self.assertTrue(host.pending_button.isHidden())
        host.finished()

    def test_stop_manual_retry_does_not_prompt_for_remaining_chats(self):
        host = self.host
        host.launch_groups(self.names[1:], review_targets=self.names)
        worker = host.worker

        def stop():
            dialog = host.findChildren(QMessageBox)[-1]
            next(b for b in dialog.buttons() if b.text() == "停止补导").click()

        QTimer.singleShot(0, stop)
        self.assertFalse(worker.confirm_chat(self.names[1], "open_chat"))
        self.assertTrue(worker.stop.is_set())
        self.assertFalse(worker.confirm_chat(self.names[2], "open_chat"))
        host.on_event("end", "", "已停止")
        host.finished()
        self.assertEqual(tuple(host.pending_groups), self.names[1:])
        self.assertTrue(host.pending_button.isEnabled())
