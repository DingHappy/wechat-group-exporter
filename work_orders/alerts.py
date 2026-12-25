"""Reviewable observations tied to chat evidence, never diagnoses or dispatches."""
from dataclasses import dataclass
import hashlib
import json
import re
import unicodedata

from chat_time import parse_clock
from day_filter import message_day
from work_orders.health_sync import instant
from work_orders.vitals import PRESSURE, evidence_ids, valid_pressure


SYSTOLIC_LIMIT = 140
DIASTOLIC_LIMIT = 90
PRESSURE_RULE = f"高压 ≥ {SYSTOLIC_LIMIT} 或低压 ≥ {DIASTOLIC_LIMIT} mmHg"
SINGLE_PRESSURE = re.compile(
    r"(收缩压|高压|舒张压|低压)(?:为|是|测得|测到|达到|到了|升到|升至)?[:=]?(\d{2,3})"
    r"(?:mmhg|毫米汞柱)?了?$", re.I)
PRESSURE_CONTEXT = re.compile(r"目标|参考|阈值|正常范围|标准|示例|举例|假设|如果|不超过|测试用|更正|误报")


_PATTERNS = {
    "体温变化": r"体温(?:一直|又|有点|明显|突然|持续|在|有些|开始|比昨天|比之前|比早上|比刚才)*"
            r"(?:升温|升高|上升|高了|偏高|升了|升到|升至|上来了|过高|异常)|发(?:高|低)?烧|发热|低热|高热"
            r"|(?:老人|爷爷|奶奶|身体|身上).{0,4}(?:升温|发烫)",
    "食欲下降": r"(?:胃口|食欲)(?:很|不太|太|较|有点|一直|变|越来越)?"
            r"(?:不好|差|不佳|不振|下降|小了|变差|减退|不好转)|(?:胃口|食欲)不太好|没(?:有|啥|什么)?(?:胃口|食欲)"
            r"|吃不(?:下|进)|不想吃(?:饭|东西)|什么都不想吃|不肯吃饭|没吃几口|只吃了?(?:一|两|几)口|厌食",
    "睡眠问题": r"(?:睡眠|睡眠质量|睡得|睡的)(?:很|有点|太|比较|不太|一直)?(?:不好|不太好|差|不安稳|不踏实)"
            r"|睡不(?:着|好|踏实)|失眠|没(?:有)?睡(?:好|着)|(?:整夜|一夜|一宿|昨晚).{0,5}(?:没睡|没合眼|醒了好几次)"
            r"|(?:夜里|半夜|晚上).{0,5}(?:醒了好几次|总醒|老醒|频繁醒|醒来就睡不着)",
    "餐食反馈": r"(?:饭菜|菜品|饭|菜|餐食|汤|味道|口味|午餐|晚餐|早餐|肉|粥).{0,10}"
            r"(?:难吃|不太?好吃|难以下咽|太咸|偏咸|太淡|太辣|太油|太硬|太凉|凉了|没熟|馊了|变质|不新鲜|有异[物味]|不满意|差评|吃不惯|不合(?:口味|胃口))"
            r"|(?:太|很|真|特别)难吃|不合(?:口味|胃口)|吃不惯|咸得吃不下",
    "跌倒受伤": r"摔(?:倒|了(?:一跤|一下)|跤|伤)|跌(?:倒|了一跤|伤)|滑倒|绊倒|磕伤|扭伤|烫伤|撞伤",
    "用药问题": r"漏服|漏吃了?(?:一次|一顿|今天的|早上的)?药|忘(?:了|记|记了)?(?:吃|服)药|(?:药|药片)忘(?:了|记)吃"
            r"|(?:药|药片)(?:吃错|吃多|没吃|漏吃|忘吃|吃完了)|(?:吃错|多吃|没吃|没服|拒绝吃|不肯吃)药|重复服药",
    "身体不适": r"不舒服|不太舒服|身体不适|疼痛|头晕|头疼|头痛|腹痛|肚子疼|胸闷|胸痛|气短|喘不上气"
            r"|呼吸困难|恶心|呕吐|拉肚子|腹泻|便秘|乏力|咳嗽|心慌|意识不清|晕倒|昏倒|呛咳",
    "血压心率反馈": r"(?:血压|心率|心跳|脉搏)(?:有点|特别|明显|一直|突然)?(?:偏高|偏低|过高|过低|升高|太快|太慢|异常|不稳)",
    "送餐异常": r"(?:饭菜|餐食|饭|餐|外卖|菜|送餐).{0,8}(?:没送到|没收到|还没到|未送达|没来|漏送|送错|送晚|送迟|迟到|洒了|撒了|少送)"
            r"|(?:漏送|错送|少送|没送|送错|送漏)(?:了)?(?:午|早|晚)?(?:餐|饭|菜)|送餐员.{0,5}迟到",
    "联系异常": r"联系不上|失联|打不通(?:电话)?|电话.{0,5}(?:没人接|无人接听|一直不接)|敲门.{0,6}(?:没反应|无人回应|没人应)",
    "服务反馈": r"(?:服务|护工|保洁|护理员|阿姨).{0,8}(?:态度差|态度不好|迟到|没来|爽约|不满意|投诉|差评)"
            r"|没人上门|未按时上门|^(?:给个|给了个|这次)?差评$",
    "情绪变化": r"情绪(?:低落|异常|不稳定|很差|不好)|闷闷不乐|一直在哭|突然暴躁",
}
RULES = {kind: re.compile(pattern) for kind, pattern in _PATTERNS.items()}
CATEGORIES = tuple(RULES) + ("其他异常",)
SKIP = re.compile(
    r"如果|假如|万一|假设|举例|例如|比如|示例|测试用|(?:要|需)防止|防范|预防|避免|以免|防摔|注意防|"
    r"要是|是否|有没有|会不会|是不是|怎么样|好不好|难不难|[？?]|[吗么][啊呀呢]?$|"
    r"请问|担心|当心|(?<!不)小心|谨防|留意是否|提醒.{0,12}不要|"
    r"(?:手机|电脑|设备|电池|机器|充电器|温度枪|体温计).{0,5}(?:发热|摔了|摔倒)"
)
NEGATED = re.compile(
    r"(?:没有|并没有|没|未|并非|不是|不曾|否认|无|不会|不再|并未|别|不要|并不|不)"
    r"(?:再|出现|发现|发生|感觉|觉得|说|什么|明显|任何|过|有|感到|特别|那么|太|很|在|过于|明显的)*$"
)
RESOLVED = re.compile(r"已经好了|已好转|已经好转|已恢复|恢复正常|已解决|已纠正|退烧了|误报|说错了|发错了")
PLACEHOLDERS = ("[图文或其他]", "[图片]", "[边界片段]", "引用或附加内容", "查看原图")


