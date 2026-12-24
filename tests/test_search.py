"""Exercise WeChat navigation without a device, OCR service or personal data."""

import threading
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from search_ocr import SearchOCR
from phone import (
    CHAT, MAIN, RESULTS_BOX, SEARCH, SIZE, TITLE, TOOLS, Phone, _recent_row, _results,
    GroupNeedsReview, _search_code, _search_results,
)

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
    def test_chatting_main_ui_supports_current_group_batch_and_search_return(self):
        activity = "com.tencent.mm.ui.chatting.variants.ChattingMainUI"
        for component in (activity, ".ui.chatting.variants.ChattingMainUI"):
            with self.subTest(component=component):
                phone = SimulatedPhone([])
                phone.batch_targets = (NAME, "模拟乙群")
                phone._focus = Phone._focus.__get__(phone)
                phone._shell = Mock(return_value="mCurrentFocus=Window{abc u0 com.tencent.mm/"
                                    + component + "}")
                phone.lines = lambda image: phone.heading
                self.assertEqual(phone.current_group()[0], NAME)
                self.assertIs(phone.open_group(NAME), phone.screen)
                self.assertEqual(phone._activity, activity)
                self.assertIsNone(phone._find_result(NAME))
                self.assertIs(phone._finish_open(NAME), phone.screen)
                self.assertIs(phone.frame(), phone.screen)
                self.assertTrue(all(c.args == ("dumpsys window | grep mCurrentFocus",)
                                    for c in phone._shell.call_args_list))
                # Changing the actual activity must still stop input before a swipe.
                phone._shell.return_value = "mCurrentFocus=Window{abc u0 com.tencent.mm/" + CHAT + "}"
                with self.assertRaisesRegex(RuntimeError, "手机页面发生变化"):
                    phone.swipe(500, 600)
                self.assertEqual(phone._shell.call_args.args, ("dumpsys window | grep mCurrentFocus",))

    def test_unknown_wechat_page_does_not_trigger_input_or_an_unlock_warning(self):
        phone = SimulatedPhone([])
        phone.activity = "com.tencent.mm.ui.chatting.variants.UnrelatedUI"
        phone.batch_targets = (NAME, "模拟乙群")
        with self.assertRaisesRegex(GroupNeedsReview, "微信页面"):
            phone.open_group(NAME)
        with self.assertRaisesRegex(RuntimeError, "微信页面"):
            phone.current_group()
        self.assertFalse(phone.taps)

    def test_second_group_waits_for_settled_toolbar_before_first_swipe(self):
        phone = SimulatedPhone([SECTION, COLLAPSED])
        phone.batch_targets = ("模拟甲群", NAME)
        phone.activity = CHAT
        phone._attach(phone.screen, CHAT, phone.batch_targets[0])
        moving = phone.screen.copy()
        ImageDraw.Draw(moving).rectangle((10, 2300, 41, 2425), fill="white")
        frames = [moving, phone.screen, phone.screen, phone.screen]
        phone._capture = Mock(side_effect=frames)
        self.assertIs(phone._finish_open(NAME), phone.screen)
        self.assertEqual(phone._capture.call_count, 3)
        self.assertEqual(phone._target, NAME)
        self.assertIs(phone.frame(), phone.screen)
        self.assertFalse(phone.taps)

    def test_moving_toolbar_cannot_authorize_capture(self):
        phone = SimulatedPhone([SECTION, COLLAPSED])
        phone.activity = CHAT
        moving = phone.screen.copy()
        ImageDraw.Draw(moving).rectangle((10, 2300, 41, 2425), fill="white")
        phone._capture = Mock(side_effect=[moving, phone.screen] * 2)
        with self.assertRaisesRegex(RuntimeError, "未开始采集"):
            phone._finish_open(NAME)
        self.assertFalse(phone._activity)
        self.assertFalse(phone.taps)

    def test_short_screen_skips_only_the_scrolling_rows_below_header(self):
        phone = SimulatedPhone([SECTION, COLLAPSED])
        phone.activity = CHAT
        phone.screen.info["rescaled"] = True
        phone.screen.paste("#d0d0d0", (0, 264, SIZE[0], 265))
        phone._attach(phone.screen, CHAT)  # User-confirmed chat without an OCR fallback.
        phone.screen.paste("#151515", (160, 263, 805, 278))
        self.assertIs(phone.frame(), phone.screen)
        phone.screen.paste("#151515", (190, 164, 812, 201))
        with self.assertRaisesRegex(RuntimeError, "群名"):
            phone.frame()
        self.assertFalse(phone._activity)

    def test_toolbar_still_checked_after_stabilization(self):
        phone = SimulatedPhone([SECTION, COLLAPSED])
        phone._search(NAME)
        ImageDraw.Draw(phone.screen).rectangle((10, 2300, 41, 2425), fill="white")
        with self.assertRaisesRegex(RuntimeError, "底部工具栏"):
            phone.frame()
        self.assertFalse(phone._activity)

    def test_search_to_chat(self):
        phone = SimulatedPhone([SECTION, COLLAPSED])
        self.assertIs(phone._search(NAME), phone.screen)
        self.assertEqual(phone.taps, [(960, 212), (587, 576 + RESULTS_BOX[1])])
        self.assertEqual(phone._activity, CHAT)

    def test_frequent_collapsed_row_requires_visible_full_query_and_count(self):
        heading = ("最常使用", 43, 150, 210, 205)
        for query, row, accepted in (
            (NAME, COLLAPSED, True),
            (NAME[:-1], COLLAPSED, False),
            (NAME, (PREFIX + "…", *COLLAPSED[1:]), False),
        ):
            with self.subTest(query=query, row=row):
                phone = SimulatedPhone([heading, row])
                phone.activity = SEARCH
                phone.lines = lambda image: (
                    [(query, 50, 20, 810, 90)] if image.height == 212 else phone.read_lines(image)
                )
                if accepted:
                    self.assertEqual(phone._find_result(NAME), (587, 576 + RESULTS_BOX[1]))
                else:
                    with self.assertRaises(RuntimeError):
                        phone._find_result(NAME)
                self.assertFalse(phone.taps)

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


