"""Calendar-day selection with synthetic Android frames, no device or service."""

import io
import json
import os
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from batch import Job, run_job
from capture import CHAT_TOP, CHAT_WIDTH, HEIGHT
from day_filter import DayFilter, divider_kind, dividers, message_day
from phone import Phone

DAY = date(2026, 1, 1)


def frame():
    return Image.new("RGB", (1156, 2510), "#ededed")


def mark(image, y, *, older=False):
    half = 90 if older else 44
    top = CHAT_TOP + y
    image.paste("#a5a5a5", (578 - half, top, 578 + half, top + 28))


def read_label(strip, gray=False):
    if not gray:
        return "", 0
    width = (strip[:, :, 0] < 221).any(axis=0).sum()
    return ("昨天 17:35" if width == 180 else "08:16"), 0.99


def sample():
    image = frame()
    mark(image, 100, older=True)
    image.paste("red", (150, CHAT_TOP + 200, 600, CHAT_TOP + 340))
    mark(image, 400)
    image.paste("blue", (150, CHAT_TOP + 500, 600, CHAT_TOP + 640))
    mark(image, 750)
    image.paste("green", (150, CHAT_TOP + 860, 600, CHAT_TOP + 1000))
    image.paste("blue", (150, CHAT_TOP + 1130, 600, CHAT_TOP + 1270))
    return image


class DividerTests(unittest.TestCase):
    def test_message_days_within_one_chat(self):
        self.assertEqual(message_day("今天 下午3：05"), message_day("08:16"))
        self.assertEqual(message_day("昨天 上午8:00"), message_day("昨日 17:00"))
        self.assertNotEqual(message_day("昨天 08:16"), message_day("08:16"))
        self.assertEqual(message_day("星期一"), message_day("周一 09:00"))
        self.assertEqual(message_day("4-1 18:30"), message_day("4月1日 上午9:10"))
        self.assertNotEqual(message_day("4-1 18:30"), message_day("4-11 8:30"))
        self.assertEqual(message_day("未显示时间", "2026-04-01"), "2026-04-01")
        self.assertIsNone(message_day("未显示时间"))
        self.assertIsNone(message_day("上午9:99"))

    def test_only_bare_times_are_current(self):
        for text in ("08:16", "8：17", "上午10:02", "下午 3:05", "00:00", " ２３ : ５９ "):
            self.assertEqual(divider_kind(text), "current", text)
        for text in ("昨天 17:35", "星期四 09:12", "周三", "昨天晚上 10:11",
                     "12月31日 18:00", "2025年12月31日 周三 12:32", "2025-12-31"):
            self.assertEqual(divider_kind(text), "older", text)
        for text in ("", "明天 08:16", "08:16到", "24:01", "08:60", "15:7", "12:34:56"):
            self.assertIsNone(divider_kind(text), text)

    def test_no_status_bar_bubble_date_prefix_or_uncertain_match(self):
        image = frame()
        mark(image, -230)
        mark(image, HEIGHT + 50)
        image.paste("#a5a5a5", (180, 500, 268, 528))
        image.paste("white", (410, 600, 710, 670))
        image.paste("#a5a5a5", (534, 624, 622, 651))
        mark(image, 500, older=True)
        mark(image, 760)
        reader = Mock()
        reader.scan.side_effect = [("17:35", 0.99), ("08:16", 0.4)]
        self.assertFalse(list(dividers(image, reader)))
        self.assertEqual(reader.scan.call_count, 2)

    def test_phone_date_not_computer_date(self):
        phone = Phone("dummy", Mock(), threading.Event())
        with patch.object(phone, "_shell", return_value=DAY.isoformat()) as shell:
            self.assertEqual(phone.local_date(), DAY)
            shell.assert_called_once_with("date +%Y-%m-%d")
        with patch.object(phone, "_shell", return_value=""):
            with self.assertRaisesRegex(RuntimeError, "手机日期"):
                phone.local_date()


class DayExportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.phone = Mock()
        self.phone.local_date.return_value = DAY
        self.stop = threading.Event()
        self.events = []
        self.reader = self.enterContext(patch("report.Recognizer")).return_value
        self.reader.scan.side_effect = read_label
        self.upload = self.enterContext(patch("deepseek_vision.transcribe", side_effect=AssertionError))
        self.slide = self.enterContext(patch("capture.slide", side_effect=AssertionError))
        self.latest = self.enterContext(patch("capture.latest", return_value=sample()))
        self.approve = Mock(return_value="")

    def export(self, *, single=False, writer=None, groups=("测试群",)):
        job = Job(groups, self.root, limit=1, current_only=single, today_only=True, deepseek=True)
        run_job(job, self.phone, self.stop, lambda *e: self.events.append(e), writer,
                approve_group=self.approve, approve_image=self.approve)
        self.upload.assert_not_called()
        return [e[0] for e in self.events]

    def test_mixed_screen_masks_old_pixels_before_preview_and_local_export(self):
        previews = []

        def approve(preview):
            previews.extend(pic.read() for pic in preview.images)
            return ""

        self.approve.side_effect = approve
        self.assertIn("saved", self.export(), self.events)
        self.slide.assert_not_called()
        self.assertTrue(previews)
        self.assertTrue(list(self.root.rglob("*.xlsx")))
        md = next(self.root.rglob("聊天记录.md")).read_text(encoding="utf-8-sig")
        self.assertIn(DAY.isoformat(), md)
        self.assertNotIn("昨天", md)
        for images in (previews, [p.read_bytes() for p in self.root.rglob("*.png")]):
            colors = set()
            for data in images:
                with Image.open(io.BytesIO(data)) as im:
                    colors.update(color for count, color in im.getcolors())
            self.assertNotIn((255, 0, 0), colors)
            self.assertIn((0, 0, 255), colors)
            self.assertIn((0, 128, 0), colors)

    def test_newest_unlabelled_screen_inherits_earlier_marker_across_overlap(self):
        older = sample()
        newer = frame()
        newer.paste(older.crop((0, CHAT_TOP + 820, CHAT_WIDTH, CHAT_TOP + HEIGHT)), (0, CHAT_TOP))
        newer.paste("orange", (150, CHAT_TOP + 1600, 600, CHAT_TOP + 1750))
        self.latest.return_value = newer
        self.slide.side_effect = [older]
        colors = set()

        def approve(preview):
            for pic in preview.images:
                with Image.open(io.BytesIO(pic.read())) as image:
                    colors.update(color for _, color in image.getcolors())
            return ""

        self.approve.side_effect = approve
        writer = Mock(return_value={"rows": 5})
        with patch("capture.offset", return_value=820):
            self.assertIn("saved", self.export(writer=writer), self.events)
        self.slide.assert_called_once()
        self.assertEqual(self.approve.call_args.args[0].screens, 2)
        self.assertTrue({(0, 0, 255), (0, 128, 0), (255, 165, 0)} <= colors)
        self.assertNotIn((255, 0, 0), colors)
        self.assertEqual([s for path, s in writer.call_args.args[2]], [0, 820])
        self.assertFalse(any(self.root.rglob(".pages-*")))

    def test_no_timestamp_single_or_previous_day_only_batch_skip(self):
        self.phone.current_group.return_value = ("测试群", frame())
        self.assertIn("no_today", self.export(single=True))
        older = frame()
        mark(older, 100, older=True)
        self.latest.return_value = older
        self.assertIn("empty", self.export())
        self.slide.assert_not_called()
        self.approve.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    def test_single_preview_is_clipped_without_paging(self):
        self.phone.current_group.return_value = ("测试群", sample())
        self.assertIn("cancelled", self.export(single=True))
        png = self.approve.call_args.args[0]
        with Image.open(io.BytesIO(png)) as im:
            self.assertTrue((np.asarray(im)[:397] == 237).all())
            self.assertEqual(im.getpixel((200, 540)), (0, 0, 255))
        self.latest.assert_not_called()
        self.slide.assert_not_called()

    def test_no_state_carried_between_groups(self):
        older = frame()
        mark(older, 500, older=True)
        self.latest.side_effect = [sample(), older]
        result = self.export(groups=("甲", "乙"))
        self.assertEqual(result.count("saved"), 1)
        self.assertEqual(result.count("empty"), 1)
        self.approve.assert_called_once()
        self.assertEqual(len(list(self.root.rglob("*.xlsx"))), 1)

    def update_day(self, current, *, photos=False, cloud=False):
        self.latest.return_value = current
        # Model centered notices as well as the smaller time labels.
        self.reader.scan.side_effect = lambda pixels, gray=False: (
            read_label(pixels, gray) if len(pixels) <= 58 else ("系统通知", .99)
        )
        self.events.clear()
        job = Job(("测试群",), self.root, today_only=True, merge_history=True,
                  download_photos=photos, deepseek=cloud)
        run_job(job, self.phone, self.stop, lambda *e: self.events.append(e),
                approve_group=self.approve)
        self.assertFalse([e for e in self.events if e[0] in ("error", "partial")], self.events)
        return [e[0] for e in self.events]

    def test_existing_day_stops_at_verified_tail_before_ocr_or_upload(self):
        from chat_history import exports
        from work_orders.intake import read_transcript

        first = frame()
        mark(first, 60, older=True)
        mark(first, 200)
        first.paste("blue", (180, 620, 700, 770))
        self.assertIn("saved", self.update_day(first))
        old = exports(self.root)[0][0][1]
        before = old.read_bytes()
        current = first.copy()
        current.paste("#ededed", (0, CHAT_TOP, CHAT_WIDTH, CHAT_TOP + 120))
        with patch("report._read", side_effect=AssertionError):
            self.assertIn("duplicate", self.update_day(current, cloud=True))
        self.approve.assert_not_called()
        self.upload.assert_not_called()
        self.assertEqual(len(exports(self.root)[0]), 1)
        # Another identical reply under the same time is a new occurrence.
        current.paste("blue", (180, 870, 700, 1020))
        self.assertIn("saved", self.update_day(current))
        recent = exports(self.root)[0][0][1]
        self.assertEqual(len(read_transcript(recent)[1]), 2)
        self.assertEqual(old.read_bytes(), before)
        self.assertIn("duplicate", self.update_day(current))
        self.slide.assert_not_called()

    def test_verified_tail_spans_two_screens_and_only_new_content_is_previewed(self):
        from chat_history import exports

        old = frame()
        mark(old, 50, older=True)
        mark(old, 180)
        old.paste("green", (180, CHAT_TOP + 300, 600, CHAT_TOP + 620))
        old.paste("blue", (180, CHAT_TOP + 800, 600, CHAT_TOP + 1150))
        self.assertIn("saved", self.update_day(old))
        older = old.copy()
        older.paste("#ededed", (0, CHAT_TOP, CHAT_WIDTH, CHAT_TOP + 110))
        current = frame()
        current.paste(older.crop((0, CHAT_TOP + 450, CHAT_WIDTH, CHAT_TOP + HEIGHT)), (0, CHAT_TOP))
        current.paste("orange", (180, CHAT_TOP + 1600, 600, CHAT_TOP + 1780))
        self.slide.side_effect = [older]
        colors = set()

        def inspect(preview):
            for pic in preview.images:
                with Image.open(io.BytesIO(pic.read())) as im:
                    colors.update(c for _, c in im.getcolors())
            return ""

        self.approve.side_effect = inspect
        with patch("capture.offset", return_value=450):
            self.assertIn("saved", self.update_day(current, cloud=True))
        self.slide.assert_called_once()
        self.approve.assert_called_once()
        self.assertIn((255, 165, 0), colors)
        self.assertFalse({(0, 128, 0), (0, 0, 255)} & colors)
        self.assertEqual(exports(self.root)[0][0][3], 3)
        self.upload.assert_not_called()

    def test_same_clock_but_changed_bubble_continues_scanning(self):
        first = frame()
        mark(first, 60, older=True)
        mark(first, 200)
        first.paste("blue", (180, 620, 700, 770))
        self.assertIn("saved", self.update_day(first))
        current = first.copy()
        current.paste("#ededed", (0, CHAT_TOP, CHAT_WIDTH, CHAT_TOP + 120))
        current.paste("red", (180, 620, 700, 770))
        older = frame()
        mark(older, 70, older=True)
        self.slide.side_effect = [older]
        with patch("capture.offset", return_value=550):
            self.assertIn("duplicate", self.update_day(current))
        self.slide.assert_called_once()

    def test_existing_day_with_missing_original_retries_and_then_skips(self):
        from chat_history import exports
        from test_chat_photos import photo_bytes, scene
        from work_orders.intake import read_transcript

        original, box = scene(start=720)
        mark(original, 80, older=True)
        mark(original, 220)
        self.assertIn("saved", self.update_day(original))
        current = original.copy()
        current.paste("#ededed", (0, CHAT_TOP, CHAT_WIDTH, CHAT_TOP + 140))
        # Slight resampling changes the digest but not the photo or message.
        x, y = box[:2]
        current.putpixel((x + 4, y + 4), tuple(c + 1 for c in current.getpixel((x + 4, y + 4))))
        with patch("chat_photos.download", return_value=(photo_bytes(current.crop(box)), "jpg")) as fetch:
            self.assertIn("saved", self.update_day(current, photos=True))
            self.assertIn("duplicate", self.update_day(current, photos=True))
            fetch.assert_called_once()
        self.slide.assert_not_called()
        recent = exports(self.root)[0][0][1]
        row, = read_transcript(recent)[1]
        self.assertTrue(row.get("photo"))

    def test_half_width_photo_backfills_even_with_no_new_messages(self):
        from test_chat_photos import resized_scene
        self.check_photo_backfill(*resized_scene(579, 488))

    def test_tall_photo_backfills_even_with_no_new_messages(self):
        from test_chat_photos import resized_scene
        self.check_photo_backfill(*resized_scene(450, 1320))

    def test_large_display_backfills_even_with_no_new_messages(self):
        from test_chat_photos import pale_scene
        self.check_photo_backfill(*pale_scene(large_display=True))

    def check_photo_backfill(self, image, box):
        from chat_history import exports
        from test_chat_photos import photo_bytes
        from work_orders.intake import read_transcript

        self.phone.screen_size = (1080, 1920)
        mark(image, 80, older=True)
        mark(image, 220)
        with patch("chat_photos.photo_box", return_value=None):
            self.assertIn("saved", self.update_day(image, photos=True))
        before = exports(self.root)[0][0][1]
        image.paste("#ededed", (0, CHAT_TOP, CHAT_WIDTH, CHAT_TOP + 140))
        data = photo_bytes(image.crop(box))
        with patch("chat_photos.download", return_value=(data, "jpg")) as fetch:
            self.assertIn("saved", self.update_day(image, photos=True))
            self.assertIn("duplicate", self.update_day(image, photos=True))
            fetch.assert_called_once()
        after = exports(self.root)[0][0][1]
        self.assertNotEqual(before, after)
        self.assertFalse(read_transcript(before)[1][0].get("photo"))
        row, = read_transcript(after)[1]
        self.assertEqual((after.parent / "图片" / "聊天图片" / row["photo"]).read_bytes(), data)

    def test_pale_photos_in_previous_screenshots_are_recovered_once(self):
        from chat_history import exports
        from test_chat_photos import pale_scene, photo_bytes
        from work_orders.intake import read_transcript

        self.phone.screen_size = (1080, 1920)
        first, box = pale_scene()
        second, _ = pale_scene(narrow=True)
        first.paste(second.crop((0, 720, CHAT_WIDTH, 1390)), (0, 1440))
        mark(first, 80, older=True)
        mark(first, 220)
        with patch("chat_photos.photo_box", return_value=None):
            self.assertIn("saved", self.update_day(first, photos=True))
        old = exports(self.root)[0][0][1]
        current = first.copy()
        current.paste("#ededed", (0, CHAT_TOP, CHAT_WIDTH, CHAT_TOP + 140))
        data = [photo_bytes(image.crop(box)) for image in (first, second)]
        with patch("chat_photos.download", side_effect=[(raw, "jpg") for raw in data]) as fetch:
            self.assertIn("saved", self.update_day(current, photos=True))
            self.assertEqual(fetch.call_count, 2)
            self.assertIn("duplicate", self.update_day(current, photos=True))
            self.assertEqual(fetch.call_count, 2)
        recent = exports(self.root)[0][0][1]
        self.assertNotEqual(recent, old)
        self.assertFalse(any(row.get("photo") for row in read_transcript(old)[1]))
        rows = read_transcript(recent)[1]
        self.assertEqual([(recent.parent / "图片" / "聊天图片" / row["photo"]).read_bytes()
                          for row in rows], data)

    def test_backfill_only_taps_the_missing_photo_among_verified_messages(self):
        from chat_history import exports
        from test_chat_photos import pale_scene, photo_bytes
        from work_orders.intake import read_transcript

        self.phone.screen_size = (1080, 1920)
        image, box = pale_scene(large_display=True)
        second, _ = pale_scene(narrow=True)
        image.paste(second.crop((0, 720, CHAT_WIDTH, 1390)), (0, 1440))
        mark(image, 80, older=True)
        mark(image, 220)
        missing = photo_bytes(image.crop(box))
        existing = photo_bytes(second.crop(box))
        with patch("chat_photos.download", side_effect=[None, (existing, "jpg")]):
            self.assertIn("saved", self.update_day(image, photos=True))
        old = exports(self.root)[0][0][1]
        image.paste("#ededed", (0, CHAT_TOP, CHAT_WIDTH, CHAT_TOP + 140))
        with patch("chat_photos.download", return_value=(missing, "jpg")) as fetch:
            self.assertIn("saved", self.update_day(image, photos=True))
            fetch.assert_called_once()
            self.assertEqual(fetch.call_args.args[1], box)
            self.assertIn("duplicate", self.update_day(image, photos=True))
            fetch.assert_called_once()
        recent = exports(self.root)[0][0][1]
        self.assertNotEqual(recent, old)
        self.assertFalse(read_transcript(old)[1][0].get("photo"))
        rows = read_transcript(recent)[1]
        self.assertEqual([(recent.parent / "图片" / "聊天图片" / row["photo"]).read_bytes()
                          for row in rows], [missing, existing])

    def test_midnight_during_capture_fails_closed(self):
        self.phone.local_date.side_effect = [DAY, date(2026, 1, 2)]
        self.assertIn("error", self.export())
        self.approve.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    def test_failure_does_not_leave_raw_pages(self):
        with patch.object(DayFilter, "restrict", side_effect=OSError("disk")) as restrict:
            self.assertIn("error", self.export())
        self.assertFalse(restrict.call_args.args[0][0][0].parent.exists())
        self.assertFalse(list(self.root.rglob("*.png")))
        self.approve.assert_not_called()


class WindowTests(unittest.TestCase):
    def test_scope_is_exclusive_and_persisted_for_both_actions(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from ui import Window

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            settings.write_text(json.dumps({"destination": tmp, "limit": 5}))
            w = Window(settings)
            self.assertTrue(w.limited.isChecked())
            w.editor.setPlainText("测试群")
            w.add.click()
            w.today.click()
            self.assertFalse(w.limit.isEnabled())
            self.assertIn("当日", w.engine_tip.text())
            with patch.object(w, "launch") as launch:
                w.start_batch()
                w.save_current()
            jobs = [call.args[0] for call in launch.call_args_list]
            self.assertEqual([j.current_only for j in jobs], [False, True])
            self.assertTrue(all(j.today_only for j in jobs))
            w.close()
            w = Window(settings)
            self.assertTrue(w.today.isChecked())
            self.assertFalse(w.limit.isEnabled())
            w.limited.click()
            self.assertTrue(w.limit.isEnabled())
            self.assertEqual(w.limit.value(), 5)
            w.all_pages.click()
            self.assertFalse(w.today.isChecked())
            w.close()
            app.processEvents()
