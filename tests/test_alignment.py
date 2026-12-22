"""Synthetic WeChat pages with an animated image and stable text."""

import unittest
from unittest.mock import Mock, patch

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


if __name__ == "__main__":
    unittest.main()
