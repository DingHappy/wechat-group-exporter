"""Explicit CRM follow-up preview and guarded writes. No automatic synchronization."""
import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import http.client
import io
import json
import re
from typing import NamedTuple
from urllib.parse import urlsplit
import uuid

from PIL import Image, ImageOps

import crm
from crm import CrmError
from work_orders import alerts, daily, health_sync as health, intake, menu_sync
from work_orders.photo_review import image_bytes
from work_orders.vitals import evidence_ids

BJ = timezone(timedelta(hours=8))
BUCKET = "health-1309172277.cos.ap-shanghai.myqcloud.com"
MAX_NOTE = 240
MAX_PHOTOS = 6
ALERT_STATUS = "abnormal"
STALE = "客户、负责人、跟进或测量记录有变化，请刷新后重新选择。"
UNCERTAIN = "尚未确认写入结果，请先刷新当天记录核对，避免重复提交。"


class RequestConflict(CrmError):
    """The CRM has already reserved the submitted request ID."""


def units(text):
    return len(text.encode("utf-16-le")) // 2


def source_date(review):
    """Only use an attested single-day export. Never infer from menu text or Mac time."""
    from chat_history import exports
    import openpyxl

    data = review.data
    days = set()
    for _, path, name, count, _ in exports(review.file.parent.parent)[0]:
        if name != data["customer_name"] or count != len(data["messages"]):
            continue
        try:
            group, rows = intake.load_chat(path, include_photos=True)
            if group != name or len(rows) != count or not all(
                    all(a.get(k) == b.get(k) for k in ("time", "sender", "text", "photo"))
                    for a, b in zip(rows, data["messages"])):
                continue
            book = openpyxl.load_workbook(path, read_only=True, data_only=True, keep_links=False)
            try:
                match = re.search(r"仅当日（(\d{4}-\d\d-\d\d)）", str(book.active["A2"].value))
                if match:
                    days.add(date.fromisoformat(match[1]))
            finally:
                book.close()
        except Exception:  # An unrelated damaged workbook cannot supply the date.
            continue
    return days.pop() if len(days) == 1 else None


def summary(review, number):
    if not number:
        return ""
    order = review.order(number)
    lines = [order["title"] + ("　" + order["requester_name"] if order["requester_name"] else ""),
             order["work_description"], order["follow_up"]]
    reserved = {mid for v in review.data.get("vital_signs", []) for mid in evidence_ids(v)}
    replies = [m for m in review.progress(number) if m["id"] not in reserved]
    if replies:
        lines.append("后续进展")
        lines.extend(" ".join((m["time"], m["sender"], m["text"])).strip() for m in replies)
    return "\n".join(x.strip() for x in lines if x.strip())


def measurement(review, item):
    msg = review.data["messages"][item["source_id"] - 1]
    when = "微信 " + msg["time"] if msg["time"] else "测量"
    if item.get("measured_at"):
        dt = datetime.fromisoformat(item["measured_at"]).astimezone(BJ)
        when = dt.strftime("%m-%d %H:%M")
        if dt.second or dt.microsecond:
            when += dt.strftime(":%S")
        if dt.microsecond:
            when += f".{dt.microsecond // 1000:03d}"
    fields = []
    if item["systolic_mmhg"] is not None:
        fields.append(f"血压 {item['systolic_mmhg']}/{item['diastolic_mmhg']} mmHg")
    if item.get("heart_rate_bpm") is not None:
        fields.append(f"心率 {item['heart_rate_bpm']} 次/分")
    if item["temperature_c"] is not None:
        fields.append(f"体温 {item['temperature_c']} ℃")
    return when + "　" + "，".join(fields)


@dataclass(frozen=True)
class Record:
    id: int
    actor: int
    name: str
    version: int
    note: str
    photos: tuple
    request: str
    status: str | None = None
    deleted_at: str | None = None


class Change(NamedTuple):
    target: Record | None
    note: str
    photos: tuple
    menu_key: str = ""
    restore: bool = False
    daily: bool = False


