"""Plan service notes and independent health inserts from confirmed evidence."""
from dataclasses import dataclass, replace
import re

from crm import CrmError
from day_filter import message_day
from work_orders import alerts, followup as api, health_sync as health, menu_sync
from work_orders.photo_review import DEVICES
from work_orders.review_store import CONFIRMED, Review
from work_orders.vitals import from_message


@dataclass(frozen=True)
class Entry:
    kind: str
    number: int
    note: str
    photos: tuple
    blocked: str = ""
    needs_service: bool = True
    vital: health.Reading | None = None
    hint: str = ""
    menu_key: str = ""
    review_id: int | None = None
    photo_target: api.Record | None = None
    alert_key: str = ""

    @property
    def title(self):
        return f"{self.kind} {self.number:02d}"


@dataclass(frozen=True)
class Selection:
    entry: Entry
    photos: tuple
    target: api.Record | None = None
    join_order: int | None = None  # None = automatic, 0 = separate, >0 = draft order number

    @property
    def addition(self):
        if self.entry.photo_target:
            return ""
        if self.target and self.entry.menu_key:
            return self.entry.note + "\n" + menu_sync.append_tag(self.entry.menu_key)
        return self.entry.note

    @property
    def identity(self):
        if self.target:
            return ("append", self.target.id)
        return ("menu", self.entry.menu_key) if self.entry.menu_key else ("note", self.entry.note)


def counts(review):
    return tuple(sum(item["preview_status"] == CONFIRMED for item in review.data.get(key, ()))
                 for key in ("orders", "vital_signs"))


def alert_count(review):
    return sum(a.confirmed(review.data) for a in alerts.find(review.data))


def lookup(review, date):
    times = set()
    for item in review.data.get("vital_signs", ()):
        if item["preview_status"] == CONFIRMED:
            try:
                value = health.reading(review, item, date)
            except (ValueError, OverflowError):
                continue  # The card will explain why this reading cannot be submitted.
            if value:
                times.add(value.at)
    return api.lookup(review.data["customer_name"], date, vital_times=tuple(sorted(times)))


def _compact(text, day):
    def clock(match):
        try:
            at = health.source_time(day.date, match[1])
            return at[5:10] + at[11:16]
        except ValueError:
            return match[0]
    text = re.sub(r"\s+", "", text).replace("，", ",")
    return re.sub(r"微信((?:今天)?(?:凌晨|早上|上午|中午|下午|晚上)?\d{1,2}[:：]\d\d)", clock, text)


def _includes_reading(day, note, text):
    """A temperature or pulse can be the second or third field of a joined line."""
    when, _, fields = text.partition("　")
    prefix = _compact(when, day)
    wanted = set(_compact(fields, day).split(","))
    for line in note.splitlines():
        timestamp, _, values = line.removeprefix("测量　").partition("　")
        if (_compact(timestamp, day) == prefix
                and wanted.issubset(_compact(values, day).split(","))):
            return True
    return False


def _existing(day, text, *, measurement=False):
    compact = _compact(text, day)
    request = api.new_row(day, text, [])["request_id"]
    for row in day.records:
        if alerts.is_daily(row.note):
            continue
        if ((compact and compact in _compact(row.note, day))
                or (measurement and _includes_reading(day, row.note, text))
                or row.request == request):
            return f"跟进 #{row.id} 已有"
    return ""


