"""Exercise the actual embedded results page with local, synthetic workbooks."""

import json
import os
import tempfile
from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from openpyxl import Workbook
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from ui import Window, Worker
from work_orders import intake
from work_orders.batch_page import Recognition


class ResultsTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.names = ("春和苑", "松林里")
        self.settings = self.root / "settings.json"
        self.settings.write_text(
            json.dumps(
                {
                    "groups": [[name, True] for name in self.names],
                    "destination": str(self.root),
                    "unknown_preference": 79,
                }
            )
        )
        self.network = self.enterContext(patch("http.client.HTTPSConnection"))
        self.submit = self.enterContext(patch("work_orders.followup_batch.submit"))
        self.enterContext(patch.object(Worker, "start"))
        self.host = Window(self.settings)
        self.host.show()
        self.addCleanup(self.host.close)

    def tearDown(self):
        self.submit.assert_not_called()
        self.network.assert_not_called()

    def failed_batch(self, events=("error", "error")):
        host = self.host
        host.start.click()
        for name, event in zip(host.worker.job.groups, events, strict=True):
            host.on_event(event, name, "请解锁手机，打开微信并切换到消息列表。")
        host.on_event("end", "", "任务结束")
        with patch("ui.result_notice"):
            host.finished()
        self.app.processEvents()
        return host.results_page

    def test_retry_locked_groups_in_one_job_without_manual_queue(self):
        page = self.failed_batch()
        self.assertFalse(self.host.pending_groups)
        self.assertEqual(tuple(page.retry_checks), self.names)
        self.assertEqual(page.retry_button.text(), "批量补导（2）")
        self.assertIn("2 个群待补导", page.message.text())
        page.retry_all.click()
        self.assertFalse(page.retry_button.isEnabled())
        self.assertFalse(any(c.isChecked() for c in page.retry_checks.values()))
        page.retry_all.click()
        check = page.retry_checks[self.names[0]]
        QTest.mouseClick(check.parentWidget(), Qt.LeftButton)
        self.assertEqual(page.retry_button.text(), "批量补导（1）")
        page.compare_tab.click()
        self.assertIsNone(page.retry_button)
        page.overview_tab.click()
        self.assertFalse(page.retry_checks[self.names[0]].isChecked())
        page.retry_checks[self.names[0]].click()
        page.retry_button.click()
        self.assertEqual(self.host.worker.job.groups, self.names)
        self.assertEqual(self.host.worker.job.review_targets, self.names)
        self.assertTrue(self.host.worker.job.download_photos)
        self.assertIsNone(self.host.results_page)
        self.host.on_event("empty", self.names[0], "无消息")
        self.host.on_event("deferred", self.names[1], "请手动打开")
        self.host.finished()
        self.assertIsNone(self.host.results_page.retry_button)
        self.assertEqual(tuple(self.host.pending_groups), self.names[1:])

    def test_batch_retry_preserves_other_outcomes_and_selection(self):
        host = self.host
        for n in ("已完成", "已部分保存", "无新增", "无消息", "中途停止"):
            host.insert(n)
        events = ("deferred", "error", "saved", "partial", "duplicate", "empty", "stopped")
        page = self.failed_batch(events)
        self.assertEqual(tuple(page.retry_checks), (*self.names, "中途停止"))
        original = host.batch_outcomes.copy()
        names = host.selected()
        page.retry_checks[self.names[0]].click()
        page.retry_button.click()
        self.assertEqual(host.worker.job.groups, (self.names[1], "中途停止"))
        self.assertEqual(host.worker.job.review_targets, names)
        self.assertEqual(host.selected(), names)
        for name in set(names) - set(host.worker.job.groups):
            self.assertEqual(host.batch_outcomes[name], original[name])
        host.finished()

    def test_single_retry_still_only_opens_one_group(self):
        page = self.failed_batch()
        singles = [b for b in page.surface.findChildren(QPushButton) if b.text() == "单独补导"]
        self.assertEqual(len(singles), 2)
        singles[1].click()
        self.assertEqual(self.host.worker.job.groups, self.names[1:])
        self.host.finished()

    def test_retry_rechecks_identity_and_current_status(self):
        page = self.failed_batch()
        self.host.online_ids[self.names[0]] = 123
        self.host.batch_outcomes[self.names[1]] = ("saved", self.root, "已保存")
        page.retry_button.click()
        self.assertIsNone(self.host.worker)
        self.assertIs(self.host.results_page, page)

    def test_update_restores_existing_groups_only_and_never_runs_automatically(self):
        host = self.host
        host.restore_pending((*self.names, "已移除的群"))
        self.assertIsNone(host.results_page)
        host.restore_pending((*self.names, self.names[0]))
        self.assertIsNone(host.worker)
        self.assertEqual(host.review_targets, self.names)
        self.assertEqual(host.results_page.retry_button.text(), "批量补导（2）")
        host.results_page.retry_checks[self.names[0]].click()
        host.results_page.retry_button.click()
        self.assertEqual(host.worker.job.groups, self.names[1:])
        self.assertEqual(host.worker.job.review_targets, self.names)
        host.finished()

    def export(self, second="saved"):
        self.host.start.click()
        folder = self.root / "群聊导出_1"
        self.host.on_event("folder", "", str(folder))
        for group, event in zip(self.names, ("saved", second)):
            path = folder / group / "聊天记录.xlsx"
            path.parent.mkdir(parents=True)
            book = Workbook()
            ws = book.active
            ws.append([group + " · 聊天记录"])
            ws.append(["仅当日（2025-04-01）"])
            ws["E3"] = "消息内容"
            ws.append([1, "上午9:30", "群友", "文字", "血压 115/73，心率75"])
            ws.append([2, "上午9:35", "群友", "文字", "体温36.5℃"])
            book.save(path)
            book.close()
            self.host.on_event(event, group, "模拟导出")
        self.host.finished()
        self.app.processEvents()
        page = self.host.results_page
        self.assertIs(page.window(), self.host)
        self.assertTrue(page.isVisible() and page.grid)
        self.assertTrue(self.host.nav_results.isChecked())
        self.assertIsNone(page.worker)
        return page

    def recognize(self, page):
        page.engine_choice.setCurrentIndex(1)
        self.assertFalse(page.cloud)
        page.identify.click()
        self.assertFalse(self.host.nav.isEnabled())
        self.assertTrue(page.worker.wait(15000))
        self.app.processEvents()
        self.assertIsNone(page.worker)
        self.assertTrue(self.host.nav.isEnabled())

    def test_recognition_banner_tracks_selected_groups_and_failure(self):
        page = self.export()
        page.groups[0].rows[0]["photo"] = "1.jpg"
        page.groups[0].rows[1]["photo"] = "2.jpg"
        with patch.object(Recognition, "start"):
            page.identify.click()
        self.app.processEvents()
        banner = page.waiting
        self.assertTrue(banner.isVisible())
        self.assertFalse(page.recognition_actions.isVisible())
        self.assertEqual(banner.bar.maximum(), 4)
        self.assertEqual(banner.bar.value(), 0)
        self.assertGreaterEqual(banner.bar.height(), 12)
        self.assertTrue(banner.bar.animation.isActive())
        self.assertEqual(page.queue_labels[0].text(), "识别中")
        self.assertEqual(page.queue_labels[1].text(), "排队中")
        page.worker.progress.emit(1, 1, "正在识别图片  2 / 2")
        self.assertEqual(banner.bar.value(), 1)
        self.assertIn("2 / 2", banner.stage.text())
        page.worker.progress.emit(1, 2, "正在整理工单和测量摘要…")
        self.assertEqual(banner.bar.value(), 2)
        page.worker.group_finished.emit(1, False)
        page.worker.progress.emit(2, 0, "正在读取聊天记录…")
        self.assertEqual(page.queue_labels[0].text(), "识别失败")
        self.assertEqual(page.queue_labels[1].text(), "识别中")
        self.assertEqual(banner.name.toolTip(), self.names[1])
        self.assertEqual(banner.bar.value(), 3)
        page.recognized()
        self.assertFalse(banner.isVisible())
        self.assertTrue(self.host.nav.isEnabled())

    def test_text_only_detail_waits_for_current_group_then_stops(self):
        page = self.export()
        page.compare_tab.click()
        page.engine_choice.setCurrentIndex(1)
        started, release = Event(), Event()
        original = intake.local_preview

        def pause(*args):
            started.set()
            release.wait(5)
            return original(*args)

        with patch.object(intake, "local_preview", side_effect=pause):
            page.identify.click()
            try:
                self.assertTrue(started.wait(4))
                self.app.processEvents()
                self.assertTrue(page.waiting.isVisible())
                self.assertIn("摘要", page.waiting.stage.text())
                self.assertEqual(page.waiting.bar.maximum(), 2)
                self.assertEqual(page.waiting.bar.value(), 0)
                page.waiting.stop.click()
                self.assertTrue(page.worker.isInterruptionRequested())
                self.assertFalse(page.waiting.stop.isEnabled())
            finally:
                release.set()
                self.assertTrue(page.worker.wait(10000))
        self.app.processEvents()
        self.assertIsNone(page.worker)
        self.assertIsNotNone(page.groups[0].review)
        self.assertIsNone(page.groups[1].review)
        self.assertTrue(self.host.nav.isEnabled())
        self.assertFalse(page.grid)

    def test_confirm_from_both_views_and_restore(self):
        page = self.export()
        self.assertEqual(page.exports, {0, 1})
        self.recognize(page)
        self.assertEqual(len(page.item_checks), 4)
        self.assertFalse(page.preview_button.isEnabled())
        page.group_buttons[0].click()
        self.assertEqual(page.items("已确认"), [(0, 0), (0, 1)])
        link = next(
            b
            for b in page.surface.findChildren(QPushButton)
            if b.text() == "对照原话" and self.names[0] in b.accessibleName()
        )
        link.click()
        self.assertFalse(page.grid)
        self.assertEqual((page.focused, page.source), (0, 0))
        self.assertTrue(page.item_checks[0, 0].isChecked())
        page.item_checks[0, 0].click()
        page.overview_tab.click()
        self.assertEqual(page.items("已确认"), [(0, 1)])
        page.review_all.click()
        self.assertEqual(len(page.items("已确认")), 4)
        page.group_buttons[1].click()
        self.assertTrue(page.preview_button.isEnabled())
        self.host.nav_history.click()
        self.assertFalse(self.host.batch_scope.isChecked())
        self.host.history_search.setText(self.names[0])
        self.assertEqual(self.host.history_names, [self.names[0]])
        self.host.batch_action.click()
        self.assertEqual(len(self.host.results_page.groups), 1)
        self.host.nav_results.click()
        restored = self.host.results_page
        self.assertEqual(restored.items("已确认"), [(0, 0), (0, 1)])
        self.assertFalse(restored.exports)
        self.assertIsNone(restored.identify)
        restored.review_all.click()
        restored.review_all.click()
        self.assertFalse(restored.items("已确认"))
        self.host.close()
        self.assertEqual(
            json.loads(self.settings.read_text())["unknown_preference"], 79
        )

    def test_duplicate_does_not_reuse_old_chat(self):
        page = self.export("duplicate")
        self.assertIsNone(page.retry_button)
        self.assertEqual(page.exports, {0})
        self.assertEqual(page.groups[1].state, "无新增")
        self.assertFalse(page.groups[1].rows)
        self.recognize(page)
        self.assertEqual(set(page.group_buttons), {0})
        self.assertFalse(page.groups[1].review)

    def test_filtered_review_cannot_confirm_hidden_group(self):
        page = self.export()
        self.recognize(page)
        page.compare_tab.click()
        page.search(self.names[1])
        page.review_all.click()
        self.assertEqual(page.items("已确认"), [(1, 0), (1, 1)])
        page.overview_tab.click()
        page.open_item(0, 1)
        self.assertEqual(page.focused, 0)
        self.assertEqual(page.query, "")
        page.groups[0].partial = "部分保存"
        page.render()
        self.assertNotIn(0, page.group_buttons)
        page.review_all.click()
        self.assertFalse(page.items("已确认"))
