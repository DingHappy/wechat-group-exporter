"""Per-batch local review files. Changes never call a model or a service."""
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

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
        for key in ("source_ids", "context_ids"):
            ids = order.get(key)
            if (not isinstance(ids, list) or len(ids) > len(messages)
                    or any(type(n) is not int or not 1 <= n <= len(messages) for n in ids)):
                raise invalid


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
    def create(cls, destination, data):
        validate(data)
        destination = Path(destination)
        destination.mkdir(mode=0o700, parents=True, exist_ok=True)
        prefix = datetime.now().astimezone().strftime("工单预览_%Y%m%d_%H%M%S_")
        directory = Path(tempfile.mkdtemp(dir=destination, prefix=prefix))
        prepared = dict(data, created_at=now())
        try:
            atomic_write(directory / FILENAME, prepared)
        except Exception:
            directory.rmdir()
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

    def _save(self, orders):
        if (self.file.is_symlink() or self.file.parent.is_symlink()
                or self.file.stat().st_mtime_ns != self.stamp):
            raise ValueError("记录已在其他位置更改，请重新打开后再操作。")
        changed = dict(self.data, orders=orders, updated_at=now())
        validate(changed)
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


def history(destination):
    """Only inspect local work-order batches, never unrelated chat exports."""
    entries = []
    failures = 0
    for path in Path(destination).glob("工单预览_*/" + FILENAME):
        try:
            result = Review.load(path).data
            created = datetime.fromisoformat(result["created_at"]).astimezone()
            pending = sum(order["preview_status"] == PENDING for order in result["orders"])
            entries.append((created, path, result["customer_name"], len(result["orders"]), pending))
        except (ValueError, OSError, RecursionError, OverflowError):
            failures += 1
    return sorted(entries, reverse=True), failures