def entries(review, day):
    """Never infer an association from proximity or the tab currently in view."""
    result = []
    data = review.data
    msgs = data["messages"]
    vitals = data.get("vital_signs", [])
    reserved = {v["source_id"] for v in vitals}
    menus = {}
    for order in data["orders"]:
        if order["preview_status"] != CONFIRMED:
            continue
        n = order["index"]
        sources = tuple(i for i in order.get("photo_ids", ())
                        if i not in reserved and msgs[i-1].get("photo_kind") not in DEVICES)
        text = api.summary(review, n)
        menu = menu_sync.source(day, order, msgs)
        if menu is None:
            result.append(Entry("工单", n, text, sources, _existing(day, text)))
            continue

        note = menu.note(text)
        duplicate, possible = menu_sync.match(day, menu, text, api.new_row(day, text, [])["request_id"])
        reason = hint = ""
        photo_target = None
        if menu.key in menus:
            reason = f"与工单 {menus[menu.key]:02d} 是同一条菜单，跳过"
        elif duplicate:
            reason = f"跟进 #{duplicate} 已有"
            sources = tuple(i for i in sources if msgs[i-1].get("photo_kind") == "餐食"
                            and msgs[i-1].get("photo_sha256"))
            if sources:
                originals = menu_sync.originals(day, menu.key)
                if not menu.clock or len(originals) != 1:
                    reason += "，无法唯一核对菜单来源，未补传"
                elif not _can_backfill(day, originals[0], menu):
                    reason += "，负责人或原菜单不匹配，未补传"
                elif len(originals[0].photos) >= api.MAX_PHOTOS:
                    reason += "，照片已达上限"
                else:
                    reason = ""
                    photo_target = originals[0]
                    hint = (f"原跟进 #{duplicate} 已有 {len(photo_target.photos)} 张照片。"
                            "仅补传下方勾选的餐食照，保留原照片和备注。")
        elif possible:
            hint = (f"跟进 #{possible} 有相同内容，无法核对发送时间。"
                    "已默认跳过，另一份菜单可勾选新建。")
        elif not menu.clock:
            hint = "微信未显示发送时间，同一天相同的无时间菜单只保存一次。"
        menus.setdefault(menu.key, n)
        result.append(Entry("工单", n, note, sources, reason, hint=hint, menu_key=menu.key,
                            review_id=possible if not reason else None, photo_target=photo_target))

    seen = set()
    for n, v in enumerate(vitals, 1):
        if v["preview_status"] != CONFIRMED:
            continue
        entry = _measurement_entry(review, day, v, n)
        key = _compact(entry.note, day)
        if not entry.blocked and key in seen:
            entry = Entry("测量", n, entry.note, (), "本批次重复，跳过")
        if not entry.blocked:
            seen.add(key)
        result.append(entry)
    result.extend(_alert_entries(data, day))
    return result


def _alert_entries(data, day):
    rows = alerts.existing(day)
    old = rows[0] if len(rows) == 1 else None
    seen = set()
    for n, alert in enumerate(alerts.find(data), 1):
        if not alert.confirmed(data):
            continue
        reason = ""
        if alert.lead not in (None, day.lead):
            reason = "客户 ID 不一致，请返回核对"
        elif not alert.applies(day, data["messages"][alert.source-1]):
            reason = "消息或实测日期与跟进日期不符，请核对日期"
        elif len(rows) > 1 or (old and (old.actor != day.owner or not alerts.is_daily(old.note))):
            reason = "无法唯一核对原异常跟进或负责人不同，请人工核对"
        elif old and alert.line in old.note.splitlines()[1:]:
            reason = f"异常跟进 #{old.id} 已有"
        elif alert.line in seen:
            reason = "本批异常重复，跳过"
        if not reason:
            seen.add(alert.line)
        yield Entry("异常", n, alert.line, (), blocked=reason, alert_key=alert.key,
                    hint=f"消息 {alert.source:02d}")


def preview_cards(review, day):
    """Filter the displayed choices in the lookup worker. Submission checks them again."""
    cards = []
    for entry in entries(review, day):
        photos = entry.photos
        if entry.photo_target:
            try:
                photos = api.missing_photos(review, entry.photo_target, photos)
                reason = "" if photos else "餐食照片已齐全，无需补传"
            except CrmError as exc:
                photos, reason = (), str(exc)
            if reason:
                entry = replace(entry, blocked=f"跟进 #{entry.photo_target.id}　{reason}",
                                hint="", photo_target=None)
        cards.append((entry, photos))
    return cards


