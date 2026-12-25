"""Per-batch local review files. Changes never call a model or a service."""
import hashlib
import json
import re
import shutil
import os
import tempfile
from datetime import datetime
from pathlib import Path

from work_orders import alerts
from work_orders.photo_review import KINDS, PHOTO, image_bytes, photo_path
from work_orders.vitals import draft, update_summary, validate_reading

FILENAME = "工单记录.json"
PENDING = "待核实"
CONFIRMED = "已确认"
FIELDS = {
    "title": ("工单标题", 120, True),
    "requester_name": ("需求提出人", 256, False),
    "service_type": ("服务类型", 80, True),
    "category": ("事项分类", 60, True),
    "time_mention": ("涉及时间", 80, False),
    "work_description": ("工单内容", 800, True),
    "follow_up": ("后续跟进", 500, False),
}


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def checked_fields(values):
    result = {}
    for key, (label, limit, required) in FIELDS.items():
        text = values.get(key, "")
        if not isinstance(text, str) or len(text) > limit:
            raise ValueError(f"{label}应为不超过 {limit} 字的文字。")
        if required and not text.strip():
            raise ValueError(f"请填写{label}。")
        result[key] = text.strip()
    return result


def validate(data):
    """Validate saved previews, including the original pre-review JSON format."""
    invalid = ValueError("工单记录不完整或格式不正确。")
    if not isinstance(data, dict) or data.get("mode") != "preview_only":
        raise invalid
    checks = data.get("alert_checks", {})
    if not isinstance(checks, dict) or not all(
            isinstance(k, str) and re.fullmatch("[0-9a-f]{64}", k)
            and v in (CONFIRMED, "已忽略") for k, v in checks.items()):
        raise invalid
    if "service_summary" in data:
        base = data["service_summary"]
        if not isinstance(base, str) or not base.strip() or len(base) > 3000:
            raise invalid
    for key, limit in (("customer_name", 240), ("summary", 3000)):
        s = data.get(key)
        if not isinstance(s, str) or not s.strip() or len(s) > limit:
            raise invalid
    messages, orders = data.get("messages"), data.get("orders")
    if (not isinstance(messages, list) or not 1 <= len(messages) <= 500
            or not isinstance(orders, list) or len(orders) > 500):
        raise invalid
    for i, msg in enumerate(messages, 1):
        if (not isinstance(msg, dict) or type(msg.get("id")) is not int or msg["id"] != i
                or not all(isinstance(msg.get(k), str) for k in ("text", "sender", "time"))
                or not msg["text"].strip() or len(msg["sender"]) > 256):
            raise invalid
        if "photo" in msg and (not isinstance(msg["photo"], str) or not PHOTO.fullmatch(msg["photo"])
                               or not isinstance(msg.get("photo_kind"), str)
                               or msg["photo_kind"] not in KINDS):
            raise invalid
        if "photo_sha256" in msg and ("photo" not in msg or not isinstance(msg["photo_sha256"], str)
                                      or not re.fullmatch("[0-9a-f]{64}", msg["photo_sha256"])):
            raise invalid
    vitals = data.get("vital_signs", [])
    if not isinstance(vitals, list) or len(vitals) > 2000:
        raise invalid
    for item in vitals:
        if (not isinstance(item, dict) or type(item.get("source_id")) is not int
                or not 1 <= item["source_id"] <= len(messages)
                or item.get("preview_status") not in (PENDING, CONFIRMED)
                or item.get("origin") not in ("文字", "图片", "手动")):
            raise invalid
        if not {"systolic_mmhg", "diastolic_mmhg", "temperature_c"} <= item.keys():
            raise invalid
        item.setdefault("heart_rate_bpm", None)
        validate_reading(item)
        if "text_source_id" in item:
            text_id = item["text_source_id"]
            if (type(text_id) is not int or not 1 <= text_id <= len(messages)
                    or item["origin"] != "图片" or messages[text_id - 1].get("photo")
                    or not messages[item["source_id"] - 1].get("photo_sha256")):
                raise invalid
    if sum(len(m["text"]) + len(m["time"]) for m in messages) > 60000:
        raise invalid
    seen = set()
    for order in orders:
        if not isinstance(order, dict):
            raise invalid
        # Older batches retain only pseudonyms. Do not guess a name or rewrite the file.
        order.setdefault("requester_name", "")
        index = order.get("index")
        if (type(index) is not int or not 1 <= index <= 500 or index in seen
                or order.get("customer_name") != data["customer_name"]
                or order.get("preview_status") not in (PENDING, CONFIRMED)
                or not order.get("source_ids") or not FIELDS.keys() <= order.keys()):
            raise invalid
        seen.add(index)
        checked_fields(order)
        for key in ("source_ids", "context_ids", "photo_ids"):
            ids = order.get(key, [] if key == "photo_ids" else None)
            if (not isinstance(ids, list) or len(ids) > len(messages)
                    or any(type(n) is not int or not 1 <= n <= len(messages) for n in ids)):
                raise invalid
        photos = order.get("photo_ids", [])
        if (len(photos) != len(set(photos))
                or any(not messages[i-1].get("photo_sha256") for i in photos)):
            raise invalid


