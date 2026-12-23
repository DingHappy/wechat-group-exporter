"""Recognize a complete dated menu without inferring servings or delivery."""

import re

_HEADER = re.compile(
    r"(?P<date>(?:\d{4}年)?(?:0?[1-9]|1[0-2])月(?:0?[1-9]|[12]\d|3[01])[日号])"
    r"(?:[ \t]*(?:星期|周)[一二三四五六日天])?"
    r"(?:[ \t]*(?:早餐|午餐|晚餐|中餐))?"
)
_BODY = re.compile(
    r"(?:菜单|菜品)?[：:\s]*"
    r"(?P<dishes>[^：:。！？!?]+?)\s*"
    r"主食[ \t]*[：:][ \t]*(?P<staple>[^\n：:。！？!?]+?)\s*"
    r"辅食[ \t]*[：:][ \t]*(?P<side>[^\n：:。！？!?]+)"
)
_CHANGE = re.compile(r"取消|停餐|不用|不送|不要|改成|改为|更正|已送|送达|已完成|仅供参考|示例|样例")


def menu_entry(text, source_id=1):
    """Return a single draft for one self-contained menu, or defer to contextual review."""
    if len(text) > 740 or _CHANGE.search(text):
        return None
    text = re.sub(r"\\(?=\r?\n)", "", text).strip()
    header = _HEADER.match(text)
    if not header or _HEADER.search(text, header.end()):
        return None
    body = _BODY.fullmatch(text[header.end():].strip())
    if not body:
        return None
    dishes, staple, side = (value.strip() for value in body.groups())
    if not all((dishes, staple, side)) or any(x in dishes for x in ("主食", "辅食")):
        return None
    # Keep the order in the source. Never invent dish boundaries in flattened OCR.
    dishes = "、".join(line.strip(" 、，,") for line in dishes.splitlines() if line.strip())
    if not dishes or any(mark in side for mark in ("主食", "辅食")):
        return None
    return {
        "title": header["date"] + "备餐",
        "service_type": "助餐服务",
        "category": "备餐安排",
        "description": f"菜品　{dishes}\n主食　{staple}\n辅食　{side}",
        "when": header.group(),
        "follow_up": "",
        "source_ids": [source_id],
        "context_ids": [],
    }