@dataclass(frozen=True)
class Day:
    group: str
    date: str
    lead: int
    owner: int
    name: str
    records: tuple
    vital_times: tuple = ()
    health_rows: tuple = ()
    deleted: tuple = ()


@dataclass(frozen=True)
class Receipt:
    services: tuple
    health: tuple
    added_photos: int = 0
    photo_targets: tuple = ()
    restored: tuple = ()

    def summary(self):
        parts = []
        if self.restored:
            parts.append("已恢复原跟进 " + "、".join(f"#{rid}" for rid in self.restored))
        if self.added_photos:
            ids = "、".join(f"#{rid}" for rid in self.photo_targets)
            parts.append(f"已补传并回查 {self.added_photos} 张餐食照片　·　原跟进 {ids}")
        others = tuple(row for row in self.services if row.id not in self.photo_targets)
        if self.added_photos and not others and not self.health:
            return parts[0] + "　·　未新建跟进"
        for label, rows in (("跟进", others), ("血压表", self.health)):
            if rows:
                ids = "、".join(f"#{r.id}" for r in rows[:4])
                parts.append(f"{label} {len(rows)} 条 {ids}" + (" 等" if len(rows) > 4 else ""))
        return ("" if self.added_photos else "已回查核对　") + "　·　".join(parts)


def graphql(query, variables, *, writing=False):
    kind, token = crm.configured()
    headers = {"Content-Type": "application/json"}
    if kind == "bearer":
        headers["Authorization"] = "Bearer " + token
    else:
        headers["x-hasura-admin-secret"] = token
    conn = http.client.HTTPSConnection(crm.HOST, timeout=15)
    try:
        body = json.dumps(dict(query=query, variables=variables)).encode()
        conn.request("POST", crm.PATH, body, headers)
        res = conn.getresponse()
        if res.status != 200:
            raise ValueError
        result = json.loads(res.read(2 ** 20))
        if (writing and isinstance(result, dict) and result.get("errors")
                and "crm_service_records_actor_site_user_id_request_id_key"
                in str(result["errors"])):
            raise RequestConflict("跟进标识已被占用，可能已有记录或记录已删除。请重新查重，勿重复提交。")
        if not isinstance(result, dict) or result.get("errors") or not isinstance(result.get("data"), dict):
            raise ValueError
        return result["data"]
    except (ValueError, OSError, http.client.HTTPException, RecursionError):
        raise CrmError(UNCERTAIN if writing else "无法查询 CRM 记录，请检查网络和读表权限。") from None
    finally:
        conn.close()


def photo_list(value):
    if isinstance(value, str) and value.startswith("{") and value.endswith("}"):
        value = next(csv.reader([value[1:-1]], escapechar="\\", strict=True), [])
    if not isinstance(value, list) or any(not isinstance(x, str) or not x for x in value):
        raise ValueError
    return tuple(value)


def array(values):
    return "{" + ",".join(json.dumps(x, ensure_ascii=False) for x in values) + "}"


