"""Locate WeChat's first time-only divider on aligned screens, before export."""

import re
import unicodedata

import numpy as np
from PIL import Image

from capture import CHAT_BOTTOM, CHAT_TOP, CHAT_WIDTH, HEIGHT, pixels
from report import BACKGROUND, _runs

_CLOCK = r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9]"
_OLDER = re.compile(
    r"(?:(?:昨天|前天|昨日|上?周[一二三四五六日天]|星期[一二三四五六日天])"
    r"|(?:(?:\d{4}年)?\d{1,2}月\d{1,2}[日号]|(?:\d{4}[./-])?\d{1,2}[./-]\d{1,2})"
    r"(?:(?:星期|周)[一二三四五六日天])?)"
    rf"(?:(?:凌晨|早上|上午|中午|下午|晚上)?{_CLOCK})?"
)


def divider_kind(text):
    """Match the whole label. '昨天 17:35' must never match a bare clock."""
    value = "".join(unicodedata.normalize("NFKC", text).split())
    if re.fullmatch(rf"(?:凌晨|早上|上午|中午|下午|晚上)?{_CLOCK}", value):
        return "current"
    if _OLDER.fullmatch(value):
        return "older"
    return None


def dividers(image, reader):
    """Use only isolated centered gray WeChat labels, not bubbles or the status bar."""
    chat = pixels(image)
    ink = chat[:, :, 0] < 221
    for top, bottom in _runs(ink.any(axis=1), 10):
        height = bottom - top
        if top < 3 or bottom > HEIGHT - 3 or not 14 <= height <= 58:
            continue
        columns = np.flatnonzero(ink[top:bottom].any(axis=0))
        left, right = int(columns[0]), int(columns[-1]) + 1
        if abs(left + right - image.width) > 80 or not 40 <= right - left <= 620:
            continue
        strip = chat[top:bottom]
        if strip.min() < 105 or strip.max() > 249 or np.ptp(strip, axis=2).max() > 25:
            continue
        text, score = reader.scan(strip, gray=True)
        kind = divider_kind(text)
        if score < 0.80 or kind is None:
            continue
        # A dropped date prefix cannot make a wide label look like a time alone.
        limit = 6.8 if text.strip().startswith(("凌晨", "早上", "上午", "中午", "下午", "晚上")) else 4.6
        if kind == "current" and right - left > limit * height:
            continue
        yield top, bottom, kind


class DayFilter:
    """Positions are relative to the top of the latest screen, before any swipes."""

    def __init__(self, reader):
        self.reader = reader
        self.distance = 0
        self.first = None

    def observe(self, image, shift):
        self.distance += shift
        for top, bottom, kind in reversed(list(dividers(image, self.reader))):
            if kind == "older":
                if self.first is not None and self.first < bottom - self.distance:
                    self.first = None
                return True
            position = top - self.distance
            if self.first is None or position < self.first:
                self.first = position
        return False

    def crop(self, image, distance=0):
        if self.first is None:
            return None
        start = max(0, self.first + distance - 3)
        if not start:
            return image
        result = image.copy()
        result.paste((BACKGROUND,) * 3, (0, CHAT_TOP, CHAT_WIDTH, min(CHAT_BOTTOM, CHAT_TOP + start)))
        return result

    def restrict(self, pages):
        """Mask old pixels even for report fallbacks that use an entire chat screen."""
        if self.first is None:
            return []
        distance = 0
        kept = []
        for path, shift in pages:
            distance += shift
            start = self.first + distance
            if start >= (shift or HEIGHT):
                break
            if start > 3:
                with Image.open(path) as frame:
                    cropped = self.crop(frame, distance)
                cropped.save(path, compress_level=2)
            kept.append((path, shift))
        return kept