def _measurement_entry(review, day, item, number):
    text = api.measurement(review, item)

    def blocked(reason):
        return Entry("测量", number, text, (), reason, False)

    if item.get("lead_id") not in (None, day.lead):
        return blocked("客户 ID 不一致，请返回核对")
    previous = _existing(day, text, measurement=True)
    mid = item["source_id"]
    msg = review.data["messages"][mid - 1]
    sources = (mid,) if (not previous and msg.get("photo_sha256")
                         and msg.get("photo_kind") != "餐食") else ()
    try:
        value = health.reading(review, item, day.date)
    except (ValueError, OverflowError):
        return blocked("无法确定时间，请补填实测时间并重新确认")
    if not value:
        return blocked("没有可提交的测量值，请返回核对")
    if value.at not in day.vital_times:
        return blocked("尚未查询该时刻的血压表，请刷新")
    try:
        saved = health.existing(day.health_rows, value)
    except CrmError as exc:
        return blocked(str(exc))
    origin = "实测时间" if item.get("measured_at") else "按微信消息时间"
    when = value.at.split("+")[0].removesuffix(".000").replace("T", " ")
    if when.endswith(":00") and len(when) == 19:
        when = when[:-3]
    hint = f"{origin}　{when}（北京时间）"
    if saved and previous:
        return blocked(f"{previous}，血压表 #{saved} 已有")
    if saved:
        hint += f"　血压表 #{saved} 已有，仅保存跟进"
    elif previous:
        hint += f"　{previous}，仅补血压表"
    return Entry("测量", number, text, sources, needs_service=not previous,
                 vital=None if saved else value, hint=hint)


def appendable(day):
    """Measurements and previously mixed records cannot receive order updates."""
    return tuple(r for r in day.records if r.actor == day.owner and not alerts.is_daily(r.note)
                 and r.request != alerts.day_key(day) and not from_message(r.note)
                 and not re.search(r"(?:血压|心率|脉搏|体温)\s*[:：]?\s*\d", r.note))


def _can_backfill(day, row, menu):
    # A photo-only repair on our own keyed, joined menu must keep the full note.
    return row in appendable(day) or (
        row.actor == day.owner and row.request == menu.key
        and row.note.startswith(f"微信菜单 {menu.clock}　") and "\n测量　" in row.note
    )


def validate(day, selection):
    entry, photos, old = selection.entry, selection.photos, selection.target
    if entry.blocked:
        raise CrmError(entry.blocked)
    if entry.kind == "异常":
        if (not entry.alert_key or old or photos or entry.vital or selection.join_order is not None
                or entry.menu_key or not entry.needs_service):
            raise CrmError("异常只保存到独立跟进，不附带照片或新增测量。")
        return
    if alerts.is_daily(selection.addition):
        raise CrmError("请使用异常跟进核对入口。")
    if selection.join_order is not None and (
            entry.kind != "测量" or not entry.needs_service
            or type(selection.join_order) is not int or selection.join_order < 0):
        raise CrmError("只能为待保存的测量选择关联工单。")
    if entry.photo_target:
        if old != entry.photo_target or not entry.menu_key:
            raise CrmError("补传只能保存到已匹配的原跟进。")
        if not photos:
            raise CrmError("请至少勾选一张待补传的餐食照片。")
    elif old and (entry.kind != "工单" or old not in appendable(day)):
        raise CrmError("仅工单可以追加至不含测量的原跟进。")
    if len(set(photos)) != len(photos) or not set(photos).issubset(entry.photos):
        raise CrmError("只能上传本条已确认记录的关联图片。")
    if not entry.needs_service:
        if not entry.vital or entry.kind != "测量" or photos or old:
            raise CrmError("已有跟进不可重复提交或追加照片。")
        return
    if old and entry.review_id:
        raise CrmError("旧跟进无法核对时间，请核对后单独新建。")
    return api.validate(day, old, selection.addition, len(photos), menu_key=entry.menu_key)


def pending(choices):
    return tuple(dict.fromkeys(s.entry.vital for s in choices if s.entry.vital))


@dataclass(frozen=True)
class Followup:
    change: api.Change
    members: tuple[Entry, ...]


def _same_day(msg, day):
    return (msg.get("export_day") in (None, day.date)
            and message_day(msg["time"], day.date) in (day.date, day.date[5:]))


def order_clocks(review, day):
    """Count *all* orders for ambiguity, even those not checked in this preview."""
    clocks = {}
    messages = review.data["messages"]
    for order in review.data["orders"]:
        sources = [messages[i - 1] for i in sorted(order["source_ids"])]
        if not all(_same_day(msg, day) for msg in sources):
            continue
        menu = menu_sync.source(day, order, messages)
        try:
            clock = menu.clock if menu else health.source_time(day.date, sources[0]["time"])[11:16]
        except (ValueError, OverflowError):
            clock = ""
        clocks[order["index"]] = clock
    return clocks