def lookup(group, day, *, vital_times=(), with_status=False):
    """Match the whole name, including punctuation. Read services by day and health data by instant."""
    if date.fromisoformat(day) > datetime.now(BJ).date():
        raise CrmError("跟进日期不能晚于北京时间今天。")
    lead_id = crm.lookup(group)
    base = """query FollowupDay($id:bigint!, $date:date!, $after:bigint!) {
      lead:auth_crm_leads(where:{id:{_eq:$id}},limit:1){
        service_group_name owner_site_user_id stage site_user{id status real_name}
      }
      records:auth_crm_service_records(where:{lead_id:{_eq:$id},service_date:{_eq:$date},
        id:{_gt:$after}},limit:30,order_by:{id:asc}){
        id actor_site_user_id actor_name_snapshot version note photos deleted_at request_id %s
      }
    }""" % ("status" if with_status else "")
    records = []
    after = 0
    try:
        while True:
            data = graphql(base, dict(id=lead_id, date=day, after=after))
            lead, = data["lead"]
            user = lead["site_user"]
            if (lead["service_group_name"] != group or lead["stage"] == "archived" or not user
                    or not user["id"] or user["id"] != lead["owner_site_user_id"]
                    or user["status"] != "active" or not (user["real_name"] or "").strip()):
                raise CrmError("请核对完整群名及客户负责人，归档客户或无有效负责人的客户无法提交。")
            if after and owner != user:
                raise CrmError(STALE)
            owner = user
            if not data["records"]:
                break
            for r in data["records"]:
                if int(r["id"]) <= after or len(records) >= 500:
                    raise CrmError("当天记录不完整，无法提交。")
                after = int(r["id"])
                records.append(Record(after, r["actor_site_user_id"], r["actor_name_snapshot"],
                                      r["version"], r["note"], photo_list(r["photos"]), r["request_id"],
                                      r["status"] if with_status else None, r["deleted_at"]))
        active = tuple(r for r in reversed(records) if r.deleted_at is None)
        removed = tuple(r for r in reversed(records) if r.deleted_at is not None)
        return Day(group, day, lead_id, owner["id"], owner["real_name"].strip()[:100],
                   active, tuple(vital_times), health.fetch(graphql, lead_id, vital_times), removed)
    except (TypeError, ValueError, KeyError, csv.Error):
        raise CrmError("跟进记录不完整，请刷新后核对。") from None


def validate(day, old, addition, count, *, menu_key=""):
    if old and (old not in day.records or old.actor != day.owner):
        raise CrmError("只能追加到当前负责人录入的跟进。可选择新建。")
    if not addition and (not old or not count):
        raise CrmError("请填写跟进内容或勾选测量。")
    if count + (len(old.photos) if old else 0) > MAX_PHOTOS:
        raise CrmError("含原照片最多 6 张，请减少本次勾选。")
    if alerts.is_daily(addition):
        if menu_key or count or not alerts.can_extend(day, old, addition):
            raise CrmError("当天异常跟进已变化或无法唯一核对，请刷新后再试。")
        if units(addition) > MAX_NOTE:
            raise CrmError(f"当天异常跟进共 {units(addition)} 字，超过 240 字，请减少勾选。")
        return addition
    if old and (alerts.is_daily(old.note) or old.request == alerts.day_key(day)):
        raise CrmError("异常跟进不能追加工单、测量或照片。")
    if menu_key and not addition:
        if menu_sync.originals(day, menu_key) != (old,):
            raise CrmError("无法唯一匹配原菜单跟进，已停止补传。")
        return old.note
    note = old.note if old else ""
    if addition:
        if menu_key:
            if menu_sync.originals(day, menu_key):
                raise CrmError("该条微信菜单已提交，请刷新。")
        elif not old and any(r.note.strip() == addition for r in day.records):
            raise CrmError("当天已有相同内容，请核对原跟进记录。")
        if old and addition in old.note:
            raise CrmError("本次内容已在原记录中，请勿重复追加。")
        note += ("\n" if note else "") + addition
    if units(note) > MAX_NOTE:
        raise CrmError("备注超过 240 字，请精简本次内容或选择新建。")
    return note