class WindowsSearchTests(unittest.TestCase):
    def setUp(self):
        self.make_phone()

    def make_phone(self):
        self.phone = SimulatedPhone([])
        self.reader = self.phone.search_ocr = SearchOCR()
        self.phone.lines = lambda image: []
        self.reader._model = Mock()
        self.reader._model.scan.return_value = ("", 0)
        self.phone.manual_open = Mock(return_value=False)
        self.phone._enter_full_name = Mock()

    def test_light_hint_and_blinking_caret_but_not_a_dark_query(self):
        draw = ImageDraw.Draw(self.phone.screen)
        draw.rectangle((220, 182, 610, 243), fill="#aaaaaa")
        draw.rectangle((213, 180, 217, 250), fill="#07c160")
        self.reader._model.scan.return_value = ("搜索本地或网络结果", .99)
        self.assertEqual(self.phone._field_state(self.phone.screen, NAME), "empty")
        draw.rectangle((152, 181, 158, 230), fill="#222222")
        self.assertEqual(self.phone._field_state(self.phone.screen, NAME), "unknown")
        self.reader._model.scan.return_value = ("搜索", .99)
        self.assertEqual(self.phone._field_state(self.phone.screen, NAME), "unknown")

    def test_windows_batch_defers_uncertain_field_without_input_or_prompt(self):
        from phone import GroupNeedsReview

        self.phone.batch_targets = (NAME, "另一个群")
        self.reader.field = Mock(return_value=("已有文字", False))
        with self.assertRaises(GroupNeedsReview):
            self.phone._search(NAME)
        self.phone._enter_full_name.assert_not_called()
        self.phone.manual_open.assert_not_called()
        self.assertEqual(self.phone.taps, [(960, 212)])

    def test_uncertain_or_changing_field_never_types(self):
        for first in [("", True), ("搜索", True), ("搜索其他内容", False)]:
            with self.subTest(first=first):
                self.make_phone()
                self.reader.field = Mock(side_effect=[first] + [("别的文字", False)] * 4)
                with self.assertRaisesRegex(RuntimeError, "已跳过"):
                    self.phone._search(NAME)
                self.phone._enter_full_name.assert_not_called()
                self.phone.manual_open.assert_called_once_with(NAME)
                self.assertEqual(self.phone.taps, [(960, 212)])

    def page(self, label="最常使用", extra=False):
        draw = ImageDraw.Draw(self.phone.screen)
        draw.rectangle((48, 392, 204, 437), fill="#737373")
        for y in ([563, 759] if extra else [563]):
            draw.rectangle((51, y-22, 152, y+80), fill="#282828")
            draw.rectangle((206, y, 876, y+54), fill="#58b16b")
            draw.rectangle((905, y, 974, y+60), fill="#131313")
        # A network suggestion has no avatar gutter.
        draw.rectangle((141, 933, 851, 987), fill="#58b16b")
        self.reader._read = Mock(side_effect=lambda a, **kw: (
            label if a.shape[1] < 500 else COLLAPSED[0]
        ))
        self.reader.title = Mock(return_value=NAME + "(12)")
        self.reader.field = Mock(return_value=(NAME, False))

    def test_missing_native_ocr_slow_field_then_single_input_and_tap(self):
        self.page()
        self.reader.field.side_effect = [
            ("", True), ("搜索本地或网络结果", True), ("搜索", True),
            (NAME, False), (NAME, False)
        ]
        self.phone._search(NAME)
        self.phone._enter_full_name.assert_called_once_with(NAME)
        self.assertEqual(self.phone.taps, [(960, 212), (603, 590)])
        self.assertEqual(self.phone._activity, CHAT)

    def test_merged_avatar_and_name_recovered_no_second_input(self):
        self.page()
        self.phone.lines = lambda im: [("头像" + COLLAPSED[0], 50, 317, 981, 400)] if (
            im.width == SIZE[0]
        ) else []
        self.phone._search(NAME)
        self.phone._enter_full_name.assert_not_called()
        self.assertEqual(self.phone.taps, [(960, 212), (603, 590)])

    def test_contact_network_or_ambiguous_rows_require_operator(self):
        for label in ["联系人", "搜索网络结果", "最常使用"]:
            with self.subTest(label=label):
                self.make_phone()
                self.page(label, extra=label == "最常使用")
                with self.assertRaisesRegex(RuntimeError, "已跳过"):
                    self.phone._search(NAME)
                self.assertEqual(self.phone.taps, [(960, 212)])

    def test_changed_query_blocks_tap(self):
        self.page()
        self.reader.field.side_effect = [(NAME, False)] * 2 + [("其他", False)] * 4
        with self.assertRaisesRegex(RuntimeError, "已跳过"):
            self.phone._search(NAME)
        self.assertEqual(self.phone.taps, [(960, 212)])

    def test_lost_keyboard_acknowledgement_does_not_repeat_input(self):
        phone = self.phone
        phone.activity = SEARCH
        phone._shell = Mock(side_effect=["example/.Keyboard", "", "", "", "result=0"])
        self.reader.field = Mock(side_effect=[("搜索", True), (NAME, False)])
        with patch("phone.subprocess.run", return_value=Mock(returncode=0)) as restore:
            Phone._enter_full_name(phone, NAME)
        broadcasts = [c for c in phone._shell.call_args_list if c.args[:2] == ("am", "broadcast")]
        self.assertEqual(len(broadcasts), 1)
        self.assertEqual(restore.call_args_list[0].args[0][-2:], ["set", "example/.Keyboard"])

    def test_wait_for_composer_to_settle(self):
        phone = self.phone
        self.reader.title = Mock(return_value=NAME)
        phone.activity = CHAT
        moving = phone.screen.copy()
        ImageDraw.Draw(moving).rectangle(TOOLS, fill="#404040")
        phone._capture = Mock(side_effect=[moving, phone.screen, phone.screen, phone.screen])
        self.assertIs(phone._finish_open(NAME), phone.screen)
        self.assertEqual(phone._capture.call_count, 3)
        self.assertIs(phone.frame(), phone.screen)

    def test_title_does_not_include_icon_or_message_fragment(self):
        im = Image.new("RGB", (850, 136), "#ededed")
        draw = ImageDraw.Draw(im)
        draw.rectangle((344, 5, 500, 73), fill="black")
        draw.rectangle((780, 15, 830, 55), fill="black")
        draw.rectangle((35, 120, 600, 135), fill="black")
        self.reader._model.scan.return_value = ("微信(1)", .98)
        self.assertEqual(self.reader.title(im), "微信(1)")
        pixels = self.reader._model.scan.call_args.args[0]
        self.assertEqual(pixels.shape[:2], (69, 510))


