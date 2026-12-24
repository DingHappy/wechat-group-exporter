import json
import sys
import threading
from pathlib import Path

import api_key
import crm
import crm_ui

from batch import Job, adb_location, explain, run_job, split_names
from chat_history import TranscriptPage
from design import symbol
from work_orders.panel import HistoryList, OrderDialog
from PySide6.QtCore import QSize, QStandardPaths, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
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
    QStackedWidget,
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


def result_notice(parent, title, messages):
    """Keep the export summary readable when macOS uses dark appearance."""
    dialog = QMessageBox(parent)
    dialog.setObjectName("exportNotice")
    dialog.setOption(QMessageBox.Option.DontUseNativeDialog)
    dialog.setWindowTitle(title)
    dialog.setTextFormat(Qt.PlainText)
    dialog.setText(title)
    dialog.setInformativeText("\n\n".join(messages[:4]))
    if len(messages) > 4:
        dialog.setDetailedText("\n\n".join(messages))
    dialog.setDefaultButton(dialog.addButton("知道了", QMessageBox.AcceptRole))
    return dialog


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


class ModelCheck(QThread):
    def __init__(self, key):
        super().__init__()
        self.key = key
        self.result = ""

    def run(self):
        try:
            from deepseek_vision import check_model

            check_model(self.key)
            self.result = "连接成功，华数模型列表包含 DeepSeek V4.1 Flash。"
        except (RuntimeError, ValueError) as exc:
            self.result = str(exc)
        except Exception:
            self.result = "模型检查失败，请稍后再试。"
        finally:
            self.key = ""