def checked_note(day, change):
    """Check the actual write, including the full replacement shown for daily summaries."""
    old = change.target
    text = change.note.strip()
    count = len(change.photos)
    if change.restore:
        if (not old or old not in day.deleted or not old.deleted_at or not old.request
                or old.actor != day.owner or any(r.request == old.request for r in day.records)
                or sum(r.request == old.request for r in day.deleted) != 1):
            raise CrmError("已删除跟进或负责人有变化，无法恢复，请刷新。")
    elif old and old.deleted_at is not None:
        raise CrmError("已删除的跟进需要单独勾选「恢复并更新」。")
    if not old:
        key = change.menu_key or new_row(day, text, [])["request_id"]
        for row in day.deleted:
            if row.request == key:
                raise CrmError(f"跟进 #{row.id} 已删除，未新建。请刷新后核对是否恢复。")
    if not change.daily and not change.restore:
        return validate(day, old, text, count, menu_key=change.menu_key)
    if change.daily:
        daily.validate(day, old, text, change.menu_key)
    elif old.request == alerts.day_key(day):
        if (count or change.menu_key or not alerts.is_daily(old.note)
                or alerts.existing(day) or alerts.merged(old, text.splitlines()[1:]) != text):
            raise CrmError("无法核对已删除的异常跟进。")
    elif text != old.note or alerts.is_daily(text) or change.menu_key != old.request:
        raise CrmError("恢复旧跟进必须保留原编号和原备注。")
    if not text or units(text) > MAX_NOTE:
        raise CrmError(f"合并后共 {units(text)}/240 字，请精简工单内容或调整勾选。")
    total = count + (len(old.photos) if old else 0)
    if total > MAX_PHOTOS:
        raise CrmError(f"合并后共 {total}/6 张照片，请减少本次勾选。")
    return text


def jpeg(review, mid):
    """Validate the exact source shown to the user. Strip location and other metadata."""
    msg = review.data["messages"][mid - 1]
    try:
        raw = image_bytes(review.file.parent, msg["photo"])
        if hashlib.sha256(raw).hexdigest() != msg["photo_sha256"]:
            raise ValueError
        with Image.open(io.BytesIO(raw)) as image:
            result = io.BytesIO()
            ImageOps.exif_transpose(image).convert("RGB").save(result, format="JPEG", quality=94)
            return result.getvalue()
    except (KeyError, ValueError, OSError, Image.DecompressionBombError, SyntaxError):
        raise CrmError(f"消息 {mid:02d} 的图片已变化或不可用，请重新核对。") from None


def existing_photo_digests(paths, *, strict=False):
    """Check only service photos on the chosen record, with no redirects or credentials."""
    found = set()
    for path in paths:
        if not re.fullmatch(r"upload/service/[a-zA-Z0-9_-]+\.jpg", path):
            if strict:
                raise CrmError("无法核对原照片路径，已停止补传。")
            continue
        conn = http.client.HTTPSConnection(BUCKET, timeout=12)
        try:
            conn.request("GET", "/" + path)
            response = conn.getresponse()
            if response.status == 404 and not strict:
                continue
            if response.status != 200:
                raise ValueError
            limit = 32 * 1024 * 1024
            raw = response.read(limit + 1)
            if not raw or len(raw) > limit or (strict and response.length):
                raise ValueError
            found.add(hashlib.sha256(raw).hexdigest())
        except (OSError, ValueError, http.client.HTTPException):
            raise CrmError("无法核对原照片，请稍后重试。") from None
        finally:
            conn.close()
    return found


def check_existing(paths, digests, *, strict=False):
    if existing_photo_digests(paths, strict=strict) & digests:
        raise CrmError("已选照片已在这条跟进中，请取消重复照片，未上传。")


def missing_photos(review, old, sources):
    """Compare original files and the metadata-free JPEG bytes sent by this app."""
    seen = existing_photo_digests(old.photos, strict=True)
    missing = []
    for mid in sources:
        digests = {review.data["messages"][mid - 1]["photo_sha256"],
                   hashlib.sha256(jpeg(review, mid)).hexdigest()}
        if not seen.intersection(digests):
            missing.append(mid)
        seen.update(digests)
    return tuple(missing)


