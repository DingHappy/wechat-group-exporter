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
