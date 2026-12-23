"""Conservative local extraction of meal changes and their immediate replies."""
import re

from work_orders.menu import menu_entry

_DAY = r"(?:今天|明天|后天|下周[一二三四五六日天])"
_AMOUNT = r"(?:[一二两三四五六七八九十半]|[1-9]\d?)(?:碗|份)"
_INCREASE = r"(?:(?:再多?|额外多?|多)(?:带|加|送)|加)"
_EXTRA = re.compile(
    rf"米饭(?:{_DAY})?{_INCREASE}(?P<after>{_AMOUNT})(?!汤|粥|面|菜)"
    rf"|{_INCREASE}(?P<before>{_AMOUNT})米饭"
)
_LESS_SALT = re.compile(r"(?<!多)少(?:放|加|用)?(?:一?点[儿点]?|一些|些)?盐|盐少(?:放|加)(?:一?点|些)?")
_LIGHT = re.compile(r"(?:做|烧|炒)(?:得|的)?清?淡(?:一?点[儿点]?|一些|些)")
_SKIP = re.compile(r"取消|不用|不要|不必|无需|别再?|不想|不需要|不是|不加|不多|不少|撤回|算了|昨天|前天|"
                   r"已经|已送|已加|已带|已完成|举例|示例|假如|如果|[?？]|[吗么了][。！!]*$")
_ACK = re.compile(r"(?:好的?[,， ]*)?(?:收到|知道了|已收到|明白了|谢谢|OK|好的)[。！! .]*", re.I)
_RELAY = re.compile(r"^(?:好的|收到)|我们?(?:会|来|去)|会让|让(?:他们|厨房|厨师|师傅)|"
                    r"(?:通知|告诉|跟)(?:厨房|厨师|师傅)")


def acknowledgement(text):
    return bool(_ACK.fullmatch(text))


def _change(text):
    """Return only one unambiguous adjustment, with wording grounded in the request."""
    extra = _EXTRA.search(text)
    salt = _LESS_SALT.search(text) or (("咸" in text or "菜" in text) and _LIGHT.search(text))
    if bool(extra) == bool(salt):
        return None
    action = extra or salt
    days = re.findall(_DAY, text[:action.end()])
    when = days[-1] if days else ""
    if extra:
        amount = extra.group("after") or extra.group("before")
        return "主食加量", f"米饭多带{amount}", when
    return "口味调整", "菜品少盐" if "盐" in action.group() else "菜品做淡一点", when


def local_entries(rows):
    """Keep menus intact. Only link contiguous replies in the same chat time group."""
    entries = []
    active = None
    for msg in rows:
        mid, raw = msg["id"], msg["text"]
        menu = menu_entry(raw, mid)
        if menu:
            entries.append(menu)
            active = None
            continue
        if active:
            source = rows[active["source_ids"][0] - 1]
            if msg["time"] != source["time"] or mid - source["id"] > 3:
                active = None
        if active and acknowledgement(raw):
            active["context_ids"].append(mid)
            continue
        text = re.sub(r"[\s,，、]", "", raw)
        if (msg.get("photo") or raw.startswith("[") or len(raw) > 180 or _SKIP.search(text)):
            active = None
            continue
        change = _change(text)
        if not change:
            active = None
            continue
        category, title, when = change
        if _RELAY.search(text) and not re.search("请|麻烦|希望|要求", text):
            # A promise to relay a change is neither a new request nor completion.
            if (active and active["category"] == category
                    and (not when or when == active["when"])
                    and (category == "口味调整" or active["title"].endswith(title))):
                active["context_ids"].append(mid)
            else:
                active = None
            continue
        active = {
            "title": when + title, "category": category, "service_type": "助餐服务",
            "description": raw, "when": when, "follow_up": "待落实",
            "source_ids": [mid], "context_ids": [],
        }
        entries.append(active)
    return entries


def menu_changes(rows):
    """Find uninterrupted food adjustments beside a single dated menu."""
    entries = local_entries(rows)
    menus = [e["source_ids"][0] for e in entries if e["category"] == "备餐安排"]
    changes = {e["source_ids"][0]: e for e in entries if e["category"] != "备餐安排"}
    groups = {}
    for mid in menus:
        menu = rows[mid - 1]
        # Two menus close together make a reply's target ambiguous.
        if any(other != mid and abs(other - mid) <= 8 and
               rows[other - 1]["time"] == menu["time"] for other in menus):
            continue
        replies = set()
        for msg in rows[mid:mid+8]:
            i = msg["id"]
            if msg["time"] != menu["time"]:
                break
            if i in replies:
                continue
            if msg.get("photo") or msg["text"].startswith(("[图片", "[图文或其他")):
                if msg.get("photo_kind") in ("血压计", "体温计", "心率计"):
                    break
                continue
            change = changes.get(i)
            if not change or (not menu["time"] and msg["sender"] != menu["sender"]):
                break
            if re.search(r"另一个|另一份|隔壁|\d+月\d+[日号]|下周|后天", msg["text"]):
                break
            groups.setdefault(mid, []).append(change)
            replies.update(change["context_ids"])
    return groups


def progress_kind(raw):
    """Label the message without interpreting a reply as proof of completion."""
    if acknowledgement(raw):
        return "回复"
    text = re.sub(r"[\s,，、]", "", raw)
    change = _change(text)
    if not change or _SKIP.search(text):
        return ""
    if _RELAY.search(text) and not re.search("请|麻烦|希望|要求", text):
        return "转达计划"
    return change[0]