class KeyDialog(QDialog):
    """Manage a single WASU key without rendering previously stored values."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("华数 API Key 设置")
        self.setFixedWidth(490)
        self.worker = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(14)
        layout.addWidget(label("DeepSeek V4.1 Flash", "section"))
        layout.addWidget(label("华数网关   ·   https://token.wasu.cn/v1"))
        self.status = label("", "key")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.secret = QLineEdit()
        self.secret.setEchoMode(QLineEdit.Password)
        self.secret.setPlaceholderText("粘贴新的华数 API Key")
        self.secret.setAccessibleName("华数 API Key")
        layout.addWidget(self.secret)
        self.note = label("", "tip")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        actions = row(layout)
        self.remove = button("清除", self.remove_saved)
        self.check = button("测试连接", self.check_connection, "soft")
        self.cancel = button("取消", self.reject)
        self.save = button("保存", self.save_key, "primary")
        for control in (self.remove, self.check, self.cancel, self.save):
            control.setAutoDefault(False)
            actions.addWidget(control)
        actions.insertStretch(2)
        self.secret.textChanged.connect(self.key_changed)
        self.refresh()

    def refresh(self):
        self.note.setText("密钥以明文保存在本机，仅当前用户可读写。测试连接只向华数查询模型列表，不上传聊天截图。")
        try:
            self.saved = api_key.has_saved_key()
            state = ("已保存在本机（明文）" if self.saved else
                     "使用 WASU_API_KEY 环境变量" if api_key.environment_key() else "尚未配置")
        except Exception:
            self.saved = False
            state = "暂时无法读取本地配置文件"
        self.status.setText("华数 API Key   ·   " + state)
        self.update_actions()

    def key_changed(self):
        self.note.setText("保存会以明文替换本机华数密钥。测试连接仅查询模型列表，不会上传截图。")
        self.update_actions()

    def update_actions(self):
        typed = bool(self.secret.text().strip())
        idle = self.worker is None
        self.secret.setEnabled(idle)
        self.remove.setEnabled(idle and self.saved)
        self.save.setEnabled(idle and typed)
        self.cancel.setEnabled(idle)
        self.check.setEnabled(idle and bool(typed or self.saved or api_key.environment_key()))

    def save_key(self):
        try:
            api_key.save_key(self.secret.text())
        except (ValueError, RuntimeError) as exc:
            self.note.setText(str(exc))
        except Exception:
            self.note.setText("无法保存到本地配置文件，请检查访问权限。")
        else:
            self.secret.clear()
            self.accept()

    def remove_saved(self):
        if QMessageBox.question(
            self, "清除华数密钥", "从本机清除此应用保存的华数 API Key？环境变量保留。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        try:
            api_key.clear_key()
        except Exception:
            self.note.setText("无法清除密钥，请检查本地配置文件访问权限。")
        else:
            self.secret.clear()
            self.refresh()
            self.note.setText("已清除本地配置文件中的华数 API Key。")

    def check_connection(self):
        try:
            key = self.secret.text().strip() or api_key.configured_key()
            self.worker = ModelCheck(api_key.validate_key(key))
        except (RuntimeError, ValueError) as exc:
            self.note.setText(str(exc))
            return
        except Exception:
            self.note.setText("无法读取密钥，请检查本地配置文件访问权限。")
            return
        self.update_actions()
        self.note.setText("正在向华数查询模型列表…")
        self.worker.finished.connect(self.checked)
        self.worker.start()

    def checked(self):
        self.note.setText(self.worker.result)
        self.worker.deleteLater()
        self.worker = None
        self.update_actions()

    def reject(self):
        if self.worker is None:
            self.secret.clear()
            super().reject()


def confirm_image(parent, preview):
    """Approve one screen or the exact set of prepared images for one group."""
    from report import GroupPreview

    batch = isinstance(preview, GroupPreview)
    count = len(preview.images) if batch else 1
    dialog = QDialog(parent)
    dialog.setWindowTitle("华数 DeepSeek V4.1 Flash · " + ("本群预览" if batch else "单屏预览"))
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(20, 18, 20, 18)
    if batch:
        title = label(preview.group, "section")
        title.setWordWrap(True)
        title.setFixedWidth(430)
        title.ensurePolished()
        title.setMinimumHeight(title.sizeHint().height())
        layout.addWidget(title)
    scope = f"本群 {preview.screens} 屏整理为 {count} 张图，最多请求 {count} 次。" if batch else ""
    note = label(scope + "确认后将预览图上传至 token.wasu.cn，按用量计费。"
                 "图片可能包含头像、昵称和聊天内容，请确认你有权上传。", "tip")
    note.setWordWrap(True)
    note.setFixedWidth(430)
    note.ensurePolished()
    note.setMinimumHeight(note.sizeHint().height())
    layout.addWidget(note)
    picture = label("")
    height = max(160, min(540, dialog.screen().availableGeometry().height() - 365))
    picture.setFixedSize(430, height)
    picture.setAlignment(Qt.AlignCenter)
    layout.addWidget(picture)
    index = 0
    if count > 1:
        nav = row(layout)
        prev = button("上一张", lambda: show(index - 1), "soft")
        following = button("下一张", lambda: show(index + 1), "soft")
        counter = label("", "key")
        nav.addStretch()
        nav.addWidget(prev)
        nav.addWidget(counter)
        nav.addWidget(following)
        nav.addStretch()

    def show(position):
        nonlocal index
        screen = QPixmap()
        try:
            png = preview.images[position].read() if batch else preview
            if not screen.loadFromData(png, "PNG"):
                raise ValueError
        except (OSError, ValueError):
            QMessageBox.warning(dialog, "预览失败", "无法核对图片，本次不上传。")
            dialog.reject()
            return False
        index = position
        picture.setPixmap(screen.scaled(picture.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
        if count > 1:
            prev.setEnabled(index > 0)
            following.setEnabled(index < count - 1)
            counter.setText(f"{index + 1} / {count}")
        return True

    if not show(0):
        dialog.deleteLater()
        return ""
    secret = QLineEdit()
    secret.setEchoMode(QLineEdit.Password)
    try:
        source = ("本地配置文件" if api_key.has_saved_key() else
                  "环境变量" if api_key.environment_key() else "")
    except Exception:
        source = ""
    if source:
        secret.setPlaceholderText(f"将使用{source}中的华数密钥，或输入临时密钥")
    else:
        secret.setPlaceholderText("请输入华数 API Key，仅本次使用")
    layout.addWidget(secret)
    actions = row(layout)
    actions.addStretch()
    cancel = button("改用本地 OCR" if batch else "取消", dialog.reject)
    accept = button(f"上传本群 {count} 张并识别" if batch else "上传此图并识别",
                    dialog.accept, "primary")
    accept.setAutoDefault(False)
    cancel.setDefault(True)
    actions.addWidget(cancel)
    actions.addWidget(accept)
    accept.setEnabled(bool(source))
    secret.textChanged.connect(lambda text: accept.setEnabled(bool(source or text.strip())))
    try:
        if dialog.exec() != QDialog.Accepted:
            return ""
        key = secret.text().strip() or api_key.configured_key()
        return api_key.validate_key(key)
    except Exception:
        QMessageBox.warning(parent, "无法读取华数密钥", "请检查 API Key 设置或输入临时密钥。")
        return ""
    finally:
        secret.clear()
        dialog.deleteLater()


class PendingCheck(QCheckBox):
    def hitButton(self, point):
        return self.rect().contains(point)


class PendingGroups(QDialog):
    """Select failed groups for another automatic pass with manual fallback."""

    def __init__(self, parent, pending):
        super().__init__(parent)
        self.setObjectName("window")
        self.setWindowTitle("待处理群聊")
        self.resize(520, min(525, 176 + 76 * len(pending)))
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)
        root.addWidget(label(f"待处理群聊  {len(pending)}", "section"))
        hint = label("助手会先自动进群，找不到或无法核对时再提示你手动打开。\n"
                     "只补导勾选的群，使用当前导出设置，原记录保留。", "small")
        hint.setWordWrap(True)
        root.addWidget(hint)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        contents = QWidget()
        contents.setObjectName("list")
        scroll.setWidget(contents)
        rows = QVBoxLayout(contents)
        rows.setContentsMargins(0, 0, 4, 0)
        rows.setSpacing(8)
        self.checks = {}
        for name, reason in pending.items():
            area = panel(rows, padding=12)
            area.setSpacing(5)
            check = PendingCheck(name.replace("&", "&&"))
            check.setToolTip(name)
            check.setCursor(Qt.PointingHandCursor)
            check.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            check.setChecked(True)
            self.checks[name] = check
            area.addWidget(check)
            note = label(reason, "bad")
            note.setWordWrap(True)
            area.addWidget(note)
        rows.addStretch()
        root.addWidget(scroll, 1)
        actions = row(root)
        actions.addStretch()
        later = button("稍后处理", self.reject)
        later.setDefault(True)
        actions.addWidget(later)
        self.proceed = button("", self.accept, "primary")
        self.proceed.setAutoDefault(False)
        actions.addWidget(self.proceed)
        for check in self.checks.values():
            check.toggled.connect(self.update_count)
        self.update_count()

    def selected(self):
        return tuple(name for name, check in self.checks.items() if check.isChecked())

    def update_count(self):
        count = len(self.selected())
        self.proceed.setEnabled(count > 0)
        self.proceed.setText(f"开始补导（{count}）")


class Worker(QThread):
    event = Signal(str, str, str)
    preview = Signal(object)

    def __init__(self, job):
        super().__init__()
        self.job = job
        self.install_requested = False
        self.stop = threading.Event()
        self.decision = threading.Event()
        self.chat_decision = threading.Event()
        self.chat_approved = False
        self.key = ""

    def confirm_chat(self, name, event="confirm_chat"):
        self.chat_approved = False
        self.chat_decision.clear()
        self.event.emit(event, name, "")
        while not self.chat_decision.wait(0.2):
            if self.stop.is_set():
                return False
        return self.chat_approved and not self.stop.is_set()

    def approve_image(self, preview):
        self.key = ""
        self.decision.clear()
        self.preview.emit(preview)
        while not self.decision.wait(0.2):
            if self.stop.is_set():
                return ""
        key, self.key = self.key, ""
        return key

    def run(self):
        try:
            from local_ocr import LocalOCR
            from phone import Phone

            with LocalOCR() as reader:
                phone = Phone(adb_location(), reader.lines, self.stop)
                phone.search_progress = lambda name, msg: self.event.emit("progress", name, msg)
                if self.job is None:
                    self.event.emit("device", "", phone.connect())
                    if self.install_requested:
                        self.event.emit("installing", "", "")
                        self.event.emit("installed", "", phone.install_input_helper())
                else:
                    if sys.platform == "win32" and not self.job.current_only:
                        from search_ocr import SearchOCR

                        phone.search_ocr = SearchOCR()
                    phone.confirm_chat = self.confirm_chat
                    phone.manual_open = lambda name: self.confirm_chat(name, "open_chat")
                    run_job(self.job, phone, self.stop, self.event.emit,
                            approve_image=self.approve_image, approve_group=self.approve_image)
        except InterruptedError:
            self.event.emit("end", "", "已停止")
        except Exception as exc:
            self.event.emit("fatal", "", explain(exc))


class GroupRow(QFrame):
    def __init__(self, name, selected, owner):
        super().__init__()
        self.setObjectName("entry")
        self.setCursor(Qt.PointingHandCursor)
        self._row_pressed = False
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

    def _selectable(self, point):
        return (self.check.isEnabled() and self.rect().contains(point)
                and (self.remove.isHidden() or not self.remove.geometry().contains(point)))

    def mousePressEvent(self, event):
        # The checkbox and remove button handle their own clicks. Qt forwards
        # clicks in the unused checkbox width, margins and status label here.
        self._row_pressed = (event.button() == Qt.LeftButton
                             and self._selectable(event.position().toPoint()))
        if self._row_pressed:
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self._row_pressed and event.button() == Qt.LeftButton:
            self._row_pressed = False
            event.accept()
            if self._selectable(event.position().toPoint()):
                self.check.click()
        else:
            super().mouseReleaseEvent(event)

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
    def __init__(self, state_path=None, worker_factory=Worker, *, defer_online=False):
        super().__init__()
        self.setObjectName("window")
        self.setWindowTitle("微信群聊导出助手")
        self.setWindowIcon(symbol("logo"))
        self.resize(1160, 790)
        self.setMinimumSize(830, 610)
        self.state_file = (
            state_path
            or Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))
            / "groups.json"
        )
        self.defer_online = defer_online
        self.worker_factory = worker_factory
        self.worker = None
        self.manual_entries = {}
        self.entries = self.manual_entries
        self.online = False
        self.online_ids = {}
        self.crm_query = None
        self.crm_reselect = {}
        self.batch_folder = None
        self.batch_outcomes = {}
        self.pending_groups = {}
        self.review_targets = ()
        self.review_ids = {}
        self.messages = []
        self.quit_after = False
        self.state = self.load_state()
        self.order_page = None
        self.transcript = None
        self.results_page = None
        self.history_name = ""
        self.pages = QStackedWidget()
        self.home = QWidget()
        self.pages.addWidget(self.home)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.build_header(outer)
        outer.addWidget(self.pages)
        root = QVBoxLayout(self.home)
        root.setContentsMargins(24, 20, 24, 22)
        root.setSpacing(16)
        middle = row(root, 16)
        root.setStretch(1, 1)
        self.build_history_index(panel(middle, 30, 14))
        groups = panel(middle, 56)
        self.build_groups(groups)
        options = panel(middle, 44)
        self.options_panel = options.parentWidget()
        self.build_options(options)
        footer = panel(root, padding=17)
        self.home_footer = footer.parentWidget()
        self.build_footer(footer)
        self.hotkey = QShortcut(QKeySequence("Ctrl+Return"), self)
        self.hotkey.activated.connect(self.add_groups)
        for name, selected in self.state.get("groups", []):
            if name and name not in self.entries:
                self.insert(name, selected)
        if self.state.get("online_groups") is True:
            self.source_mode.setChecked(True)
        else:
            self.changed()
        initial = "groups"
        if not self.online and not self.entries:
            if self.exports_list.items:
                initial = "exports"
            elif self.history_list.items:
                initial = "orders"
        self.switch_list(initial, refresh=False)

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
            **self.state,
            "online_groups": self.online,
            "groups": [[name, entry.check.isChecked()] for name, entry in self.manual_entries.items()],
            "destination": self.path.text(),
            "limit": 0 if self.all_pages.isChecked() else self.limit.value(),
            "today_only": self.today.isChecked(),
            "merge_history": self.merge_history.isChecked(),
            "download_photos": self.download_photos.isChecked(),
        }
        if state == self.state and self.state_file.exists():
            return
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            temp = self.state_file.with_suffix(".tmp")
            temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(self.state_file)
            self.state = state
        except OSError:
            self.detail.setText("无法保存本机偏好设置，本次仍可导出。")

    def build_header(self, root):
        self.nav = QFrame()
        self.nav.setObjectName("navigation")
        self.nav.setStyleSheet("""
            QFrame#navigation {background:white; border-bottom:1px solid #DDE7E6;}
            QPushButton#nav {font-size:14px; border:none; background:transparent;
                             padding:9px 12px; color:#526A6B;}
            QPushButton#nav:hover {background:#F0F6F5;}
            QPushButton#nav:checked {background:#DFF4ED; color:#08745D;}
        """)
        root.addWidget(self.nav)
        line = QHBoxLayout(self.nav)
        line.setContentsMargins(19,12,18,12)
        line.setSpacing(6)
        logo = label("")
        logo.setPixmap(symbol("logo").pixmap(37, 37))
        line.addWidget(logo)
        brand = label("微信群聊导出助手", "headline")
        brand.setStyleSheet("font-size:19px;font-weight:700;color:#103638;")
        line.addWidget(brand)
        line.addStretch()
        self.nav_group = button("群聊导出", lambda: self.switch_list("groups"), "nav")
        self.nav_results = button("本次结果", self.open_results, "nav")
        self.nav_history = button("历史记录", self.open_history, "nav")
        for tab in (self.nav_group, self.nav_results, self.nav_history):
            tab.setCheckable(True)
            line.addWidget(tab)
        line.addStretch()
        self.pending_button = button("", self.review_pending, "soft")
        self.pending_button.setToolTip("自动补导选中的群，无法进群时再提示手动打开。")
        self.pending_button.hide()
        line.addWidget(self.pending_button)
        self.nav_folder = button("打开目录", self.open_folder, "link", "folder", "#007761")
        line.addWidget(self.nav_folder)
        self.connection = QWidget()
        line.addWidget(self.connection)
        line = QHBoxLayout(self.connection)
        line.setContentsMargins(0,0,0,0)
        line.setSpacing(6)
        device_icon = label("")
        device_icon.setPixmap(symbol("device").pixmap(20, 20))
        line.addWidget(device_icon)
        self.device = label("设备待检测")
        self.device.setMaximumWidth(106)
        line.addWidget(self.device)
        self.detect = button("检测连接", lambda: self.launch(None))
        line.addWidget(self.detect)
        self.install_helper = button("安装输入助手", self.confirm_install_helper, "soft")
        self.install_helper.setToolTip("可选。用于在手机微信搜索完整中文群名，已安装则跳过。")
        if sys.platform == "win32" and getattr(sys, "frozen", False):
            line.addWidget(self.install_helper)
        else:
            self.install_helper.setParent(self)
            self.install_helper.hide()
        self.snapshot = button("仅导出当前屏", self.save_current, "soft")
        self.snapshot.setToolTip("先在手机中打开目标群。只读取当前一屏，不切群、不翻页。")
        line.addWidget(self.snapshot)

    def build_groups(self, left):
        tabs = row(left, 6)
        self.groups_tab = button("群聊清单", lambda: self.switch_list("groups"), "switch")
        self.exports_tab = button("导出历史", lambda: self.switch_list("exports"), "switch")
        self.history_tab = button("工单历史", lambda: self.switch_list("orders"), "switch")
        for tab in (self.groups_tab, self.exports_tab, self.history_tab):
            tab.setCheckable(True)
            tab.setStyleSheet("""
                QPushButton { border: none; background: transparent; padding: 6px 10px;
                              font-size: 14px; color: #526A6B; border-radius: 7px; }
                QPushButton:hover { background: #F0F6F5; }
                QPushButton:checked { background: #DFF4ED; color: #08745D; }
            """)
            tabs.addWidget(tab)
        tabs.addStretch()
        rule(left)
        self.group_inputs = QWidget()
        inputs = QVBoxLayout(self.group_inputs)
        inputs.setContentsMargins(0, 0, 0, 0)
        inputs.setSpacing(10)
        left.addWidget(self.group_inputs)
        title = row(inputs)
        self.source_mode = crm_ui.SourceSwitch()
        self.source_mode.toggled.connect(self.change_source)
        title.addWidget(self.source_mode)
        self.counter = label("", "counter")
        title.addWidget(self.counter)
        title.addStretch()
        self.all_button = button("全选", self.toggle_all, "link")
        title.addWidget(self.all_button)
        self.editor = QPlainTextEdit()
        self.editor.setFixedHeight(85)
        self.editor.setPlaceholderText("每行输入一个完整群名，支持批量粘贴")
        self.editor.setAccessibleName("要添加的微信群名，每行一个")
        inputs.addWidget(self.editor)
        self.crm_search = QLineEdit()
        self.crm_search.setClearButtonEnabled(True)
        self.crm_search.setPlaceholderText("搜索群名或潜客 ID")
        self.crm_search.setAccessibleName("筛选线上群名")
        self.crm_search.textChanged.connect(self.filter_online)
        tools = row(inputs, 6)
        tools.addWidget(self.crm_search, 1)
        self.quick_tip = label("⌘ + Return 快速添加" if sys.platform == "darwin" else "Ctrl + Enter 快速添加")
        tools.addWidget(self.quick_tip)
        self.crm_settings = button("CRM 密钥设置", self.configure_crm, "link")
        self.crm_load = button("刷新", self.load_online, "link")
        self.crm_load.setToolTip("群名会自动加载。点击可重新读取最新清单。")
        tools.addWidget(self.crm_load)
        tools.addWidget(self.crm_settings)
        tools.addStretch()
        self.online_controls = [self.crm_search, self.crm_settings, self.crm_load]
        for control in self.online_controls:
            control.hide()
        self.add = button("添加到清单", self.add_groups, "soft", "add", "#0A7960")
        tools.addWidget(self.add)
        self.batch_bar = QWidget()
        actions = QHBoxLayout(self.batch_bar)
        actions.setContentsMargins(0, 0, 0, 0)
        self.batch_scope = QCheckBox("只看本次导出")
        actions.addWidget(self.batch_scope)
        actions.addStretch()
        self.last_batch = button("上次核对", lambda: self.open_multi(last=True), "link")
        actions.addWidget(self.last_batch)
        self.batch_action = button("批量核对", lambda: self.open_multi(), "soft")
        self.batch_action.setToolTip("选择多个客户，批量识别、对照原话和预览提交")
        actions.addWidget(self.batch_action)
        left.addWidget(self.batch_bar)
        self.exports_list = HistoryList()
        self.exports_list.requested.connect(self.open_transcript)
        self.batch_scope.toggled.connect(self.filter_history)
        left.addWidget(self.exports_list, 1)
        self.history_list = HistoryList()
        self.history_list.requested.connect(self.open_batch)
        left.addWidget(self.history_list, 1)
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
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setMinimumHeight(74)
        self.listbox.addWidget(self.empty)
        self.listbox.addStretch()
        self.list_hint = label("按清单顺序逐群导出，群名与勾选状态保存在本机。")
        self.list_hint.setWordWrap(True)
        left.addWidget(self.list_hint)

    def build_history_index(self, layout):
        self.history_index = layout.parentWidget()
        self.history_index.setMinimumWidth(216)
        layout.addWidget(label("全部群聊", "section"))
        self.history_search = QLineEdit()
        self.history_search.setPlaceholderText("搜索群名")
        self.history_search.setClearButtonEnabled(True)
        self.history_search.textChanged.connect(self.filter_history)
        layout.addWidget(self.history_search)
        self.history_pending = QCheckBox("只看待核对")
        self.history_pending.toggled.connect(self.filter_history)
        layout.addWidget(self.history_pending)
        rule(layout)
        self.history_groups = QScrollArea()
        self.history_groups.setWidgetResizable(True)
        self.history_groups.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        layout.addWidget(self.history_groups, 1)
        self.history_tip = label("")
        self.history_tip.setWordWrap(True)
        layout.addWidget(self.history_tip)

    def pick_history(self, name):
        self.history_name = name
        self.filter_history()

    def filter_history(self):
        query = self.history_search.text().strip().casefold()
        chats = self.exports_list.items
        orders = self.history_list.items
        pending = {b.property("group_name") for b in orders if b.property("needs_review")}
        current = self.batch_scope.isChecked() and bool(self.batch_outcomes)
        def in_batch(tile):
            if not current:
                return True
            _, folder, _ = self.batch_outcomes.get(tile.property("group_name"), ("", None, ""))
            return folder is not None and folder in Path(tile.property("source_path")).parents
        counts = {}
        for tiles, column in [(chats, 0), (orders, 1)]:
            for tile in tiles:
                name = tile.property("group_name")
                if query not in name.casefold() or (self.history_pending.isChecked() and name not in pending):
                    continue
                if not column and not in_batch(tile):
                    continue
                counts.setdefault(name, [0,0])[column] += 1
        names = [n for n,c in counts.items() if not current or c[0]]
        if self.history_name not in names:
            self.history_name = ""
        old_position = self.history_groups.verticalScrollBar().value()
        panel_widget = QWidget()
        panel_widget.setObjectName("list")
        content = QVBoxLayout(panel_widget)
        content.setContentsMargins(0,0,4,0)
        content.setSpacing(6)
        for name in [""]+names:
            title = name
            metrics = self.fontMetrics()
            if metrics.horizontalAdvance(name) > 162:
                split = max(1, len(name) // 2)
                title = "\n".join(
                    metrics.elidedText(piece, Qt.ElideMiddle, 162)
                    for piece in (name[:split], name[split:])
                )
            caption = (f"{title}\n导出 {counts[name][0]}    工单记录 {counts[name][1]}"
                       if name else f"全部群聊（{len(names)}）")
            control = button(caption.replace("&","&&"), lambda _=False,n=name: self.pick_history(n))
            control.setAccessibleName(name or "全部群聊")
            control.setToolTip(name)
            control.setCheckable(True)
            control.setChecked(name == self.history_name)
            control.setStyleSheet("""
                QPushButton {text-align:left;padding:10px 12px;border:1px solid #DCE9E6;}
                QPushButton:checked {background:#DEF6ED;color:#00735C;border-color:#85D7BB;}
            """)
            content.addWidget(control)
        content.addStretch()
        self.history_groups.setWidget(panel_widget)
        self.history_groups.verticalScrollBar().setValue(old_position)
        shown = {self.history_name} if self.history_name else set(names)
        self.history_names = [n for n in names if n in shown and counts[n][0]]
        for items, tab, title in [(chats,self.exports_tab,"导出历史"), (orders,self.history_tab,"工单历史")]:
            count=0
            for tile in items:
                on = tile.property("group_name") in shown
                if items is chats:
                    on = on and in_batch(tile)
                elif self.history_pending.isChecked():
                    on = on and tile.property("needs_review")
                tile.setVisible(on)
                count += int(on)
            tab.setText(f"{title}  {count}")
        self.history_tip.setText("按完整群名归档，旧记录保留。" if names else "暂无匹配的群聊，请调整筛选。")
        self.batch_action.setEnabled(bool(self.history_names))
        self.batch_action.setText("核对本群" if self.history_name else "批量核对")

    def refresh_history(self):
        self.exports_list.refresh(self.path.text(), chats=True)
        self.history_list.refresh(self.path.text())
        self.filter_history()
        self.nav_results.setEnabled(not self.worker and bool(self.batch_outcomes or self.exports_list.items))

    def highlight_nav(self, section):
        self.nav_group.setChecked(section=="groups")
        self.nav_results.setChecked(section=="results")
        self.nav_history.setChecked(section=="history")
        self.connection.setVisible(section=="groups")
        self.nav_folder.setVisible(section!="groups")
        self.hotkey.setEnabled(section=="groups" and not self.worker)

    def drop_results(self):
        page = self.results_page
        if not page:
            return True
        if page.worker or page.submitting:
            return False
        self.pages.setCurrentWidget(self.home)
        self.pages.removeWidget(page)
        self.results_page = None
        page.deleteLater()
        return True

    def switch_list(self, tab, *, refresh=True):
        if not self.drop_results():
            return
        group_mode = tab=="groups"
        self.highlight_nav("groups" if group_mode else "history")
        self.groups_tab.setVisible(group_mode)
        self.exports_tab.setVisible(not group_mode)
        self.history_tab.setVisible(not group_mode)
        self.options_panel.setVisible(group_mode)
        self.home_footer.setVisible(group_mode)
        self.history_index.setVisible(not group_mode)
        if not group_mode and refresh:
            self.refresh_history()
        self.groups_tab.setChecked(group_mode)
        self.exports_tab.setChecked(tab=="exports")
        self.history_tab.setChecked(tab=="orders")
        self.group_inputs.setVisible(group_mode)
        self.scroller.setVisible(group_mode)
        self.batch_bar.setVisible(tab=="exports")
        self.batch_scope.setVisible(bool(self.batch_outcomes))
        self.exports_list.setVisible(tab=="exports")
        self.history_list.setVisible(tab=="orders")
        self.list_hint.setText({
            "groups": ("仅查询群名和潜客 ID。新测量会按完整群名在线匹配，已选群始终显示。" if self.online else
                       "按清单顺序逐群导出，群名与勾选状态保存在本机。"),
            "exports": "按导出时间排列。点击记录查看原文，核对时可切换同群的导出版本。",
            "orders": "点击记录可核对本地工单，无需连接手机或再次付费。",
        }[tab])

    def open_history(self):
        self.batch_scope.setChecked(False)
        self.switch_list("exports")

    def open_results(self):
        if self.results_page and not self.results_page.history_mode:
            self.nav_results.setChecked(True)
            return
        self.open_multi(current=True)

    def restore_pending(self, names):
        """Reopen an interrupted batch after an update, without starting an export."""
        if (not names or self.worker or self.crm_query or self.batch_outcomes
                or not self.nav_group.isChecked() or not set(names) <= self.entries.keys()):
            return
        self.review_targets = tuple(dict.fromkeys(names))
        self.review_ids = {n: self.online_ids.get(n) for n in self.review_targets}
        self.batch_outcomes = {
            n: ("stopped", None, "上次导出未完成，请解锁手机并打开微信。")
            for n in self.review_targets
        }
        self.open_results()

    def open_multi(self, *, last=False, current=False):
        from chat_history import exports
        from work_orders.multi_review import last_reviews, load_groups
        from work_orders.results_page import ResultsPage

        if self.worker or self.transcript or self.order_page or not self.drop_results():
            return
        root = Path(self.path.text())
        self.refresh_history()
        previous = last_reviews(root) if last else None
        if last and not previous:
            self.switch_list("exports")
            self.list_hint.setText("尚无批量识别的草稿。请先选择导出记录。")
            return
        outcomes = {}
        names = ()
        if current:
            outcomes = dict(self.batch_outcomes)
            if not outcomes:
                # After restart, restore only the newest export folder, never unrelated groups.
                files = exports(root)[0]
                folder = self.batch_folder
                if not folder and files:
                    folder = root / files[0][1].relative_to(root).parts[0]
                outcomes = {
                    name: ("saved", folder, "")
                    for _, path, name, _, _ in files if folder in path.parents
                }
                if not outcomes:
                    self.switch_list("exports")
                    self.list_hint.setText("未找到本次导出的聊天记录，请检查保存位置。")
                    return
        elif not last:
            names = self.history_names
            if self.batch_scope.isChecked():
                outcomes = {n: self.batch_outcomes[n] for n in names if n in self.batch_outcomes}
            if not names:
                return
        groups, saved = load_groups(root, self.online_ids if self.online else {},
                                    outcomes, names=names, resume=previous)
        if not groups:
            self.switch_list("exports")
            self.list_hint.setText("没有可处理的历史导出，请先导出群聊。")
            return
        retryable = self.retry_targets().intersection(outcomes)
        page = ResultsPage(
            self.pages, root, groups, saved, history=not current, retryable=retryable,
            batch_retryable=self.retry_targets(failed_only=True) if current else (),
        )
        page.retry_group.connect(lambda name: self.retry_results((name,)))
        page.retry_batch.connect(lambda names: self.retry_results(names, failed_only=True))
        page.busy_changed.connect(self.nav.setDisabled)
        self.results_page = page
        self.pages.addWidget(page)
        self.pages.setCurrentWidget(page)
        self.highlight_nav("results" if current else "history")
        self.setWindowTitle("微信群聊导出助手")

    def retry_targets(self, *, failed_only=False):
        # A locked phone produces "error" rather than the manual queue's "deferred".
        return {
            name for name in self.review_targets
            if name in self.entries and name in self.batch_outcomes
            and self.review_ids.get(name) == self.online_ids.get(name)
            and (not failed_only or self.batch_outcomes[name][0] in ("error", "deferred", "stopped"))
        }

    def retry_results(self, names, *, failed_only=False):
        page = self.results_page
        if self.worker or self.crm_query or not page or page.phase != 1:
            return
        if failed_only and (page.history_mode or not page.grid):
            return
        chosen = set(names) & self.retry_targets(failed_only=failed_only)
        groups = tuple(g.name for g in page.groups if g.name in chosen and not g.rows)
        if groups and self.drop_results():
            self.launch_groups(groups, review_targets=self.review_targets)

    def open_transcript(self, file):
        if self.worker or self.transcript or self.order_page:
            return
        try:
            page = TranscriptPage(Path(file), self.close_transcript, self.preview_transcript)
        except Exception:
            self.set_detail("聊天记录读取失败，请检查文件是否已移动或损坏。")
            self.refresh_history()
            return
        self.transcript = page
        self.nav.hide()
        self.hotkey.setEnabled(False)
        self.pages.addWidget(page)
        self.pages.setCurrentWidget(page)
        self.setWindowTitle("聊天记录 · 微信群聊导出助手")

    def close_transcript(self):
        page, self.transcript = self.transcript, None
        self.pages.setCurrentWidget(self.home)
        self.pages.removeWidget(page)
        self.nav.show()
        self.hotkey.setEnabled(self.groups_tab.isChecked())
        self.setWindowTitle("微信群聊导出助手")
        page.deleteLater()

    def preview_transcript(self, menu_message=None):
        file = self.transcript.path
        if not file.is_file():
            QMessageBox.warning(self, "聊天记录已移动", "请返回导出历史并重新选择记录。")
            return
        self.open_batch(file.parent, self.transcript.group, menu_message=menu_message)
        if self.order_page:
            self.order_page.dismiss.setText("返回聊天记录")

    def build_options(self, right):
        right.setSpacing(8)
        heading = row(right)
        heading.addWidget(label("导出设置", "section"))
        heading.addStretch()
        self.key_settings = button("华数 API Key 设置", self.configure_key, "link")
        self.key_settings.setVisible(sys.platform in ("darwin", "win32"))
        heading.addWidget(self.key_settings)
        engine = row(right, 8)
        engine.addWidget(label("聊天记录识别", "key"))
        self.recognition = QComboBox()
        self.recognition.setObjectName("recognition")
        self.recognition.setAccessibleName("聊天记录识别")
        self.recognition.addItem("本地 OCR（免费）", False)
        self.recognition.addItem("华数 DeepSeek V4.1 Flash（付费）", True)
        self.recognition.ensurePolished()
        width = self.recognition.fontMetrics().horizontalAdvance(self.recognition.itemText(1))
        self.recognition.setMinimumSize(width + 34, 34)
        self.recognition.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.recognition.setCursor(Qt.PointingHandCursor)
        engine.addWidget(self.recognition, 1)
        rule(right)
        right.addWidget(label("每个群的采集范围", "key"))
        self.all_pages = QRadioButton("全部记录")
        self.all_pages.setToolTip("全部可加载记录")
        self.today = QRadioButton("当日")
        self.today.setToolTip("按手机日期筛选，从微信居中的首个纯时间标记（如 08:16）开始保留。")
        self.limited = QRadioButton("最近")
        self.options = QButtonGroup(self)
        size = row(right, 6)
        for option in (self.all_pages, self.today, self.limited):
            self.options.addButton(option)
            size.addWidget(option)
            if option is not self.limited:
                size.addStretch()
        self.limit = QSpinBox()
        self.limit.setRange(1, 99999)
        self.limit.setFixedWidth(72)
        self.limit.setButtonSymbols(QSpinBox.NoButtons)
        self.limit.setAlignment(Qt.AlignCenter)
        self.limit.setToolTip("输入每群最多采集的屏数，或用上下键调整")
        limit = self.state.get("limit", 2)
        if not isinstance(limit, int) or not 0 <= limit <= 99999:
            limit = 0
        self.limit.setValue(limit or 30)
        self.limited.toggled.connect(self.limit.setEnabled)
        if self.state.get("today_only") is True:
            self.today.setChecked(True)
        else:
            (self.limited if limit else self.all_pages).setChecked(True)
        self.limit.setEnabled(self.limited.isChecked())
        size.addWidget(self.limit)
        size.addWidget(label("屏", "key"))
        rule(right)
        files = row(right)
        self.download_photos = QCheckBox("同时下载聊天图片")
        self.download_photos.setChecked(self.state.get("download_photos", True) is True)
        self.download_photos.setToolTip(
            "打开完整可见的照片，通过微信保存到手机相册，再复制到导出目录。"
            "表情、视频、截断或无法核实的图片保留截图。下次启动会记住此选择。"
        )
        files.addWidget(self.download_photos)
        files.addStretch()
        self.order_preview = button("工单预览…", self.preview_orders, "soft")
        self.order_preview.setToolTip("查看历史识别记录，对照原话编辑和确认本地工单")
        files.addWidget(self.order_preview)
        self.merge_history = QCheckBox("合并同群记录，跳过重复消息")
        self.merge_history.setChecked(self.state.get("merge_history", True) is not False)
        self.merge_history.setToolTip(
            "按保存位置、完整群名、采集模式和手机日期匹配上次导出。"
            "「当日」核对到上次的时间和消息后停止翻页。无法核实时继续向前查找。"
            "有新增时另存完整记录，原文件保留。「仅导出当前屏」单独保存。"
        )
        right.addWidget(self.merge_history)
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
        if sys.platform == "darwin":
            default = Path.home() / "WeChatGroupExports"
        saved_dir = self.state.get("destination")
        self.set_path(saved_dir if isinstance(saved_dir, str) and saved_dir else str(default))
        right.addWidget(self.path)
        right.addStretch()
        self.engine_tip = label("", "tip")
        self.engine_tip.setWordWrap(True)
        self.engine_tip.setMinimumHeight(58)
        right.addWidget(self.engine_tip)
        self.download_photos.toggled.connect(self.update_engine)
        self.today.toggled.connect(self.update_engine)
        self.recognition.currentIndexChanged.connect(self.update_engine)
        self.update_engine()

    def update_engine(self):
        cloud = self.recognition.currentData()
        self.recognition.setToolTip(self.recognition.currentText())
        photos = self.download_photos.isChecked()
        self.snapshot.setToolTip(
            "只导出当前屏，不翻页。会打开可识别的照片并保存到手机相册和电脑。" if photos
            else "先在手机中打开目标群。只读取当前一屏，不切群、不翻页。"
        )
        if photos:
            self.engine_tip.setText(
                ("边翻页边保存，电脑只保留当日照片，手机相册可能多出跨日照片。"
                 if self.today.isChecked() else "照片会保存到手机相册和电脑，请勿操作手机。")
                + ("预览确认后上传截图，按用量计费。" if cloud else "无法核实的图片保留截图。")
            )
            return
        if self.today.isChecked():
            self.engine_tip.setText(
                "按微信居中的时间（如 08:16）筛选当日消息。"
                + ("确认预览后上传华数，按用量计费。" if cloud else "找不到当日时间标记时跳过。")
            )
            return
        self.engine_tip.setText(
            "每群采集完先预览，确认后上传至华数识别并生成文件。按用量计费。"
            if cloud else
            "每群采集完在本机识别并生成文件。请使用竖屏、浅色模式和默认字号。"
        )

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
        self.history_name = ""
        self.history_search.clear()
        self.history_pending.setChecked(False)
        self.path.setText(str(path))
        self.path.setCursorPosition(len(str(path)))
        self.path.setToolTip(str(path))
        self.batch_folder = None
        self.batch_outcomes.clear()
        self.batch_scope.setChecked(False)
        self.batch_scope.hide()
        self.refresh_history()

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
                raise OSError("请手动打开保存目录。")
        except OSError as exc:
            QMessageBox.warning(self, "无法打开目录", str(exc))

    def insert(self, name, selected=True):
        entry = GroupRow(name, selected, self)
        self.entries[name] = entry
        self.listbox.insertWidget(self.listbox.count() - 1, entry)

    def change_source(self, online):
        self.clear_pending()
        self.online = online
        if self.online:
            self.entries = {}
        else:
            self.clear_online()
            self.crm_reselect.clear()
            self.entries = self.manual_entries
        for entry in self.manual_entries.values():
            entry.setVisible(not self.online)
        for control in (self.editor, self.add, self.quick_tip):
            control.setVisible(not self.online)
        for control in self.online_controls:
            control.setVisible(self.online)
        self.switch_list("groups")
        if self.online:
            self.load_online()
        else:
            self.empty.setText("添加群名后，可在这里勾选多个群。")
            self.changed()
            self.status.setText("手动输入")
            self.set_detail("手动清单已恢复。")

    def clear_online(self):
        if self.entries is not self.manual_entries:
            for entry in self.entries.values():
                self.listbox.removeWidget(entry)
                entry.hide()
                entry.deleteLater()
            self.entries.clear()
        self.online_ids.clear()
        self.crm_search.clear()

    def configure_crm(self):
        dialog = crm_ui.CrmSettings(self)
        if dialog.exec() == QDialog.Accepted:
            self.clear_pending()
            self.clear_online()
            self.load_online()
        dialog.deleteLater()

    def load_online(self):
        if self.defer_online or self.worker or not self.online:
            return
        self.crm_reselect = {n: self.online_ids[n] for n in self.selected()}
        self.pending_button.setEnabled(False)
        self.clear_online()
        self.changed()
        self.crm_load.setVisible(False)
        self.crm_search.setEnabled(False)
        try:
            saved = api_key.has_saved_key(crm=True)
        except (OSError, RuntimeError):
            self.online_error("无法读取 CRM 密钥，请检查本机配置。")
            return
        if not saved:
            self.online_error("请在「CRM 密钥设置」中保存密钥，保存后会自动加载群名。")
            return
        self.empty.setText("正在加载线上群名…")
        self.status.setText("正在加载线上群名…")
        self.set_detail("只读查询 CRM，不会上传聊天记录或照片。")
        self.crm_settings.setEnabled(False)
        # Reuse an in-flight lookup on a rapid off/on toggle. Settings cannot
        # change while this request is in progress.
        if self.crm_query is None:
            self.crm_query = crm_ui.Query(crm.groups)
            self.crm_query.finished.connect(self.online_loaded)
            self.crm_query.start()

    def online_error(self, message):
        self.empty.setText(message)
        if not self.worker:
            self.status.setText("未加载线上群名")
            self.set_detail(message)

    def online_loaded(self):
        query, self.crm_query = self.crm_query, None
        query.deleteLater()
        self.crm_settings.setEnabled(not self.worker)
        if self.quit_after:
            if not self.worker:
                self.close()
            return
        if not self.online:
            return
        self.crm_load.setVisible(True)
        self.crm_load.setText("重试" if query.error else "刷新")
        self.crm_load.setEnabled(not self.worker)
        previous, self.crm_reselect = self.crm_reselect, {}
        if query.error:
            self.online_error(query.error)
            return
        found = query.result
        self.online_ids = {n: ident for n, ident in found.items() if ident is not None}
        page = self.results_page
        if page and not page.worker and page.phase == 1:
            for group in page.groups:
                if not group.lead:
                    group.lead = str(self.online_ids.get(group.name) or "")
            if not page.grid:
                page.render()
        for name, (_, ident) in list(self.pending_groups.items()):
            if self.online_ids.get(name) != ident:
                del self.pending_groups[name]
        for name, ident in self.online_ids.items():
            self.insert(name, previous.get(name) == ident)
            entry = self.entries[name]
            entry.remove.hide()
            entry.check.setEnabled(not self.worker)
            entry.show_state(f"ID {ident}")
            if name in self.pending_groups:
                self.mark_pending(name)
        self.update_pending()
        skipped = len(found) - len(self.entries)
        self.empty.setText("暂无可用的线上群名。")
        self.changed()
        self.crm_search.setEnabled(not self.worker and bool(self.entries))
        if not self.worker:
            self.status.setText(f"已加载 {len(self.entries)} 个线上群")
            self.set_detail(f"跳过 {skipped} 个重名群，请在 CRM 核对。" if skipped else "勾选需要导出的群聊。")

    def filter_online(self):
        if not self.online:
            return
        text = self.crm_search.text().strip().casefold()
        for name, entry in self.entries.items():
            match = text in name.casefold() or text in str(self.online_ids[name])
            entry.setVisible(match or entry.check.isChecked() or name in self.pending_groups)
        self.all_button.setEnabled(not text and bool(self.entries) and not self.worker)
        if self.entries:
            self.empty.setText("未找到符合条件的群名。")
            self.empty.setVisible(not any(not e.isHidden() for e in self.entries.values()))

    def discard(self, name):
        if self.worker:
            return
        self.pending_groups.pop(name, None)
        self.update_pending()
        item = self.entries.pop(name)
        item.hide()
        self.listbox.removeWidget(item)
        item.deleteLater()
        self.changed()

    def add_groups(self):
        if self.worker or self.online:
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
        self.switch_list("groups")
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
        typed = not self.online and split_names(self.editor.toPlainText())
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
        self.filter_online()
        self.refresh_action()
        self.store_state()

    def preview_orders(self):
        if self.worker:
            return
        groups = self.selected()
        recent = self.batch_folder
        if recent and not (recent / "聊天记录.xlsx").exists():
            candidates = list(recent.glob("*/聊天记录.xlsx"))
            if len(candidates) == 1:
                recent = candidates[0].parent
        self.open_batch(recent, groups[0] if len(groups) == 1 else "")

    def open_batch(self, recent, group="", *, menu_message=None):
        if self.worker or self.order_page:
            return
        page = OrderDialog(self.pages, self.path.text(), recent, group,
                           menu_message=menu_message, online=self.online)
        self.order_page = page
        self.nav.hide()
        self.home_size = self.size()
        self.home_position = self.pos()
        page.closed.connect(self.return_home)
        self.pages.addWidget(page)
        self.pages.setCurrentWidget(page)
        self.hotkey.setEnabled(False)
        self.setWindowTitle("工单预览 · 微信群聊导出助手")
        if not self.isMaximized() and not self.isFullScreen():
            area = self.screen().availableGeometry()
            self.resize(max(self.width(), min(1160, area.width() - 40)),
                        max(self.height(), min(815, area.height() - 66)))
            if self.frameGeometry().right() > area.right() or self.frameGeometry().bottom() > area.bottom():
                self.move(area.center() - self.rect().center())

    def return_home(self):
        page, self.order_page = self.order_page, None
        self.pages.setCurrentWidget(self.home)
        self.pages.removeWidget(page)
        self.nav.setVisible(not self.transcript)
        self.hotkey.setEnabled(self.groups_tab.isChecked() and not self.transcript)
        self.setWindowTitle("微信群聊导出助手")
        if not self.isMaximized() and not self.isFullScreen():
            self.resize(self.home_size)
            self.move(self.home_position)
        if self.transcript and not page.output:
            self.pages.setCurrentWidget(self.transcript)
            self.hotkey.setEnabled(False)
            self.setWindowTitle("聊天记录 · 微信群聊导出助手")
        elif page.output:
            if self.transcript:
                self.close_transcript()
            self.switch_list("orders")
            self.status.setText("已查看本地工单")
            self.set_detail(str(page.output))
        else:
            self.refresh_history()
        page.deleteLater()

    def configure_key(self):
        dialog = KeyDialog(self)
        if dialog.exec() == QDialog.Accepted:
            self.status.setText("华数 API Key 已保存")
            self.set_detail("选择华数识别时会使用本地配置文件中的密钥。")
        dialog.deleteLater()

    def save_current(self):
        self.launch(Job((), Path(self.path.text()), 1, current_only=True,
                        deepseek=self.recognition.currentData(), today_only=self.today.isChecked(),
                        download_photos=self.download_photos.isChecked()))

    def approve_image(self, preview):
        worker = self.worker
        try:
            if worker and not worker.stop.is_set():
                worker.key = confirm_image(self, preview)
        finally:
            if worker:
                worker.decision.set()

    def confirm_chat(self, name, *, manual=False):
        worker = self.worker
        if not worker:
            return
        try:
            if worker.stop.is_set():
                return
            box = QMessageBox(self)
            box.setOption(QMessageBox.Option.DontUseNativeDialog)
            box.setTextFormat(Qt.PlainText)
            retry = worker.job and worker.job.review_targets
            if manual:
                box.setWindowTitle("补导群聊" if retry else "在手机上打开群聊")
                box.setText(f"请在手机微信中打开「{name}」")
                if retry:
                    box.setInformativeText(
                        f"补导 {self.finished_groups + 1} / {len(worker.job.groups)}  ·  "
                        "自动进群未成功，请手动打开目标群，收起键盘后再点「已打开，核对群名」。"
                        "跳过后仍保留在待处理列表。"
                    )
                else:
                    box.setInformativeText(
                        "未能自动确认目标群。请手动搜索并进入群聊，收起键盘后再继续。"
                        "无需安装输入法，助手会重新核对当前页面。"
                    )
                proceed = box.addButton("已打开，核对群名", QMessageBox.AcceptRole)
            else:
                box.setWindowTitle("确认当前群聊")
                box.setText(f"请看手机，当前打开的是「{name}」吗？")
                box.setInformativeText("助手没能从标题认出这个群。继续后，聊天记录将保存在该群名下。")
                proceed = box.addButton("是，继续导出", QMessageBox.AcceptRole)
            skip = box.addButton("跳过此群", QMessageBox.RejectRole)
            stop_retry = None
            if retry and self.finished_groups + 1 < len(worker.job.groups):
                stop_retry = box.addButton("停止补导", QMessageBox.DestructiveRole)
            box.setDefaultButton(skip)
            box.setEscapeButton(skip)
            box.exec()
            if stop_retry and box.clickedButton() is stop_retry:
                self.request_stop()
            worker.chat_approved = box.clickedButton() is proceed
            box.deleteLater()
        finally:
            worker.chat_decision.set()

    def update_pending(self):
        count = len(self.pending_groups)
        self.pending_button.setText(f"待处理 {count}")
        self.pending_button.setVisible(bool(count))
        self.pending_button.setEnabled(not self.worker and not self.crm_query and bool(self.entries))

    def clear_pending(self):
        self.pending_groups.clear()
        self.review_targets = ()
        self.review_ids.clear()
        self.update_pending()

    def mark_pending(self, name):
        reason, _ = self.pending_groups[name]
        self.entries[name].show_state(f"待处理 · {reason}", "bad")

    def review_pending(self):
        if self.worker or self.crm_query or not self.pending_groups:
            return
        pending = {name: reason for name, (reason, ident) in self.pending_groups.items()
                   if name in self.entries and self.online_ids.get(name) == ident}
        if not pending:
            return
        dialog = PendingGroups(self, pending)
        try:
            if dialog.exec() == QDialog.Accepted and dialog.selected():
                self.launch_groups(dialog.selected(), review_targets=self.review_targets)
        finally:
            dialog.deleteLater()

    def start_batch(self):
        if self.worker:
            return
        if not self.online and self.editor.toPlainText().strip():
            self.add_groups()
        if self.selected():
            self.launch_groups(self.selected())

    def launch_groups(self, groups, *, review_targets=()):
        self.store_state()
        self.launch(Job(
            groups, Path(self.path.text()),
            self.limit.value() if self.limited.isChecked() else 0,
            deepseek=self.recognition.currentData(),
            today_only=self.today.isChecked(),
            download_photos=self.download_photos.isChecked(),
            review_targets=review_targets,
            merge_history=self.merge_history.isChecked(),
        ))

    def busy(self, value):
        self.nav_history.setEnabled(not value)
        self.nav_results.setEnabled(not value and bool(self.batch_outcomes or self.exports_list.items))
        self.update_pending()
        self.batch_bar.setEnabled(not value)
        self.history_list.setEnabled(not value)
        self.exports_list.setEnabled(not value)
        for control in self.online_controls:
            control.setEnabled(not value and self.crm_query is None)
        for w in [self.source_mode, self.editor, self.browse,
                  self.detect, self.install_helper, self.snapshot, self.key_settings,
                  self.download_photos, self.merge_history, self.order_preview,
                  self.all_pages, self.today, self.limited, self.recognition]:
            w.setEnabled(not value)
        self.all_button.setEnabled(not value and bool(self.entries) and not self.crm_search.text().strip())
        self.limit.setEnabled(not value and self.limited.isChecked())
        for entry in self.entries.values():
            entry.check.setEnabled(not value)
            entry.remove.setEnabled(not value)
        self.stop.setEnabled(value and self.worker.job is not None and not self.worker.job.current_only)
        self.refresh_action()

    def confirm_install_helper(self):
        if self.worker:
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle("安装输入助手")
        dialog.setText("在当前连接的安卓手机上安装「群聊导出输入助手」？")
        dialog.setInformativeText(
            "只需安装一次。批量搜索时会临时切换输入法，在微信搜索框填入完整群名，随后恢复。"
            "请只连接一台手机，并在手机上确认安装。手动打开群聊无需安装。"
        )
        install = dialog.addButton("继续安装", QMessageBox.AcceptRole)
        cancel = dialog.addButton("取消", QMessageBox.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        if dialog.clickedButton() == install:
            self.launch(None, install=True)
        dialog.deleteLater()

    def launch(self, job, *, install=False):
        if self.worker or not self.drop_results():
            return
        self.worker = self.worker_factory(job)
        if install:
            self.worker.install_requested = True
        if job and job.deepseek:
            self.worker.preview.connect(self.approve_image)
        self.worker.event.connect(self.on_event)
        self.worker.finished.connect(self.finished)
        self.busy(True)
        self.messages = []
        self.photo_results = []
        self.finished_groups = 0
        self.empty_groups = 0
        self.duplicate_groups = 0
        self.error_groups = 0
        self.success = 0
        self.partial = 0
        self.failed = False
        self.status.setText("正在检测设备…")
        self.set_detail("请确认已连接数据线并允许 USB 调试。")
        self.progress.setRange(0, 0)
        if job:
            self.batch_folder = None
            if not job.review_targets:
                self.batch_outcomes.clear()
            if not job.current_only:
                for name in job.groups:
                    self.batch_outcomes[name] = ("stopped", None, "本次尚未导出。")
            self.batch_scope.setChecked(bool(self.batch_outcomes))
        if job and not job.current_only:
            if not job.review_targets:
                self.clear_pending()
                self.review_targets = job.groups
                self.review_ids = {name: self.online_ids.get(name) for name in job.groups}
            self.switch_list("groups")
            for n, e in self.entries.items():
                if n in job.groups:
                    e.show_state("排队中")
                elif not job.review_targets:
                    e.show_state("未选择")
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
            if self.worker.job and self.worker.job.current_only:
                self.status.setText("正在识别当前群聊…")
                self.set_detail("只读取当前一屏，请保持微信在前台。")
            else:
                self.set_detail("请在手机上打开微信，选好群聊后开始导出。")
        elif event == "installing":
            self.status.setText("正在安装输入助手…")
            self.set_detail("请在手机上确认安装，期间保持 USB 连接。")
        elif event == "installed":
            self.status.setText("输入助手已就绪")
            self.set_detail(text)
        elif event in ("confirm_chat", "open_chat"):
            self.confirm_chat(name, manual=event == "open_chat")
        elif event in ("cancelled", "upload"):
            self.status.setText(text)
            self.set_detail("仅在确认后上传预览图，不会自动提交其他屏幕。")
        elif event == "photo":
            self.status.setText(text)
        elif event == "photo_result":
            self.photo_results.append((name, text))
        elif event == "progress_day":
            self.set_detail(text)
        elif event == "no_today":
            self.status.setText("当前屏未识别到当日消息")
            self.set_detail(text)
        elif event == "snapshot":
            self.success = 1
            self.status.setText("当前屏已导出，请核对原图")
            self.set_detail(text)
            self.progress.setRange(0, 1)
            self.progress.setValue(1)
        elif event == "folder":
            self.batch_folder = Path(text)
        elif event == "fatal":
            self.failed = True
            self.device.setText("请检查连接或设置")
            self.device.setStyleSheet("color:#AD4A24;")
            self.status.setText("任务中断")
            self.set_detail(text)
            self.messages.append(text)
        elif event == "fallback":
            self.messages.append(f"{name}\n{text}" if name else text)
        elif event == "progress":
            self.status.setText(
                f"{self.finished_groups + 1} / {len(self.worker.job.groups)}   {name}"
            )
            self.entries[name].show_state(text, "good")
            self.scroller.ensureWidgetVisible(self.entries[name])
            self.set_detail(text)
            self.status.setToolTip(name)
        elif event in ("saved", "partial", "error", "stopped", "empty", "deferred", "duplicate"):
            if name in self.batch_outcomes:
                self.batch_outcomes[name] = (event, self.batch_folder, text)
            self.finished_groups += 1
            if event == "duplicate":
                self.duplicate_groups += 1
            if event == "empty":
                self.empty_groups += 1
            if event == "saved":
                self.success += 1
            if event == "partial":
                self.partial += 1
            if event == "error":
                self.error_groups += 1
            if event in ("partial", "error"):
                state = "部分保存" if event == "partial" else "未导出"
                self.messages.append(f"{name}  ·  {state}\n{text}")
            if event == "deferred":
                self.pending_groups[name] = (text, self.online_ids.get(name))
                self.mark_pending(name)
            else:
                if event in ("saved", "partial", "empty", "duplicate"):
                    self.pending_groups.pop(name, None)
                role = {"saved": "good", "empty": "small", "duplicate": "small"}.get(event, "bad")
                self.entries[name].show_state(text, role)
            self.update_pending()
            self.progress.setRange(0, len(self.worker.job.groups))
            self.progress.setValue(self.finished_groups)
        elif event == "end":
            summary = f"{text}  ·  已导出 {self.success} 群，部分保存 {self.partial} 群"
            if self.duplicate_groups:
                summary += f"，无新增 {self.duplicate_groups} 群"
            if self.empty_groups:
                summary += f"，跳过 {self.empty_groups} 群"
            if self.error_groups:
                summary += f"，失败 {self.error_groups} 群"
            self.status.setText(summary)
            if self.batch_folder and not self.batch_folder.is_dir():
                self.batch_folder = None
            if self.pending_groups:
                self.set_detail(f"还有 {len(self.pending_groups)} 个群待处理，可在「本次结果」选择补导。")
                return
            if self.duplicate_groups and self.duplicate_groups == len(self.worker.job.groups):
                self.set_detail("没有新增消息，已跳过重复导出。可在「导出历史」查看原记录。")
                return
            if self.worker.job and self.worker.job.today_only and not (self.success or self.partial):
                if self.empty_groups == len(self.worker.job.groups) and self.empty_groups:
                    self.set_detail("未识别到当日时间标记，本次没有保存或上传聊天记录。")
                    return
            if self.worker.job and self.worker.job.download_photos and self.photo_results:
                if len(self.photo_results) == 1:
                    self.set_detail(self.photo_results[0][1])
                else:
                    self.set_detail("各群图片下载结果请悬停查看，详情见聊天记录.md。")
                    self.detail.setToolTip("\n".join(f"{group}　{note}" for group, note in self.photo_results))
                return
            self.set_detail(
                "在「本次结果」识别并核对工单和测量。"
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
        if worker.job and self.failed and (self.success or self.partial or self.duplicate_groups):
            self.switch_list("exports")
        if self.progress.maximum() == 0:
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
        for e in self.entries.values():
            if e.name in self.pending_groups:
                self.mark_pending(e.name)
            elif e.note.text() == "排队中":
                e.show_state("未执行")
        if self.quit_after:
            self.close()
            return
        if worker.job and not self.failed and (self.batch_outcomes or self.success):
            self.open_results()
        if self.messages:
            title = "导出提示" if worker.job else "连接提示"
            dialog = result_notice(self, title, self.messages)
            dialog.exec()
            dialog.deleteLater()

    def closeEvent(self, event):
        if self.results_page and (self.results_page.worker or self.results_page.submitting):
            event.ignore()
            return
        if self.order_page and not self.order_page.can_exit():
            event.ignore()
            return
        if self.worker:
            self.quit_after = True
            self.request_stop()
            event.ignore()
            return
        if self.crm_query is not None:
            self.quit_after = True
            event.ignore()
            return
        self.store_state()
        super().closeEvent(event)
