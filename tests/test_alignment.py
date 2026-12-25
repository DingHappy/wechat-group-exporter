"""Synthetic WeChat pages with an animated image and stable text."""

import unittest
from unittest.mock import Mock, call, patch

import numpy as np
from PIL import Image

import capture


def screen(rows):
    image = Image.new("RGB", (1156, 2510), "#ededed")
    image.paste(Image.fromarray(rows), (0, capture.CHAT_TOP))
    return image


def animated_pair(shift=1265, *, text=True):
    rng = np.random.default_rng(571)
    data = np.full((capture.HEIGHT + shift, capture.CHAT_WIDTH, 3), 237, dtype=np.uint8)
    if text:
        data[shift + 32:shift + 212, 180:630] = rng.integers(
            0, 235, (180, 450, 3), dtype=np.uint8
        )

    def frame(start):
        data[shift + 295:shift + 641, 181:527] = rng.integers(
            0, 255, (346, 346, 3), dtype=np.uint8
        )
        return screen(data[start:start + capture.HEIGHT])

    return frame(shift), frame(0), frame(0)


class AlignmentTests(unittest.TestCase):
    def test_dominant_sticker_needs_independent_static_content_for_alignment(self):
        shift = 686
        rng = np.random.default_rng(57)
        rows = np.full((capture.HEIGHT + shift, 1124, 3), 237, dtype=np.uint8)

        def frame(start, shade):
            rows[shift+268:shift+703, 184:532] = shade
            image = screen(rows[start:start+capture.HEIGHT])
            image.info.update(rescaled=True, composer_top=2141)
            return image

        for with_text in (False, True):
            if with_text:
                for y in (38, 841):
                    text = rng.integers(25, 229, (118, 73, 3), dtype=np.uint8)
                    rows[shift+y:shift+y+118, 201:785] = text.repeat(8, axis=1)
            anchor, sample, settled = frame(shift, 2), frame(0, 91), frame(0, 207)
            self.assertIsNone(capture.offset(settled, anchor))
            self.assertEqual(capture.offset(settled, anchor, stationary=sample),
                             shift if with_text else None)

    def test_local_motion_does_not_break_static_overlap(self):
        anchor, first, settled = animated_pair()
        self.assertIsNone(capture.offset(settled, anchor))
        self.assertEqual(capture.offset(settled, anchor, stationary=first), 1265)
        self.assertEqual(capture.offset(settled, first, stationary=first), 0)

    def test_rescaled_viewport_excludes_fixed_blank_composer_and_handles_motion(self):
        anchor, first, settled = animated_pair(shift=560)
        for image in (anchor, first, settled):
            image.info.update(rescaled=True, composer_top=2141)
            image.paste("#ededed", (0, 2141, 1156, 2278))
        # This bubble only overlaps the padding in the scrolled frame.
        anchor.paste("black", (220, 1650, 900, 1700))
        self.assertEqual(capture.offset(settled, anchor, stationary=first), 560)
        self.assertEqual(capture.offset(first, settled, stationary=settled), 0)
        empty = Image.new("RGB", first.size, "#ededed")
        self.assertIsNone(capture.offset(first, empty, stationary=settled))

    def test_paused_sticker_at_history_limit_needs_stable_rows_at_both_ends(self):
        anchor = Image.new("RGB", (1156, 2510), "#ededed")
        anchor.info.update(rescaled=True, composer_top=2141)
        rng = np.random.default_rng(212)
        for y in (390, 1720):
            tile = rng.integers(0, 230, (164, 40, 3), dtype=np.uint8)
            anchor.paste(Image.fromarray(tile.repeat(16, axis=1)), (195, y))
        paused = anchor.copy()
        anchor.paste("black", (200, 1000, 410, 1230))
        paused.paste("#777777", (200, 1000, 410, 1230))
        self.assertIsNone(capture.offset(paused, anchor))
        self.assertEqual(capture.offset(paused, anchor, stationary=paused), 0)
        bounce = Image.new("RGB", anchor.size)
        bounce.paste(paused, (0, 14))
        self.assertIsNone(capture.offset(paused, anchor, stationary=bounce))

    def test_animation_alone_cannot_prove_overlap(self):
        anchor, first, settled = animated_pair(text=False)
        self.assertIsNone(capture.offset(settled, anchor, stationary=first))

    def test_switched_page_is_not_motion(self):
        anchor, _, settled = animated_pair()
        other = Image.new("RGB", settled.size, "black")
        self.assertIsNone(capture.offset(settled, anchor, stationary=other))
        self.assertIsNone(capture.offset(settled, other, stationary=anchor))

    def test_recovery_preserves_pixels_and_adds_the_overlap_only_once(self):
        anchor, first, settled = animated_pair()
        phone = Mock()
        phone.open_group.return_value = anchor
        phone.frame.side_effect = [anchor, first, settled]
        stop = Mock()
        stop.is_set.return_value = stop.wait.return_value = False
        pages = []

        def save(picture, shift, folder, output):
            output.append((picture, shift))

        with patch.object(capture, "add_page", save):
            capture.collect(phone, "模拟测试群", 2, None, pages, stop, lambda _: None)
        self.assertEqual([d for _, d in pages], [0, 1265])
        self.assertIs(pages[1][0], settled)
        self.assertEqual(phone.swipe.call_count, 2)
        self.assertLessEqual(phone.swipe.call_args.args[0], 600)
        self.assertGreaterEqual(phone.swipe.call_args.args[1], 700)


