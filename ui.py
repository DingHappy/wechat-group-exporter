import json
import threading
from pathlib import Path

from batch import Job, adb_location, explain, run_job, split_names
from design import symbol
from PySide6.QtCore import QSize, QStandardPaths, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


def row(layout, spacing=10):
    line = QHBoxLayout()
    line.setSpacing(spacing)
    layout.addLayout(line)
    return line


def label(text, role="small"):
    item = QLabel(text)
    item.setTextFormat(Qt.PlainText)
    item.setObjectName(role)
    return item


def button(text, action, kind="", icon="", ink="#456760"):
    item = QPushButton(text)
    item.setObjectName(kind)
    item.setCursor(Qt.PointingHandCursor)
    item.clicked.connect(action)
    if icon:
        item.setIcon(symbol(icon, ink))
        item.setIconSize(QSize(17, 17))
    return item


def panel(parent, stretch=0, padding=21):
    card = QFrame()
    card.setObjectName("panel")
    parent.addWidget(card, stretch)
    box = QVBoxLayout(card)
    box.setContentsMargins(padding, padding, padding, padding)
    box.setSpacing(13)
    return box


def rule(layout):
    divider = QFrame()
    divider.setObjectName("line")
    divider.setFixedHeight(1)
    layout.addWidget(divider)


class Worker(QThread):
    event = Signal(str, str, str)

    def __init__(self, job):
        super().__init__()
        self.job = job
        self.stop = threading.Event()

    def run(self):
        try:
            from local_ocr import WindowsOCR
            from phone import Phone

            with WindowsOCR() as reader:
                phone = Phone(adb_location(), reader.lines, self.stop)
                if self.job is None:
                    self.event.emit("device", "", phone.connect())
                else:
                    run_job(self.job, phone, self.stop, self.event.emit)
        except InterruptedError:
            self.event.emit("end", "", "已停止")
        except Exception as exc:
            self.event.emit("fatal", "", explain(exc))


class GroupRow(QFrame):
    def __init__(self, name, selected, owner):
        super().__init__()
        self.setObjectName("entry")
        self.name = name
        line = QHBoxLayout(self)
        line.setContentsMargins(12, 7, 8, 7)
        line.setSpacing(9)
        self.check = QCheckBox(name.replace("&", "&&"))
        self.check.setToolTip(name)
        self.check.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.check.setMinimumWidth(85)
        self.check.setChecked(selected)
        self.check.toggled.connect(owner.changed)
        self.check.setCursor(Qt.PointingHandCursor)
        line.addWidget(self.check, 1)
        self.note = label("等待导出")
        self.note.setMaximumWidth(184)
        self.note.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        line.addWidget(self.note)
        self.remove = button("", lambda: owner.discard(name), "remove", "delete", "#718785")
        self.remove.setFixedSize(26, 26)
        self.remove.setToolTip("从清单移除")
        self.remove.setAccessibleName("移除 " + name)
        line.addWidget(self.remove)
        self.update_style()
        self.note.setText("等待导出" if selected else "未选择")

    def update_style(self):
        self.setProperty("chosen", self.check.isChecked())
        self.style().unpolish(self)
        self.style().polish(self)

    def show_state(self, msg, role="small"):
        self.note.setToolTip(msg)
        self.note.setText(self.note.fontMetrics().elidedText(msg, Qt.ElideRight, 177))
        self.note.setObjectName(role)
        self.note.style().unpolish(self.note)
        self.note.style().polish(self.note)


