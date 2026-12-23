"""Normalize the clock shown by a WeChat time divider."""

import re
import unicodedata
from datetime import time


def parse_clock(label: str) -> time:
    """Reject ambiguous labels rather than reading a time from a chat bubble."""
    text = "".join(unicodedata.normalize("NFKC", label).split())
    match = re.fullmatch(r"(?:今天)?(凌晨|早上|上午|中午|下午|晚上)?(\d{1,2}):([0-5]\d)", text)
    if not match:
        raise ValueError
    period, hour, minute = match[1], int(match[2]), int(match[3])
    if period in ("凌晨", "早上", "上午"):
        if hour > 12:
            raise ValueError
        hour %= 12
    elif period in ("下午", "晚上", "中午"):
        if not 1 <= hour <= 12:
            raise ValueError
        if not (period == "中午" and hour == 11):
            hour = hour % 12 + 12
    return time(hour, minute)
