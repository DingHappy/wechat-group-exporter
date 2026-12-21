"""Exercise WeChat navigation without a device, OCR service or personal data."""

import threading
import unittest

from PIL import Image, ImageDraw

from phone import CHAT, MAIN, RESULTS_BOX, SEARCH, SIZE, TITLE, TOOLS, Phone, _results

PREFIX = "模拟项目-设备维护-"
NAME = PREFIX + "A4035"
SECTION = ("群聊", 45, 410, 128, 456)
COLLAPSED = (PREFIX + "…(12)", 206, 544, 968, 608)


class ResultTests(unittest.TestCase):
    def test_collapsed_result_below_expanded_search_field(self):
        for dots in ("…", "⋯", "...", "..", "。 。 。"):
            with self.subTest(dots=dots):
                rows = [
                    (NAME, 151, 0, 932, 26),
                    ("搜索", 973, 227, 1049, 265),
                    SECTION,
                    (PREFIX, 206, 544, 838, 607),
                    (dots, 853, 578, 900, 587),
                    ("（12）", 913, 548, 968, 608),
                ]
                self.assertEqual(_results(reversed(rows), NAME), [(587, 576)])

    def test_frequent_group_above_web_section(self):
        name = "模拟群-A4035"
        rows = [
            (name, 221, 0, 517, 26),
            ("最常使用", 46, 144, 207, 187),
            ("图", 55, 291, 160, 328),
            (name + "(12)", 203, 285, 561, 337),
            ("搜索网络结果", 136, 467, 381, 515),
            (name + "(12)", 203, 587, 561, 639),
        ]
        self.assertEqual(_results(rows, name), [(382, 311)])

    def test_indented_network_heading_ends_the_group_section(self):
        rows = [
            SECTION,
            ("★ 搜索网络结果", 151, 580, 425, 623),
            (NAME, 207, 690, 911, 752),
        ]
        self.assertFalse(_results(rows, NAME))

    def test_sections_offsets_and_fragments(self):
        for section in ("群聊（1）", "群聊 1", "Group Chats", "最常使用"):
            with self.subTest(section=section):
                rows = [
                    (section, 48, 31, 284, 76),
                    (PREFIX, 285, 138, 665, 184),
                    ("A4035", 667, 140, 775, 183),
                    ("(12人)", 781, 141, 887, 186),
                ]
                self.assertEqual(_results(rows, NAME), [(586, 162)])
        self.assertEqual(_results([SECTION, (NAME, 205, 530, 609, 570)], NAME), [(407, 550)])

    def test_do_not_infer_from_query_contact_or_substring(self):
        for label, text in (
            ("联系人", NAME + "(12)"),
            ("聊天记录（2）", NAME + "(12)"),
            ("最常使用", NAME),
            ("最常使用", COLLAPSED[0]),
            ("群聊", "模拟…(12)"),
            ("群聊", PREFIX + "(12)"),
            ("群聊", PREFIX + "…"),
            ("群聊", PREFIX + "…(0)"),
            ("群聊", NAME + "分组(12)"),
            ("群聊", "其他" + COLLAPSED[0]),
            ("群聊", NAME + "(0)"),
        ):
            with self.subTest(label=label, text=text):
                rows = [
                    (NAME, 210, 0, 913, 50),
                    SECTION,
                    (label, 48, 500, 250, 541),
                    (text, 207, 607, 897, 650),
                ]
                self.assertFalse(_results(rows, NAME))

    def test_different_rows_do_not_merge(self):
        rows = [
            SECTION,
            (PREFIX, 203, 544, 605, 601),
            ("A4035(12)", 612, 664, 805, 720),
        ]
        self.assertFalse(_results(rows, NAME))