class HistoryPacingTests(unittest.TestCase):
    def setUp(self):
        self.phone = Mock()
        self.stop = Mock()
        self.stop.is_set.return_value = self.stop.wait.return_value = False
        self.photos = Mock()
        self.pages = []
        self.frames = [Image.new("RGB", (1, 1), (i, 0, 0)) for i in range(9)]
        self.enterContext(patch("capture.latest", return_value=self.frames[0]))
        self.phone.frame.side_effect = self.frames[1:]
        self.enterContext(patch(
            "capture.add_page", lambda image, shift, folder, pages: pages.append((image, shift))
        ))
        self.match = self.enterContext(patch("capture.offset"))

    def collect(self, shifts, limit=0, **options):
        self.match.side_effect = shifts
        return capture.collect(
            self.phone, "测试群", limit, None, self.pages, self.stop, lambda _: None,
            photos=self.photos, **options,
        )

    def test_unknown_screen_size_keeps_conservative_gesture(self):
        self.collect([560, 500, 552], limit=4)
        self.assertEqual(self.phone.swipe.call_args_list, [
            call(capture.HISTORY_STEP, capture.HISTORY_DURATION_MS)
        ] * 3)
        self.assertLess(capture.HISTORY_FAST_SECONDS, capture.HISTORY_SETTLE_SECONDS)
        self.assertEqual(self.stop.wait.call_args_list, [
            call(capture.HISTORY_SETTLE_SECONDS), call(capture.HISTORY_FAST_SECONDS),
            call(capture.HISTORY_FAST_SECONDS),
        ])
        self.assertEqual([d for _, d in self.pages], [0, 560, 500, 552])

    def test_fast_swipes_follow_verified_travel_and_slow_after_overshoot(self):
        self.phone.screen_size = (1080, 1920)
        for frame in self.frames[:5]:
            frame.info.update(rescaled=True, composer_top=2141)
        self.collect([556, 966, 1290, 1280, 551], limit=5)
        self.assertEqual(self.phone.swipe.call_args_list, [
            call(555, 765), call(829, 500), call(829, 500), call(555, 765),
        ])
        self.assertEqual([d for _, d in self.pages], [0, 556, 966, 1280, 551])
        self.assertNotIn(self.frames[3], [p for p, _ in self.pages])

    def test_sticker_or_cut_portrait_reserves_more_overlap(self):
        picture = Image.new("RGB", (1156, 2510), "#ededed")
        picture.info.update(rescaled=True, composer_top=2141)
        size = (1080, 1920)
        self.assertEqual(capture._fast_gesture(picture, size), (829, 500))
        for box in [(182, 550, 537, 985), (182, 550, 519, 985), (182, 240, 616, 1010)]:
            with self.subTest(box=box):
                media = picture.copy()
                media.paste("blue", box)
                self.assertEqual(capture._fast_gesture(media, size), (645, 500))

    def test_fast_gesture_preserves_the_bottom_of_tall_and_pale_photos(self):
        for color in ("blue", "#f2f2f2"):
            picture = Image.new("RGB", (1156, 2510), "#ededed")
            picture.info.update(rescaled=True, composer_top=2141)
            picture.paste(color, (182, 238, 616, 1810))
            amount, duration = capture._fast_gesture(picture, (1080, 1920))
            self.assertEqual(duration, 500)
            self.assertGreater(amount, capture.CHAT_TOP - 238)
            self.assertLess(1810 + amount * 1.4, 2141)

    def test_slow_transfer_does_not_add_another_full_wait(self):
        with patch("capture.time.monotonic", side_effect=[5.0, 6.8]):
            self.collect([555, None, 565], limit=3)
        self.assertEqual(self.stop.wait.call_args_list[-1], call(0))
        self.assertEqual(self.phone.swipe.call_count, 2)
        self.assertEqual([p for p, _ in self.pages], [self.frames[i] for i in (0, 1, 3)])

    def test_uncertain_early_frame_is_not_saved_or_used_for_photos_or_dates(self):
        clock = self.enterContext(patch("capture.time.monotonic"))
        for shift in (0, -130, 10, None, 950):
            with self.subTest(early=shift):
                transfer = 0.65
                clock.side_effect = [0, capture.HISTORY_FAST_SECONDS + transfer]
                self.phone.reset_mock()
                self.phone.frame.side_effect = self.frames[1:]
                self.frames[2].info.update(rescaled=True, composer_top=2141)
                self.stop.reset_mock()
                self.photos.reset_mock()
                self.pages.clear()
                day = Mock()
                day.observe.return_value = False
                self.collect([552, shift, 561, 550], limit=4, day_filter=day)
                kept = [self.frames[i] for i in (0, 1, 3, 4)]
                self.assertEqual([p for p, _ in self.pages], kept)
                self.assertEqual([c.args[0] for c in self.photos.visit.call_args_list], kept)
                self.assertEqual([c.args[0] for c in day.observe.call_args_list], kept)
                self.assertEqual(self.phone.swipe.call_count, 3)
                waits = [c.args[0] for c in self.stop.wait.call_args_list]
                self.assertAlmostEqual(sum(waits[1:3]) + transfer, capture.HISTORY_SETTLE_SECONDS)
                self.assertEqual(waits[-1], capture.HISTORY_SETTLE_SECONDS)

    def test_end_needs_three_confirmed_swipes_even_when_first_sample_stalls(self):
        reason = self.collect([550, 0, 0, 0, 0])
        self.assertIn("连续三次", reason)
        self.assertEqual(len(self.pages), 2)
        self.assertEqual(self.phone.swipe.call_count, 4)
        self.assertEqual(self.phone.frame.call_count, 5)

    def test_cancelling_recheck_keeps_last_verified_page(self):
        self.stop.wait.side_effect = [False, False, True]
        with self.assertRaises(InterruptedError):
            self.collect([550, None])
        self.assertEqual(len(self.pages), 2)
        self.assertEqual(self.photos.visit.call_count, 2)
        self.assertEqual(self.phone.frame.call_count, 2)


if __name__ == "__main__":
    unittest.main()
