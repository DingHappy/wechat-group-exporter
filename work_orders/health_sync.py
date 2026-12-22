"""Plan append-only health inserts from confirmed measurements. No pulse column."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import re
import unicodedata

from crm import CrmError

BJ = timezone(timedelta(hours=8))


def instant(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError
    return dt.astimezone(BJ).isoformat(timespec="milliseconds")


def source_time(day, label):
    """Use only a complete time marker. Never take the time from a chat bubble."""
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
    dt = datetime.combine(date.fromisoformat(day), time(hour, minute), tzinfo=BJ)
    return dt.isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class Reading:
    at: str
    high: int | None
    low: int | None
    temp: float | None

    def payload(self, lead, actor):
        return dict(lead_id=lead, measured_at=self.at, systolic_mmhg=self.high,
                    diastolic_mmhg=self.low, temperature_c=self.temp,
                    created_by_site_user_id=actor, updated_by_site_user_id=actor)


@dataclass(frozen=True)
class Stored:
    id: int
    reading: Reading
    creator: int | None
    editor: int | None


def reading(review, item, day):
    if item["systolic_mmhg"] is None and item["temperature_c"] is None:
        return None
    if item.get("measured_at"):
        at = instant(item["measured_at"])
    else:
        msg = review.data["messages"][item["source_id"] - 1]
        at = source_time(day, msg["time"])
    return Reading(at, item["systolic_mmhg"], item["diastolic_mmhg"], item["temperature_c"])


def fetch(graphql, lead, times):
    """Read only this lead's relevant times, including pre-existing manual entries."""
    query = """query ConfirmedMeasurements($lead:bigint!, $times:[timestamptz!]!, $after:bigint!){
      rows:auth_crm_lead_vital_signs(where:{lead_id:{_eq:$lead},measured_at:{_in:$times},
          id:{_gt:$after}},order_by:{id:asc},limit:100){
        id lead_id measured_at systolic_mmhg diastolic_mmhg temperature_c
        created_by_site_user_id updated_by_site_user_id
      }
    }"""
    rows = []
    after = 0
    try:
        while times:
            page = graphql(query, dict(lead=lead, times=times, after=after))["rows"]
            if not isinstance(page, list):
                raise ValueError
            if not page:
                break
            for item in page:
                at = instant(item["measured_at"])
                if int(item["lead_id"]) != lead or at not in times or int(item["id"]) <= after:
                    raise ValueError
                after = int(item["id"])
                temp = item["temperature_c"]
                value = Reading(at, item["systolic_mmhg"], item["diastolic_mmhg"],
                                None if temp is None else float(temp))
                rows.append(Stored(after, value, item["created_by_site_user_id"],
                                   item["updated_by_site_user_id"]))
    except (TypeError, KeyError, ValueError, AttributeError, OverflowError):
        raise CrmError("健康表返回数据不完整，无法安全查重。") from None
    return tuple(rows)


def existing(rows, value):
    """Ignore unrelated readings but never overwrite a conflicting or partial match."""
    for row in rows:
        r = row.reading
        if (r.at == value.at and (value.high is None or (r.high, r.low) == (value.high, value.low))
                and (value.temp is None or r.temp == value.temp)):
            return row.id
    if any(r.reading.at == value.at and (
            (value.high is not None and r.reading.high is not None)
            or (value.temp is not None and r.reading.temp is not None)) for r in rows):
        raise CrmError("同一时刻已有不同或不完整的读数，请核对实测时间和数值。")
    return None


def validate_pending(times, rows, values):
    """Block overlapping local readings, stale plans and unchecked timestamps."""
    checked = list(rows)
    for value in values:
        if value.at not in times:
            raise CrmError("尚未核对该测量时间，请刷新。")
        if existing(checked, value) is not None:
            raise CrmError("血压表或本批次已有该测量，请刷新核对。")
        checked.append(Stored(0, value, None, None))