def _clauses(text):
    """Keep questions and negations attached to their source clause."""
    text = text.split("引用或附加内容", 1)[0]
    for piece in re.split(r"[\n，,。；;！!]|(?<=[？?])|(?:但是|不过|可是)", text):
        piece = piece.strip()
        if not piece or piece.startswith(PLACEHOLDERS):
            continue
        compact = "".join(unicodedata.normalize("NFKC", piece).split())
        if not SKIP.search(compact) and not RESOLVED.search(compact):
            yield piece, compact


def _positive(text, match):
    prefix = text[max(0, match.start()-14):match.start()]
    suffix = text[match.end():match.end()+9]
    if NEGATED.search(prefix) or re.match(r"(?:了没|了吗|没有|吗|么|时要|的话|的情况吗|的例子|的风险|了怎么办|已缓解|好转)", suffix):
        return False
    if re.search(r"(?:没有|并非|不是|不觉得|并不|不再).{0,5}$", prefix):
        return False
    return not re.search(r"(?:不|没有|不是|不觉得|不太)(?:那么|很|太)?(?:难吃|咸|油|辣|差|硬)"
                         r"|(?:没|未|不会|没有)(?:有)?(?:送错|漏送|送晚|迟到|爽约)", match[0])


def classify(text):
    """Return supported categories and verbatim clauses in transcript order."""
    kinds, quotes = [], []
    for piece, compact in _clauses(text):
        hits = [k for k, pattern in RULES.items()
                if any(_positive(compact, m) for m in pattern.finditer(compact))]
        if hits:
            kinds.extend(hits)
            quotes.append(piece)
    return tuple(dict.fromkeys(kinds)), tuple(dict.fromkeys(quotes))


