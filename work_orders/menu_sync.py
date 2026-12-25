"""Stable menu identity from original WeChat evidence, independent of the edited draft."""
from dataclasses import dataclass
import hashlib
import json
import re
import unicodedata

from work_orders import daily, health_sync
from work_orders.menu import menu_entry


# Date selection is handled by the preview. Never extract a clock from dishes or replies.
_PREFIX = re.compile(
    r"^(?:今天|昨天|前天|昨日|上?周[一二三四五六日天]|星期[一二三四五六日天]|"
    r"(?:(?:\d{4}年)?\d{1,2}月\d{1,2}[日号]|(?:\d{4}[./-])?\d{1,2}[./-]\d{1,2})"
    r"(?:(?:星期|周)[一二三四五六日天])?)"
)
_OLD_HEADER = re.compile(r"^群聊导入\s*([^\n·]+?)\s*·\s*备餐")
_NEW_HEADER = re.compile(r"^微信菜单 (\d\d:\d\d|时间未显示)", re.M)


def _compact(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def _clock(day, label):
    try:
        return health_sync.source_time(day.date, _PREFIX.sub("", _compact(label)))[11:16]
    except (ValueError, OverflowError):
        return ""


@dataclass(frozen=True)
class Menu:
    key: str
    clock: str
    raw: str
    meal: str

    def note(self, text):
        meal = "　" + self.meal if self.meal else ""
        return f"微信菜单 {self.clock or '时间未显示'}{meal}　{text}"


def source(day, order, messages):
    """Use the menu bubble, or the ordered source parts for a multi-message menu."""
    parts = [messages[i - 1] for i in sorted(set(order["source_ids"]))]
    complete = [msg for msg in parts if menu_entry(msg["text"])]
    if order["category"] != "备餐安排" and not (len(parts) == 1 and complete):
        return None
    if len(complete) == 1:
        parts = complete
    first = parts[0]
    clock = _clock(day, first["time"])
    raw = "\n".join(msg["text"] for msg in parts)
    identity = ["wechat-menu-v1", day.lead, day.date, clock, _compact(raw)]
    key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
    header = menu_entry(first["text"])
    meal = re.search(r"(?:早餐|午餐|中餐|晚餐)$", header["when"]) if header else None
    return Menu(key, clock, raw, meal[0] if meal else "")


def append_tag(key):
    # An append must keep the previous record's request_id. Mark only its new section.
    return f"〔菜单来源 {key[:20]}〕"


def originals(day, key):
    """Only stored source identifiers can authorize a photo-only update."""
    tag = append_tag(key)
    return tuple(row for row in day.records
                 if row.request == key or tag in row.note.splitlines()
                 or (row.request == daily.day_key(day) and daily.tagged(row.note, key)))


def match(day, menu, old_note, old_request):
    """Return a definite match or an unchecked legacy candidate, never both."""
    exact = originals(day, menu.key)
    if exact:
        return exact[0].id, None
    legacy = hashlib.sha256("\n".join((day.group, menu.raw, day.date)).encode()).hexdigest()
    candidate = None
    compact = _compact(old_note)
    for row in day.records:
        # Never match a newly stamped menu by its body alone. It could be another meal.
        sections = _NEW_HEADER.split(row.note)
        old_part = sections[0]
        for clock, body in zip(sections[1::2], sections[2::2]):
            if (not menu.clock or clock == "时间未显示") and compact in _compact(body):
                candidate = candidate or row.id
        if not old_part:
            continue
        if (row.request not in (legacy, old_request)
                and not (compact and compact in _compact(old_part))):
            continue
        header = _OLD_HEADER.match(old_part)
        clock = _clock(day, header[1]) if header else ""
        if clock and menu.clock:
            if clock == menu.clock:
                return row.id, None
        elif candidate is None:
            candidate = row.id
    return None, candidate