class NoImeNavigationTests(unittest.TestCase):
    def setUp(self):
        self.phone = SimulatedPhone([SECTION, (NAME + "(12)", 210, 515, 965, 588)])
        self.phone.batch_targets = (NAME,)
        self.phone._has_export_ime = lambda: False
        self.phone._enter_full_name = Mock(side_effect=AssertionError("unexpected keyboard switch"))
        self.phone.manual_open = Mock(return_value=False)
        self.inbox = Image.new("RGB", SIZE, "white")
        self.row = (PREFIX + "A4…", 215, 746, 905, 821)
        self.time = ("上午10:02", 933, 748, 1120, 810)
        draw = ImageDraw.Draw(self.inbox)
        for top in (746, 998):
            draw.rectangle((44, top, 102, top + 125), fill="#324d65")
            draw.rectangle((215, top, 905, top + 52), fill="#161616")
        self.phone.lines = lambda image: (
            [self.row, self.time] if image.size == SIZE and self.phone.activity == MAIN
            else self.phone.read_lines(image)
        )

    def test_timestamp_removed_and_single_candidate_opened_without_ime(self):
        self.phone._capture = lambda activity: self.inbox if activity == MAIN else self.phone.screen

        def tap(*args):
            self.assertEqual(args, (MAIN, "tap", "560", "783"))
            self.phone.activity = CHAT

        self.phone._input = tap
        image = self.phone._open_from_inbox(NAME, self.inbox)
        self.assertIs(image, self.phone.screen)
        self.phone._enter_full_name.assert_not_called()
        self.phone.manual_open.assert_not_called()

    def test_retry_prefers_stable_inbox_row_even_with_input_helper(self):
        phone = self.phone
        phone.manual_retry = True
        phone._has_export_ime = Mock(return_value=True)
        phone._capture = lambda activity: self.inbox if activity == MAIN else phone.screen
        phone.lines = lambda image: (
            phone.read_lines(image) if phone.activity == CHAT else
            [(NAME, *self.row[1:]), self.time] if image.size == SIZE else
            [("微信(1)", 10, 10, 130, 70)]
        )

        def tap(activity, action, x, y):
            phone.activity = CHAT

        phone._input = Mock(side_effect=tap)
        self.assertIs(phone.open_group(NAME), phone.screen)
        phone._input.assert_called_once_with(MAIN, "tap", "560", "783")
        phone.manual_open.assert_not_called()
        phone._enter_full_name.assert_not_called()
        phone._has_export_ime.assert_not_called()

    def test_retry_does_not_tap_a_displaced_chat_or_prompt_twice(self):
        phone = self.phone
        phone.manual_retry = True
        phone._capture = Mock(side_effect=[self.inbox, phone.screen])
        phone.lines = lambda image: [self.row, self.time] if image.size == SIZE else [
            ("微信", 10, 10, 130, 70)
        ]
        with self.assertRaisesRegex(RuntimeError, "已跳过"):
            phone.open_group(NAME)
        phone.manual_open.assert_called_once_with(NAME)
        self.assertFalse(phone.taps)
        self.assertFalse(phone._activity)

    def test_no_tap_for_duplicate_row_similar_target_or_gray_preview(self):
        second = (self.row[0], 215, 998, 905, 1072)
        self.assertIsNone(_recent_row(self.inbox, [self.row, second], NAME))
        self.assertIsNone(_recent_row(self.inbox, [self.row], NAME, [NAME, PREFIX + "A4036"]))
        ImageDraw.Draw(self.inbox).rectangle(self.row[1:], fill="#aaa")
        self.assertIsNone(_recent_row(self.inbox, [self.row], NAME))

    def test_unstable_list_requires_operator(self):
        with self.assertRaisesRegex(RuntimeError, "已跳过"):
            self.phone._open_from_inbox(NAME, self.inbox)
        self.phone.manual_open.assert_called_once_with(NAME)
        self.assertFalse(self.phone.taps)

    def test_only_safe_unique_suffix(self):
        self.assertEqual(_search_code(NAME), "A4035")
        self.assertEqual(_search_code("模拟小组X319"), "X319")
        self.assertEqual(_search_code("模拟小组87543"), "87543")
        for name in ("模拟小组", "群-ABCD", "群-123", "群-a4b5;退出", "群-1234&", "群-1234/"):
            self.assertEqual(_search_code(name), "")
        self.assertEqual(_search_code(NAME, (NAME, "第二组a4035")), "")

    def test_leading_ellipsis_only_with_matching_code_and_context(self):
        for dots in ("：", ".", "…"):
            row = (dots + NAME[1:] + "(12)", 198, 570, 980, 633)
            self.assertTrue(_search_results([SECTION, row], NAME, code="A4035")[0])
            self.assertFalse(_results([SECTION, row], NAME))
            self.assertFalse(_search_results([SECTION, row], NAME, code="A4036")[0])
        for text in ("…A4035(12)", "…错误项目名称A4035(12)", PREFIX + "…(12)"):
            row = (text, 198, 570, 980, 633)
            self.assertFalse(_search_results([SECTION, row], NAME, code="A4035")[0])

    def test_code_search_enters_no_chinese_and_does_not_submit(self):
        inputs = []

        def receive(activity, action, *values):
            inputs.append((activity, action, *values))
            if action == "tap":
                self.phone.activity = SEARCH if activity == MAIN else CHAT

        self.phone._input = receive
        self.phone.lines = self.phone.read_lines
        self.phone._open_from_inbox(NAME, self.inbox)
        self.assertEqual(inputs, [(MAIN, "tap", "960", "212"), (SEARCH, "text", "A4035"),
                                  (SEARCH, "tap", "587", "791")])
        self.phone._enter_full_name.assert_not_called()

    def test_wrong_chat_is_never_attached_by_suffix_alone(self):
        self.phone.heading = [("另一个群-A4035(8)", 20, 18, 621, 81)]
        self.phone.activity = CHAT
        with self.assertRaisesRegex(RuntimeError, "已跳过"):
            self.phone._finish_open(NAME, guided=True)
        self.assertFalse(self.phone._activity)

    def test_manual_path_after_no_eligible_code(self):
        name = "模拟项目群"

        def open_chat(target):
            self.assertEqual(target, name)
            self.phone.heading = [(target + "(3)", 5, 13, 405, 80)]
            self.phone.activity = CHAT
            return True

        self.phone.manual_open = open_chat
        self.assertIs(self.phone._open_from_inbox(name, self.inbox), self.phone.screen)
        self.assertEqual(self.phone._target, name)
        self.assertFalse(self.phone.taps)


