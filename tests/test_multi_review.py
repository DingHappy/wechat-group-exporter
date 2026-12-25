"""Cross-client review and submission boundaries. All network calls are stubbed."""

import os
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import openpyxl
from PIL import Image
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QRadioButton

import crm
from work_orders import followup as api
from work_orders import followup_batch as fb
from work_orders import multi_review as model
from work_orders.batch_page import BatchPage, Recognition
from work_orders.review_store import Review


class MultiReviewTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.names = ("示例一区", "示例二区")
        self.make("A", self.names[0], "上午9:01", "血压 113/74，心率 72")
        self.make("B", self.names[1], "上午9:02", "血压 118/75，脉搏 70")
        self.network = patch("http.client.HTTPSConnection", side_effect=AssertionError()).start()
        self.addCleanup(patch.stopall)
        self.addCleanup(self.network.assert_not_called)
        self.local = patch("work_orders.photo_review.LocalOCR").start()
        self.groups, self.saved = model.load_groups(self.root, {}, names=self.names)

    def make(self, folder, name, clock, text):
        path = self.root / "群聊导出_1" / folder / "聊天记录.xlsx"
        path.parent.mkdir(parents=True)
        book = openpyxl.Workbook()
        ws = book.active
        ws.append([name + " · 聊天记录"])
        ws.append(["仅当日（2025-04-01）"])
        ws.append(["ID", "时间", "昵称", "类型", "消息内容", "待核对", "原始画面", "聊天图片"])
        ws.append([1, clock, "群友", "文字", text, None, "截图"])
        ws["G4"].hyperlink = "../../other.png"
        book.save(path)
        book.close()
        return path

    def review(self):
        worker = Recognition(dict(enumerate(self.groups)), self.root, False)
        worker.run()
        for i, g in enumerate(self.groups):
            g.bind(worker.results[i])
        w = BatchPage(None, self.root, self.groups, self.saved)
        self.addCleanup(w.close)
        return w

    def add_photos(self, group, *colors):
        album = group.path.parent / "图片" / "聊天图片"
        album.mkdir(parents=True)
        book = openpyxl.load_workbook(group.path)
        photos = []
        for n, color in enumerate(colors, 2):
            path = album / f"微信图片-{n:04d}.jpg"
            if color:
                Image.new("RGB", (92, 60), color).save(path)
                photos.append(path)
            book.active.append(
                [n, "上午9:06", "群友", "图文或其他", "聊天图片", None, "截图", path.name]
            )
        Image.new("RGB", (92, 60), "orange").save(album.parent / "对照截图.png")
        Image.new("RGB", (92, 60), "yellow").save(album / "微信图片-0999.jpg")
        book.save(group.path)
        book.close()
        group.open(group.path, {})
        return photos

    def prepare_batch(self):
        self.prompt = self.enterContext(patch("work_orders.evidence_ui.approve_photos"))
        self.vision = self.enterContext(
            patch("work_orders.wasu_photos.recognize", return_value=("餐食", None))
        )
        self.chat = self.enterContext(
            patch("work_orders.intake.ask", return_value=({"summary": "测试", "orders": []}, {}))
        )
        w = BatchPage(None, self.root, self.groups, self.saved)
        self.addCleanup(w.close)
        self.assertTrue(w.cloud)
        self.assertTrue(
            next(r for r in w.surface.findChildren(QRadioButton) if "DeepSeek" in r.text()).isChecked()
        )
        self.assertIsNone(w.worker)
        self.vision.assert_not_called()
        self.chat.assert_not_called()
        return w

    def process_batch(self, w, action="付费识别"):
        next(b for b in w.surface.findChildren(QPushButton) if b.text().startswith(action)).click()
        self.prompt.assert_not_called()
        self.assertIsNotNone(w.worker)
        self.assertTrue(w.worker.wait(10000))
        self.app.processEvents()
        self.assertEqual(w.phase, 1)
        self.assertFalse([g.error for g in self.groups if g.error])

    def test_open_batch_does_not_start_paid_recognition(self):
        self.add_photos(self.groups[0], "green")
        w = self.prepare_batch()
        with patch.object(w, "recognize") as start:
            w.render()
            QTimer.singleShot(0, lambda: QTest.keyClick(w, Qt.Key_Return))
            QTimer.singleShot(100, w.reject)
            w.exec()
            start.assert_not_called()
        self.chat.assert_not_called()
        self.vision.assert_not_called()

    def test_progress_counts_completed_photos_before_summary_and_local_save(self):
        self.add_photos(self.groups[1], "green", "blue")
        self.prepare_batch()
        worker = Recognition({1: self.groups[1]}, self.root, True)
        stages = []
        worker.progress.connect(lambda *args: stages.append(args))
        worker.run()
        self.assertNotIsInstance(worker.results[1], str)
        self.assertEqual([(pos, n) for pos, n, _ in stages],
                         [(1, 0), (1, 0), (1, 1), (1, 2), (1, 2)])
        self.assertIn("1 / 2", stages[1][2])
        self.assertIn("2 / 2", stages[2][2])
        self.assertIn("提取工单", stages[3][2])
        self.assertIn("保存", stages[4][2])
        self.assertEqual(self.vision.call_count, 2)
        self.chat.assert_called_once()

    def test_paid_one_click_includes_all_linked_originals_by_group(self):
        files = self.add_photos(self.groups[0], "green", "blue", None)
        files += self.add_photos(self.groups[1], "red")
        w = self.prepare_batch()
        self.assertIn("3 张原图", w.message.text())
        self.process_batch(w)
        self.assertEqual(
            [c.args[0] for c in self.vision.call_args_list], [p.read_bytes() for p in files]
        )
        self.assertEqual(self.chat.call_count, 2)
        for g in self.groups:
            self.assertEqual(g.review.data["messages"][1]["photo_engine"], "deepseek")
            self.assertEqual(g.items[0].state, "待确认")

    def test_paid_measurement_text_before_photo_one_preview_and_two_links(self):
        from work_orders.vitals import reading

        photo, = self.add_photos(self.groups[0], "blue")
        w = self.prepare_batch()
        self.vision.return_value = ("血压计", reading(113, 74, heart_rate=72))
        self.process_batch(w)
        g = self.groups[0]
        item, = g.items
        self.assertEqual((item.src, item.photos, item.desc), ((1, 0), (2,), "图文合并"))
        self.assertEqual(g.review.picture(2).read_bytes(), photo.read_bytes())
        self.assertEqual(len(self.groups[1].items), 1)
        w.detail(0)
        for title, n in (("定位文字", 0), ("定位图片", 1)):
            next(b for b in w.surface.findChildren(QPushButton) if b.text() == title).click()
            self.assertEqual(w.source_row, n)
        w.confirm([(0, 0)])
        with patch.object(api, "lookup", side_effect=self.lookup):
            day = fb.lookup(g.review, g.day)
        self.assertEqual(day.vital_times, ("2025-04-01T09:06:00.000+08:00",))
        (entry, photos), = fb.preview_cards(g.review, day)
        self.assertEqual((entry.kind, photos, entry.vital.high), ("测量", (2,), 113))
        self.assertIn("心率 72", entry.note)
        self.assertEqual(entry.vital.heart_rate_bpm, 72)
        self.assertEqual(fb.counts(Review.load(g.review.file)), (0, 1))

    def test_confirmed_thermometer_photo_syncs_without_pressure_or_pulse(self):
        from work_orders.vitals import reading

        g = self.groups[0]
        self.add_photos(g, "green")
        w = self.prepare_batch()
        self.vision.return_value = ("体温计", reading(temperature=36.7))
        self.process_batch(w)
        w.confirm([(0, 1)])
        with patch.object(api, "lookup", side_effect=self.lookup):
            day = fb.lookup(g.review, g.day)
        (entry, photos), = fb.preview_cards(g.review, day)
        self.assertEqual(photos, (2,))
        self.assertIn("体温 36.7", entry.note)
        payload = entry.vital.payload(day.lead, day.owner)
        self.assertEqual(payload["temperature_c"], 36.7)
        self.assertIsNone(payload["heart_rate_bpm"])
        self.assertIsNone(payload["systolic_mmhg"])
        self.assertIsNone(payload["diastolic_mmhg"])

    def test_accessibility_changes_paid_scope_without_a_mouse_click(self):
        (first,) = self.add_photos(self.groups[0], "blue")
        self.add_photos(self.groups[1], "red")
        w = self.prepare_batch()
        w.groupChecks[1].setChecked(False)
        self.assertEqual(w.exports, {0})
        self.assertIn("1 张原图", w.message.text())
        self.process_batch(w)
        self.vision.assert_called_once_with(first.read_bytes())
        self.chat.assert_called_once()
        self.assertIsNone(self.groups[1].review)

    def test_replaced_photo_is_not_sent_and_text_still_runs(self):
        (first,) = self.add_photos(self.groups[0], "blue")
        w = self.prepare_batch()
        Image.new("RGB", (92, 60), "red").save(first)
        self.process_batch(w)
        self.assertEqual(self.chat.call_count, 2)
        self.vision.assert_not_called()
        self.assertEqual(self.groups[0].review.data["messages"][1]["photo_engine"], "changed")

    def test_screenshot_only_warning_and_no_photo_request(self):
        g = self.groups[0]
        self.add_photos(g, None)
        book = openpyxl.load_workbook(g.path)
        book.active["G5"].hyperlink = "图片/000002.png"
        Image.new("RGB", (120, 60), "white").save(g.path.parent / "图片" / "000002.png")
        book.save(g.path)
        book.close()
        g.open(g.path, {})
        w = self.prepare_batch()
        self.assertEqual((g.photos, g.screenshot_only), (0, 1))
        self.assertTrue(any("1 条图文消息仅有截图" in l.text() for l in w.surface.findChildren(QLabel)))
        self.process_batch(w)
        self.vision.assert_not_called()
        w.detail(0)
        self.assertTrue(any("仅有截图" in l.text() for l in w.surface.findChildren(QLabel)))

    def test_unlinked_meal_can_be_attached_in_current_group_only(self):
        g = self.groups[0]
        self.add_photos(g, "green")
        book = openpyxl.load_workbook(g.path)
        book.active["E4"] = "明天请多带一碗米饭"
        book.save(g.path)
        book.close()
        g.open(g.path, {})
        with patch("work_orders.photo_review.recognize", return_value=("餐食", None)):
            w = self.review()
        w.detail(0)
        self.assertFalse(g.items[0].photos)
        self.assertTrue(any("尚未关联工单" in l.text() for l in w.surface.findChildren(QLabel)))
        w.confirm([(0, 0)])
        with patch("work_orders.evidence_ui.select_photo_ids", return_value=[2]):
            next(b for b in w.surface.findChildren(QPushButton) if b.text() == "选择图片").click()
        self.assertEqual(g.items[0].photos, (2,))
        self.assertEqual(g.items[0].state, "待确认")
        self.assertEqual(Review.load(g.review.file).order(1)["photo_ids"], [2])
        w.detail(1)
        self.assertFalse(any("选择图片" == b.text() for b in w.surface.findChildren(QPushButton)))

    def test_local_choice_survives_redraw_and_keeps_photos_offline(self):
        (first,) = self.add_photos(self.groups[0], "blue")
        w = self.prepare_batch()
        next(r for r in w.surface.findChildren(QRadioButton) if "本地识别" in r.text()).click()
        w.choose_group(1)
        self.assertFalse(w.cloud)
        self.assertTrue(
            next(r for r in w.surface.findChildren(QRadioButton) if "本地识别" in r.text()).isChecked()
        )
        with patch("work_orders.photo_review.recognize", return_value=("餐食", None)) as local:
            self.process_batch(w, "本地识别")
        self.assertEqual(local.call_args.args[0], first.read_bytes())
        self.chat.assert_not_called()
        self.vision.assert_not_called()

    def test_isolated_local_drafts_and_resume(self):
        with patch("work_orders.intake.ask", side_effect=AssertionError()) as cloud:
            w = self.review()
        cloud.assert_not_called()
        self.assertEqual(w.phase, 1)
        self.assertEqual(self.groups[0].items[0].vals, ("113", "74", "72"))
        self.assertEqual(self.groups[1].items[0].vals, ("118", "75", "70"))
        self.assertEqual(self.groups[0].shots, {})
        w.confirm(w.available(1))
        self.assertEqual(w.items("已确认"), [(1, 0)])
        self.make("C", self.names[1], "上午9:02", "另一条无关的更新")
        groups, _ = model.load_groups(self.root, {}, resume=model.last_reviews(self.root))
        restored = {g.name: g for g in groups}
        self.assertEqual(restored[self.names[1]].items[0].state, "已确认")
        self.assertEqual(restored[self.names[0]].items[0].state, "待确认")
        self.assertEqual(len(list(self.root.glob("工单预览_*"))), 2)
        w.confirm([(1, 0)])
        self.assertFalse(w.items("已确认"))

    def test_deferred_duplicate_and_missing_never_borrow_history(self):
        for event in ("deferred", "empty", "duplicate", "error", "saved"):
            groups, _ = model.load_groups(self.root, {}, {self.names[0]: (event, None, "原因")})
            self.assertFalse(groups[0].rows)
        folder = self.root / "群聊导出_1"
        partial, _ = model.load_groups(self.root, {}, {self.names[0]: ("partial", folder, "")})
        self.assertTrue(partial[0].rows)
        self.assertTrue(partial[0].warning)

    def test_failure_does_not_abort_sibling_or_take_its_text(self):
        self.groups[0].path.write_bytes(b"changed")
        worker = Recognition(dict(enumerate(self.groups)), self.root, False)
        worker.run()
        self.assertIsInstance(worker.results[0], str)
        self.assertEqual(worker.results[1].data["customer_name"], self.names[1])

    def test_scope_and_exception_filter(self):
        w = self.review()
        w.scope = {1}
        self.assertEqual(w.visible_ids(), [1])
        w.scope.add(0)
        self.groups[0].error = "原图无法读取"
        self.assertFalse(w.available(0))
        w.filter("异常")
        self.assertEqual(w.visible_ids(), [0])
        w.search("二区")
        self.assertFalse(w.visible_ids())

    def lookup(self, group, date, *, vital_times):
        return api.Day(group, date, 10 + self.names.index(group), 9, "测试", (), vital_times)

    def test_combined_preview_changes_per_customer_and_keeps_health_inserts(self):
        g = self.groups[0]
        menu = "4月1日\n西红柿炒蛋\n炒青菜\n主食：米饭一份\n辅食：红薯"
        g.open(self.make("C", g.name, "上午9:01", menu), {})
        w = self.review()
        g.review.save_vital(None, 1, dict(systolic_mmhg=116, diastolic_mmhg=71,
                                          heart_rate_bpm=76, temperature_c=None,
                                          measured_at=None, lead_id=None))
        g.bind(g.review)
        w.confirm([(0, 0), (0, 1), (1, 0)])
        with patch.object(api, "lookup", side_effect=self.lookup), patch.object(fb, "submit") as submit:
            w.preview()
            self.assertTrue(w.commit.isEnabled(), w.message.text())
            self.assertIn("新建跟进 2 条", w.message.text())
            self.assertIn("血压表 2 条", w.message.text())
            order, vital = w.cards[0]
            self.assertIn("116/71", order.body.text())
            self.assertNotIn("118/75", order.body.text())
            vital.target.setCurrentIndex(vital.target.findData(0))
            self.assertNotIn("116/71", order.body.text())
            self.assertIn("新建跟进 3 条", w.message.text())
            vital.check.click()
            self.assertIn("血压表 1 条", w.message.text())
            submit.assert_not_called()

    def test_photo_backfill_and_different_customer_create_share_one_confirmation(self):
        g = self.groups[0]
        self.add_photos(g, "green")
        book = openpyxl.load_workbook(g.path)
        book.active["E4"] = "4月1日\n西红柿炒蛋\n炒青菜\n主食：米饭一份\n辅食：红薯"
        book.save(g.path)
        book.close()
        g.open(g.path, {})
        with patch("work_orders.photo_review.recognize", return_value=("餐食", None)):
            w = self.review()
        w.confirm([(0, 0), (1, 0)])
        first = self.lookup(g.name, g.day, vital_times=())
        entry, = fb.entries(g.review, first)
        self.assertEqual(entry.photos, (2,))
        old = api.Record(55, first.owner, first.name, 2, entry.note, (), entry.menu_key)

        def lookup(group, date, *, vital_times):
            if group == first.group:
                return replace(first, records=(old,))
            return self.lookup(group, date, vital_times=vital_times)

        with patch.object(api, "lookup", side_effect=lookup), patch.object(fb, "submit") as submit:
            w.preview()
            self.assertTrue(w.commit.isEnabled(), w.message.text())
            self.assertIn("原跟进补传 1 张", w.message.text())
            self.assertIn("新建跟进 1 条", w.message.text())
            self.assertIn("血压表 1 条", w.message.text())
            self.assertEqual(w.commit.text(), "确认提交（2 项）")
            w.cards[1][0].check.click()
            self.assertEqual(w.commit.text(), "确认补传（1 张）")
            w.cards[1][0].check.click()
            w.cards[0][0].images[0][1].click()
            self.assertFalse(w.commit.isEnabled())
            w.cards[0][0].images[0][1].click()
            self.assertTrue(w.commit.isEnabled())
            submit.assert_not_called()
            submit.side_effect = [Mock(summary=lambda: "已补传"), crm.CrmError("失败")]
            w.commit.click()
            w.submit()
        self.assertEqual(submit.call_count, 2)
        update, create = [call.args[2][0] for call in submit.call_args_list]
        self.assertEqual((update.target, update.addition, update.photos), (old, "", (2,)))
        self.assertIsNone(create.target)
        self.assertEqual(create.entry.vital.high, 118)
        self.assertEqual(w.items("已提交"), [(0, 0)])
        self.assertEqual(w.items("已确认"), [(1, 0)])

    def test_preview_only_and_per_customer_receipts(self):
        w = self.review()
        w.confirm([(0, 0), (1, 0)])
        with patch.object(api, "lookup", side_effect=self.lookup), patch.object(fb, "submit") as submit:
            w.preview()
            self.assertEqual(w.phase, 2)
            submit.assert_not_called()
            self.assertTrue(w.commit.isEnabled())
            self.assertEqual(len(w.send_plan), 2)
            submit.side_effect = [Mock(summary=lambda: "测试回执"), crm.CrmError("上传失败")]
            w.submit()
        self.assertEqual(w.phase, 3)
        self.assertEqual(w.items("已提交"), [(0, 0)])
        self.assertEqual(w.items("已确认"), [(1, 0)])
        self.assertEqual(submit.call_count, 2)
        for idx, call in enumerate(submit.call_args_list):
            review, day, choices, _ = call.args
            self.assertEqual(day.group, self.names[idx])
            self.assertEqual(day.group, review.data["customer_name"])
            self.assertEqual(choices[0].entry.vital.high, [113, 118][idx])
        g = self.groups[0]
        g.bind(Review.load(g.review.file))
        self.assertEqual(g.items[0].state, "已提交")

    def test_selection_filter_and_unconfirmed_excluded(self):
        w = self.review()
        w.confirm([(1, 0)])
        with patch.object(api, "lookup", side_effect=self.lookup) as lookup:
            w.search("一区")
            w.preview()
            lookup.assert_not_called()
            w.search("")
            w.preview()
            self.assertEqual(lookup.call_count, 1)
            self.assertEqual(lookup.call_args.args[0], self.names[1])
            w.cards[1][0].check.setChecked(False)
            self.assertFalse(w.commit.isEnabled())
            w.submit()
            self.assertEqual(w.phase, 2)

    def test_ambiguous_date_and_customer_fail_closed(self):
        w = self.review()
        w.confirm([(0, 0), (1, 0)])
        self.groups[0].day = ""
        self.groups[1].lead = "777"
        with patch.object(api, "lookup", side_effect=self.lookup) as lookup:
            w.preview()
            self.assertEqual(lookup.call_count, 1)
            self.assertFalse(w.commit.isEnabled())
            self.assertEqual(set(w.issues), {0, 1})
