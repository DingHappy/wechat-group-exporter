"""No real UI, user media, model, account or network is needed."""

import io
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from openpyxl import load_workbook
from PIL import Image, ImageDraw

from batch import Job, run_job
from capture import add_page, collect
from chat_photos import (
    GALLERY, STICKER_VIEWER, PhotoCollector, _album, _new_file, _sample, _save_point, download,
)
from phone import CHAT, SIZE, Phone
from report import Message, _cloud_rows, write_report
from work_orders.intake import load_chat, read_transcript


def scene(side="left", start=520, seed=7):
    frame = Image.new("RGB", SIZE, "#ededed")
    x, top = (182, start + 58) if side == "left" else (554, start)
    avatar = 34 if side == "left" else 1007
    frame.paste("blue", (avatar, start, avatar + 115, start + 115))
    rng = np.random.default_rng(seed)
    tile = Image.fromarray(rng.integers(0, 250, size=(105, 105, 3), dtype=np.uint8))
    frame.paste(tile.resize((420, 420)), (x, top))
    return frame, (x, top, x + 420, top + 420)


def photo_bytes(thumb):
    stream = io.BytesIO()
    thumb.save(stream, format="JPEG", quality=93)
    return stream.getvalue()


def resized_scene(width=579, height=488, *, right=False, rounded=True, start=720):
    """A WeChat thumbnail after normalising the phone screen."""
    frame, _ = scene("right" if right else "left", start=start)
    frame.paste("#ededed", (158, start, 996, start + 500))
    x, y = (974 - width, start) if right else (182, start + 68)
    size = (width, height)
    noise = np.random.default_rng(45).integers(0, 240, (92, 120, 3), dtype=np.uint8)
    tile = Image.fromarray(noise).resize(size)
    mask = Image.new("L", size)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, width - 1, height - 1), radius=15 if rounded else 0,
                                          fill=255)
    frame.paste(tile, (x, y), mask)
    return frame, (x, y, x + width, y + height)


def pale_scene(*, narrow=False, right=False, outline=True, rounded=True, large_display=False):
    """A synthetic instrument whose housing can blend into the chat background."""
    frame = Image.new("RGB", SIZE, "#ededed")
    start = 720
    x, y = (540, start) if right else (182, start + 68)
    avatar = 1007 if right else 34
    frame.paste("blue", (avatar, start, avatar + 115, start + 115))
    box = (x, y, x + 434, y + 602)
    draw = ImageDraw.Draw(frame)
    draw.rounded_rectangle((x, y, x + 433, y + 601), radius=15 if rounded else 0,
                           fill="#f2f2f2" if large_display else "#f6f6f6",
                           outline="#cecece" if outline else None, width=2)
    if large_display:
        # The grey LCD covers 57% of the thumbnail. The rest is only five
        # levels brighter than the chat, so only the outer outline is reliable.
        display = np.random.default_rng(20).integers(150, 175, (430, 346), dtype=np.uint8)
        frame.paste(Image.fromarray(display), (x + 44, y + 86))
        draw.text((x + 97, y + 146), "120\n 80", fill="black", font_size=91)
        return frame, box
    # Large patches have almost the same shade as the chat background.
    half = 68 if narrow else 174
    for dx in range(-half, half):
        shade = int(231 + 12 * np.cos(dx / 4.5))
        draw.line((x + 217 + dx, y + 40, x + 217 + dx, y + 562), fill=(shade,) * 3)
    draw.rounded_rectangle((x + 162, y + 70, x + 272, y + 201), radius=25,
                           fill="#a8bfc1", outline="#414448", width=13)
    draw.text((x + 183, y + 111), "123", fill="black", font_size=35)
    return frame, box


class ChatPhotoTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        self.phone = Mock()
        self.stop = threading.Event()
        self.phone.stop = self.stop
        self.phone._activity = CHAT
        self.notify = Mock()
        self.frame, self.box = scene()
        self.thumb = self.frame.crop(self.box)
        self.data = photo_bytes(self.thumb)
        self.phone.frame.return_value = self.frame
        self.phone.current_group.return_value = ("测试群", self.frame)
        self.photos = PhotoCollector(self.phone, self.root, self.notify)
        self.ocr = self.enterContext(patch("report.Recognizer"))
        self.ocr.return_value.scan.return_value = ("测试昵称", .99)

    def test_default_never_opens_media(self):
        with patch("chat_photos.download") as fetch:
            report = run_job(Job((), self.root, current_only=True), self.phone, self.stop, self.notify)
            fetch.assert_not_called()
        self.assertNotIn("photos", report)
        self.assertFalse(list(self.root.rglob("*.jpg")))

    def test_real_file_links_and_history_without_model_paths(self):
        with patch("chat_photos.download", return_value=(self.data, "jpg")) as fetch:
            job = Job((), self.root, current_only=True, download_photos=True)
            report = run_job(job, self.phone, self.stop, self.notify)
            fetch.assert_called_once()
        self.assertEqual(report["photos"], 1)
        path = Path(report["xlsx"])
        photo = next(path.parent.glob("图片/聊天图片/*.jpg"))
        self.assertEqual(photo.read_bytes(), self.data)
        book = load_workbook(path)
        self.addCleanup(book.close)
        self.assertIn(".png", book.active["G4"].hyperlink.target)
        self.assertIn(photo.name, book.active["H4"].hyperlink.target)
        self.assertIn(photo.name, Path(report["md"]).read_text(encoding="utf-8-sig"))
        self.assertEqual(read_transcript(path)[1][0]["photo"], photo.name)
        self.assertNotIn("photo", load_chat(path)[1][0])

    def test_right_photo_and_overlapping_screens(self):
        pages = []
        with patch("chat_photos.download", return_value=(self.data, "jpg")) as fetch:
            for shift in (0, 430):
                frame, _ = scene("right", 490 + shift)
                add_page(frame, shift, self.root, pages)
                self.photos.visit(frame, shift)
            fetch.assert_called_once()
        report = write_report(self.root / "out", "测试群", pages, "", self.notify, photos=self.photos)
        self.assertEqual((report["rows"], report["photos"]), (1, 1))

    def test_skip_small_square_sticker_on_rescaled_device_but_keep_rounded_photo(self):
        # The physical 324px square is stretched vertically in the reference frame.
        self.phone.screen_size = (1080, 1920)
        x, y, r, b = self.box
        self.frame.paste("#ededed", (x, y, r, b))
        self.frame.paste(self.thumb.resize((347, 425)), (x, y))
        self.frame.paste("#ededed", (x + 340, y + 424, x + 347, y + 425))
        with patch("chat_photos.download", return_value=None) as fetch:
            self.photos.visit(self.frame)
            pages = []
            add_page(self.frame, 0, self.root, pages)
            self.assertFalse(self.photos.publish(pages, self.root))
            fetch.assert_not_called()
            self.phone.frame.assert_not_called()
            for left in (x, x + 343):
                for top in (y, y + 421):
                    self.frame.paste("#ededed", (left, top, left + 4, top + 4))
            self.photos.visit(self.frame)
            fetch.assert_called_once()

    def test_tall_photo_on_short_phone_is_saved_before_first_swipe(self):
        frame, box = scene(start=1350)
        x, y = box[:2]
        frame.paste(self.thumb.resize((434, 701)), (x, y))
        frame.info.update(rescaled=True, composer_top=2141)
        self.phone.screen_size = (1080, 1920)
        self.phone.local_date.return_value = date(2026, 1, 1)
        older = Image.new("RGB", SIZE, "#ededed")
        calls = []

        def save(phone, region, thumbnail, notify):
            calls.append("save")
            self.assertEqual(thumbnail.size, (434, 701))
            return photo_bytes(thumbnail), "jpg"

        def swipe(*args, **kwargs):
            calls.append("swipe")
            return older

        with (patch("capture.latest", return_value=frame),
              patch("capture.slide", side_effect=swipe),
              patch("capture.offset", return_value=1000),
              patch("day_filter.dividers", side_effect=[[], [(60, 88, "older"), (240, 268, "current")]]),
              patch("chat_photos.download", side_effect=save)):
            run_job(Job(("示例群",), self.root, today_only=True, download_photos=True),
                    self.phone, self.stop, self.notify)
        self.assertEqual(calls, ["save", "swipe"])
        self.phone.frame.assert_not_called()
        path = next(self.root.rglob("聊天记录.xlsx"))
        photo = next(self.root.rglob("*.jpg"))
        self.assertEqual(read_transcript(path)[1][-1]["photo"], photo.name)
        self.assertIn(photo.name, path.with_suffix(".md").read_text(encoding="utf-8-sig"))

    def test_return_from_sticker_viewer_requires_same_chat_and_thumbnail(self):
        self.phone._focus.return_value = STICKER_VIEWER
        with patch("chat_photos._wait_for", side_effect=[False, True]):
            self.assertIsNone(download(self.phone, self.box, self.thumb, self.notify))
        self.phone._input.assert_called_with(STICKER_VIEWER, "keyevent", "4")
        self.notify.assert_called_once()
        self.phone.frame.side_effect = [self.frame, scene(seed=11)[0]]
        with patch("chat_photos._wait_for", side_effect=[False, True]):
            with self.assertRaisesRegex(RuntimeError, "未能核对原聊天位置"):
                download(self.phone, self.box, self.thumb, self.notify)

    def test_no_back_for_unexpected_activity(self):
        self.phone._focus.return_value = "other.activity"
        self.phone.frame.side_effect = [self.frame, RuntimeError("页面发生变化")]
        with patch("chat_photos._wait_for", return_value=False):
            with self.assertRaises(RuntimeError):
                download(self.phone, self.box, self.thumb)
        self.phone._input.assert_called_once()
        self.assertEqual(self.phone._input.call_args.args[1], "tap")

    def test_content_masked_by_day_filter_is_never_opened(self):
        window = Mock()
        window.observe.return_value = True
        window.crop.return_value = None
        with patch("chat_photos.download") as fetch, patch("capture.latest", return_value=self.frame):
            collect(self.phone, "测试群", 0, self.root, [], self.stop, self.notify,
                    day_filter=window, photos=self.photos)
            fetch.assert_not_called()

    def test_unconfirmed_photo_before_first_clock_not_published_or_counted(self):
        from day_filter import DayFilter

        window = DayFilter(Mock())
        pages = []
        current, box = scene(start=1400, seed=89)
        current.paste(self.frame.crop((0, 520, 1124, 1000)), (0, 520))
        with (patch("capture.latest", return_value=current),
              patch("day_filter.dividers", return_value=[(900, 928, "current")]),
              patch("chat_photos.download", return_value=(self.data, "jpg")) as fetch):
            collect(self.phone, "示例群", 1, self.root, pages, self.stop, self.notify,
                    day_filter=window, photos=self.photos)
        self.assertEqual(fetch.call_count, 2)
        self.photos.restrict(window.first)
        self.assertEqual(len(list(self.root.glob("*.jpg"))), 1)
        report = write_report(self.root / "out", "示例群", window.restrict(pages), "",
                              self.notify, photos=self.photos)
        self.assertEqual((report["rows"], report["photos"], report["attempts"]), (1, 1, 1))
        self.assertFalse(report["photo_note"])

    def test_no_day_marker_discards_pending_files_and_does_not_revisit(self):
        self.phone.local_date.return_value = date(2026, 1, 1)
        with (patch("capture.latest", return_value=self.frame),
              patch("capture.slide", return_value=Image.new("RGB", SIZE, "#ededed")),
              patch("capture.offset", return_value=1000),
              patch("day_filter.dividers", side_effect=[[], [(60, 88, "older")]]),
              patch("chat_photos.download", return_value=(self.data, "jpg")) as fetch):
            run_job(Job(("示例群",), self.root, today_only=True, download_photos=True),
                    self.phone, self.stop, self.notify)
        fetch.assert_called_once()
        self.phone.frame.assert_not_called()
        self.assertTrue(any(e.args[0] == "empty" for e in self.notify.call_args_list))
        self.assertFalse(list(self.root.iterdir()))

    def test_saved_photo_cannot_be_linked_to_changed_thumbnail(self):
        pages = []
        add_page(scene(seed=123)[0], 0, self.root, pages)
        with patch("chat_photos.download", return_value=(self.data, "jpg")):
            self.photos.visit(self.frame)
        self.assertFalse(self.photos.publish(pages, self.root))
        self.assertIn("未匹配", self.photos.summary(0))

    def test_bubbles_stickers_and_partial_images_are_skipped(self):
        with patch("chat_photos.download") as fetch:
            for color in ("white", "#95ec69", "#ededed"):
                image = self.frame.copy()
                image.paste(color, self.box)
                self.photos.visit(image)
            partial, _ = scene(start=263)
            self.photos.visit(partial)
            fetch.assert_not_called()

    def test_complete_rounded_photos_fit_the_chat_not_a_fixed_thumbnail_size(self):
        cases = [(578, 488), (579, 471), (645, 512), (764, 128), (128, 685),
                 (395, 1000), (461, 1370)]
        for index, (w, h) in enumerate(cases):
            with (self.subTest(width=w, height=h),
                  patch("chat_photos.download", return_value=None) as fetch):
                self.phone.screen_size = [(1080, 1920), (720, 1600), (1440, 3200)][index % 3]
                screen, box = resized_scene(w, h, right=bool(index % 2))
                photos = PhotoCollector(self.phone, self.root, self.notify)
                photos.visit(screen)
                fetch.assert_called_once()
                self.assertEqual(fetch.call_args.args[1], box)

    def test_rectangular_cards_and_clipped_photos_are_not_tapped(self):
        self.phone.screen_size = (1080, 1920)
        with patch("chat_photos.download", return_value=None) as fetch:
            for w, h in [(579, 488), (645, 512), (461, 1370), (128, 685)]:
                self.photos.visit(resized_scene(w, h, rounded=False)[0])
            self.photos.visit(resized_scene(840, 488)[0])
            self.photos.visit(resized_scene(461, 1550)[0])
            cut, _ = resized_scene(461, 1370)
            cut.info["composer_top"] = 2100
            self.photos.visit(cut)
            fetch.assert_not_called()

    def test_first_swipe_reveals_cut_photo_without_pushing_it_under_composer(self):
        self.phone.screen_size = (1080, 1920)
        first, _ = resized_scene(440, 1600, start=125)
        first.info["composer_top"] = 2141
        expected = []

        def swipe(phone, stop, step, *args):
            self.assertLess(step, 555)
            shift = round(step * 1.3)
            full, box = resized_scene(440, 1600, start=125 + shift)
            full.info["composer_top"] = 2141
            expected.append(box)
            return full

        with (patch("capture.latest", return_value=first), patch("capture.slide", side_effect=swipe),
              patch("capture.offset", side_effect=lambda *args: expected[0][1] - 193),
              patch("chat_photos.download", return_value=None) as fetch):
            collect(self.phone, "测试群", 2, self.root, [], threading.Event(), self.notify,
                    photos=self.photos)
            fetch.assert_called_once()
            self.assertEqual(fetch.call_args.args[1], expected[0])

    def test_pale_photos_need_a_rounded_outline_and_a_shaded_subject(self):
        self.phone.screen_size = (1080, 1920)
        with patch("chat_photos.download", return_value=None) as fetch:
            for kw in ({"outline": False}, {"rounded": False}):
                self.photos.visit(pale_scene(**kw)[0])
            flat, box = pale_scene()
            x, y, r, b = box
            flat.paste("white", (x + 15, y + 15, r - 15, b - 15))
            for line in range(y + 35, b - 50, 60):
                ImageDraw.Draw(flat).text((x + 30, line), "123456789", fill="black", font_size=32)
            self.photos.visit(flat)
            fetch.assert_not_called()
            frame, box = pale_scene(narrow=True, right=True)
            self.photos.visit(frame)
            fetch.assert_called_once()
            self.assertEqual(fetch.call_args.args[1], box)

    def test_large_grey_display_requires_photo_outline_and_two_way_texture(self):
        self.phone.screen_size = (1080, 1920)
        with patch("chat_photos.download", return_value=None) as fetch:
            for kw in ({"outline": False}, {"rounded": False}):
                self.photos.visit(pale_scene(large_display=True, **kw)[0])
            frame, box = pale_scene(large_display=True)
            x, y, r, _ = box
            # A card with horizontal colour variation but no vertical shading.
            card = frame.copy()
            line = frame.crop((x + 44, y + 86, r - 44, y + 87))
            card.paste(line.resize((line.width, 430)), (x + 44, y + 86))
            self.photos.visit(card)
            fetch.assert_not_called()
            for right in (False, True):
                frame, box = pale_scene(large_display=True, right=right)
                photos = PhotoCollector(self.phone, self.root, self.notify)
                photos.visit(frame)
                photos.visit(frame)
                fetch.assert_called_once()
                self.assertEqual(fetch.call_args.args[1], box)
                fetch.reset_mock()

    def test_changed_thumbnail_does_not_tap(self):
        self.phone.frame.return_value = scene(seed=12)[0]
        self.assertIsNone(download(self.phone, self.box, self.thumb))
        self.phone._input.assert_not_called()

    def test_no_guess_when_save_label_is_ambiguous(self):
        save = ("保 存 图 片", 50, 1980, 190, 2012)
        self.assertIsNone(_save_point([save, save]))
        self.assertIsNone(_save_point([("发送给朋友", *save[1:])]))
        self.assertIsNone(_save_point([("保存图片", 10, 100, 88, 116)]))
        self.assertEqual(_save_point([save]), save[1:])

    def test_only_new_matching_bytes_from_allowed_album(self):
        good = "/sdcard/Pictures/WeiXin/mmexport1234567891234.jpg"
        self.phone._shell.return_value = "\n".join([good, good + ";xyz", good.replace("/Pictures", "/other")])
        self.assertEqual(_album(self.phone), {good})
        self.phone._shell.return_value = str(len(self.data))
        self.phone._device.return_value = self.data
        with patch("chat_photos._album", return_value={good}):
            self.assertEqual(_new_file(self.phone, set(), _sample(self.thumb)), (self.data, "jpg"))
            other, box = scene(seed=12)
            self.assertIsNone(_new_file(self.phone, set(), _sample(other.crop(box))))
            self.phone._device.reset_mock()
            self.assertIsNone(_new_file(self.phone, {good}, _sample(self.thumb)))
            self.phone._device.assert_not_called()

    def _viewer_and_menu(self):
        viewer = Image.new("RGB", SIZE, "black")
        viewer.paste(self.thumb.resize((1156, 1156)), (0, 677))
        menu = viewer.copy()
        menu.paste("white", (0, 1460, 1156, 2400))
        self.phone.lines.return_value = [
            ("发送给朋友", 50, 1600, 170, 1640),
            ("保存图片", 50, 1970, 180, 2014),
            ("取消", 530, 2300, 620, 2350),
        ]
        return viewer, menu

    def test_gallery_waits_for_window_save_then_back(self):
        viewer, menu = self._viewer_and_menu()
        self.phone._screen.side_effect = [viewer, menu, menu]
        self.phone._focus.side_effect = ["", GALLERY, GALLERY, CHAT]
        self.phone._shell.return_value = str(len(self.data))
        self.phone._device.return_value = self.data
        with patch("chat_photos._album",
                   side_effect=[set(), {"/sdcard/Pictures/WeiXin/mmexport1234567891234.jpg"}]):
            result = download(self.phone, self.box, self.thumb)
        self.assertEqual(result, (self.data, "jpg"))
        self.phone._input.assert_any_call(GALLERY, "tap", "115", "1992")
        self.phone._input.assert_called_with(GALLERY, "keyevent", "4")
        self.assertEqual(self.phone.frame.call_count, 2)

    def test_slow_viewer_menu_and_album_retry_without_second_save(self):
        viewer, menu = self._viewer_and_menu()
        loading = Image.new("RGB", SIZE, "black")
        self.phone._screen.side_effect = [loading, viewer, viewer, menu, menu]
        self.phone._focus.side_effect = [GALLERY, GALLERY, CHAT]
        self.phone._shell.return_value = str(len(self.data))
        self.phone._device.return_value = self.data
        new = {"/sdcard/Pictures/WeiXin/mmexport1234567891234.jpg"}
        with patch("chat_photos._album", side_effect=[set(), set(), new]):
            result = download(self.phone, self.box, self.thumb)
        self.assertEqual(result, (self.data, "jpg"))
        actions = [c.args[:2] for c in self.phone._input.call_args_list]
        self.assertEqual(actions.count((GALLERY, "swipe")), 1)
        self.assertEqual(actions.count((GALLERY, "tap")), 1)

    def test_early_menu_that_moves_never_receives_a_save_tap(self):
        viewer, menu = self._viewer_and_menu()
        self.phone._screen.side_effect = [viewer, menu, viewer]
        self.phone._focus.side_effect = [GALLERY, GALLERY, CHAT]
        with patch("chat_photos._album", return_value=set()):
            with self.assertRaisesRegex(RuntimeError, "图片菜单发生变化"):
                download(self.phone, self.box, self.thumb)
        self.assertNotIn((GALLERY, "tap"), [c.args[:2] for c in self.phone._input.call_args_list])
        self.phone._device.assert_not_called()

    def test_album_entry_written_late_is_retried_without_saving_twice(self):
        self.phone._shell.side_effect = ["0", str(len(self.data))]
        self.phone._device.return_value = self.data
        new = {"/sdcard/Pictures/WeiXin/mmexport1234567891234.jpg"}
        with patch("chat_photos._album", return_value=new):
            result = _new_file(self.phone, set(), _sample(self.thumb), self.notify)
        self.assertEqual(result, (self.data, "jpg"))
        self.phone._device.assert_called_once()
        self.notify.assert_not_called()

    def test_failed_download_reports_stage_in_export_and_ui(self):
        self.phone._focus.side_effect = [GALLERY, GALLERY, CHAT]
        self.phone._screen.return_value = Image.new("RGB", SIZE, "black")
        report = run_job(Job((), self.root, current_only=True, download_photos=True),
                         self.phone, self.stop, self.notify)
        self.assertEqual((report["photos"], report["attempts"]), (0, 1))
        reason = "预览大图与聊天缩略图未能核对"
        self.assertIn(reason, report["photo_note"])
        self.assertIn(reason, Path(report["md"]).read_text(encoding="utf-8-sig"))
        self.assertIn(reason, self.notify.call_args.args[-1])
        self.assertTrue(list(self.root.rglob("000001.png")))

    def test_empty_album_is_distinct_from_no_candidate(self):
        self.assertIn("未识别到完整", self.photos.summary(0))
        with patch("chat_photos._album", return_value=set()):
            self.assertIsNone(_new_file(self.phone, set(), _sample(self.thumb), lambda reason: self.photos._miss(0, reason)))
        self.assertIn("未发现新增照片", self.photos.summary(0))

    def test_menu_fallback_never_guesses_an_ambiguous_or_unchanged_action(self):
        from chat_photos import _windows_save_point

        viewer = Image.new("RGB", SIZE, "black")
        menu = Image.new("RGB", SIZE, "white")
        for count in range(4):
            menu.paste("black", (55 + count * 245, 1970, 183 + count * 245, 2014))
        reader = Mock()
        reader.scan.side_effect = [(label, .99) for label in ["保存图片", "编辑", "取消", "保存图片"]]
        self.assertIsNone(_windows_save_point(menu, viewer, reader))
        reader.scan.reset_mock()
        self.assertIsNone(_windows_save_point(menu, menu, reader))
        reader.scan.assert_not_called()
        reader.scan.side_effect = [("保存图片", .99), ("编辑", .99), ("?", 0), ("?", 0)]
        self.assertIsNone(_windows_save_point(menu, viewer, reader))

    def test_export_aligned_pages_downloads_before_swipe_only_once(self):
        current, _ = scene()
        previous, _ = scene(start=950)
        calls = []

        def save(*_):
            calls.append("download")
            return self.data, "jpg"

        def slide(*args, **kwargs):
            calls.append("history")
            return previous

        with (patch("capture.latest", return_value=current),
              patch("capture.slide", side_effect=slide),
              patch("chat_photos.download", side_effect=save)):
            job = Job(("模拟群",), self.root, limit=2, download_photos=True)
            run_job(job, self.phone, self.stop, self.notify)
        self.assertEqual(calls, ["download", "history"])
        self.assertEqual(len(list(self.root.rglob("*.jpg"))), 1)
        self.assertTrue(any(e.args[0] == "saved" and "2 屏" in e.args[-1]
                            for e in self.notify.call_args_list))

    def test_no_file_keeps_screenshot_and_returns_from_gallery(self):
        self.phone._focus.return_value = GALLERY
        with patch("chat_photos._from_viewer", return_value=None):
            job = Job((), self.root, current_only=True, download_photos=True)
            report = run_job(job, self.phone, self.stop, self.notify)
        self.phone._input.assert_called_with(GALLERY, "keyevent", "4")
        self.assertEqual((report["photos"], report["attempts"]), (0, 1))
        self.assertTrue(list(self.root.rglob("000001.png")))

    def test_unaligned_cloud_rows_are_not_assigned_photos(self):
        item = Message("图文或其他", "我", "图片")
        self.assertIsNone(next(_cloud_rows([item], "a", {1: "x"}, 0, 2))[2])
        self.assertEqual(next(_cloud_rows([item], "a", {2: "x"}, 1, 1))[2], "x")

    def test_rescaled_android_composer_excluded_from_chat(self):
        phone = Phone("", Mock(), self.stop)
        image = self.frame.copy()
        image.info["rescaled"] = True
        image.paste("#dddddd", (0, 2143, 1156, 2144))
        image.paste("#f7f7f7", (0, 2144, 1156, 2310))
        for x in (35, 1080):
            image.paste("black", (x, 2188, x + 42, 2250))
        with patch.object(phone, "_require"):
            result = phone._attach(image, CHAT)
        self.assertTrue(np.all(np.asarray(result)[2142:2278] == 237))
