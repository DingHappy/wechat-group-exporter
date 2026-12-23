"""Local transcript history, independent of paid work-order generation."""

import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QImageReader, QPixmap
from PySide6.QtWidgets import QLineEdit, QSizePolicy, QVBoxLayout, QWidget

from work_orders import intake
from work_orders.review_widgets import (
    THEME, ScrollList, button, divider, frame, icon, label, message_view, row,
)


@lru_cache(maxsize=256)
def _summary(path, modified_ns, size):
    """Cache only the workbook header and count. Recheck changed files."""
    import openpyxl

    book = openpyxl.load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        sheet = book.worksheets[0]
        header = sheet.iter_rows(max_row=4, max_col=5, values_only=True)
        title = str(next(header)[0] or "")
        context = str(next(header)[0] or "")
        if not title.endswith(" · 聊天记录") or next(header)[4] != "消息内容":
            raise ValueError("不是聊天记录表")
        count = sum(max(0, (s.max_row or 3) - 3) for s in book.worksheets)
        if count == 1 and not next(header)[0]:
            count = 0  # Empty export with a screenshot link in column G.
        source = "聊天记录"
        if "DeepSeek" in context:
            source = "华数 + 本地" if "本地 OCR" in context else "华数 DeepSeek"
        elif "本地 OCR" in context:
            source = "本地 OCR"
        return title.removesuffix(" · 聊天记录").strip(), count, source, context
    finally:
        book.close()


def export_scope(context):
    """Only trust the phone date recorded by the batch, never a menu or file date."""
    if any(marker in context for marker in ("当前屏", "当前可见的一屏", "部分保存", "已导出此前对齐")):
        return None
    scopes = re.findall(r"(?:仅当日|最近采集|全部采集)（\d{4}-\d\d-\d\d）", context)
    return scopes[0] if len(scopes) == 1 else None


def exports(destination, *, scope=None):
    """Single-screen files sit in a batch. Each multi-group file is one level deeper."""
    root = Path(destination)
    entries = []
    failures = 0
    for pattern in ("*/聊天记录.xlsx", "*/*/聊天记录.xlsx"):
        for path in root.glob(pattern):
            try:
                parts = path.relative_to(root).parts
                if any(part.startswith((".", "整理中-")) for part in parts):
                    continue
                if any(p.is_symlink() for p in (path, path.parent, root / parts[0])):
                    continue
                if not parts[0].startswith("群聊导出_") and not (
                    path.with_suffix(".md").is_file() and (path.parent / "图片").is_dir()
                ):
                    continue
                stat = path.stat()
                name, count, source, context = _summary(path, stat.st_mtime_ns, stat.st_size)
                if scope and (not count or len(parts) != 3 or export_scope(context) != scope):
                    continue
                stamp = datetime.fromtimestamp(stat.st_mtime).astimezone()
                entries.append((stamp, path, name, count, source))
            except Exception:  # One unreadable or incomplete workbook must not block the UI.
                failures += 1
    return sorted(entries, reverse=True), failures


def find_previous(destination, groups, scope):
    """Use the most recent matching batch per group, never a single-screen preview."""
    previous = {}
    selected = set(groups)
    for _, path, group, _, _ in exports(destination, scope=scope)[0]:
        if group in selected:
            previous.setdefault(group, path)
    return previous