class Window(QWidget):
    def __init__(self, state_path=None, worker_factory=Worker):
        super().__init__()
        self.setObjectName("window")
        self.setWindowTitle("微信群聊导出助手")
        self.setWindowIcon(symbol("logo"))
        self.resize(965, 712)
        self.setMinimumSize(830, 610)
        self.state_file = (
            state_path
            or Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))
            / "groups.json"
        )
        self.worker_factory = worker_factory
        self.worker = None
        self.entries = {}
        self.batch_folder = None
        self.messages = []
        self.quit_after = False
        self.state = self.load_state()
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 22)
        root.setSpacing(16)
        self.build_header(root)
        middle = row(root, 16)
        root.setStretch(1, 1)
        self.build_groups(panel(middle, 56))
        self.build_options(panel(middle, 44))
        self.build_footer(panel(root, padding=17))
        for name, selected in self.state.get("groups", []):
            if name and name not in self.entries:
                self.insert(name, selected)
        self.changed()
        self.hotkey = QShortcut(QKeySequence("Ctrl+Return"), self)
        self.hotkey.activated.connect(self.add_groups)

    def load_state(self):
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
            if isinstance(state, dict) and all(
                isinstance(n, str) and isinstance(b, bool) for n, b in state.get("groups", [])
            ):
                return state
        except (ValueError, OSError, TypeError):
            pass
        return {}

    def store_state(self):
        state = {
            "groups": [[name, entry.check.isChecked()] for name, entry in self.entries.items()],
            "destination": self.path.text(),
            "limit": self.limit.value() if self.limited.isChecked() else 0,
        }
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            temp = self.state_file.with_suffix(".tmp")
            temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(self.state_file)
        except OSError:
            self.detail.setText("无法保存本机偏好设置，本次仍可导出。")

    def build_header(self, root):
        line = row(root, 12)
        logo = label("")
        logo.setPixmap(symbol("logo").pixmap(46, 46))
        line.addWidget(logo)
        line.addWidget(label("微信群聊导出助手", "headline"))
        line.addStretch()
        device_icon = label("")
        device_icon.setPixmap(symbol("device").pixmap(20, 20))
        line.addWidget(device_icon)
        self.device = label("设备待检测")
        line.addWidget(self.device)
        self.detect = button("检测连接", lambda: self.launch(None))
        line.addWidget(self.detect)

    def build_groups(self, left):
        title = row(left)
        title.addWidget(label("选择群聊", "section"))
        self.counter = label("", "counter")
        title.addWidget(self.counter)
        title.addStretch()
        self.all_button = button("全选", self.toggle_all, "link")
        title.addWidget(self.all_button)
        self.editor = QPlainTextEdit()
        self.editor.setFixedHeight(85)
        self.editor.setPlaceholderText("每行输入一个完整群名，支持批量粘贴")
        self.editor.setAccessibleName("要添加的微信群名，每行一个")
        left.addWidget(self.editor)
        tools = row(left)
        tools.addWidget(label("Ctrl + Enter 快速添加"))
        tools.addStretch()
        self.add = button("添加到清单", self.add_groups, "soft", "add", "#0A7960")
        tools.addWidget(self.add)
        rule(left)
        self.scroller = QScrollArea()
        self.scroller.setWidgetResizable(True)
        self.scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        left.addWidget(self.scroller, 1)
        widget = QWidget()
        widget.setObjectName("list")
        self.scroller.setWidget(widget)
        self.listbox = QVBoxLayout(widget)
        self.listbox.setContentsMargins(0, 0, 4, 0)
        self.listbox.setSpacing(8)
        self.empty = label("添加群名后，可在这里勾选多个群。")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setMinimumHeight(74)
        self.listbox.addWidget(self.empty)
        self.listbox.addStretch()
        left.addWidget(label("按清单顺序逐群导出，群名与勾选状态保存在本机。"))

    def build_options(self, right):
        right.addWidget(label("导出设置", "section"))
        right.addWidget(label("每个群的采集范围", "key"))
        self.all_pages = QRadioButton("全部可加载记录")
        self.limited = QRadioButton("最近")
        self.options = QButtonGroup(self)
        self.options.addButton(self.all_pages)
        self.options.addButton(self.limited)
        right.addWidget(self.all_pages)
        size = row(right, 8)
        size.addWidget(self.limited)
        self.limit = QSpinBox()
        self.limit.setRange(1, 99999)
        self.limit.setFixedWidth(90)
        self.limit.setButtonSymbols(QSpinBox.NoButtons)
        self.limit.setAlignment(Qt.AlignCenter)
        self.limit.setToolTip("输入每群最多采集的屏数，或用上下键调整")
        limit = self.state.get("limit", 0)
        if not isinstance(limit, int) or not 0 <= limit <= 99999:
            limit = 0
        self.limit.setValue(limit or 30)
        self.limited.toggled.connect(self.limit.setEnabled)
        self.limit.setEnabled(bool(limit))
        (self.limited if limit else self.all_pages).setChecked(True)
        size.addWidget(self.limit)
        size.addWidget(label("屏", "key"))
        size.addStretch()
        rule(right)
        right.addWidget(label("每群单独保存", "key"))
        right.addWidget(label("Excel 表格  /  Markdown 文档  /  对照截图", "normal"))
        rule(right)
        folder = row(right, 3)
        folder.addWidget(label("保存位置", "key"))
        folder.addStretch()
        self.browse = button("更改", self.choose, "link")
        folder.addWidget(self.browse)
        self.path = QLineEdit()
        self.path.setReadOnly(True)
        default = (
            Path(QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)) / "微信群聊导出"
        )
        saved_dir = self.state.get("destination")
        self.set_path(saved_dir if isinstance(saved_dir, str) and saved_dir else str(default))
        right.addWidget(self.path)
        right.addStretch()
        tip = label(
            "连接安卓手机，解锁并打开微信。采集期间请保持亮屏，避免切换页面。当前适配 1156 × 2510 浅色聊天界面。",
            "tip",
        )
        tip.setWordWrap(True)
        right.addWidget(tip)

    def build_footer(self, bottom):
        line = row(bottom, 12)
        status = QVBoxLayout()
        status.setSpacing(5)
        self.status = label("准备就绪", "status")
        self.detail = label("选好群聊后，点击「开始导出」。")
        for item in (self.status, self.detail):
            item.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            status.addWidget(item)
        self.progress = QProgressBar()
        self.progress.setFixedHeight(6)
        self.progress.setTextVisible(False)
        self.progress.setValue(0)
        status.addWidget(self.progress)
        line.addLayout(status, 1)
        self.open_dir = button("打开目录", self.open_folder, "link", "folder", "#007761")
        line.addWidget(self.open_dir)
        self.stop = button("停止并保存", self.request_stop, "stop")
        self.stop.setEnabled(False)
        line.addWidget(self.stop)
        self.start = button("开始导出", self.start_batch, "primary", "save", "#FFFFFF")
        line.addWidget(self.start)
        self.editor.textChanged.connect(self.refresh_action)

    def set_path(self, path):
        self.path.setText(str(path))
        self.path.setCursorPosition(len(str(path)))
        self.path.setToolTip(str(path))
        self.batch_folder = None

    def choose(self):
        chosen = QFileDialog.getExistingDirectory(self, "选择保存位置", self.path.text())
        if chosen:
            self.set_path(chosen)
            self.store_state()

    def open_folder(self):
        destination = self.batch_folder or Path(self.path.text())
        try:
            destination.mkdir(parents=True, exist_ok=True)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(destination))):
                raise OSError("请在资源管理器中打开保存目录。")
        except OSError as exc:
            QMessageBox.warning(self, "无法打开目录", str(exc))

    def insert(self, name, selected=True):
        entry = GroupRow(name, selected, self)
        self.entries[name] = entry
        self.listbox.insertWidget(self.listbox.count() - 1, entry)

    def discard(self, name):
        if self.worker:
            return
        item = self.entries.pop(name)
        item.hide()
        self.listbox.removeWidget(item)
        item.deleteLater()
        self.changed()

    def add_groups(self):
        if self.worker:
            return
        groups = split_names(self.editor.toPlainText())
        if not groups:
            self.editor.setFocus()
            return
        for name in groups:
            if name not in self.entries:
                self.insert(name)
            else:
                self.entries[name].check.setChecked(True)
        self.editor.clear()
        self.changed()
        self.scroller.ensureWidgetVisible(self.entries[groups[-1]])
        self.status.setText(f"已选中 {len(self.selected())} 个群")
        self.set_detail("点击「开始导出」后会自动检测手机并核对群名。")

    def selected(self):
        return tuple(n for n, e in self.entries.items() if e.check.isChecked())

    def toggle_all(self):
        value = len(self.selected()) != len(self.entries)
        for e in self.entries.values():
            e.check.blockSignals(True)
            e.check.setChecked(value)
            e.check.blockSignals(False)
        self.changed()

    def refresh_action(self):
        typed = split_names(self.editor.toPlainText())
        self.add.setEnabled(not self.worker and bool(typed))
        self.start.setEnabled(not self.worker and bool(self.selected() or typed))

    def changed(self):
        chosen = self.selected()
        self.counter.setText(f"已选 {len(chosen)} / {len(self.entries)}")
        self.all_button.setText(
            "取消全选" if chosen and len(chosen) == len(self.entries) else "全选"
        )
        self.all_button.setEnabled(bool(self.entries) and not self.worker)
        self.empty.setVisible(not self.entries)
        for e in self.entries.values():
            e.update_style()
            if e.note.text() in ("未选择", "等待导出"):
                e.show_state("等待导出" if e.check.isChecked() else "未选择")
        self.refresh_action()
        self.store_state()

    def start_batch(self):
        if self.worker:
            return
        if self.editor.toPlainText().strip():
            self.add_groups()
        if self.selected():
            self.store_state()
            job = Job(
                self.selected(),
                Path(self.path.text()),
                self.limit.value() if self.limited.isChecked() else 0,
            )
            self.launch(job)

    def busy(self, value):
        for w in [self.editor, self.browse, self.detect, self.all_pages, self.limited]:
            w.setEnabled(not value)
        self.all_button.setEnabled(not value and bool(self.entries))
        self.limit.setEnabled(not value and self.limited.isChecked())
        for entry in self.entries.values():
            entry.check.setEnabled(not value)
            entry.remove.setEnabled(not value)
        self.stop.setEnabled(value and self.worker.job is not None)
        self.refresh_action()

    def launch(self, job):
        if self.worker:
            return
        self.worker = self.worker_factory(job)
        self.worker.event.connect(self.on_event)
        self.worker.finished.connect(self.finished)
        self.busy(True)
        self.messages = []
        self.finished_groups = 0
        self.success = 0
        self.partial = 0
        self.failed = False
        self.status.setText("正在检测设备…")
        self.set_detail("请确认已连接数据线并允许 USB 调试。")
        self.progress.setRange(0, 0)
        if job:
            self.batch_folder = None
            for n, e in self.entries.items():
                e.show_state("排队中" if n in job.groups else "未选择")
        self.worker.start()

    def set_detail(self, text):
        self.detail.setToolTip(text)
        self.detail.setText(
            self.detail.fontMetrics().elidedText(
                text, Qt.ElideRight, max(250, self.detail.width() - 4)
            )
        )

    def on_event(self, event, name, text):
        if event == "device":
            self.device.setText(text[:28])
            self.device.setToolTip(text)
            self.device.setStyleSheet("color:#08745D;")
            self.status.setText("手机已连接")
            self.set_detail("请在手机上打开微信，选好群聊后开始导出。")
        elif event == "folder":
            self.batch_folder = Path(text)
        elif event == "fatal":
            self.failed = True
            self.device.setText("请检查连接或设置")
            self.device.setStyleSheet("color:#AD4A24;")
            self.status.setText("任务中断")
            self.set_detail(text)
            self.messages.append(text)
        elif event == "progress":
            self.status.setText(
                f"{self.finished_groups + 1} / {len(self.worker.job.groups)}   {name}"
            )
            self.entries[name].show_state(text, "good")
            self.scroller.ensureWidgetVisible(self.entries[name])
            self.set_detail(text)
            self.status.setToolTip(name)
        elif event in ("saved", "partial", "error", "stopped"):
            self.finished_groups += 1
            if event == "saved":
                self.success += 1
            if event == "partial":
                self.partial += 1
            if event in ("partial", "error"):
                self.messages.append(name + "　" + text)
            self.entries[name].show_state(text, "good" if event == "saved" else "bad")
            self.progress.setRange(0, len(self.worker.job.groups))
            self.progress.setValue(self.finished_groups)
        elif event == "end":
            self.status.setText(f"{text}  ·  已导出 {self.success} 群，部分保存 {self.partial} 群")
            self.set_detail(
                "本次任务结束，点击「打开目录」查看结果。"
                if self.success + self.partial
                else "本次没有保存聊天记录。"
            )

    def request_stop(self):
        if self.worker is not None:
            self.worker.stop.set()
            self.stop.setEnabled(False)
            self.status.setText("正在停止并保存…")
            self.set_detail("正在整理已采集的页面，请稍候。")

    def finished(self):
        worker = self.worker
        self.worker = None
        worker.deleteLater()
        self.busy(False)
        if self.progress.maximum() == 0:
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
        for e in self.entries.values():
            if e.note.text() == "排队中":
                e.show_state("未执行")
        if self.quit_after:
            self.close()
        elif self.messages:
            dialog = QMessageBox(self)
            dialog.setWindowTitle("导出提示" if worker.job else "连接提示")
            dialog.setTextFormat(Qt.PlainText)
            dialog.setText("\n\n".join(self.messages[:4]))
            if len(self.messages) > 4:
                dialog.setDetailedText("\n".join(self.messages))
            dialog.exec()

    def closeEvent(self, event):
        if self.worker:
            self.quit_after = True
            self.request_stop()
            event.ignore()
            return
        self.store_state()
        super().closeEvent(event)