def copy_evidence(source, destination, messages):
    copied = set()
    for msg in messages:
        if not msg.get("photo_sha256") or msg["photo"] in copied:
            continue
        try:
            data = image_bytes(source, msg["photo"])
        except (ValueError, SyntaxError) as exc:
            raise OSError("图片已移动或损坏") from exc
        if hashlib.sha256(data).hexdigest() != msg["photo_sha256"]:
            raise OSError("图片已变更，需要重新识别")
        album = destination / "图片" / "聊天图片"
        album.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (album / msg["photo"]).open("xb") as handle:
            if os.name == "posix":
                os.fchmod(handle.fileno(), 0o600)
            handle.write(data)
        copied.add(msg["photo"])


def atomic_write(file, data):
    """Create a user-only temporary file on the same filesystem, then replace."""
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=file.parent, mode="w", encoding="utf-8",
                                         delete=False) as handle:
            temp = Path(handle.name)
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(file)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


class Review:
    def __init__(self, file, data):
        validate(data)
        self.file = file
        self.data = data
        self.undo = []
        self.stamp = file.stat().st_mtime_ns if file.exists() else None

    @classmethod
    def create(cls, destination, data, *, photo_source=None):
        validate(data)
        destination = Path(destination)
        destination.mkdir(mode=0o700, parents=True, exist_ok=True)
        prefix = datetime.now().astimezone().strftime("工单预览_%Y%m%d_%H%M%S_")
        directory = Path(tempfile.mkdtemp(dir=destination, prefix=prefix))
        prepared = dict(data, created_at=now())
        try:
            copy_evidence(photo_source, directory, data["messages"])
            atomic_write(directory / FILENAME, prepared)
        except Exception:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        return cls(directory / FILENAME, prepared)

    @classmethod
    def load(cls, file):
        file = Path(file)
        if (file.is_symlink() or file.parent.is_symlink() or not file.is_file()
                or file.stat().st_size > 8 * 1024 * 1024):
            raise ValueError("无法读取此工单记录。")
        data = json.loads(file.read_text(encoding="utf-8-sig"))
        validate(data)
        if "created_at" not in data:
            t = file.stat().st_mtime
            data["created_at"] = datetime.fromtimestamp(t).astimezone().isoformat()
        try:
            datetime.fromisoformat(data["created_at"])
        except TypeError:
            raise ValueError("识别时间无效。") from None
        return cls(file, data)

    def order(self, number):
        return next(o for o in self.data["orders"] if o["index"] == number)

    def progress(self, number):
        """Resolve later text replies from the original transcript, including old previews."""
        order = self.order(number)
        last_request = max(order["source_ids"])
        replies = []
        for mid in sorted(set(order["context_ids"])):
            msg = self.data["messages"][mid - 1]
            if (mid > last_request and not msg.get("photo")
                    and not msg["text"].startswith(("[图片", "[图文或其他", "[边界片段"))):
                replies.append(msg)
        return replies

    def picture(self, source_id):
        msg = self.data["messages"][source_id - 1]
        if msg.get("photo_sha256"):
            return photo_path(self.file.parent, msg["photo"])
        return None

    def _save(self, orders, **changes):
        if (self.file.is_symlink() or self.file.parent.is_symlink()
                or self.file.stat().st_mtime_ns != self.stamp):
            raise ValueError("记录已在其他位置更改，请重新打开后再操作。")
        changed = dict(self.data, orders=orders, updated_at=now(), **changes)
        validate(changed)
        if "vital_signs" in changes and "service_summary" in changed:
            update_summary(changed)
        atomic_write(self.file, changed)
        self.data = changed
        self.stamp = self.file.stat().st_mtime_ns

    def _replace(self, new):
        self._save([new if o["index"] == new["index"] else o for o in self.data["orders"]])

    def edit(self, number, fields):
        old = self.order(number)
        values = checked_fields({**old, **fields})
        if all(old[k] == v for k, v in values.items()):
            return False
        updated = dict(old, **values, preview_status=PENDING, edited_at=now())
        updated.pop("confirmed_at", None)
        self._replace(updated)
        return True

    def confirm(self, number):
        updated = self.order(number).copy()
        if updated["preview_status"] == PENDING:
            updated.update(preview_status=CONFIRMED, confirmed_at=now())
        else:
            updated["preview_status"] = PENDING
            updated.pop("confirmed_at", None)
        self._replace(updated)

    def review_alert(self, key, *, ignore=False):
        """Confirm only the exact evidence shown, never a replacement at the same index."""
        if not any(a.key == key for a in alerts.find(self.data)):
            raise ValueError("异常来源或提醒值已变化，请重新核对。")
        checks = self.data.get("alert_checks", {}).copy()
        state = "已忽略" if ignore else CONFIRMED
        if checks.get(key) == state:
            checks.pop(key)
        else:
            checks[key] = state
        self._save(self.data["orders"], alert_checks=checks)

    def attach(self, number, ids):
        old = self.order(number)
        if old.get("photo_ids", []) == ids:
            return
        updated = dict(old, photo_ids=ids, preview_status=PENDING, edited_at=now())
        updated.pop("confirmed_at", None)
        self._replace(updated)

    def save_vital(self, index, source, values):
        items = self.data.get("vital_signs", []).copy()
        fields = ("systolic_mmhg", "diastolic_mmhg", "temperature_c", "heart_rate_bpm",
                  "lead_id", "measured_at")
        values = {k: values.get(k) for k in fields}
        validate_reading(values)
        if index is None:
            items.append(draft(source, values, "手动") | values)
        else:
            updated = dict(items[index], **values)
            if items[index] == updated:
                return
            updated.update(preview_status=PENDING, edited_at=now())
            updated.pop("confirmed_at", None)
            items[index] = updated
        self._save(self.data["orders"], vital_signs=items)

    def match_vitals(self, group, lead_id):
        """Only fill empty IDs in pending entries. Never revise an existing assignment."""
        if self.data["customer_name"] != group or type(lead_id) is not int or not 0 < lead_id < 2**63:
            raise ValueError("群名或潜客 ID 不匹配，未修改测量记录。")
        items = self.data.get("vital_signs", [])
        if any(v.get("lead_id") not in (None, lead_id) for v in items):
            raise ValueError("已有潜客 ID 与线上结果不一致，请人工核对。")
        pending = [i for i, v in enumerate(items)
                   if v["preview_status"] == PENDING and v.get("lead_id") is None]
        if not pending:
            raise ValueError("没有待匹配的测量记录。")
        updated = items.copy()
        for i in pending:
            updated[i] = dict(items[i], lead_id=lead_id, edited_at=now())
        self._save(self.data["orders"], vital_signs=updated)

    def confirm_vital(self, index):
        items = self.data["vital_signs"].copy()
        updated = items[index].copy()
        if updated["preview_status"] == PENDING:
            updated.update(preview_status=CONFIRMED, confirmed_at=now())
        else:
            updated["preview_status"] = PENDING
            updated.pop("confirmed_at", None)
        items[index] = updated
        self._save(self.data["orders"], vital_signs=items)

    def delete_vital(self, index):
        items = self.data["vital_signs"].copy()
        items.pop(index)
        self._save(self.data["orders"], vital_signs=items)

    def delete(self, number):
        orders = self.data["orders"].copy()
        old = self.order(number)
        index = orders.index(old)
        orders.pop(index)
        self._save(orders)
        self.undo.append((index, old))

    def restore(self):
        index, old = self.undo[-1]
        orders = self.data["orders"].copy()
        orders.insert(index, old)
        self._save(orders)
        self.undo.pop()
        return old["index"]


def history(destination, *, with_vitals=False):
    """Only inspect local work-order batches, never unrelated chat exports."""
    entries = []
    failures = 0
    for path in Path(destination).glob("工单预览_*/" + FILENAME):
        try:
            result = Review.load(path).data
            created = datetime.fromisoformat(result["created_at"]).astimezone()
            pending = sum(order["preview_status"] == PENDING for order in result["orders"])
            entry = (created, path, result["customer_name"], len(result["orders"]), pending)
            if with_vitals:
                items = result.get("vital_signs", [])
                entry += (len(items), sum(v["preview_status"] == PENDING for v in items))
            entries.append(entry)
        except (ValueError, OSError, RecursionError, OverflowError):
            failures += 1
    return sorted(entries, reverse=True), failures