def upload(data, cache):
    """Upload only a checked image, never send a CRM credential to the media endpoint."""
    digest = hashlib.sha256(data).hexdigest()
    filename = cache.setdefault(digest, "service-" + uuid.uuid4().hex + ".jpg")
    path = "upload/service/" + filename
    boundary = uuid.uuid4().hex
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"'
            '\r\nContent-Type: image/jpeg\r\n\r\n').encode() + data + f"\r\n--{boundary}--\r\n".encode()

    def present():
        conn = http.client.HTTPSConnection(BUCKET, timeout=18)
        try:
            conn.request("GET", "/" + path)
            res = conn.getresponse()
            if res.status == 404:
                return False
            if res.status != 200 or res.read(len(data) + 1) != data:
                raise ValueError
            return True
        finally:
            conn.close()

    try:
        if present():
            return path
        conn = http.client.HTTPSConnection(crm.HOST, timeout=30)
        try:
            conn.request("POST", "/memberapi/users/upload", body,
                         {"Content-Type": "multipart/form-data; boundary=" + boundary})
            res = conn.getresponse()
            if res.status not in (200, 201):
                raise ValueError
            result = json.loads(res.read(65536))
            value = result["data"]
            if result["code"] not in (0, 200):
                raise ValueError
            if isinstance(value, dict) and value.get("key"):
                if value["key"] != path:
                    raise ValueError
            else:
                url = urlsplit(value if isinstance(value, str) else value["url"])
                if url.scheme != "https" or url.netloc != BUCKET or url.path != "/" + path:
                    raise ValueError
        finally:
            conn.close()
        if not present():
            raise ValueError
        return path
    except (OSError, KeyError, TypeError, ValueError, http.client.HTTPException, RecursionError):
        raise CrmError("照片上传或校验失败，未写跟进。可能已有图片上传，请在本窗口重试。") from None


APPEND = """mutation AppendFollowup($id:bigint!,$lead:bigint!,$owner:Int!,$date:date!,
        $version:Int!,$before:String!,$photos:_text!,$changes:auth_crm_service_records_set_input!){
  write:update_auth_crm_service_records(where:{id:{_eq:$id},lead_id:{_eq:$lead},
    actor_site_user_id:{_eq:$owner},deleted_at:{_is_null:true},service_date:{_eq:$date},
    crm_lead:{owner_site_user_id:{_eq:$owner}},version:{_eq:$version},
    note:{_eq:$before},photos:{_eq:$photos}},_set:$changes,_inc:{version:1}){returning{id}}
}"""
CREATE = """mutation NewFollowup($record:auth_crm_service_records_insert_input!){
  write:insert_auth_crm_service_records_one(object:$record){id}
}"""


def new_row(day, note, photos, *, menu_key=""):
    # A second click for the same logical note must not create a second service.
    logical = json.dumps([day.group, day.lead, day.date, note], ensure_ascii=False)
    abnormal = alerts.is_daily(note)
    rid = (alerts.day_key(day) if abnormal
           else menu_key or hashlib.sha256(logical.encode()).hexdigest())
    # Leave ordinary follow-ups on the database default. Keep their request hashes unchanged.
    fields = {"status": ALERT_STATUS} if abnormal else {}
    body = dict(action="create", request_id=rid, service_date=day.date, note=note, photos=photos,
                **fields)
    wire = json.dumps(dict(leadId=str(day.lead), body=body), ensure_ascii=False, separators=(",", ":"))
    return dict(lead_id=day.lead, service_date=day.date, actor_site_user_id=day.owner,
                actor_name_snapshot=day.name, note=note, photos=array(photos), request_id=rid,
                request_hash=hashlib.sha256(wire.encode()).hexdigest(), **fields)


def _append_vars(day, old, note, photos):
    changes = dict(photos=array(photos), updated_at=datetime.now(timezone.utc).isoformat())
    if old.deleted_at is not None:
        changes["deleted_at"] = None
    if alerts.is_daily(note):
        changes["status"] = ALERT_STATUS
    if note != old.note:
        changes["note"] = note
    return dict(id=old.id, lead=day.lead, owner=day.owner, date=day.date,
                version=old.version, before=old.note, photos=array(old.photos), changes=changes)