def _destination(review, day, choice, clocks, available):
    """Match on the WeChat divider, keeping explicit measurement times intact."""
    item = review.data["vital_signs"][choice.entry.number - 1]
    at = health.reading(review, item, day.date).at
    source = review.data["messages"][item["source_id"] - 1]
    same_day = at[:10] == day.date and _same_day(source, day)
    if choice.join_order is not None:
        if choice.join_order == 0:
            return ("separate", choice.entry.number)
        if not same_day or choice.join_order not in available:
            raise CrmError(f"{choice.entry.title} 请勾选对应的同日新建工单，或改为单独跟进。")
        return ("order", choice.join_order)
    if same_day:
        try:
            clock = health.source_time(day.date, source["time"])[11:16]
        except (ValueError, OverflowError):
            clock = ""
        matches = [n for n, t in clocks.items() if len(clocks) == 1 or (clock and clock == t)]
        if len(matches) == 1 and matches[0] in available:
            return ("order", matches[0])
    return ("health", at)


def _joined_note(day, members):
    first = members[0]
    if len(members) == 1:
        return first.addition
    lines = [first.addition] if first.entry.kind == "工单" else []
    values = {}
    for choice in members:
        if choice.entry.kind != "测量":
            continue
        when, _, fields = choice.entry.note.partition("　")
        if when.startswith("微信 "):
            when = "微信 " + health.source_time(day.date, when[3:])[11:16]
        values.setdefault(when, []).append(fields)
    for when, fields in values.items():
        lines.append("测量　" + when + "　" + "，".join(fields))
    return "\n".join(lines)


def plan(review, day, choices):
    """Shared by both previews and recomputed on the frozen review before writing."""
    if review.data["customer_name"] != day.group:
        raise CrmError("群名不匹配，请重新核对。")
    clocks = order_clocks(review, day)
    groups = {}
    available = set()
    seen = set()
    for choice in choices:
        validate(day, choice)
        if not choice.entry.needs_service:
            continue
        if choice.identity in seen:
            raise CrmError("内容或追加目标重复，请取消一项或选择新建。")
        seen.add(choice.identity)
        if choice.entry.kind == "工单":
            n = choice.entry.number
            groups["order", n] = [choice]
            if n in clocks and not choice.target:
                available.add(n)
    health.validate_pending(day.vital_times, day.health_rows, pending(choices))
    for choice in choices:
        if choice.entry.kind == "测量" and choice.entry.needs_service:
            key = _destination(review, day, choice, clocks, available)
            groups.setdefault(key, []).append(choice)

    result = []
    for members in groups.values():
        first = members[0]
        photos = tuple(mid for s in members for mid in s.photos)
        note = _joined_note(day, members)
        if len(members) > 1:
            if len(set(photos)) != len(photos):
                raise CrmError(f"{first.entry.title} 合并后有重复照片，请取消重复勾选。")
            if api.units(note) > api.MAX_NOTE or len(photos) > api.MAX_PHOTOS:
                raise CrmError(f"{first.entry.title} 合并后 {api.units(note)}/240 字，"
                               f"{len(photos)}/6 张照片。请将部分测量改为单独跟进或减少照片。")
            api.validate(day, None, note, len(photos), menu_key=first.entry.menu_key)
        change = api.Change(first.target, note, photos, first.entry.menu_key)
        result.append(Followup(change, tuple(s.entry for s in members)))
    selected = tuple(s.entry for s in choices if s.entry.kind == "异常")
    if selected:
        records = alerts.existing(day)
        old = records[0] if len(records) == 1 else None
        note = alerts.merged(old, [e.note for e in selected])
        api.validate(day, old, note, 0)
        result.append(Followup(api.Change(old, note, ()), selected))
    return result


def submit(review, day, selections, cache):
    """Re-read confirmation flags and evidence before any media or database write."""
    if not selections:
        raise CrmError("没有待提交的已确认记录。")
    try:
        saved = Review.load(review.file)
    except (OSError, ValueError, TypeError, RecursionError):
        raise CrmError("无法读取本机记录，请重新打开。") from None
    if saved.stamp != review.stamp or saved.data["customer_name"] != day.group:
        raise CrmError("本机记录已改变，请重新核对。")
    allowed = set(entries(saved, day))
    seen = set()
    for choice in selections:
        if choice.entry not in allowed or choice.entry in seen:
            raise CrmError("提交内容已变化，请重新核对已确认记录。")
        seen.add(choice.entry)
    operations = [group.change for group in plan(saved, day, selections)]
    return api.write_records(saved, day, operations, cache, pending(selections))
