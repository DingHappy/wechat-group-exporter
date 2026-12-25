"""One reviewed service summary per customer and attested chat day."""
import base64
import hashlib
import re

from crm import CrmError

HEADER = "【当日服务】"


def day_key(day):
    identity = f"wechat-service-day-v1/{day.lead}/{day.date}"
    return hashlib.sha256(identity.encode()).hexdigest()


def menu_tag(key):
    # Keep the same 80 bits as the legacy append marker within the CRM note budget.
    token = base64.urlsafe_b64encode(bytes.fromhex(key[:20])).decode().rstrip("=")
    return f"〔餐{token}〕"


def tagged(note, key):
    return (note.startswith(HEADER + "\n") and re.fullmatch("[0-9a-f]{64}", key)
            and any(line.endswith(menu_tag(key)) for line in note.splitlines()[1:]))


def verified(review, date):
    messages = review.data["messages"]
    return bool(messages) and all(m.get("export_day") == date for m in messages)


def target(day):
    key = day_key(day)
    rows = [r for r in (*day.records, *day.deleted) if r.request == key]
    if not rows:
        return None
    row = rows[0]
    if (len(rows) != 1 or row.actor != day.owner or not row.note.startswith(HEADER + "\n")
            or row.status == "abnormal"):
        raise CrmError("当日工单不唯一、原备注已修改或负责人不同，请人工核对。")
    return row


def compact(text):
    return "，".join(" ".join(s.split()) for s in text.splitlines() if s.strip()).strip("，。")


def order_line(order, clock, menu):
    """Summarize approved fields locally, never use the unfiltered chat summary."""
    desc = compact(order["work_description"])
    follow = compact(order["follow_up"])
    title = compact(order["title"])
    if menu:
        title = menu.meal or next((s for s in ("早餐", "午餐", "中餐", "晚餐")
                                    if s in order.get("time_mention", "") or s in title), "备餐")
        desc = re.sub(r"^(?:菜品|菜单)[ ：:]+", "", desc)
        desc = re.sub(r"(主食|辅食|水果) +", r"\1", desc)
    elif desc and len(desc) >= len(title):
        # The title labels the source card. The confirmed request and follow-up are the summary.
        title = ""
    parts = []
    for text in (title, desc, follow):
        if text and text not in parts:
            parts.append(text)
    return (clock or "时间未显示") + "　" + "　".join(parts)


def sort_key(line):
    match = re.match(r"^(?:微信 |实测 |\d\d-\d\d )?(\d\d:\d\d(?::\d\d(?:\.\d+)?)?)", line)
    return match[1] if match else "99:99"


def merge(old, lines):
    previous = old.note.splitlines()[1:] if old else []
    ordered = sorted(dict.fromkeys([*previous, *lines]), key=sort_key)
    return HEADER + "\n" + "\n".join(ordered)


def validate(day, old, note, key):
    if key != day_key(day) or target(day) != old:
        raise CrmError("当日工单有变化，请刷新后重新核对。")
    lines = note.splitlines()[1:]
    if not lines or merge(old, lines) != note:
        raise CrmError("无法完整保留原工单内容，请刷新后重新核对。")
    if old and note == old.note and old.deleted_at is None:
        raise CrmError("当天工单已包含勾选内容，请刷新。")