def _write(day, prepared, vitals):
    """Use one mutation for the entire selection. Each alias has its own variables."""
    # Restores must use the guarded filter below even when only one row was selected.
    guarded = any(old and (old.deleted_at or old.request == daily.day_key(day))
                  for old, _, _, _ in prepared)
    if len(prepared) == 1 and not vitals and not guarded:
        old, note, photos, menu_key = prepared[0]
        if old:
            variables = _append_vars(day, old, note, photos)
            rows = graphql(APPEND, variables, writing=True)["write"]["returning"]
            row, = rows
        else:
            record = new_row(day, note, photos, menu_key=menu_key)
            row = graphql(CREATE, dict(record=record), writing=True)["write"]
        return [int(row["id"])], []

    definitions, fields, variables = [], [], {}
    for i, (old, note, photos, menu_key) in enumerate(prepared):
        if old:
            where = dict(id={"_eq": old.id}, lead_id={"_eq": day.lead},
                         actor_site_user_id={"_eq": day.owner}, deleted_at={"_is_null": True},
                         service_date={"_eq": day.date}, version={"_eq": old.version},
                         crm_lead={"owner_site_user_id": {"_eq": day.owner}},
                         note={"_eq": old.note}, photos={"_eq": array(old.photos)})
            if old.deleted_at is not None or old.request == daily.day_key(day):
                where["request_id"] = {"_eq": old.request}
            if old.deleted_at is not None:
                where["deleted_at"] = {"_eq": old.deleted_at}
            definitions.extend([f"$filter{i}:auth_crm_service_records_bool_exp!",
                                f"$changes{i}:auth_crm_service_records_set_input!"])
            variables[f"filter{i}"] = where
            variables[f"changes{i}"] = _append_vars(day, old, note, photos)["changes"]
            fields.append(f"row{i}:update_auth_crm_service_records(where:$filter{i},"
                          f"_set:$changes{i},_inc:{{version:1}}){{returning{{id}}}}")
        else:
            definitions.append(f"$entry{i}:auth_crm_service_records_insert_input!")
            variables[f"entry{i}"] = new_row(day, note, photos, menu_key=menu_key)
            fields.append(f"row{i}:insert_auth_crm_service_records_one(object:$entry{i}){{id}}")
    for i, value in enumerate(vitals):
        definitions.append(f"$vital{i}:auth_crm_lead_vital_signs_insert_input!")
        variables[f"vital{i}"] = value.payload(day.lead, day.owner)
        fields.append(f"health{i}:insert_auth_crm_lead_vital_signs_one(object:$vital{i}){{id}}")
    query = "mutation ConfirmedFollowups(" + ",".join(definitions) + "){" + " ".join(fields) + "}"
    response = graphql(query, variables, writing=True)
    ids = []
    for i, (old, _, _, _) in enumerate(prepared):
        row = response[f"row{i}"]
        if old:
            row, = row["returning"]
        ids.append(int(row["id"]))
    return ids, [int(response[f"health{i}"]["id"]) for i in range(len(vitals))]


