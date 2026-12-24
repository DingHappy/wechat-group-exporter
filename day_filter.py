"""Locate WeChat's first time-only divider on aligned screens, before export."""

import re
import unicodedata

import numpy as np
from PIL import Image

from capture import CHAT_BOTTOM, CHAT_TOP, CHAT_WIDTH, HEIGHT, pixels
from report import BACKGROUND, _runs

_CLOCK = r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9]"
_TIME = rf"(?:凌晨|早上|上午|中午|下午|晚上)?{_CLOCK}"
_OLDER = re.compile(
    r"(?P<day>(?:昨天|前天|昨日|上?周[一二三四五六日天]|星期[一二三四五六日天])"
    r"|(?:(?:\d{4}年)?\d{1,2}月\d{1,2}[日号]|(?:\d{4}[./-])?\d{1,2}[./-]\d{1,2})"
    r"(?:(?:星期|周)[一二三四五六日天])?)"
    rf"(?:{_TIME})?"
)


def message_day(label, export_day=None):
    """Day key within one transcript, from the WeChat divider, never the menu body."""
    text = unicodedata.normalize("NFKC", label).strip()
    value = "".join(text.split())
    if not value or value == "未显示时间":
        return export_day
    if value == "今天" or re.fullmatch(rf"(?:今天)?{_TIME}", value):
        return export_day or "今天"
    # Preserve the boundary in "4-1 18:30" so it cannot become "4-11 8:30".
    numeric = re.fullmatch(rf"((?:\d{{4}}[./-])?\d{{1,2}}[./-]\d{{1,2}})\s+{_TIME}", text)
    older = _OLDER.fullmatch(numeric[1] if numeric else value)
    if not older:
        return None
    day = older["day"].replace("昨日", "昨天").replace("星期", "周").replace("周天", "周日")
    numbers = re.findall(r"\d+", day)
    if numbers:
        return "-".join(n.zfill(2) for n in numbers)
    return day


def divider_kind(text):
    """Match the whole label. '昨天 17:35' must never match a bare clock."""
    value = "".join(unicodedata.normalize("NFKC", text).split())
    if re.fullmatch(_TIME, value):
        return "current"
    if _OLDER.fullmatch(value):
        return "older"
    return None


def dividers(image, reader, *, clocks=None):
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
        if clocks is not None and kind == "current":
            clocks[top] = text
        yield top, bottom, kind


class DayFilter:
    """Positions are relative to the top of the latest screen, before any swipes."""

    def __init__(self, reader, history=None):
        self.reader = reader
        self.distance = 0
        self.first = None
        self.history = history
        self.overlap = None

    def observe(self, image, shift, *, pages=None, screen_size=None):
        self.distance += shift
        clocks = {}
        for top, bottom, kind in reversed(list(dividers(image, self.reader, clocks=clocks))):
            if kind == "older":
                if self.first is not None and self.first < bottom - self.distance:
                    self.first = None
                return True
            position = top - self.distance
            if self.history and pages and top in clocks:
                self.overlap = self.history.match(pages, position, clocks[top], screen_size)
                if self.overlap:
                    self.first = self.overlap.position
                    return True
            if self.first is None or position < self.first:
                self.first = position
        return False

    def crop(self, image, distance=0):
        if self.first is None:
            return None
        start = max(0, self.first + distance - 3)
        skip = self.overlap.skip if self.overlap else None
        if not start and not skip:
            return image
        result = image.copy()
        if start:
            result.paste((BACKGROUND,) * 3, (0, CHAT_TOP, CHAT_WIDTH, min(CHAT_BOTTOM, CHAT_TOP + start)))
        if skip:
            top, end = max(0, skip[0] + distance), min(HEIGHT, skip[1] + distance)
            if top < end:
                result.paste((BACKGROUND,) * 3, (0, CHAT_TOP + top, CHAT_WIDTH, CHAT_TOP + end))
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
            if start > 3 or (self.overlap and self.overlap.skip):
                with Image.open(path) as frame:
                    cropped = self.crop(frame, distance)
                cropped.save(path, compress_level=2)
            kept.append((path, shift))
        return kept