def model_hints(answer, rows):
    """Keep only grounded model evidence. Never use a model-written note or arbitrary label."""
    hints = answer.get("alerts")
    if not isinstance(hints, list):
        return []
    result = []
    for hint in hints[:500]:
        if not isinstance(hint, dict):
            continue
        n, category, quote = (hint.get(k) for k in ("source_id", "category", "quote"))
        if (type(n) is not int or not 1 <= n <= len(rows) or category not in CATEGORIES
                or not isinstance(quote, str) or not 2 <= len(quote) <= 160):
            continue
        for piece, compact in _clauses(rows[n-1]["text"]):
            if quote not in piece or NEGATED.search(piece.split(quote, 1)[0].strip()):
                continue
            if (re.search(r"不再|并非|已经恢复|并没有|没出现|没发生|不是|否认|已好转", compact)
                    or piece.startswith(("没有", "没发烧", "无不适", "未出现", "并不"))):
                continue
            # Numeric readings are checked locally, including after manual corrections.
            if ((PRESSURE.search(compact) or SINGLE_PRESSURE.search(compact))
                    and not any(rule.search(compact) for rule in RULES.values())):
                continue
            if (re.search(r"体温|测温|额温|腋温|℃|°C", compact) and re.search(r"\d{2}", compact)
                    and not RULES["体温变化"].search(compact)):
                continue
            if re.search(r"(?:胃口|睡眠|食欲|睡得|身体)(?:非常|很|特别|挺)?(?:好|正常|不错)|没有异常|无异常", compact):
                continue
            if category in RULES and RULES[category].search(compact) and not any(
                    _positive(compact, m) for m in RULES[category].finditer(compact)):
                continue
            result.append({"source_id": n, "category": category, "quote": piece})
            break
    return result


DEFAULT_LIMIT = 37.3
HEADER = "【群聊异常跟进】"


def _settings():
    from api_key import KEY_FILE
    from PySide6.QtCore import QSettings
    return QSettings(str(KEY_FILE.parent.parent / "alerts.ini"), QSettings.IniFormat)


def temperature_limit():
    try:
        value = float(_settings().value("temperature", DEFAULT_LIMIT))
        if 30 <= value <= 45:
            return round(value, 1)
    except (TypeError, ValueError, OverflowError):
        pass
    return DEFAULT_LIMIT


def set_limit(value):
    if not 30 <= value <= 45:
        raise ValueError("请核对体温提醒值。")
    settings = _settings()
    settings.setValue("temperature", round(value, 1))
    settings.sync()
    if settings.status() != settings.Status.NoError:
        raise OSError("无法保存提醒设置。")


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def day_key(day):
    return _digest(["wechat-daily-alerts-v1", day.lead, day.date])


def _clock(label):
    if message_day(label) and re.match(r"^(?:\d{1,4}[-年./月]|昨天|前天|昨日|上?周|星期)", label.strip()):
        match = re.search(r"(?:凌晨|早上|上午|中午|下午|晚上)?\s*\d{1,2}[:：]\d{2}\s*$", label)
        if match:
            label = match[0]
    try:
        return parse_clock(label).strftime("%H:%M")
    except ValueError:
        return "时间未显示"


def _pressure_reason(high, low):
    hits = []
    if high is not None and high >= SYSTOLIC_LIMIT:
        hits.append(f"高压≥{SYSTOLIC_LIMIT}")
    if low is not None and low >= DIASTOLIC_LIMIT:
        hits.append(f"低压≥{DIASTOLIC_LIMIT}")
    return "、".join(hits)


def _single_pressure(text):
    """An explicit single value is chat evidence only. Never invent a paired reading."""
    if "压" not in text or PRESSURE_CONTEXT.search(text) or SKIP.search(text):
        return
    if PRESSURE.search(unicodedata.normalize("NFKC", text)):
        return
    parts = []
    for piece, compact in _clauses(text):
        match = SINGLE_PRESSURE.search(compact)
        if not match or not _positive(compact, match):
            continue
        value = int(match[2])
        high = match[1] in ("收缩压", "高压")
        reason = _pressure_reason(value if high else None, None if high else value)
        if reason:
            parts.append(f"{piece}（{reason}）")
    return "，".join(parts)


def _pressure_description(v, text):
    """Quote exactly the matching reading, even if a message also contains a recheck."""
    high, low = v.get("systolic_mmhg"), v.get("diastolic_mmhg")
    if not valid_pressure(high, low):
        return
    reason = _pressure_reason(high, low)
    if not reason:
        return
    origin = "图文合并" if v.get("text_source_id") else v["origin"]
    if origin == "文字" and not v.get("edited_at"):
        body = text.split("引用或附加内容", 1)[0]
        for line in re.split(r"[;；。]", body):
            if PRESSURE_CONTEXT.search(line) or SKIP.search(line) or RESOLVED.search(line):
                continue
            normalized = unicodedata.normalize("NFKC", line)
            for match in PRESSURE.finditer(normalized):
                if [int(n) for n in match.groups() if n] != [high, low]:
                    continue
                if NEGATED.search(normalized[:match.start()].rstrip()):
                    continue
                raw = line[match.start():match.end()] if len(line) == len(normalized) else match[0]
                return f"{' '.join(raw.splitlines())}（{reason}）"
        # Older drafts may have a verified pair in a format the current
        # parser doesn't recognise. Never quote unrelated text instead.
        if (PRESSURE.search(unicodedata.normalize("NFKC", text))
                or PRESSURE_CONTEXT.search(text) or SKIP.search(text) or RESOLVED.search(text)):
            return
    elif origin == "文字":
        origin = "修订"
    return f"{origin}记录血压 {high}/{low} mmHg（{reason}）"