def write_records(review, day, operations, cache, vitals=()):
    """Validate every selection before uploading, then re-read all records by ID."""
    if (review.data["customer_name"] != day.group or review.file.is_symlink()
            or review.file.stat().st_mtime_ns != review.stamp):
        raise CrmError("本机记录已改变，请重新打开并核对。")

    def reload_day(**options):
        return lookup(day.group, day.date, vital_times=day.vital_times, **options)

    prepared, targets, required = [], set(), set()
    if vitals:
        required.add("insert_auth_crm_lead_vital_signs_one")
        health.validate_pending(day.vital_times, day.health_rows, vitals)
    buffers = {}
    operations = [Change(*op) for op in operations]
    # A photo-only update must keep its original record and note. Scope its
    # stricter checks to that target, never to a new order in the same batch.
    backfills = {}
    menu_keys = set()
    restored = tuple(op.target.id for op in operations if op.restore and op.target)
    for op in operations:
        old, sources, menu_key = op.target, op.photos, op.menu_key
        note = checked_note(day, op)
        if menu_key:
            if not op.note.strip():
                backfills[old.id] = len(sources)
            if menu_key in menu_keys:
                raise CrmError("同一条微信菜单只能提交一次。")
            menu_keys.add(menu_key)
        identity = ("append", old.id) if old else ("create", menu_key or note)
        if identity in targets:
            raise CrmError("存在相同内容或追加目标，请核对后分别提交。")
        targets.add(identity)
        required.add("update_auth_crm_service_records" if old else "insert_auth_crm_service_records_one")
        for mid in sources:
            if mid not in buffers:
                buffers[mid] = jpeg(review, mid)
        if len({buffers[mid] for mid in sources}) != len(sources):
            raise CrmError("请勿重复勾选同一张照片。")
        prepared.append((old, note, list(old.photos if old else ()), menu_key))
    if not (prepared or vitals) or reload_day() != day:
        raise CrmError(STALE)
    if buffers:
        fields = graphql("query FollowupPermissions {__schema{mutationType{fields{name}}}}", {})
        mutation = fields["__schema"]["mutationType"] or {}
        if not required.issubset({f["name"] for f in mutation.get("fields", [])}):
            raise CrmError("当前 CRM 令牌没有所需写入权限，未上传图片。")
        for op in operations:
            old, sources = op.target, op.photos
            if old and old.photos and sources:
                digests = {review.data["messages"][i-1]["photo_sha256"] for i in sources}
                digests.update(hashlib.sha256(buffers[i]).hexdigest() for i in sources)
                check_existing(old.photos, digests, strict=op.restore or op.daily or old.id in backfills)
        paths = {mid: upload(data, cache) for mid, data in buffers.items()}
        for op, (old, note, photos, _) in zip(operations, prepared):
            photos.extend(paths[mid] for mid in op.photos if paths[mid] not in photos)
            if old and not op.restore and old.note == note and tuple(photos) == old.photos:
                raise CrmError("图片已在这条跟进中，无需重复提交。")
        if reload_day() != day:
            raise CrmError("照片已上传，" + STALE)
    if review.file.stat().st_mtime_ns != review.stamp:
        raise CrmError("本机记录已改变，请重新核对。")
    try:
        ids, health_ids = _write(day, prepared, vitals)
        # Only batches that wrote an alert need access to the new status column.
        has_alert = any(alerts.is_daily(note) for _, note, _, _ in prepared)
        after = reload_day(with_status=True) if has_alert else reload_day()
        if after.lead != day.lead or len(set(ids)) != len(prepared):
            raise ValueError
        records = {r.id: r for r in after.records}
        for rid, (old, note, photos, menu_key) in zip(ids, prepared):
            row = records[rid]
            revised = old and (old.id in backfills or old.id in restored
                               or old.request == daily.day_key(day))
            if (row.deleted_at is not None or row.note != note or row.actor != day.owner
                    or row.photos != tuple(photos)
                    or (alerts.is_daily(note) and (
                        row.request != alerts.day_key(day) or row.status != ALERT_STATUS))
                    or (menu_key and not old and row.request != menu_key)
                    or (old and row.id != old.id)
                    or (revised and (row.request != old.request or row.version != old.version + 1))):
                raise ValueError
        stored = {r.id: r for r in after.health_rows}
        if len(set(health_ids)) != len(vitals):
            raise ValueError
        for rid, value in zip(health_ids, vitals):
            if (stored[rid] != health.Stored(rid, value, day.owner, day.owner)
                    or any(r.id != rid and r.reading == value for r in after.health_rows)):
                raise ValueError
        return Receipt(tuple(records[rid] for rid in ids), tuple(stored[rid] for rid in health_ids),
                       sum(backfills.values()), tuple(backfills), restored)
    except RequestConflict as exc:
        raise CrmError(str(exc) + (" 照片已上传。" if buffers else "")) from None
    except (KeyError, TypeError, ValueError, CrmError):
        raise CrmError(UNCERTAIN + (" 照片已上传。" if buffers else "")) from None