class TranscriptPage(QWidget):
    """Browse the full local transcript without the work-order model's request limits."""

    PAGE_SIZE = 50

    def __init__(self, path, back, orders):
        super().__init__()
        self.path = path
        self.preview_order = orders
        self.group, self.messages = intake.read_transcript(path)
        self.setObjectName("review")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(THEME)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        bar, top = frame("bar", (22, 14, 22, 14))
        layout.addWidget(bar)
        line = row(top, 12)
        self.back = button("返回", back, "link", "back")
        line.addWidget(self.back)
        line.addWidget(label("聊天记录", "title"))
        line.addStretch()
        line.addWidget(button("打开目录", self.open_folder, "link"))
        self.orders = button("工单预览…", orders, "action", "orders", "#FFFFFF")
        line.addWidget(self.orders)
        content, body = frame("panel", (20, 18, 20, 12))
        wrap = QVBoxLayout()
        wrap.setContentsMargins(22, 16, 22, 16)
        wrap.addWidget(content)
        layout.addLayout(wrap, 1)
        head = row(body, 12)
        name = label(self.group, "section")
        name.setToolTip(self.group)
        name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        head.addWidget(name, 1)
        head.addWidget(label(f"{len(self.messages)} 条", "count"))
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("查找消息、发言人或时间")
        self.search.setFixedWidth(218)
        self.search.addAction(icon("search", "#6D8283"), QLineEdit.LeadingPosition)
        head.addWidget(self.search)
        divider(body)
        self.chat = ScrollList(14)
        body.addWidget(self.chat, 1)
        divider(body)
        controls = row(body, 10)
        hint = "本地查看，不调用模型。"
        if not self.messages:
            self.orders.setEnabled(False)
            hint = "此份记录没有可提取的消息。"
        elif len(self.messages) > 500 or sum(
            len(m["text"]) + len(m["time"]) for m in self.messages
        ) > 60000:
            self.orders.setEnabled(False)
            hint = "工单识别限 500 条、6 万字，请分段导入。"
        controls.addWidget(label(hint, "small", True), 1)
        self.prev = button("上一页", lambda: self.show_page(self.page - 1), "soft")
        self.counter = label("", "key")
        self.next = button("下一页", lambda: self.show_page(self.page + 1), "soft")
        controls.addWidget(self.prev)
        controls.addWidget(self.counter)
        controls.addWidget(self.next)
        self.search.textChanged.connect(self.filter_messages)
        self.filter_messages("")

    def open_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path.parent)))

    def photo_path(self, name):
        # Only exporter-generated names from read_transcript. Ignore workbook URLs.
        album = self.path.parent / "图片" / "聊天图片"
        path = album / name
        if (path.parent == album and path.is_file()
                and not any(p.is_symlink() for p in (album.parent, album, path))):
            return path
        return None

    def open_photo(self, name):
        path = self.photo_path(name)
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def photo_button(self, name):
        control = button("打开聊天图片", lambda: self.open_photo(name), "ref")
        path = self.photo_path(name)
        if not path:
            control.setText("聊天图片已移走")
            control.setEnabled(False)
            return control
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        size = reader.size()
        if size.isValid() and 0 < size.width() * size.height() <= 40_000_000:
            size.scale(154, 120, Qt.KeepAspectRatio)
            reader.setScaledSize(size)
            pixmap = QPixmap.fromImage(reader.read())
            if not pixmap.isNull():
                control.setIcon(QIcon(pixmap))
                control.setIconSize(pixmap.size())
        return control

    def filter_messages(self, query):
        query = query.strip().casefold()
        self.matches = [m for m in self.messages if not query or any(
            query in m[key].casefold() for key in ("text", "sender", "time")
        )]
        self.show_page(0)

    def show_page(self, page):
        self.page = page
        self.chat.reset()
        first = page * self.PAGE_SIZE
        end = min(first + self.PAGE_SIZE, len(self.matches))
        for msg in self.matches[first:end]:
            action = self.preview_order if intake.menu_entry(msg["text"]) else None
            view, _ = message_view(msg, [], None, menu_action=action)
            if msg.get("photo"):
                view.layout().addWidget(self.photo_button(msg["photo"]), 0, Qt.AlignLeft)
            self.chat.box.addWidget(view)
        if not self.matches:
            hint = ("没有匹配的消息。" if self.messages else
                    "未识别到消息，可打开目录核对截图。")
            self.chat.box.addWidget(label(hint, "tip", True))
        self.prev.setEnabled(first > 0)
        self.next.setEnabled(end < len(self.matches))
        self.counter.setText(f"{first + 1}–{end} / {len(self.matches)}" if end else "0 条")
        self.chat.verticalScrollBar().setValue(0)
