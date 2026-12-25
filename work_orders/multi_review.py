"""Local, per-export drafts for the multi-customer review window."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import openpyxl
from PIL import Image

from chat_history import exports
from work_orders import alerts, intake, photo_review
from work_orders.review_store import CONFIRMED, FILENAME, Review
from work_orders.vitals import evidence_ids


@dataclass
class Item:
    kind: str
    number: int
    title: str
    desc: str
    src: tuple
    state: str
    hint: str = ""
    vals: tuple = ()
    temperature: str = ""
    photos: tuple = ()
    author: str = ""
    receipt: str = ""
    alert_key: str = ""

    @property
    def summary(self):
        if not self.vals:
            return self.title
        hi, lo, pulse = self.vals
        return "  ".join(
            part
            for part in (
                f"血压 {hi}/{lo}" if hi else "",
                f"心率 {pulse}" if pulse else "",
                f"{self.temperature} ℃" if self.temperature else "",
            )
            if part
        )


def review_items(review):
    def status(raw):
        return CONFIRMED if raw["preview_status"] == CONFIRMED else "待确认"

    for order in review.data["orders"]:
        n = order["index"]
        sources = order["source_ids"] + order["context_ids"] + order.get("photo_ids", [])
        progress = [f"{m['time']}  {m['sender']}  {m['text']}" for m in review.progress(n)]
        if order["follow_up"]:
            progress.insert(0, order["follow_up"])
        yield Item(
            "工单",
            n,
            order["title"],
            order["work_description"],
            tuple(i - 1 for i in dict.fromkeys(sources)),
            status(order),
            "\n".join(progress),
            photos=tuple(order.get("photo_ids", ())),
            author=order["requester_name"],
        )
    for n, value in enumerate(review.data.get("vital_signs", []), 1):
        source = value["source_id"]
        nums = tuple(
            str(value.get(key) or "") for key in ("systolic_mmhg", "diastolic_mmhg", "heart_rate_bpm")
        )
        yield Item(
            "测量",
            n,
            f"测量 {n:02d}",
            "图文合并" if value.get("text_source_id") else value["origin"],
            tuple(mid - 1 for mid in evidence_ids(value)),
            status(value),
            vals=nums,
            temperature=str(value.get("temperature_c") or ""),
            photos=(source,) if review.picture(source) else (),
        )
    for n, alert in enumerate(alerts.find(review.data), 1):
        checked = review.data.get("alert_checks", {}).get(alert.key, "待确认")
        yield Item("异常", n, alert.kind, alert.line, (alert.source - 1,), checked,
                   alert_key=alert.key)


def screenshot_paths(path, rows):
    """Only display local per-message evidence. Never use screenshots as upload sources."""
    result = {}
    book = openpyxl.load_workbook(path, data_only=True, keep_links=False)
    try:
        number = 0
        for sheet in book.worksheets:
            for cells in sheet.iter_rows(min_row=4, max_col=7):
                if not cells[0].value or not cells[4].value:
                    continue
                number += 1
                link = cells[6].hyperlink
                target = (link.target or "").replace("\\", "/") if link else ""
                if re.fullmatch(r"图片/(?:华数)?[0-9]{6,9}\.png", target):
                    file = path.parent / target
                    if not file.parent.is_symlink() and not file.is_symlink() and file.is_file():
                        result[number] = file
        return result if number == len(rows) else {}
    finally:
        book.close()


def original_hashes(folder, rows):
    """Bind the count on this export to its own readable originals, never column G screenshots."""
    by_name = {}
    hashes = {}
    for row in rows:
        name = row.get("photo")
        if not name:
            continue
        if name not in by_name:
            try:
                data = photo_review.image_bytes(folder, name)
                by_name[name] = hashlib.sha256(data).hexdigest()
            except (OSError, ValueError, Image.DecompressionBombError, SyntaxError, EOFError):
                by_name[name] = None
        if by_name[name]:
            hashes[row["id"]] = by_name[name]
    return hashes


@dataclass
class Group:
    name: str
    lead: str = ""
    files: list = field(default_factory=list)
    path: Path | None = None
    rows: list = field(default_factory=list)
    chats: list = field(default_factory=list)
    items: list = field(default_factory=list)
    shots: dict = field(default_factory=dict)
    originals: dict = field(default_factory=dict, repr=False)
    review: Review | None = None
    state: str = "待补导"
    error: str = ""
    engine: str = ""
    day: str = ""
    key: str = ""
    partial: str = ""

    @property
    def photos(self):
        return len(self.originals)

    @property
    def screenshot_only(self):
        return sum(
            row["id"] in self.shots
            and row["id"] not in self.originals
            and row["text"].startswith(("[图文或其他]", "[图片]"))
            for row in self.rows
        )

    @property
    def warning(self):
        if self.error or self.partial:
            return self.error or self.partial
        if self.review and not self.items:
            return "没有识别到工单或测量，请对照原话核实。"
        if (
            self.review
            and not any(a.vals for a in self.items)
            and any(re.search(r"血压|脉搏|心率|测量|体温", m["text"]) for m in self.rows)
        ):
            return "原话提到测量，未提取到明确读数。请查看截图或补录。"
        if self.review and any(
            m.get("photo_kind") in ("待核对", "无法读取") for m in self.review.data["messages"]
        ):
            return "有未能识别的照片，请对照原图。"
        return ""

    def open(self, path, saved):
        self.path = path
        self.originals = {}
        self.rows, self.chats, self.items, self.shots = [], [], [], {}
        self.day = self.engine = self.error = self.key = ""
        self.review = None
        self.state = "读取失败"
        try:
            key = hashlib.sha256(path.read_bytes()).hexdigest()
            name, rows = intake.load_chat(path, include_photos=True)
            if name != self.name or not rows:
                raise ValueError("导出群名不符或没有消息。")
            days = {m.get("export_day") for m in rows}
            if len(days) == 1 and None not in days:
                self.day = date.fromisoformat(days.pop()).isoformat()
            self.shots = screenshot_paths(path, rows)
            self.originals = original_hashes(path.parent, rows)
            self.rows = rows
            self.chats = [(m["sender"] or "未署名", m["time"], m["text"]) for m in rows]
            self.key = key
            self.state = "已导出"
        except ValueError as exc:
            self.error = str(exc)
            return
        except Exception:
            self.error = "表格或截图索引无法读取，请选择另一份导出。"
            return
        original = saved.get((self.name, self.key))
        if original:
            try:
                review = Review.load(original)
                if review.data["customer_name"] == self.name and all(
                    all(a.get(k) == b.get(k) for k in ("sender", "time", "text", "photo", "export_day"))
                    for a, b in zip(rows, review.data["messages"], strict=True)
                ):
                    self.bind(review)
            except (OSError, TypeError, ValueError, RecursionError):
                self.error = "无法恢复上次草稿，可重新识别。"

    def bind(self, review):
        self.items = list(review_items(review))
        self.review = review
        self.state = "已识别"
        self.error = ""
        self.engine = review.data.get("batch_engine", "本机")

        receipts = review.data.get("batch_receipts", {})
        if isinstance(receipts, dict):
            for item in self.items:
                receipt = receipts.get(self.signature(item))
                if isinstance(receipt, str) and receipt and item.state == CONFIRMED:
                    item.state = "已提交"
                    item.receipt = receipt

    def signature(self, item):
        import json

        if item.kind == "异常":
            return "alert-" + item.alert_key
        raw = (
            self.review.order(item.number)
            if item.kind == "工单"
            else self.review.data["vital_signs"][item.number - 1]
        )
        return hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()

    def mark_sent(self, choices, summary):
        keys = {(s.entry.kind, s.entry.number) for s in choices}
        records = self.review.data.get("batch_receipts", {})
        receipts = dict(records) if isinstance(records, dict) else {}
        for item in self.items:
            if (item.kind, item.number) in keys:
                item.state = "已提交"
                item.receipt = summary
                receipts[self.signature(item)] = summary
        try:
            self.review._save(self.review.data["orders"], batch_receipts=receipts)
        except (OSError, ValueError):
            self.error = "线上已回查，本机回执未保存。请先查重再操作。"

    def confirm(self, idx):
        item = self.items[idx]
        if item.kind == "工单":
            self.review.confirm(item.number)
        elif item.kind == "异常":
            self.review.review_alert(item.alert_key)
        else:
            self.review.confirm_vital(item.number - 1)
        self.bind(self.review)


def index_drafts(root):
    saved = {}
    for path in sorted(Path(root).glob("工单预览_*/" + FILENAME), reverse=True):
        try:
            data = Review.load(path).data
            if isinstance(data.get("batch_source"), str):
                key = (data["customer_name"], data["batch_source"])
                if key not in saved or saved[key].stat().st_mtime_ns < path.stat().st_mtime_ns:
                    saved[key] = path
        except (ValueError, OSError, TypeError, RecursionError, OverflowError):
            continue
    return saved


def last_reviews(root):
    """Resume the latest run, even if a newer, unrelated workbook now exists."""
    drafts = []
    for path in Path(root).glob("工单预览_*/" + FILENAME):
        try:
            data = Review.load(path).data
            if isinstance(data.get("batch_run"), str) and isinstance(data.get("batch_source"), str):
                drafts.append(
                    (data["created_at"], data["batch_run"], data["customer_name"], data["batch_source"])
                )
        except (KeyError, ValueError, OSError, TypeError, RecursionError):
            continue
    if not drafts:
        return {}
    latest = max(drafts)[1]
    return {name: key for _, run, name, key in drafts if run == latest}


def load_groups(root, ids, outcomes=None, names=(), *, resume=None):
    """A failed export never falls back to an earlier conversation without user selection."""
    saved = index_drafts(root)
    catalog = {}
    for stamp, path, name, count, _ in exports(root)[0]:
        catalog.setdefault(name, []).append((f"本机导出 {stamp:%m-%d %H:%M}  ·  {count} 条", path))
    groups = []
    for name in resume or outcomes or names or catalog:
        g = Group(name, str(ids.get(name) or ""), catalog.get(name, []))
        groups.append(g)
        event, folder, reason = (outcomes or {}).get(name, ("history", None, ""))
        if event in ("duplicate", "empty"):
            g.state = "无新增" if event == "duplicate" else "无消息"
        elif event in ("saved", "partial", "history"):
            if event == "partial":
                g.partial = "仅部分保存，请核对完整性。"
            path = next((p for _, p in g.files if event == "history" or folder in p.parents), None)
            if resume:
                path = None
                for _, candidate in g.files:
                    try:
                        if hashlib.sha256(candidate.read_bytes()).hexdigest() == resume[name]:
                            path = candidate
                            break
                    except OSError:
                        continue
            if path:
                g.open(path, saved)
            else:
                g.error = "未找到这次导出的文件。"
        else:
            g.error = reason or "未完成导出。"
    return groups, saved


def generate(g, destination, *, cloud=False, run_id=None, notify=lambda _: None,
             progress=None):
    from work_orders.panel import Generate

    if not g.rows or hashlib.sha256(g.path.read_bytes()).hexdigest() != g.key:
        raise ValueError("源文件已变更，请重新打开批量处理。")
    worker = Generate(
        g.name,
        g.rows,
        g.path.parent,
        local=not cloud,
        online=False,
        approved=g.originals if cloud else None,
    )
    worker.progress.connect(progress or (lambda message, _: notify(message)))
    worker.run()
    if worker.error or worker.result is None:
        raise ValueError(worker.error or "未生成结果。")
    data = worker.result
    if data["customer_name"] != g.name:
        raise ValueError("识别结果与群名不符。")
    data.update(batch_source=g.key, batch_engine="华数" if cloud else "本机")
    if run_id:
        data["batch_run"] = run_id
    if progress:
        progress("正在保存本机草稿…", photo_review.photo_count(g.rows))
    return Review.create(destination, data, photo_source=g.path.parent)
