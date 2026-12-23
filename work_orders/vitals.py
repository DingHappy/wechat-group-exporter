"""Local measurement drafts. The message time is evidence, not a measurement timestamp."""
import math
import re
import unicodedata
from datetime import datetime

PRESSURE = re.compile(
    r"(?:(?:血压|bp)\s*(?:是|为|值为?)?\s*[:=]?\s*(\d{2,3})\s*[/／]\s*(\d{2,3})"
    r"|(?:收缩压|高压|sys)\s*[:=]?\s*(\d{2,3})\s*(?:mmhg|毫米汞柱)?"
    r"[\s,、;]*(?:舒张压|低压|dia)\s*[:=]?\s*(\d{2,3})"
    r"|(?<![\d/.])(\d{2,3})\s*/\s*(\d{2,3})\s*(?:mmhg|毫米汞柱))"
    r"(?![\d./])", re.I)
TEMPERATURE = re.compile(
    r"(?:体温|腋温|额温|耳温|口温|肛温|体温计|测温)\s*(?:是|为|值为?)?\s*[:=]?\s*"
    r"(\d{2}(?:\.\d)?)(?![\d.]|\s*(?:°?\s*f|华氏))", re.I)
HEART_RATE = re.compile(
    r"(?:心率|脉搏(?:次数)?|脉率|心跳|(?<![a-z])(?:hr|pul(?:se)?|heart\s*rate))"
    r"\s*(?:是|为|值为?)?\s*(?:(?:次\s*)?/\s*(?:分|min)|bpm)?\s*[:=]?\s*"
    r"(\d{2,3})(?![\d.:]|\s*(?:[-~～至]|/\s*\d|%|°|℃))", re.I)


def valid_pressure(high, low):
    return type(high) is int and type(low) is int and 0 < low < high <= 32767


def valid_temperature(value):
    return (type(value) in (int, float) and 0 < value < 1000
            and math.isfinite(value) and round(value, 1) == value)


def valid_heart_rate(value):
    return type(value) is int and 0 < value <= 999


def reading(high=None, low=None, temperature=None, heart_rate=None):
    return dict(systolic_mmhg=high, diastolic_mmhg=low, temperature_c=temperature,
                heart_rate_bpm=heart_rate)


def from_message(text):
    """Require measurement language. Keep repeated observations in source order."""
    text = unicodedata.normalize("NFKC", text)
    result = []
    for segment in re.split(r"[;。]|(?:复测|第二次|再次测量)", text):
        if re.search(r"示例|举例|目标|阈值|参考|正常范围|[?？吗]|是不是|是否|大约|如果|假设|不超过|不要超过|不得超过", segment):
            continue
        values = []
        for match in PRESSURE.finditer(segment):
            high, low = [int(n) for n in match.groups() if n]
            if valid_pressure(high, low):
                values.append((match.start(), reading(high, low)))
        for match in TEMPERATURE.finditer(segment):
            value = float(match[1])
            if valid_temperature(value):
                values.append((match.start(), reading(temperature=value)))
        for match in HEART_RATE.finditer(segment):
            rate = int(match[1])
            if valid_heart_rate(rate):
                values.append((match.start(), reading(heart_rate=rate)))
        # A second value for the same measurement or a new time starts another record.
        current = None
        previous = 0
        for pos, value in sorted(values, key=lambda v: v[0]):
            fields = {k: v for k, v in value.items() if v is not None}
            if (current is None or any(current[k] is not None for k in fields)
                    or re.search(r"上午|下午|晚上|早上|中午|凌晨|\d:\d|昨天|今天|\n",
                                 segment[previous:pos])):
                current = reading()
                result.append(current)
            current.update(fields)
            previous = pos
    return result


def draft(source_id, values, origin):
    return dict(values, source_id=source_id, origin=origin, lead_id=None,
                measured_at=None, preview_status="待核实")


def evidence_ids(item):
    """The primary source supplies the photo and default time, even for a text-first pair."""
    sources = (item["source_id"],)
    return sources + (item["text_source_id"],) if "text_source_id" in item else sources


def _measurement_line(item, messages):
    """Render validated readings without inferring a measurement time from WeChat."""
    source = messages[item["source_id"] - 1]
    if item.get("measured_at"):
        when = "实测 " + datetime.fromisoformat(item["measured_at"]).strftime("%m月%d日 %H:%M")
    elif source["time"] and len(source["time"]) <= 32:
        when = "微信消息 " + source["time"]
    else:
        when = f"消息 {item['source_id']:02d}"
    if item.get("text_source_id"):
        when += "（图文合并）"
    fields = []
    if item["systolic_mmhg"] is not None and item["diastolic_mmhg"] is not None:
        fields.append(f"血压 {item['systolic_mmhg']}/{item['diastolic_mmhg']} mmHg")
    if item.get("heart_rate_bpm") is not None:
        fields.append(f"心率 {item['heart_rate_bpm']} 次/分")
    if item["temperature_c"] is not None:
        fields.append(f"体温 {item['temperature_c']} ℃")
    return f"{when} · {'，'.join(fields)}（{item['preview_status']}）"


def update_summary(data):
    """Keep the service narrative separate so edits cannot leave stale readings."""
    base = data.setdefault("service_summary", data["summary"])
    items = data.get("vital_signs", [])
    if not items:
        data["summary"] = base
        return
    lines = [base if len(base) <= 2400 else base[:2399] + "…"]
    length = len(lines[0])
    for i, item in enumerate(items):
        line = _measurement_line(item, data["messages"])
        if length + 1 + len(line) > 2960:
            lines.append(f"另有 {len(items) - i} 次测量，详见测量列表。")
            break
        lines.append(line)
        length += len(line) + 1
    data["summary"] = "\n".join(lines)


def preview_line(data):
    """Keep a complete reading visible even when the service text needs collapsing."""
    text = data["summary"]
    if len(text) <= 108 and text.count("\n") <= 1:
        return text
    items = data.get("vital_signs", [])
    if not items or not data.get("service_summary"):
        return text.replace("\n", " ")[:100] + "…"
    service = " ".join(data["service_summary"].split())
    visible = service if len(service) <= 50 else service[:49] + "…"
    first = _measurement_line(items[0], data["messages"])
    extra = f" 等 {len(items)} 次测量" if len(items) > 1 else ""
    return f"{visible}\n{first}{extra}"


def validate_reading(item):
    high, low, temp = (item.get(k) for k in ("systolic_mmhg", "diastolic_mmhg", "temperature_c"))
    rate = item.get("heart_rate_bpm")
    if rate is not None and not valid_heart_rate(rate):
        raise ValueError("心率请填写最多三位的正整数，单位为次/分。")
    if high is not None or low is not None:
        if not valid_pressure(high, low):
            raise ValueError("高压、低压要成对填写正整数，请核对高低压顺序。")
    elif temp is None and rate is None:
        raise ValueError("请填写血压、体温或心率中的至少一项。")
    if temp is not None and not valid_temperature(temp):
        raise ValueError("请用摄氏度填写体温，最多一位小数。")
    lead = item.get("lead_id")
    if lead is not None and not (type(lead) is int and 0 < lead < 2**63):
        raise ValueError("潜客 ID 应为正整数，未匹配时请留空。")
    at = item.get("measured_at")
    if at is not None:
        try:
            if not isinstance(at, str) or len(at) > 40 or datetime.fromisoformat(at).tzinfo is None:
                raise ValueError
        except ValueError:
            raise ValueError("实测时间需包含日期、时分和时区，例如 2026-01-01 08:30+08:00。") from None
