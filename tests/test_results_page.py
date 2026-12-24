"""Exercise the actual embedded results page with local, synthetic workbooks."""

import json
import os
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from openpyxl import Workbook
from PySide6.QtWidgets import QApplication, QPushButton

from ui import Window, Worker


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
