"""Synthetic photos and readings only. No external requests or private exports."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from openpyxl import Workbook
from PIL import Image
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton

from work_orders import intake, photo_review
from work_orders.meter_ocr import _agree, read_display
from work_orders.panel import OrderDialog
from work_orders.review_store import CONFIRMED, PENDING, Review, history
from work_orders.vitals import draft, from_message, reading, validate_reading


class MeasurementTests(unittest.TestCase):
    def test_lcd_requires_agreement_across_distinct_views(self):
        full = (128, 76, 82)
        self.assertIsNone(_agree([full]))
        self.assertIsNone(_agree([full, full, (128, 75, 82)]))
        self.assertEqual(_agree([full, (128, 76, 81)]), reading(128, 76))
        self.assertEqual(_agree([full, (128, 76, None)]), reading(128, 76))
        self.assertEqual(_agree([full, full]), reading(128, 76, heart_rate=82))

    def test_single_rotation_is_not_enough(self):
        values = iter([(128, 76, 82)] + [None] * 24)
        with patch("work_orders.meter_ocr.Recognizer"), patch(
                "work_orders.meter_ocr._read_frame", side_effect=values):
            self.assertEqual(read_display(Image.new("L", (50, 20))), ("血压计", None))

    def test_windows_keeps_native_fallback_for_other_photos(self):
        from unittest.mock import Mock

        with patch.object(photo_review, "sys", platform="win32"), patch(
                "work_orders.meter_ocr.read_display", return_value=None):
            reader = Mock()
            reader.lines.return_value = [("体温 36.5℃", 10, 20, 110, 40)]
            data = Path(__file__).with_name("meter_display.png").read_bytes()
            self.assertEqual(photo_review.recognize(data, "", reader),
                             ("体温计", reading(temperature=36.5)))

    def test_measurements_are_independent(self):
        self.assertEqual(from_message("血压 123/72，体温 36.5℃，脉搏 83"), [reading(123, 72, 36.5, 83)])
        self.assertEqual(from_message("高压130，低压80；复测血压125/77"),
                         [reading(130, 80), reading(125, 77)])
        self.assertEqual(from_message("体温：37.1度。耳温36.9"),
                         [reading(temperature=37.1), reading(temperature=36.9)])
        for unrelated in ("2026/12/22", "低压 77", "血压 98", "室温36.5度", "体温 98.6°F",
                          "例如：今天", "体温36.57", "目标血压120/80", "他体温36.5吗？"):
            self.assertEqual(from_message(unrelated), [])

    def test_heart_rate_labels_and_repeated_measurements(self):
        for text in ("心率 75次/分", "脉搏：７５", "心跳75", "脉率为75次", "HR 75 bpm", "PUL /min 75"):
            self.assertEqual(from_message(text), [reading(heart_rate=75)], text)
        self.assertEqual(from_message("心率75，血压120/80，复测血压121/81，心率73"),
                         [reading(120, 80, heart_rate=75), reading(121, 81, heart_rate=73)])
        self.assertEqual(from_message("上午血压120/80，下午脉搏75"),
                         [reading(120, 80), reading(heart_rate=75)])
        for text in ("目标心率75", "75次", "脉搏70-80", "心率75.3", "HR 08:15", "脉搏75吗",
                     "心率000", "心率120/80", "心率百分比75%", "心率1234", "心率：80～98"):
            self.assertEqual(from_message(text), [], text)
        validate_reading(reading(heart_rate=75))
        for rate in (False, 0, 1.1, -7, 1200, "75"):
            with self.assertRaises(ValueError):
                validate_reading(reading(heart_rate=rate))

    def test_pair_only_unambiguous_complete_readings_on_one_day(self):
        value = reading(120, 80, heart_rate=75)
        photo, text = draft(1, value, "图片"), draft(2, value, "文字")
        rows = [dict(id=1, time="上午9:01", photo_sha256="a"*64),
                dict(id=2, time="下午1:12", text="血压120/80 脉搏75")]
        merge = photo_review.merge_vital_evidence
        merged = merge(rows, [photo, text])
        self.assertEqual(merged, [dict(photo, text_source_id=2)])
        self.assertEqual(merge(rows, merged), merged)
        self.assertEqual(merge(rows, [photo, dict(text, temperature_c=36.5)])[0]["temperature_c"], 36.5)
        for pair in ([text, text], [photo, photo], [photo, text, dict(photo)],
                     [photo, dict(text, heart_rate_bpm=76)], [photo, dict(text, diastolic_mmhg=79)],
                     [photo, dict(text, systolic_mmhg=121)], [photo, dict(text, origin="手动")],
                     [dict(photo, heart_rate_bpm=None), dict(text, heart_rate_bpm=None)],
                     [dict(photo, temperature_c=36.4), dict(text, temperature_c=36.5)],
                     [photo, dict(text, preview_status=CONFIRMED)],
                     [photo, dict(text, lead_id=3)], [photo, dict(text, edited_at="edited")]):
            self.assertEqual(merge(rows, pair), pair)
        for changes in (dict(time="昨天 13:12"), dict(time=""), dict(text="复测血压120/80 脉搏75")):
            self.assertEqual(merge([rows[0], rows[1] | changes], [photo, text]), [photo, text])
        dated = [dict(rows[0], export_day="2026-01-02"), dict(rows[1], export_day="2026-01-03")]
        self.assertEqual(merge(dated, [photo, text]), [photo, text])

    def test_invalid_measurements(self):
        for fields in (reading(), reading(88), reading(None, 70), reading(60, 98),
                       reading(True, False), reading(temperature=37.92),
                       reading(temperature=float("nan")), dict(reading(120, 80), lead_id=-4),
                       dict(reading(120, 80), measured_at="12:50")):
            with self.assertRaises(ValueError):
                validate_reading(fields)

    def test_device_requires_agreement_on_pressure_and_pulse(self):
        def display(low, pulse=87):
            return [("mmHg", 5, 10, 45, 30), ("12/22", 90, 10, 165, 30),
                    ("122", 20, 60, 92, 120), (str(low), 140, 65, 200, 125),
                    (str(pulse), 290, 75, 348, 132)]
        scan = photo_review._screen_reading
        self.assertEqual(scan([display(67), display(87), display(67)], "", {}),
                         ("血压计", reading(122, 67, heart_rate=87)))
        for frames in ([display(67), display(67, 89)],
                       [display(67), display(67, 89), display(68)],
                       [display(67)[:-1]]*3):
            self.assertEqual(scan(frames, "", {}), ("血压计", reading(122, 67)))
        self.assertEqual(scan([[("心率 78 bpm", 0, 0, 80, 20)]]*3, "", {}),
                         ("心率计", reading(heart_rate=78)))
        self.assertEqual(scan([[("69", 0, 0, 80, 20)]]*3, "测量", {}), ("待核对", None))
        self.assertEqual(scan([display(67), display(87)], "", {}), ("血压计", None))
        self.assertEqual(scan([display(67)[1:]]*3, "", {}), ("待核对", None))
        self.assertEqual(scan([[("体温 36.7°C", 0, 0, 180, 50)]]*3, "", {}),
                         ("体温计", reading(temperature=36.7)))
        self.assertIsNone(scan([[("室温 36.7°C", 0, 0, 180, 50)]]*3, "", {})[1])


class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.root / "fixture"
        album = self.folder / "图片" / "聊天图片"
        album.mkdir(parents=True)
        self.meal = album / "微信图片-0001.jpg"
        Image.new("RGB", (90, 70), "green").save(self.meal)
        self.device = album / "微信图片-0002.jpg"
        Image.new("RGB", (90, 70), "blue").save(self.device)
        self.excel = self.folder / "聊天记录.xlsx"
        book = Workbook()
        sheet = book.active
        sheet["A1"] = "测试群 · 聊天记录"
        sheet["E3"] = "消息内容"
        sheet["H3"] = "聊天图片"
        for i, (text, photo) in enumerate([
            ("2月1日\n香菇炒青菜\n主食：粥\n辅食：玉米", None), ("好的", None),
            ("查看图片", self.meal.name), ("查看图片", self.device.name),
            ("体温36.6℃", None),
        ], 1):
            sheet.append([i, "08:00", "测试昵称", "图文或其他" if photo else "文字", text, "", "", photo])
        book.save(self.excel)
        book.close()
        self.api = self.enterContext(patch("work_orders.intake._request", side_effect=AssertionError))
        self.scan = self.enterContext(patch("work_orders.photo_review.recognize",
                                            side_effect=[("餐食", None), ("血压计", reading(123, 69))]))

    def analyze(self):
        group, rows = intake.load_chat(self.excel, include_photos=True)
        return photo_review.analyze(intake.local_preview(group, rows), self.folder)

    def test_only_menu_links_meals_before_and_after_but_never_another_day(self):
        group, (menu, other, meal, device, _) = intake.load_chat(self.excel, include_photos=True)
        self.scan.side_effect = [("餐食", None)] * 4 + [("待核对", None), ("血压计", None)]
        rows = [dict(meal, time="昨天 晚上7:00"), dict(meal, time="上午6:30"),
                *([other] * 30), menu, *([other] * 35),
                dict(meal, time="下午5:00", sender="晚班"), dict(meal, time=""),
                dict(meal, time="20:30"), device]
        rows = [dict(m, id=i) for i, m in enumerate(rows, 1)]
        data = photo_review.analyze(intake.local_preview(group, rows), self.folder)
        self.assertEqual(data["orders"][0]["photo_ids"], [2, 69])

    def test_multiple_dates_use_chat_day_not_date_written_in_menu(self):
        group, (menu, _, meal, _, _) = intake.load_chat(self.excel, include_photos=True)
        rows = [dict(menu, time="昨天 07:00"), dict(meal, time="昨日 10:30"),
                dict(menu, time="上午7:00"), dict(meal, time="今天下午3:00"),
                dict(menu, time="2月3日 星期二 08:00"), dict(meal, time="02月03号 12:00")]
        rows = [dict(m, id=i) for i, m in enumerate(rows, 1)]
        self.scan.side_effect = [("餐食", None)] * 3
        data = photo_review.analyze(intake.local_preview(group, rows), self.folder)
        self.assertEqual([o["photo_ids"] for o in data["orders"]], [[2], [4], [6]])

    def test_two_menus_only_attach_unambiguous_nearby_meals(self):
        group, (menu, other, meal, _, _) = intake.load_chat(self.excel, include_photos=True)
        rows = [menu, meal, dict(meal, sender="其他人"), *([other] * 5),
                dict(meal, time="11:45"), dict(menu, time="17:00"), dict(meal, time="17:00")]
        rows = [dict(m, id=i) for i, m in enumerate(rows, 1)]
        self.scan.side_effect = [("餐食", None)] * 4
        data = photo_review.analyze(intake.local_preview(group, rows), self.folder)
        self.assertEqual([o["photo_ids"] for o in data["orders"]], [[2], [11]])
        # An omitted menu in a model response does not make the remaining one unique.
        data["orders"].pop()
        photo_review.complete(data, [])
        self.assertEqual(data["orders"][0]["photo_ids"], [2])
        with patch.object(intake, "load_chat", return_value=(group, rows)):
            selected = photo_review.menu_context(self.excel, menu, [menu])
        self.assertEqual(len(selected), 2)

    def test_single_day_shortcut_includes_distant_meal_without_visible_clock(self):
        from openpyxl import load_workbook

        book = load_workbook(self.excel)
        sheet = book.active
        sheet["A2"] = "仅当日（2026-02-02）"
        sheet["B4"] = "未显示时间"
        sheet.insert_rows(6, 12)
        for i in range(6, 18):
            sheet.cell(i, 1, i)
            sheet.cell(i, 5, "无关内容")
        sheet["C18"] = "另一位"
        book.save(self.excel)
        book.close()
        group, rows = intake.load_chat(self.excel, include_photos=True)
        selected = photo_review.menu_context(self.excel, rows[0], intake.normalize(rows[:1]))
        preview = intake.local_preview(group, selected)
        data = photo_review.only_menu(photo_review.analyze(preview, self.folder))
        self.assertEqual(data["orders"][0]["photo_ids"], [2])
        self.assertEqual(data["messages"][1]["photo"], self.meal.name)
        self.assertEqual(len(data["messages"]), 2)

    def test_photo_copy_and_independent_lifecycle(self):
        data = self.analyze()
        self.assertEqual([v["source_id"] for v in data["vital_signs"]], [4, 5])
        self.assertEqual(data["orders"][0]["photo_ids"], [3])
        self.assertNotIn("微信图片", str(intake._model_input(data["messages"])))
        saved = Review.create(self.root, data, photo_source=self.folder)
        self.assertEqual(saved.picture(3).read_bytes(), self.meal.read_bytes())
        self.meal.unlink()
        saved.confirm(1)
        saved.attach(1, [])
        self.assertEqual(saved.order(1)["preview_status"], PENDING)
        saved.confirm_vital(0)
        saved.delete(1)
        item = Review.load(saved.file)
        self.assertTrue(item.picture(3).is_file())
        self.assertEqual(item.data["vital_signs"][0]["preview_status"], CONFIRMED)
        item.save_vital(0, 4, reading(125, 71))
        self.assertEqual(item.data["vital_signs"][0]["preview_status"], PENDING)
        item.delete_vital(1)
        self.assertEqual(len(Review.load(item.file).data["vital_signs"]), 1)
        self.assertEqual(history(self.root, with_vitals=True)[0][0][-2:], (1, 1))
        self.api.assert_not_called()

    def test_local_pair_retains_photo_text_and_summary_after_reopen(self):
        group, rows = intake.load_chat(self.excel, include_photos=True)
        rows[4].update(time="下午3:45", sender="另一个群友", text="血压123/69 脉搏72")
        self.scan.side_effect = [("餐食", None), ("血压计", reading(123, 69, heart_rate=72))]
        result = photo_review.analyze(intake.local_preview(group, rows), self.folder)
        saved = Review.create(self.root, result, photo_source=self.folder)
        reopened = Review.load(saved.file)
        item, = reopened.data["vital_signs"]
        self.assertEqual((item["source_id"], item["text_source_id"]), (4, 5))
        self.assertEqual(reopened.picture(4).read_bytes(), self.device.read_bytes())
        self.assertEqual(reopened.data["summary"].count("123/69"), 1)
        panel = OrderDialog(None, self.root)
        self.addCleanup(panel.deleteLater)
        panel.show()
        panel.vitals_tab.click()
        for title, mid in (("定位文字", 5), ("定位图片", 4)):
            b = next(b for b in panel.vital_list.findChildren(QPushButton) if b.text() == title)
            b.click()
            self.assertIn(f"消息 {mid:02d}", panel.info.text())
        panel.close()
        for invalid in (True, 0, 4, 8):
            with self.assertRaises(ValueError):
                Review.create(self.root, dict(result, vital_signs=[dict(item, text_source_id=invalid)]),
                              photo_source=self.folder)

    def test_edit_legacy_measurement_with_pulse_and_reopen(self):
        data = self.analyze()
        for v in data["vital_signs"]:
            v.pop("heart_rate_bpm")
        saved = Review.create(self.root, data, photo_source=self.folder)
        saved.confirm_vital(0)
        panel = OrderDialog(None, self.root)
        self.addCleanup(panel.deleteLater)
        panel.show()
        panel.vitals_tab.click()
        self.assertIsNone(panel.review.data["vital_signs"][0]["heart_rate_bpm"])

        def enter_pulse():
            modal = QApplication.activeModalWidget()
            field = next(w for w in modal.findChildren(QLineEdit) if "心率" in w.accessibleName())
            field.setText("78")
            next(b for b in modal.findChildren(QPushButton) if b.text() == "保存到本机").click()

        QTimer.singleShot(0, enter_pulse)
        next(b for b in panel.vital_list.findChildren(QPushButton) if b.text() == "编辑").click()
        self.assertTrue(any("78 次/分" in w.text() for w in panel.vital_list.findChildren(QLabel)))
        loaded = Review.load(saved.file)
        v = loaded.data["vital_signs"][0]
        self.assertEqual(v["preview_status"], PENDING)
        self.assertEqual(v["heart_rate_bpm"], 78)
        self.assertEqual(v["source_id"], 4)
        self.assertEqual(v["systolic_mmhg"], 123)
        self.assertIsNone(v["temperature_c"])
        loaded.save_vital(None, 5, reading(heart_rate=72))
        self.assertEqual(Review.load(saved.file).data["vital_signs"][-1]["heart_rate_bpm"], 72)
        panel.close()

    def test_reject_changed_or_unsafe_photo(self):
        data = self.analyze()
        self.meal.write_bytes(self.device.read_bytes())
        with self.assertRaises(OSError):
            Review.create(self.root, data, photo_source=self.folder)
        self.assertFalse(list(self.root.glob("工单预览_*")))
        self.assertIsNone(photo_review.photo_path(self.folder, "../" + self.meal.name))
        if os.name == "posix":
            self.meal.unlink()
            self.meal.symlink_to(self.device)
            self.assertIsNone(photo_review.photo_path(self.folder, self.meal.name))

    def test_missing_photo_skipped_and_other_sender_meal_links_to_only_menu(self):
        self.device.unlink()
        group, rows = intake.load_chat(self.excel, include_photos=True)
        rows[2]["sender"] = "另一位"
        result = photo_review.analyze(intake.local_preview(group, rows), self.folder)
        self.assertEqual(result["orders"][0]["photo_ids"], [3])
        self.assertEqual(result["messages"][3]["photo_kind"], "无法读取")
        self.assertEqual(len(result["vital_signs"]), 1)

    def test_ui_reopen_and_confirm(self):
        dialog = OrderDialog(None, self.root, self.folder)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        dialog.local.click()
        timeout = time.monotonic() + 6
        while dialog.worker and time.monotonic() < timeout:
            self.app.processEvents()
            time.sleep(.01)
        self.assertTrue(dialog.review, dialog.info.text())
        self.assertEqual(dialog.review.order(1)["photo_ids"], [3])
        self.assertIn("体温、血压与心率", dialog.vitals_tab.text())
        dialog.vitals_tab.click()
        self.assertTrue(dialog.vital_list.isVisible())
        confirm = next(b for b in dialog.vital_list.findChildren(QPushButton) if b.text() == "确认")
        confirm.click()
        loaded = Review.load(dialog.review.file)
        self.assertEqual(loaded.data["vital_signs"][0]["preview_status"], CONFIRMED)
        self.assertEqual(loaded.data["vital_signs"][1]["temperature_c"], 36.6)
        self.assertIsNone(loaded.data["vital_signs"][0]["measured_at"])
        self.assertIsNone(loaded.data["vital_signs"][0]["lead_id"])
        self.api.assert_not_called()
        dialog.close()

    def test_menu_shortcut_preserves_changes_without_unrelated_messages(self):
        _, source = intake.load_chat(self.excel, include_photos=True)
        rows = [source[0], dict(source[1], text="明天多带一碗米饭"), source[2], source[3],
                dict(source[1], text="明天少放一点盐"), source[1], source[4]]
        rows = [dict(m, id=i) for i, m in enumerate(rows, 1)]
        with patch.object(intake, "load_chat", return_value=("测试群", rows)):
            selected = photo_review.menu_context(self.excel, rows[0], [rows[0]])
        values = intake.local_preview("测试群", selected)
        data = photo_review.only_menu(photo_review.analyze(values, self.folder))
        order, = data["orders"]
        self.assertEqual(order["context_ids"], [2, 4, 5])
        self.assertEqual(order["photo_ids"], [3])
        self.assertFalse(data["vital_signs"])
        self.assertEqual(len(data["messages"]), 5)
        saved = Review.create(self.root, data, photo_source=self.folder)
        self.assertEqual([m["text"] for m in saved.progress(1)],
                         ["明天多带一碗米饭", "明天少放一点盐", "好的"])

    def test_menu_shortcut_does_not_include_device_picture(self):
        _, original = intake.read_transcript(self.excel)
        rows = photo_review.menu_context(self.excel, original[0], intake.normalize([original[0]]))
        values = intake.local_preview("测试群", rows)
        data = photo_review.only_menu(photo_review.analyze(values, self.folder))
        self.assertEqual(data["orders"][0]["photo_ids"], [2])
        self.assertEqual(len(data["messages"]), 2)
        self.assertFalse(data["vital_signs"])