class ConfirmationTests(unittest.TestCase):
    def test_export_notice_keeps_light_background_and_readable_text(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtGui import QColor, QPalette
        from PySide6.QtWidgets import QApplication, QLabel, QWidget
        from design import STYLES
        from ui import result_notice

        app = QApplication.instance() or QApplication([])
        parent = QWidget()
        parent.setStyleSheet(STYLES)
        box = result_notice(parent, "导出提示", ["模拟群  ·  未导出\n底部工具栏已变化。"])
        palette = QPalette()
        palette.setColor(QPalette.Window, QColor("#303030"))
        box.setPalette(palette)
        box.show()
        app.processEvents()
        try:
            self.assertEqual(box.palette().color(QPalette.Window).name(), "#f3f6f7")
            message = box.findChild(QLabel, "qt_msgbox_informativelabel")
            self.assertEqual(message.palette().color(QPalette.WindowText).name(), "#274644")
            self.assertIn("未导出\n", message.text())
            self.assertEqual(box.defaultButton().text(), "知道了")
        finally:
            box.close()
            parent.close()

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
                def answer_manual():
                    box = window.findChildren(QMessageBox)[-1]
                    choices.append((box.defaultButton().text(), NAME in box.text()))
                    next(b for b in box.buttons() if "已打开" in b.text()).click()

                QTimer.singleShot(0, answer_manual)
                self.assertTrue(worker.confirm_chat(NAME, "open_chat"))
                self.assertEqual(choices[-1], ("跳过此群", True))
                worker.stop.set()
                self.assertFalse(worker.confirm_chat(NAME))
            finally:
                window.worker = None
                window.close()
                window.deleteLater()


if __name__ == "__main__":
    unittest.main()