class SimulatedPhone(Phone):
    """Drive the production tap and verification logic with synthetic OCR rows."""

    def __init__(self, rows, title=NAME, count="(12)"):
        super().__init__("simulated", self.read_lines, threading.Event())
        self.rows = rows
        self.heading = [(title, 8, 16, 675, 80), (count, 680, 20, 744, 78)]
        self.screen_size = SIZE
        self.screen = Image.new("RGB", SIZE, "white")
        ImageDraw.Draw(self.screen).rectangle(TOOLS, fill="black")
        self.activity = MAIN
        self.taps = []
        self.attempts = 0

    def _focus(self):
        return self.activity

    def _wait(self, delay=0):
        super()._wait()

    def _shell(self, *args):
        assert args[:2] == ("input", "tap")
        self.taps.append((int(args[2]), int(args[3])))
        self.activity = SEARCH if self.activity == MAIN else CHAT

    def _enter_full_name(self, name):
        assert name == NAME and self.activity == SEARCH

    def _capture(self, activity):
        self._require(activity)
        return self.screen

    def read_lines(self, image):
        if self.activity == CHAT:
            return self.heading
        if image.width == SIZE[0]:
            self.attempts += 1
            return self.rows
        return [("搜索", 51, 20, 170, 60)]


class NavigationTests(unittest.TestCase):
    def test_search_to_chat(self):
        phone = SimulatedPhone([SECTION, COLLAPSED])
        self.assertIs(phone._search(NAME), phone.screen)
        self.assertEqual(phone.taps, [(960, 212), (587, 576 + RESULTS_BOX[1])])
        self.assertEqual(phone._activity, CHAT)

    def test_wider_title_crop_can_recover_missing_text(self):
        phone = SimulatedPhone([SECTION, COLLAPSED])
        phone.activity = CHAT
        phone.lines = lambda image: phone.heading if image.width > 900 else []
        self.assertTrue(phone.verify_title(phone.screen, NAME))
        self.assertFalse(phone.verify_title(phone.screen, PREFIX + "A4036"))

    def test_middle_ellipsis_and_missing_count_do_not_require_confirmation(self):
        for mark in (".", "...", "⋯", "…", "。"):
            for count in ("", "(12)", "（12人）"):
                with self.subTest(mark=mark, count=count):
                    heading = "模拟项目" + mark + "护-A4035"
                    phone = SimulatedPhone([SECTION, COLLAPSED], heading, count)
                    phone.confirm_chat = lambda name: self.fail("Unexpected confirmation")
                    self.assertIs(phone._search(NAME), phone.screen)
                    self.assertFalse(phone.verify_title(phone.screen, PREFIX + "A4036"))
                    self.assertFalse(phone.verify_title(phone.screen, "其他项目-维护-A4035"))
                    phone.taps.clear()
                    self.assertIs(phone.open_group(NAME), phone.screen)
                    self.assertFalse(phone.taps)

    def test_title_decoration_can_change_but_not_customer_or_toolbar(self):
        phone = SimulatedPhone([SECTION, COLLAPSED])
        phone._search(NAME)
        phone.heading[0] = ("模拟项目…护-A4035", 8, 16, 630, 80)
        ImageDraw.Draw(phone.screen).rectangle(TITLE, fill="#e8e8e8")
        self.assertIs(phone.frame(), phone.screen)
        phone.heading[0] = ("模拟项目…护-A4036", 8, 16, 630, 80)
        ImageDraw.Draw(phone.screen).rectangle(TITLE, fill="#eaeaea")
        with self.assertRaisesRegex(RuntimeError, "已暂停"):
            phone.frame()
        self.assertFalse(phone._activity)
        phone = SimulatedPhone([SECTION, COLLAPSED])
        phone._search(NAME)
        ImageDraw.Draw(phone.screen).rectangle(TOOLS, fill="white")
        with self.assertRaisesRegex(RuntimeError, "已暂停"):
            phone.frame()

    def test_full_name_does_not_need_member_count(self):
        phone = SimulatedPhone([SECTION, COLLAPSED], NAME, "")
        self.assertIs(phone._search(NAME), phone.screen)

    def test_ambiguous_visible_ends_cannot_select_between_batch_targets(self):
        phone = SimulatedPhone([SECTION, COLLAPSED], "模拟项目…护-A4035")
        phone.batch_targets = (NAME, "模拟项目-园区维护-A4035")
        self.assertFalse(phone.verify_title(phone.screen, NAME))
        self.assertFalse(phone.verify_title(phone.screen, phone.batch_targets[1]))

    def test_wrong_or_prefix_only_title_cannot_auto_authorize_capture(self):
        for title, count in ((PREFIX + "A4036", "(12)"), (PREFIX + "…", "(12)"), ("", "")):
            with self.subTest(title=title, count=count):
                phone = SimulatedPhone([SECTION, COLLAPSED], title, count)
                with self.assertRaisesRegex(RuntimeError, "已跳过该群"):
                    phone._search(NAME)
                self.assertFalse(phone._activity)

    def test_operator_may_continue_or_skip_when_ocr_is_inconclusive(self):
        for proceed in (False, True):
            phone = SimulatedPhone([SECTION, COLLAPSED], "无法辨认", "")
            prompts = []
            phone.confirm_chat = lambda name: prompts.append(name) or proceed
            if proceed:
                self.assertIs(phone._search(NAME), phone.screen)
                self.assertEqual(phone._activity, CHAT)
            else:
                with self.assertRaisesRegex(RuntimeError, "已跳过该群"):
                    phone._search(NAME)
                self.assertFalse(phone._activity)
            self.assertEqual(prompts, [NAME])

    def test_confirmation_is_void_after_change_or_stop(self):
        for stop in (False, True):
            phone = SimulatedPhone([SECTION, COLLAPSED], "无法辨认", "")

            def confirm(name):
                if stop:
                    phone.stop.set()
                else:
                    phone.screen = phone.screen.copy()
                    ImageDraw.Draw(phone.screen).rectangle(TITLE, fill="black")
                return True

            phone.confirm_chat = confirm
            with self.assertRaises(InterruptedError if stop else RuntimeError):
                phone._search(NAME)
            self.assertFalse(phone._activity)

    def test_toolbar_is_required_even_with_confirmation(self):
        phone = SimulatedPhone([SECTION, COLLAPSED], "无法辨认", "")
        phone.screen = Image.new("RGB", SIZE, "white")
        phone.confirm_chat = lambda name: self.fail("Missing toolbar")
        with self.assertRaisesRegex(RuntimeError, "未进入"):
            phone._search(NAME)
        self.assertFalse(phone._activity)

    def test_multiple_prefix_matches_require_manual_selection(self):
        phone = SimulatedPhone([SECTION, COLLAPSED, (COLLAPSED[0], 206, 700, 968, 766)])

        def select(name, message):
            self.assertEqual(name, NAME)
            self.assertIn("多个", message)
            phone.activity = CHAT

        phone.search_progress = select
        phone._search(NAME)
        self.assertEqual(phone.taps, [(960, 212)])
        self.assertEqual(phone._activity, CHAT)

    def test_manual_selection_still_checks_group(self):
        phone = SimulatedPhone([SECTION], title="其他模拟群")
        phone.search_progress = lambda *_: setattr(phone, "activity", CHAT)
        with self.assertRaisesRegex(RuntimeError, "已跳过该群"):
            phone._search(NAME)
        self.assertEqual(phone.attempts, 3)
        self.assertEqual(phone.taps, [(960, 212)])
        self.assertFalse(phone._activity)

    def test_stop_and_timeout_never_select_a_row(self):
        for cancel in (True, False):
            phone = SimulatedPhone([])
            prompts = []

            def wait(name, message):
                prompts.append(message)
                if cancel:
                    phone.stop.set()

            phone.search_progress = wait
            with self.assertRaises(InterruptedError if cancel else RuntimeError):
                phone._search(NAME)
            self.assertEqual(len(prompts), 1 if cancel else 15)
            self.assertEqual(phone.taps, [(960, 212)])
            self.assertFalse(phone._activity)


class ConfirmationTests(unittest.TestCase):
    def test_desktop_confirmation_is_per_group_and_defaults_to_skip(self):
        import os
        import tempfile
        from pathlib import Path

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QMessageBox
        from ui import Window, Worker

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            window = Window(Path(tmp) / "test.json")
            worker = window.worker = Worker(None)
            worker.event.connect(window.on_event)
            choices = []

            def answer():
                box = window.findChildren(QMessageBox)[-1]
                choices.append((box.defaultButton().text(), NAME in box.text()))
                button = next(b for b in box.buttons() if "继续" in b.text())
                (button if len(choices) == 1 else box.defaultButton()).click()

            try:
                for proceed in (True, False):
                    QTimer.singleShot(0, answer)
                    self.assertEqual(worker.confirm_chat(NAME), proceed)
                    app.processEvents()
                self.assertEqual(choices, [("跳过此群", True)] * 2)
                worker.stop.set()
                self.assertFalse(worker.confirm_chat(NAME))
            finally:
                window.worker = None
                window.close()
                window.deleteLater()


if __name__ == "__main__":
    unittest.main()