@dataclass(frozen=True)
class Alert:
    source: int
    kind: str
    text: str
    clock: str
    origin: str
    lead: int | None = None
    measured_day: str = ""

    @property
    def line(self):
        return f"{self.clock}　{self.kind}　{self.text}"

    @property
    def key(self):
        return _digest([self.source, self.line, self.origin, self.lead, self.measured_day])

    def confirmed(self, data):
        return data.get("alert_checks", {}).get(self.key) == "已确认"

    def applies(self, day, msg):
        return (msg.get("export_day") in (None, day.date)
                and message_day(msg["time"], day.date) in (day.date, day.date[5:])
                and self.measured_day in ("", day.date))


def find(data):
    """Recompute from the saved evidence, including pre-feature drafts. No history writes."""
    messages = data["messages"]
    hints = {}
    for record in model_hints({"alerts": data.get("alert_hints")}, messages):
        hints.setdefault(record["source_id"], []).append(record)
    limit = temperature_limit()
    values = {}
    paired_sources = set()
    for v in data.get("vital_signs", ()):
        if valid_pressure(v.get("systolic_mmhg"), v.get("diastolic_mmhg")):
            paired_sources.update(evidence_ids(v))
        values.setdefault(v["source_id"], []).append(v)
    observations = []
    for msg in messages:
        mid, text = msg["id"], msg["text"]
        clock = _clock(msg["time"])
        categories, quotes = classify(text)
        categories, quotes = list(categories), list(quotes)
        for hint in hints.get(mid, ()):
            if hint["quote"] not in quotes:
                categories.append(hint["category"])
                quotes.append(hint["quote"])
        # Numeric readings retain the original measurement, not a clinical interpretation.
        numeric = []
        if mid not in paired_sources and (single := _single_pressure(text)):
            numeric.append(Alert(mid, "血压提醒", single, clock, "原话"))
        for v in values.get(mid, ()):
            pressure = _pressure_description(v, text)
            temp = v.get("temperature_c")
            warm = temp is not None and temp >= limit
            if not pressure and not warm:
                continue
            when, measured_day = clock, ""
            if v.get("measured_at"):
                at = instant(v["measured_at"])
                when, measured_day = at[11:16], at[:10]
            origin = v["origin"]
            if origin == "文字" and not list(_clauses(text)):
                continue
            if pressure:
                numeric.append(Alert(mid, "血压提醒", pressure, when, origin,
                                     v.get("lead_id"), measured_day))
            if not warm:
                continue
            desc = f"{origin}记录体温 {v['temperature_c']:.1f} ℃"
            if origin == "文字":
                desc = next((p for p, _ in _clauses(text) if str(v["temperature_c"]) in p), desc)
            if desc in quotes and "体温变化" in categories:
                continue
            numeric.append(Alert(mid, "体温提醒", desc, when, origin, v.get("lead_id"), measured_day))
        if quotes:
            kind = "、".join(dict.fromkeys(categories))
            observations.append(Alert(mid, kind, "，".join(quotes), clock, "原话"))
        observations.extend(numeric)
    # Keep a single row when the very same evidence was captured on overlapping screens.
    unique = {}
    for a in observations:
        msg = messages[a.source-1]
        identity = (msg.get("export_day"), msg["time"], msg["sender"], a.line, a.lead, a.measured_day)
        unique.setdefault(identity, a)
    return tuple(unique.values())


def is_daily(note):
    return note.startswith(HEADER + "\n")


def existing(day):
    return tuple(r for r in day.records if r.request == day_key(day))


def merged(old, lines):
    """Preserve existing lines verbatim and sort new ones by their visible clock."""
    previous = old.note.splitlines()[1:] if old else []
    rows = dict.fromkeys([*previous, *lines])
    return HEADER + "\n" + "\n".join(sorted(rows, key=lambda line: line[:5]))


def can_extend(day, old, note):
    """Only a complete, additive revision of our own daily record is eligible."""
    if not is_daily(note) or existing(day) != ((old,) if old else ()):
        return False
    if old and (old.actor != day.owner or not is_daily(old.note)):
        return False
    lines = note.splitlines()[1:]
    previous = old.note.splitlines()[1:] if old else []
    return (all(re.fullmatch(r"(?:\d\d:\d\d|时间未显示)　[^　]+　.+", line) for line in lines)
            and len(set(previous)) == len(previous)
            and set(previous) < set(lines) and merged(old, lines) == note)
