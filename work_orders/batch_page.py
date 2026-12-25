"""Native export selection, batch review and explicit CRM submission."""

from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QElapsedTimer, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QImageReader,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
)

import crm
import crm_ui
from design import symbol
from work_orders import alerts, evidence_ui
from work_orders import followup_batch as fb
from work_orders import multi_review as model
from work_orders.followup_ui import build_cards, preview_plan
from work_orders.photo_review import photo_count
from work_orders.review_widgets import THEME, EditForm, icon

ACCENT = "#008367"
INK = "#142F30"
MID = "#506D6D"
TEAL = "#00735C"
ORANGE = "#A75518"
GRAY = "#587171"
LINE = "#E1EBE9"
WHITE = "#FFFFFF"
STYLE = """
QWidget#window, QDialog {background: #F2F6F6;}
QLabel {font-size:14px;color:#183736;}
QPushButton:focus {border:1px solid #229F88;}
QPushButton#primary:disabled {color:#4B7269;background:#E1EDE9;}
QPushButton#primary {min-width:109px; padding:11px 19px; font-size:14px;}
QPushButton#soft {padding:8px 14px;}
QPushButton#link {font-size:13px; font-weight:600; padding:4px 5px;}
QLineEdit {background:#F6F9F9; padding:7px; border:1px solid #DFE9E8;}
QLineEdit:focus {background:white; border:1px solid #008367;}
QCheckBox {font-size:13px; color:#274949; font-weight:500;}
QCheckBox::indicator:disabled {background:#F2F5F5; border:1px solid #DCE6E5; border-radius:4px;}
QSplitter::handle {background:transparent;}
QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget {background:transparent;}
QToolTip {color:white; background:#164140;}
"""


def box(parent=None, horizontal=False, gap=0, margin=0, style="", grow=0):
    w = QFrame()
    w.setObjectName("surface" if style else "plain")
    if style:
        w.setStyleSheet("QFrame#surface{" + style + "}")
    lay = (QHBoxLayout if horizontal else QVBoxLayout)(w)
    lay.setSpacing(gap)
    lay.setContentsMargins(*((margin,) * 4 if isinstance(margin, int) else margin))
    if parent is not None:
        parent.addWidget(w, grow)
    return w, lay


def h(parent=None, gap=8, margin=0, style="", grow=0):
    return box(parent, True, gap, margin, style, grow)


def label(lay, text, size=14, ink=INK, bold=False, *, wrap=False, grow=0, bg="", pad="", rounding=6):
    q = QLabel(str(text))
    q.setTextFormat(Qt.PlainText)
    q.setWordWrap(wrap)
    q.setStyleSheet(
        f"font-size:{size}px;font-weight:{600 if bold else 400};color:{ink};"
        f"background:{bg or 'transparent'};border:none;border-radius:{rounding}px;padding:{pad or '0px'};"
    )
    if wrap or grow:
        q.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    lay.addWidget(q, grow)
    return q


def chip(lay, text, tone="good"):
    c, b = {
        "good": (TEAL, "#DDF5EC"),
        "warn": (ORANGE, "#FFF0DC"),
        "mute": (GRAY, "#EDF2F2"),
        "blue": ("#326B9D", "#E9F2FC"),
        "red": ("#AB4234", "#FDEEEA"),
    }[tone]
    tag = label(lay, text, 12, c, True, bg=b, pad="4px 8px")
    tag.setFixedHeight(25)
    lay.setAlignment(tag, Qt.AlignVCenter)
    return tag


def glyph(lay, kind, n=20, color=TEAL):
    w = QLabel()
    i = symbol(kind, color) if kind in ("logo", "device", "folder", "save") else icon(kind, color)
    w.setPixmap(i.pixmap(n * 2, n * 2))
    w.setScaledContents(True)
    w.setFixedSize(n, n)
    lay.addWidget(w)
    return w


def btn(lay, title, fn, kind="", ico="", enabled=True):
    w = QPushButton(title)
    w.setAutoDefault(False)
    w.setEnabled(enabled)
    w.setObjectName(kind)
    w.setCursor(Qt.PointingHandCursor)
    if ico:
        w.setIcon(icon(ico, WHITE if kind == "primary" else TEAL))
        w.setIconSize(QSize(16, 16))
    w.clicked.connect(lambda checked=False: fn())
    lay.addWidget(w)
    return w


def check(lay, name, value, fn, visible=True, part=False):
    c = QCheckBox()
    c.setAccessibleName(name)
    c.setToolTip(name)
    c.setCursor(Qt.PointingHandCursor)
    c.setFixedSize(20, 22)
    c.setChecked(value)
    if part:
        c.setTristate(True)
        c.setCheckState(Qt.PartiallyChecked)
        c.setStyleSheet(
            "QCheckBox::indicator:indeterminate{background:#008367;border:4px solid #D1EDE5;border-radius:5px;width:10px;height:10px;}"
        )
    c.setEnabled(visible)
    # macOS accessibility can change the value without emitting clicked.
    c.checkStateChanged.connect(lambda _: fn())
    lay.addWidget(c)
    return c


def rule(lay):
    q = QFrame()
    q.setFixedHeight(1)
    q.setStyleSheet(f"background:{LINE};border:none;")
    lay.addWidget(q)


def scroll(lay, pad=0, gap=0):
    v = QScrollArea()
    v.setFrameShape(QFrame.NoFrame)
    v.setWidgetResizable(True)
    v.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    content, b = box(margin=pad, gap=gap)
    v.setWidget(content)
    lay.addWidget(v, 1)
    return v, b


class Snippet(QLabel):
    def __init__(self, words):
        super().__init__(words)
        self.setTextFormat(Qt.PlainText)
        self.setToolTip(words)
        self.elide = Qt.ElideRight
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def set_words(self, words):
        self.setToolTip(words)
        self.setText(
            self.fontMetrics().elidedText(words, self.elide, max(25, self.width() - 8))
        )

    def resizeEvent(self, event):
        self.set_words(self.toolTip())
        super().resizeEvent(event)


class Row(QFrame):
    def __init__(self, lay, fn, selected=False):
        super().__init__()
        self.fn = fn
        self.setObjectName("hit")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setStyleSheet(
            "QFrame#hit {border-radius:9px;border:1px solid transparent;background:white;}"
            "QFrame#hit:hover {background:#F3F9F7;}"
            "QFrame#hit:focus {border:1px solid #008367;}"
            if not selected
            else "QFrame#hit{background:#E5F6F0;border:1px solid #AFE0D1;border-radius:9px;}"
        )
        lay.addWidget(self)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.fn()
        else:
            super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.fn()
        else:
            super().keyPressEvent(e)


PANEL = "background:white;border:1px solid #DDE7E6;border-radius:13px;"


def short(lay, words, size=14, bold=True, grow=1, *, name=False):
    snippet = Snippet(words)
    if name:
        snippet.elide = Qt.ElideMiddle
    snippet.setStyleSheet(f"font-size:{size}px;font-weight:{600 if bold else 400};color:{INK};")
    lay.addWidget(snippet, grow)
    return snippet


class Recognition(QThread):
    progress = Signal(int, int, str)
    group_finished = Signal(int, bool)

    def __init__(self, groups, dest, cloud):
        super().__init__()
        self.groups = groups
        self.dest = dest
        self.cloud = cloud
        self.results = {}

    def run(self):
        run_id = uuid4().hex
        for position, (i, g) in enumerate(self.groups.items(), 1):
            if self.isInterruptionRequested():
                break
            self.progress.emit(position, 0, "正在读取聊天记录…")
            try:
                self.results[i] = model.generate(
                    g,
                    self.dest,
                    cloud=self.cloud,
                    run_id=run_id,
                    progress=lambda message, completed, pos=position: self.progress.emit(
                        pos, completed, message
                    ),
                )
            except (ValueError, RuntimeError) as exc:
                self.results[i] = str(exc)
            except Exception:
                self.results[i] = "未能保存本机草稿，请检查文件及权限。"
            self.group_finished.emit(position, not isinstance(self.results[i], str))


class RecognitionBar(QProgressBar):
    """Solid fill for finished steps, moving highlight only in the current step."""

    def __init__(self, steps):
        super().__init__()
        self.setAccessibleName("识别进度")
        self.setTextVisible(False)
        self.setFixedHeight(14)
        self.setRange(0, steps)
        self.setValue(0)
        self.clock = QElapsedTimer()
        self.clock.start()
        self.animation = QTimer(self, interval=40)
        self.animation.timeout.connect(self.update)
        self.animation.start()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        track = QPainterPath()
        track.addRoundedRect(self.rect().toRectF(), 7, 7)
        painter.setClipPath(track)
        painter.fillRect(self.rect(), QColor("#D6E7E4"))
        unit = self.width() / self.maximum()
        left = round(self.value() * unit)
        painter.fillRect(0, 0, left, self.height(), QColor(ACCENT))
        if self.value() < self.maximum():
            span = min(220, unit)
            x = left - span + (unit + span) * (self.clock.elapsed() % 1600) / 1600
            pulse = QLinearGradient(x, 0, x + span, 0)
            pulse.setColorAt(0, QColor("#70CBB6"))
            pulse.setColorAt(0.5, QColor("#008367"))
            pulse.setColorAt(1, QColor("#70CBB6"))
            painter.fillRect(left, 0, round(unit), self.height(), pulse)


class RecognitionProgress(QFrame):
    """Keep the active group and stage visible above either results view."""

    def __init__(self, worker, rows):
        super().__init__()
        self.setObjectName("recognitionProgress")
        self.setStyleSheet(
            "QFrame#recognitionProgress {background:#FFFFFF; border-bottom:1px solid #CADFD9;}"
        )
        self.groups = list(worker.groups.values())
        self.rows = [rows.get(i) for i in worker.groups]
        for status in self.rows:
            if status is not None:
                status.show()
        self.offsets = [0]
        for group in self.groups:
            # Each photo and the final group summary are separate steps.
            self.offsets.append(self.offsets[-1] + photo_count(group.rows) + 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 15, 22, 17)
        layout.setSpacing(10)
        _, line = h(layout, 11)
        self.counter = chip(line, "")
        self.name = short(line, "", 16, name=True)
        self.elapsed = label(line, "已用时 00:00", 13, MID)
        self.stop = btn(line, "完成当前群后停止", self.request_stop, "soft")
        self.stop.clicked.connect(worker.requestInterruption)
        self.bar = RecognitionBar(self.offsets[-1])
        layout.addWidget(self.bar)
        _, line = h(layout, 10)
        self.stage = label(line, "", 16, TEAL, True, grow=1)
        self.counts = label(line, "", 13, MID)
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self.refresh_time)
        self.timer.start()
        self.show_step(1, 0, "正在读取聊天记录…")
        worker.progress.connect(self.show_step)
        worker.group_finished.connect(self.finish_group)

    def request_stop(self):
        self.stop.setEnabled(False)
        self.stop.setText("本群完成后将停止")

    def refresh_time(self):
        minutes, seconds = divmod(self.bar.clock.elapsed() // 1000, 60)
        self.elapsed.setText(f"已用时 {minutes:02}:{seconds:02}")

    def finish_group(self, position, success):
        status = self.rows[position - 1]
        if status is not None:
            status.setText("已识别" if success else "识别失败")
            status.setStyleSheet(f"color:{TEAL if success else ORANGE};font-weight:600;")

    def show_step(self, position, completed, message):
        group = self.groups[position - 1]
        status = self.rows[position - 1]
        if status is not None and status.text() != "识别中":
            status.setText("识别中")
            status.setStyleSheet(
                "color:white;background:#00775F;border-radius:6px;padding:4px 10px;font-weight:600;"
            )
        self.counter.setText(f"第 {position} / {len(self.groups)} 群")
        self.name.set_words(group.name)
        self.counts.setText(f"{len(group.rows)} 条消息   ·   {group.photos} 张原图")
        self.stage.setText(message)
        self.bar.setAccessibleDescription(f"{self.counter.text()}  {group.name}  {message}")
        self.bar.setValue(self.offsets[position - 1] + completed)


class BatchPage(QDialog):
    embedded = False

    def __init__(self, parent, destination, groups, saved, *, checked=(), retryable=()):
        super().__init__(parent)
        self.setObjectName("window")
        self.setStyleSheet(THEME + STYLE)
        self.setWindowTitle("批量处理 · 微信群聊导出助手")
        if self.embedded:
            self.setWindowFlags(Qt.Widget)
        else:
            self.setMinimumSize(1010, 640)
            area = self.screen().availableGeometry()
            self.resize(min(1250, area.width() - 20), min(806, area.height() - 50))
        self.info = QLabel(self)
        self.info.hide()
        self.root = QVBoxLayout(self)
        self.root.setContentsMargins(0, 0, 0, 0)
        self.root.setSpacing(0)
        self.destination = Path(destination)
        self.groups = groups
        self.scope = set(range(len(groups)))
        self.saved = saved
        self.retryable = retryable
        self.retry_names = ()
        self.worker = None
        self.submitting = False
        self.surface = None
        self.query = ""
        self.mode = "全部"
        self.selected = set()
        self.cloud = True
        self.source = None
        self.source_row = None
        self.sizes = []
        self.grid = True
        self.cache = {}
        self.issues = {}
        self.recheck = None
        self.exports = {
            i
            for i, g in enumerate(groups)
            if g.rows and not g.review and not g.partial and (not checked or g.name in checked)
        }
        self.focused = min(self.exports, default=0)
        self.phase = 1 if self.embedded else int(
            any(g.review for g in groups)
            and not self.exports
            and all(g.review for g in groups if g.rows)
        )
        self.render()

    def reject(self):
        if not self.worker and not self.submitting:
            super().reject()

    def closeEvent(self, event):
        if self.worker or self.submitting:
            event.ignore()
        else:
            super().closeEvent(event)

    def available(self, i):
        g = self.groups[i]
        if self.phase == 0:
            return [i] if g.rows else []
        if g.warning or i in self.issues:
            return []
        return [(i, j) for j, a in enumerate(g.items) if a.state == "待确认" and not a.alert_key]

    def status(self, i):
        g = self.groups[i]
        if g.state != "已识别":
            return g.state
        if g.warning or i in self.issues:
            return "待处理"
        for state in ("待确认", "已确认", "已提交"):
            if any(a.state == state for a in g.items):
                return state
        return "无结果"

    def in_filter(self, i, m):
        if self.phase and i not in self.scope:
            return False
        s = self.status(i)
        g = self.groups[i]
        if m == "全部":
            return True
        if m == "异常":
            return bool(
                g.warning or i in self.issues or s in ("待补导", "读取失败", "待处理", "识别失败")
                or any(item.alert_key and item.state == "待确认" for item in g.items)
            )
        if m == "已确认":
            return any(a.state == "已确认" for a in g.items)
        if m == "已导出":
            return bool(g.rows)
        return s == m

    def visible_ids(self):
        return [
            i
            for i, g in enumerate(self.groups)
            if self.query.strip().lower() in (g.name + g.lead).lower() and self.in_filter(i, self.mode)
        ]

    def items(self, state):
        return [
            (i, j)
            for i, g in enumerate(self.groups)
            for j, a in enumerate(g.items)
            if i in self.scope and g.state == "已识别" and a.state == state
        ]

    def get(self, k):
        return self.groups[k[0]].items[k[1]]

    def select(self, keys):
        keys = set(keys)
        s = self.exports if self.phase == 0 else self.selected
        if keys and keys <= s:
            s.difference_update(keys)
        else:
            s.update(keys)
        self.render()

    def choose_group(self, i):
        self.focused = i
        self.source = None
        self.render()

    def filter(self, m):
        self.mode = m
        self.source = None
        self.render()

    def search(self, text):
        self.query = text
        self.render("search")

    def locate(self, idx, source_row=None):
        self.source = idx
        self.source_row = source_row
        self.render()

    def render(self, restore=None):
        old = self.surface
        if old is not None:
            self.root.removeWidget(old)
            old.hide()
            old.deleteLater()
        self.surface, r = box(self.root, grow=1)
        self.queue_labels = {}
        self.commit = None
        self._header(r)
        if self.phase < 2:
            ids = self.visible_ids()
            if self.focused not in ids:
                self.focused = ids[0] if ids else -1
                self.source = None
            if self.phase == 1 and self.grid:
                self.table(r, ids)
            else:
                self.main(r, ids)
        else:
            self.overview(r)
        self.footer(r)
        if restore == "search":
            self.searchbox.setFocus()
            self.searchbox.end(False)

    def _header(self, r):
        w, t = h(r, 10, (24, 0, 22, 0), "background:white;border-bottom:1px solid #DBE5E5;")
        w.setFixedHeight(71)
        glyph(t, "logo", 35)
        label(t, "批量处理", 21, INK, True)
        t.addSpacing(4)
        label(t, f"{len(self.scope) if self.phase else len(self.groups)} 个客户", 13, MID)
        t.addStretch()
        for i, name in enumerate(["导出结果", "统一核对", "提交预览", "处理结果"]):
            if i:
                link = QFrame()
                link.setFixedSize(28, 2)
                link.setStyleSheet("background:" + ("#80C4B3" if self.phase >= i else "#DDE7E6") + ";")
                t.addWidget(link)
            n = label(
                t,
                str(i + 1),
                12,
                WHITE if i <= self.phase else MID,
                True,
                bg=ACCENT if i <= self.phase else "#EDF2F2",
                rounding=12,
            )
            n.setFixedSize(24, 24)
            n.setAlignment(Qt.AlignCenter)
            label(t, name, 14, TEAL if i <= self.phase else MID, i == self.phase)
        t.addStretch()
        chip(t, "本机草稿" if self.phase < 2 else "CRM 跟进", "mute")
        btn(t, "关闭", self.reject, "link")

    def switch_view(self, on):
        self.grid = on
        self.mode = "全部"
        self.query = ""
        self.render()

    def detail(self, i):
        self.grid = False
        self.choose_group(i)

    def table(self, r, ids):
        _, pad = box(r, margin=(18, 16, 18, 16), grow=1)
        _, p = box(pad, margin=(18, 12, 18, 8), style=PANEL, grow=1)
        _, top = h(p, 10, (1, 4, 1, 15))
        label(top, "客户总览", 18, INK, True)
        chip(top, f"{len(ids)} 位")
        top.addSpacing(12)
        for key in ("全部", "待确认", "已确认", "异常"):
            n = sum(self.in_filter(i, key) for i in range(len(self.groups)))
            m = btn(top, key + (f" {n}" if key != "全部" else ""), lambda k=key: self.filter(k), "link")
            if key == self.mode:
                m.setStyleSheet("QPushButton#link{background:#E2F5EE;padding:6px 12px;}")
            else:
                m.setStyleSheet("QPushButton#link{color:#496565; padding:6px 9px;}")
        top.addStretch()
        search = self.searchbox = QLineEdit()
        search.addAction(icon("search", MID), QLineEdit.LeadingPosition)
        search.setPlaceholderText("搜索群名或客户 ID")
        search.setClearButtonEnabled(True)
        search.setText(self.query)
        search.setFixedWidth(213)
        search.textEdited.connect(self.search)
        top.addWidget(search)
        btn(top, "对照原话", lambda: self.switch_view(False), "soft", "chat")
        _, heads = h(p, 8, (12, 11, 12, 11), "background:#F1F6F5;border-radius:7px;")
        eligible = {k for i in ids for k in self.available(i)}
        check(
            heads,
            "选择本页所有待确认项",
            bool(eligible and eligible <= self.selected),
            lambda: self.select(eligible),
            bool(eligible),
            bool(eligible & self.selected and not eligible <= self.selected),
        )
        columns = [
            ("客户 / 群名", 174),
            ("聊天原话", 0),
            ("工单", 138),
            ("血压  mmHg", 103),
            ("心率  次/分", 94),
            ("核对状态", 94),
            ("操作", 68),
        ]
        for text, width in columns:
            col = label(heads, text, 13, MID, True, grow=int(not width))
            if width:
                col.setFixedWidth(width)
        area, body = scroll(p)
        self.groupRows = {}
        for i in ids:
            g = self.groups[i]
            s = self.status(i)
            row = Row(body, lambda i=i: self.detail(i))
            self.groupRows[i] = row
            row.setAccessibleName("核对 " + g.name)
            row.setFixedHeight(68)
            ln = QHBoxLayout(row)
            ln.setContentsMargins(11, 5, 11, 5)
            ln.setSpacing(8)
            keys = set(self.available(i))
            check(
                ln,
                g.name,
                bool(keys and keys <= self.selected),
                lambda keys=keys: self.select(keys),
                bool(keys),
                bool(keys & self.selected and not keys <= self.selected),
            )
            _, customer = box(ln, gap=4)
            customer.parentWidget().setFixedSize(174, 45)
            short(customer, g.name, 14, name=True)
            label(customer, (f"ID {g.lead}  ·  " if g.lead else "") + (g.day or "日期待核实"), 12, MID)
            _, talk = box(ln, gap=5, grow=1)
            talk.parentWidget().setFixedHeight(44)
            if g.chats:
                order = next((a for a in g.items if a.kind == "工单"), None)
                n = order.src[0] if order else (g.items[0].src[0] if g.items else 0)
                who, time, words = g.chats[n]
                short(talk, f"{time}   ·   {len(g.chats)} 条   {who}", 12, False)
                words = words.replace("\n", "  ")
                talk.addWidget(Snippet(words))
            else:
                short(talk, g.error or s, 13, False)
            ready = g.state == "已识别"
            order = next((a for a in g.items if a.kind == "工单"), None) if ready else None
            vital = next((a for a in g.items if a.vals), None) if ready else None
            wrap, v = box(ln, gap=3)
            wrap.setFixedSize(138, 44)
            if order:
                short(v, order.title)
                count = sum(a.kind == "工单" for a in g.items)
                label(v, str(count) + " 条" + (" · 有跟进" if order.hint else ""), 12, MID)
            else:
                label(v, "无工单" if ready else "—", 13, MID)
            vals = (
                (vital.vals[0] + "/" + vital.vals[1] if vital.vals[0] else "—", vital.vals[2] or "—")
                if vital
                else ("—", "—")
            )
            for n, (value, width) in enumerate(zip(vals, (103, 94))):
                wrap, v = box(ln, gap=3)
                wrap.setFixedSize(width, 44)
                label(v, value, 16 if vital else 14, INK if vital else MID, bool(vital))
                if vital and n == 0:
                    label(v, f"{sum(bool(a.vals) for a in g.items)} 次 · {vital.desc}", 11, MID)
                elif vital and vital.temperature:
                    label(v, vital.temperature + " ℃", 11, MID)
                elif not vital and ready and g.warning and n == 0:
                    label(v, "请核对原话", 11, ORANGE)
            wrap, tag = h(ln, 1)
            wrap.setFixedWidth(94)
            warn = self.in_filter(i, "异常") or s == "已导出"
            row.setToolTip(g.name + "　" + (self.issues.get(i) or g.warning))
            chip(
                tag,
                "未识别" if s == "已导出" else s,
                "warn"
                if warn
                else "mute"
                if s in ("已跳过", "无新增")
                else "blue"
                if s == "待确认"
                else "good",
            )
            tag.addStretch()
            b = btn(
                ln,
                "处理" if warn else "查看" if not keys else "核对",
                lambda i=i: self.detail(i),
                "link",
            )
            b.setFixedWidth(68)
            rule(body)
        if not ids:
            label(body, "没有符合筛选条件的客户", 14, MID, pad="24px").setAlignment(Qt.AlignCenter)
        body.addStretch()

    def main(self, r, ids):
        _, a = h(r, 0, (16, 0, 16, 14) if self.embedded else (18, 16, 18, 16), grow=1)
        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(14)
        splitter.setChildrenCollapsible(False)
        a.addWidget(splitter)
        parts = []
        widths = (210, 245, 324) if self.embedded else (266, 318, 352)
        for width in widths:
            w, b = box(style=PANEL)
            w.setMinimumWidth(width)
            splitter.addWidget(w)
            parts.append(b)
        self.left(parts[0], ids)
        if self.focused != -1:
            self.review = self.groups[self.focused].review
            self.middle(parts[1])
            if self.phase:
                self.right(parts[2])
            else:
                self.setup(parts[2])
        else:
            for part, text in zip(parts[1:], ("没有匹配的客户", "请调整左侧筛选条件")):
                part.addStretch()
                x = label(part, text, 14, MID)
                x.setAlignment(Qt.AlignCenter)
                part.addStretch()
        splitter.setSizes(self.sizes or [306, 428, 452])
        splitter.splitterMoved.connect(lambda *args: setattr(self, "sizes", splitter.sizes()))

    def left(self, b, ids):
        gcount = len(self.groups)
        _, l = h(b, 7, (16, 16, 13, 8))
        label(l, "本批客户", 17, INK, True)
        chip(l, str(len(self.scope) if self.phase else gcount))
        l.addStretch()
        can = [
            key
            for i in ids
            for key in self.available(i)
            if self.phase or (not self.groups[i].review and not self.groups[i].partial)
        ]
        selected = self.selected if self.phase else self.exports
        btn(
            l,
            "取消全选" if can and set(can) <= selected else "全选可处理",
            lambda: self.select(can),
            "link",
            enabled=bool(can),
        )
        _, l = h(b, 0, (13, 2, 13, 7))
        search = self.searchbox = QLineEdit()
        search.setAccessibleName("搜索客户群名或客户 ID")
        search.setPlaceholderText("搜索群名或客户 ID")
        search.addAction(icon("search", MID), QLineEdit.LeadingPosition)
        search.setClearButtonEnabled(True)
        search.setText(self.query)
        search.textEdited.connect(self.search)
        l.addWidget(search)
        _, l = h(b, 4, (12, 2, 12, 10))
        for key in ["全部", "待确认", "异常"] if self.phase else ["全部", "已导出", "异常"]:
            n = sum(self.in_filter(i, key) for i in range(gcount))
            active = self.mode == key
            w = btn(l, key + (f" {n}" if key != "全部" else ""), lambda k=key: self.filter(k), "link")
            w.setStyleSheet(
                "QPushButton#link{font-size:13px;padding:5px 8px;color:"
                + (TEAL if active else MID)
                + ";background:"
                + ("#E2F5EE" if active else WHITE)
                + ";}"
                "QPushButton#link:hover{background:#EAF5F2;}"
            )
        l.addStretch()
        rule(b)
        area, rows = scroll(b, (8, 8, 8, 8), 4)
        current_row = None
        self.groupRows = {}
        self.groupChecks = {}
        for i in ids:
            g = self.groups[i]
            state = self.status(i)
            current = i == self.focused
            w = Row(rows, lambda i=i: self.choose_group(i), current)
            self.groupRows[i] = w
            if current:
                current_row = w
            w.setFixedHeight(62)
            w.setAccessibleName(g.name + " " + state)
            q = QHBoxLayout(w)
            q.setContentsMargins(10, 0, 10, 0)
            q.setSpacing(9)
            keys = set(self.available(i))
            c = check(
                q,
                "选择 " + g.name,
                bool(keys and keys <= selected),
                lambda k=keys: self.select(k),
                bool(keys),
                bool(keys & selected and not keys <= selected),
            )
            self.groupChecks[i] = c
            _, inner = box(q, gap=5, grow=1)
            inner.parentWidget().setFixedHeight(41)
            _, ln = h(inner, 3)
            short(ln, g.name, name=True)
            if state in (
                "待处理",
                "待补导",
                "识别失败",
                "读取失败",
                "无新增",
                "已确认",
                "已提交",
                "已跳过",
            ):
                label(
                    ln,
                    state,
                    12,
                    ORANGE
                    if state in ("待处理", "待补导", "识别失败", "读取失败")
                    else TEAL
                    if state in ("已确认", "已提交")
                    else MID,
                    True,
                )
            if state == "待补导":
                sub = "未进入目标群，需重新导出"
            elif state == "无新增":
                sub = "聊天已保存，跳过重复内容"
            elif g.state == "已导出":
                sub = f"{len(g.chats)} 条消息   ·   {g.photos} 张原图"
                if self.phase:
                    sub = "本批未识别，可单独补识别"
            else:
                count = sum(a.kind == "工单" for a in g.items)
                vital = next((a for a in g.items if a.vals), None)
                sub = f"工单 {count}   " + (vital.summary if vital else "无测量")
            short(inner, g.warning or sub, 12, False)
            inner.parentWidget().setAttribute(Qt.WA_TransparentForMouseEvents)
            w.setToolTip(g.name + "　" + sub)
        if not ids:
            label(rows, "未找到客户", 14, MID).setAlignment(Qt.AlignCenter)
        rows.addStretch()
        if current_row:
            QTimer.singleShot(0, area, lambda: area.ensureWidgetVisible(current_row, 0, 4))

    def middle(self, b):
        g = self.groups[self.focused]
        _, l = h(b, 8, (17, 15, 16, 6))
        glyph(l, "chat")
        short(l, g.name, 16, name=True)
        if g.lead:
            label(l, "ID " + g.lead, 12, MID)
        _, l = h(b, 4, (18, 0, 16, 14))
        label(l, f"聊天原文   ·   {len(g.chats)} 条消息", 13, MID)
        l.addStretch()
        label(l, g.day or "日期待核实", 13, MID)
        if (not self.phase or self.embedded) and g.files and (not self.embedded or self.history_mode):
            self.file_choice(b, g)
        rule(b)
        area, chat = scroll(b, (16, 14, 16, 12), 12)
        self.chat_area = area
        if not g.chats:
            chat.addStretch()
            label(chat, "没有本次导出的聊天记录", 14, MID).setAlignment(Qt.AlignCenter)
        selected = None
        linked = {mid for item in g.items for mid in item.photos}
        for n, (who, time, text) in enumerate(g.chats):
            ref = next((j for j, a in enumerate(g.items) if n in a.src), None)
            hit = (
                self.source is not None and self.source < len(g.items) and n in g.items[self.source].src
            )
            row, l = h(chat, 9)
            bg, fg = ("#E5F3F0", TEAL)
            avatar = label(l, who[-1] if len(who) == 2 else who[0], 13, fg, True, bg=bg, rounding=15)
            avatar.setFixedSize(30, 30)
            avatar.setAlignment(Qt.AlignCenter)
            l.setAlignment(avatar, Qt.AlignTop)
            _, v = box(l, gap=5, grow=1)
            _, meta = h(v, 7)
            short(meta, who, 13)
            label(meta, time, 12, MID)
            meta.addStretch()
            if ref is not None and g.state == "已识别":
                a = g.items[ref]
                if self.embedded:
                    tag = "测量文字" if a.vals and n != a.src[0] else (
                        a.kind if n == a.src[0] or n + 1 in a.photos else "跟进")
                    link = btn(meta, tag, lambda j=ref, row=n: self.locate(j, row), "link")
                    link.setAccessibleName(f"消息 {n+1:02} 查看{a.title}")
                    link.setToolTip("在右侧定位识别结果")
                elif a.vals and n != a.src[0]:
                    chip(meta, "测量文字", "blue")
                elif n == a.src[0] or (a.kind == "工单" and n in a.src[1:2]):
                    chip(meta, a.kind if n == a.src[0] else "跟进", "blue" if a.vals else "good")
            label(
                v,
                text,
                14,
                INK,
                wrap=True,
                bg="#D7F6EB" if hit else "#F0F4F4",
                pad="10px 12px",
                rounding=9,
            )
            mid = n + 1
            special = text.startswith(("[图文或其他", "[边界片段", "[图片"))
            if self.phase and g.review and g.review.picture(mid):
                v.addWidget(evidence_ui.picture_button(self, mid), 0, Qt.AlignLeft)
                if mid not in linked:
                    label(
                        v,
                        "已识别为餐食，尚未关联工单"
                        if g.review.data["messages"][n].get("photo_kind") == "餐食"
                        else "未关联工单或测量",
                        12,
                        ORANGE,
                        wrap=True,
                    )
            elif self.embedded and not g.review and mid in g.originals:
                self.original_picture(v, mid)
            elif special and mid in g.shots and mid not in g.originals:
                label(v, "仅有截图，未识别图片内容", 12, MID)
            if mid in g.shots:
                _, tools = h(v, 4)
                btn(
                    tools,
                    "查看截图" if special else "原始画面",
                    lambda mid=n + 1: self.view_shot(mid),
                    "link",
                )
                if self.phase and g.review and special:
                    btn(tools, "补录测量", lambda mid=n + 1: self.measure(source=mid), "link")
                tools.addStretch()
            if hit and (selected is None or n == self.source_row):
                selected = row
        chat.addStretch()
        if selected:
            QTimer.singleShot(0, area, lambda: area.ensureWidgetVisible(selected, 0, 15))

    def right(self, b):
        i = self.focused
        g = self.groups[i]
        state = self.status(i)
        _, top = h(b, 8, (17, 17, 15, 16))
        glyph(top, "orders")
        label(top, "识别结果", 17, INK, True)
        if g.state == "已识别":
            chip(top, str(len(g.items)))
        top.addStretch()
        if self.embedded:
            self.group_toggle(top, i)
        else:
            label(top, g.engine or state, 12, MID)
            btn(top, "客户总览", lambda: self.switch_view(True), "link", "back")
        rule(b)
        view, out = scroll(b, (13, 13, 13, 12), 12)
        self.result_area = view
        if g.review:
            _, line = h(out)
            label(line, f"{len(g.chats)} 条消息   ·   {g.photos} 张原图", 12, MID)
            line.addStretch()
            if self.embedded:
                self.reprocess_button(line, i)
            btn(line, "补录测量", self.measure, "link")
            if not self.embedded:
                btn(line, "血压与体温提醒", self.change_reminder, "link").setToolTip(
                    f"{alerts.PRESSURE_RULE}，体温 ≥ {alerts.temperature_limit():.1f} ℃")
            if g.screenshot_only:
                label(out, self.missing_photo_tip(g.screenshot_only), 13, ORANGE, wrap=True)
            for j, item in enumerate(g.items):
                if item.vals:
                    _, line = h(out)
                    btn(line, item.summary, lambda j=j: self.locate(j), "soft")
                    line.addStretch()
                    chip(line, item.desc + "记录", "blue")
        if not g.review or g.warning or i in self.issues:
            _, p = box(out, gap=9, margin=14, style="background:#FFF5E7;border-radius:9px;")
            label(p, state, 15, ORANGE, True)
            label(
                p,
                self.issues.get(i)
                or g.warning
                or {
                    "已导出": "本群尚未识别，可在导出结果里单独选择。",
                    "无新增": "群聊内容已保存，自动跳过。",
                    "无消息": "本次没有当日消息。",
                }.get(state, "未完成导出。"),
                14,
                INK,
                wrap=True,
            )
            _, line = h(p)
            if g.rows:
                if g.review:
                    for mid in list(g.shots)[-3:]:
                        if g.rows[mid - 1]["text"].startswith(("[图文或其他", "[图片")):
                            btn(line, f"截图 {mid:02d}", lambda m=mid: self.view_shot(m), "link")
                if not self.embedded:
                    btn(line, "切换导出", lambda: self.goto(0), "link")
            elif g.name in self.retryable and state == "待补导":
                btn(line, "单独补导", lambda: self.retry(g), "soft")
            line.addStretch()
            if not g.review:
                out.addStretch()
                return
        have_images = any(m.get("photo_sha256") for m in g.review.data["messages"])
        for j, a in enumerate(g.items):
            k = (i, j)
            highlight = j == self.source
            f, v = box(
                out,
                gap=12,
                margin=15,
                style="background:white;border:1px solid "
                + ("#169C80" if highlight else "#D6E4E1")
                + ";border-radius:11px;",
            )
            _, l = h(v, 7)
            if self.embedded:
                self.item_check(l, k)
            elif k in self.available(i):
                check(l, "选择" + a.title, k in self.selected, lambda k=k: self.select([k]))
            short(l, ("异常 · " if a.alert_key else "") + a.title, 16)
            chip(
                l, a.state, "warn" if a.state == "待确认" else "mute" if a.state == "已跳过" else "good"
            )
            who, time, _ = g.chats[a.src[0]]
            if a.alert_key:
                label(v, f"{who}   ·   消息 {a.src[0]+1:02d}   ·   单独汇总", 13, MID, wrap=True)
                label(v, a.desc, 14, INK, wrap=True, bg="#FFF5E7", pad="9px", rounding=7)
                if g.review.picture(a.src[0]+1):
                    v.addWidget(evidence_ui.picture_button(self, a.src[0]+1), 0, Qt.AlignLeft)
            elif a.vals:
                _, nums = h(
                    v, 8, margin=(11, 11, 11, 11), style="background:#F0F8F6;border-radius:8px;"
                )
                for cap, value, unit in [
                    ("血压", a.vals[0] + "/" + a.vals[1], "mmHg"),
                    ("心率", a.vals[2], "次/分"),
                ]:
                    if value in ("", "/"):
                        continue
                    _, slot = box(nums, gap=4, grow=1)
                    label(slot, cap + "  " + unit, 12, MID, True)
                    label(slot, value, 23, INK, True)
                if a.temperature:
                    _, slot = box(nums, gap=4, grow=1)
                    label(slot, "体温  ℃", 12, MID, True)
                    label(slot, a.temperature, 23, INK, True)
                if len(a.src) == 2:
                    sender, text_time, _ = g.chats[a.src[1]]
                    label(v, f"图片 {a.src[0]+1:02d}   ·   {who}   ·   {time}\n"
                             f"文字 {a.src[1]+1:02d}   ·   {sender}   ·   {text_time}", 13, MID, wrap=True)
                else:
                    label(v, f"{a.desc}记录   ·   {who}   ·   消息时间 {time}", 13, MID, wrap=True)
            else:
                label(v, f"需求提出人   {a.author or who}    ·    {time}", 13, MID, wrap=True)
                label(v, a.desc, 14, INK, wrap=True)
                if a.hint:
                    _, note = box(
                        v, gap=5, margin=(11, 9, 11, 10), style="background:#F0F8F6;border-radius:8px;"
                    )
                    label(note, "后续进展", 12, TEAL, True)
                    label(note, a.hint, 14, INK, wrap=True)
            if a.kind == "工单" and a.state in ("待确认", "已确认") and have_images:
                _, photo_line = h(v)
                label(photo_line, f"相关图片  {len(a.photos)}", 13, MID, True)
                photo_line.addStretch()
                btn(photo_line, "选择图片", lambda number=a.number: self.attach_photos(number), "link")
            for mid in a.photos:
                v.addWidget(evidence_ui.picture_button(self, mid), 0, Qt.AlignLeft)
            if a.receipt:
                label(v, a.receipt, 13, MID, wrap=True)
            rule(v)
            _, l = h(v, 6)
            if a.vals and len(a.src) == 2:
                btn(l, "定位图片", lambda j=j, n=a.src[0]: self.locate(j, n), "link", "back")
                btn(l, "定位文字", lambda j=j, n=a.src[1]: self.locate(j, n), "link", "back")
            else:
                btn(l, "定位原话", lambda j=j: self.locate(j), "link", "back")
            l.addStretch()
            if a.alert_key and a.state in ("待确认", "已忽略"):
                btn(l, "恢复" if a.state == "已忽略" else "忽略",
                    lambda j=j: self.toggle_alert(i, j), "link")
            if a.state in ("待确认", "已确认"):
                if not a.alert_key:
                    btn(l, "编辑", lambda k=k: self.edit(k), "link")
                if not self.embedded:
                    btn(
                        l,
                        "确认" if a.state == "待确认" else "撤销确认",
                        lambda k=k: self.confirm([k]),
                        "soft",
                    )
            if highlight:
                QTimer.singleShot(0, view, lambda f=f: view.ensureWidgetVisible(f, 0, 12))
        out.addStretch()

    def file_choice(self, b, g):
        _, line = h(b, 4, (16, 0, 16, 10))
        combo = QComboBox()
        combo.setAccessibleName("选择本群导出记录")
        combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        combo.setPlaceholderText("查看之前的导出…")
        for title, path in g.files:
            combo.addItem(title, path)
        combo.setCurrentIndex(next((i for i, (_, p) in enumerate(g.files) if g.path == p), -1))
        combo.activated.connect(lambda idx: self.change_file(combo.itemData(idx)))
        line.addWidget(combo)

    def change_file(self, path):
        g = self.groups[self.focused]
        if g.path == path:
            return
        g.partial = ""
        g.open(path, self.saved)
        self.selected = {k for k in self.selected if k[0] != self.focused}
        self.issues.pop(self.focused, None)
        self.exports.discard(self.focused)
        if g.rows and not g.review:
            self.exports.add(self.focused)
        self.source = None
        self.render()

    def view_shot(self, mid):
        file = self.groups[self.focused].shots[mid]
        if file.is_symlink() or file.parent.is_symlink():
            return
        reader = QImageReader(str(file))
        bounds = self.screen().availableGeometry().size() - QSize(100, 160)
        if reader.size().isValid() and 0 < reader.size().width() * reader.size().height() <= 40_000_000:
            reader.setScaledSize(reader.size().scaled(bounds, Qt.KeepAspectRatio))
        else:
            self.notify("原图尺寸异常。")
            return
        image = reader.read()
        if image.isNull():
            self.notify("截图不存在或已损坏。")
            return
        window = QDialog(self)
        window.setWindowTitle(f"本机原始画面 · 消息 {mid:02d}")
        layout = QVBoxLayout(window)
        view = QLabel()
        view.setPixmap(QPixmap.fromImage(image))
        layout.addWidget(view)
        btn(layout, "关闭", window.accept, "soft")
        window.exec()
        window.deleteLater()

    @staticmethod
    def missing_photo_tip(count):
        return (
            f"{count} 条图文消息仅有截图，不参与识图。"
            "如需识别照片，请勾选「同时下载聊天图片」重新导出。"
        )

    def batch_summary(self):
        messages = sum(len(self.groups[i].rows) for i in self.exports)
        photos = sum(self.groups[i].photos for i in self.exports)
        return f"已选 {len(self.exports)} 个客户  ·  {messages} 条消息  ·  {photos} 张原图"

    def setup(self, b):
        _, v = box(b, gap=15, margin=20, grow=1)
        label(v, "整批识别", 18, INK, True)
        label(v, "选择一次识别方式，应用到勾选的所有客户。", 14, MID, wrap=True)
        rule(v)
        for title, cloud in [("本地识别（免费）", False), ("华数 DeepSeek V4.1 Flash（付费）", True)]:
            radio = QRadioButton(title)
            radio.setChecked(self.cloud == cloud)
            radio.toggled.connect(lambda checked, c=cloud: checked and self.set_cloud(c))
            v.addWidget(radio)
        if self.cloud:
            label(
                v,
                "点击「付费识别」即向华数 token.wasu.cn 发送所选群的消息正文、时间、发言人代号"
                "和全部可用原图。可能含健康信息，按用量计费。",
                13,
                ORANGE,
                wrap=True,
            )
        else:
            label(v, "在本机提取菜单、后续要求和测量，按群分别生成草稿。", 14, MID, wrap=True)
        rule(v)
        label(v, "本批范围", 15, INK, True)
        label(
            v,
            self.batch_summary(),
            15,
            TEAL,
            True,
            wrap=True,
        )
        missing = sum(self.groups[i].screenshot_only for i in self.exports)
        if missing:
            label(v, self.missing_photo_tip(missing), 13, ORANGE, wrap=True)
        label(
            v,
            "每群一份导出，重新识别另存草稿。截图仅供本机对照。",
            14,
            MID,
            wrap=True,
        )
        if self.focused >= 0:
            g = self.groups[self.focused]
            if g.warning:
                label(v, g.warning, 13, ORANGE, wrap=True)
            if g.state == "待补导" and g.name in self.retryable:
                btn(v, "单独补导此群", lambda: self.retry(g), "soft")
        v.addStretch()

    def set_cloud(self, c):
        self.cloud = c
        self.render()

    def notify(self, message):
        dialog = QMessageBox(self)
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(message)
        dialog.exec()
        dialog.deleteLater()

    def goto(self, phase, mode="全部"):
        self.phase = phase
        self.mode = mode
        self.source = None
        self.query = ""
        self.grid = True
        if phase == 0:
            self.exports.clear()
            self.selected.clear()
        self.render()

    def retry(self, g):
        self.retry_names = (g.name,)
        self.accept()

    def edit(self, k):
        item = self.get(k)
        if item.vals:
            self.measure(item.number - 1)
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(self.review.data["customer_name"])
        dialog.resize(690, 560)
        layout = QVBoxLayout(dialog)
        dialog.cancel_edit = dialog.reject

        def save():
            try:
                self.review.edit(item.number, form.values())
            except ValueError as exc:
                form.notice.setText(str(exc))
                return
            except OSError:
                form.notice.setText("无法保存，请检查目录权限。")
                return
            dialog.accept()

        dialog.save_edit = save
        form = EditForm(dialog)
        form.load(self.review.order(item.number))
        layout.addWidget(form)
        if dialog.exec() == QDialog.Accepted:
            self.refresh_group()
        dialog.deleteLater()

    def attach_photos(self, number):
        ids = evidence_ui.select_photo_ids(self, number)
        if ids is None or ids == self.review.order(number).get("photo_ids", []):
            return
        try:
            self.review.attach(number, ids)
        except (OSError, ValueError):
            self.notify("草稿已变化或保存失败，请重新打开。")
            return
        self.refresh_group()

    def measure(self, index=None, source=None):
        evidence_ui.measurement_form(self, index, source)

    def change_reminder(self):
        if evidence_ui.reminder_settings(self):
            for g in self.groups:
                if g.review:
                    g.bind(g.review)
            self.source = self.source_row = None
            self.selected.clear()
            self.render()

    def toggle_alert(self, i, j):
        g = self.groups[i]
        try:
            g.review.review_alert(g.items[j].alert_key, ignore=True)
            g.bind(g.review)
        except (OSError, ValueError):
            self.notify("异常来源发生变化或保存失败，请重新打开草稿。")
            return
        self.render()

    def show_vitals(self):
        self.refresh_group()

    def refresh_group(self):
        self.groups[self.focused].bind(self.review)
        self.issues.pop(self.focused, None)
        self.selected = {k for k in self.selected if k[0] != self.focused}
        self.render()

    def confirm(self, keys):
        for i, j in sorted(keys):
            if i not in self.scope or self.groups[i].items[j].state == "已提交":
                continue
            g = self.groups[i]
            try:
                g.confirm(j)
                self.issues.pop(i, None)
                self.selected.discard((i, j))
            except (OSError, ValueError):
                self.issues[i] = "草稿已更改或无法保存，请重新打开。"
        self.render()

    def recognize(self):
        if self.worker or not self.exports:
            return
        chosen = {i: self.groups[i] for i in sorted(self.exports)}
        if not self.embedded:
            self.scope = set(chosen) | {i for i, g in enumerate(self.groups) if not g.rows}
        self.worker = Recognition(chosen, self.destination, self.cloud)
        self.worker.finished.connect(self.recognized)
        self.surface.setEnabled(False)
        self.waiting = RecognitionProgress(self.worker, self.queue_labels)
        self.root.insertWidget(0, self.waiting)
        self.worker.start()

    def recognized(self):
        worker = self.worker
        worker.wait()
        self.worker = None
        self.waiting.hide()
        self.waiting.deleteLater()
        for i, result in worker.results.items():
            g = self.groups[i]
            self.issues.pop(i, None)
            if isinstance(result, str):
                g.error = result
                if not g.review:
                    g.state = "识别失败"
            else:
                g.bind(result)
                self.saved[g.name, g.key] = result.file
        worker.deleteLater()
        self.selected.clear()
        self.exports.clear()
        self.goto(1)

    def preview(self, *, recheck=None):
        # Only the preview button performs read-only matching. A separate click writes.
        if recheck is None:
            chosen = sorted({i for i, j in self.items("已确认") if i in self.visible_ids()})
        else:
            chosen = [recheck] if recheck in self.visible_ids() else []
        if not chosen:
            return

        def fetch():
            result = {}
            for i in chosen:
                g = self.groups[i]
                try:
                    if not g.day:
                        raise crm.CrmError("没有唯一的当日日期，请从工单历史单独核对日期。")
                    day = fb.lookup(g.review, g.day)
                    if day.group != g.name or day.date != g.day or (g.lead and str(day.lead) != g.lead):
                        raise crm.CrmError("客户或日期不匹配，请核对完整群名。")
                    result[i] = (day, fb.preview_cards(g.review, day))
                except crm.CrmError as exc:
                    result[i] = str(exc)
                except Exception:
                    result[i] = "未能核对客户，请稍后重试。"
            return result

        try:
            self.plans = crm_ui.query(self, "正在按群名、日期查重，尚未提交…", fetch)
        except crm.CrmError as exc:
            self.notify(str(exc))
            return
        self.recheck = recheck
        self.goto(2)

    def overview(self, r):
        _, p = box(r, margin=(22, 16, 22, 12), grow=1)
        _, l = h(p, margin=(0, 0, 0, 13))
        label(l, "核对提交范围" if self.phase == 2 else "提交结果", 18, INK, True)
        l.addStretch()
        label(
            l,
            "同日服务和测量汇总为一条，异常单独汇总。已删除跟进默认跳过。"
            if self.phase == 2
            else "请核对回执，未确认成功的记录请重新查重。",
            13,
            MID,
        )
        _, body = scroll(p, gap=12)
        self.cards = {}
        if self.phase == 3:
            for i, (success, message) in self.results.items():
                _, b = box(body, gap=8, margin=16, style=PANEL)
                _, line = h(b)
                short(line, self.groups[i].name, 16)
                chip(line, "已回查" if success else "需核对", "good" if success else "warn")
                label(b, message, 14, TEAL if success else ORANGE, wrap=True)
            body.addStretch()
            return
        for i, result in self.plans.items():
            g = self.groups[i]
            panel, b = box(body, gap=8, margin=16, style=PANEL)
            _, line = h(b)
            short(line, g.name, 16, name=True)
            label(line, g.day, 14, MID)
            if isinstance(result, str):
                self.issues[i] = result
                label(b, result, 14, ORANGE, wrap=True)
                continue
            self.issues.pop(i, None)
            day, entries = result
            g.lead = str(day.lead)
            label(
                line,
                f"客户 ID {day.lead}    负责人 {day.name}    已有跟进 {len(day.records)} 条",
                13,
                MID,
            )
            for record in day.records:
                existing = short(b, f"#{record.id}   {record.note.replace(chr(10), ' ')}", 13, False, 0)
                existing.setToolTip(record.note)
            panel.review = g.review
            panel.update_state = self.update_state
            state = "已提交" if self.recheck == i else "已确认"
            allowed = {(a.kind, a.number, a.alert_key) for a in g.items if a.state == state}
            entries = [(e, photos) for e, photos in entries
                       if (e.kind, e.number, e.alert_key) in allowed]
            self.cards[i] = build_cards(panel, b, day, entries)
            if self.recheck == i:
                for card in self.cards[i]:
                    card.check.setChecked(False)
                    for _, photo, _ in getattr(card, "images", ()):
                        photo.setChecked(False)
                label(b, "本次仅核对本机已提交项。已删除跟进默认跳过，只有手动勾选后才会恢复。",
                      13, MID, wrap=True)
        body.addStretch()

    def update_state(self):
        if self.phase != 2 or self.commit is None:
            return
        self.commit.setEnabled(False)
        selected = {}
        errors = []
        creates = 0
        appends = 0
        restores = 0
        for i, cards in self.cards.items():
            day = self.plans[i][0]
            choices = [s for c in cards if (s := c.selection())]
            try:
                plan = preview_plan(self.groups[i].review, day, cards, choices)
                creates += sum(g.change.target is None for g in plan)
                appends += sum(g.change.target is not None and bool(g.change.note)
                               and not g.change.restore for g in plan)
                restores += sum(g.change.restore for g in plan)
            except crm.CrmError as exc:
                errors.append(f"{day.group}　{exc}")
            if choices:
                selected[i] = choices
        all_choices = [s for choices in selected.values() for s in choices]
        backfills = [s for s in all_choices if s.entry.photo_target]
        count = len(all_choices)
        photos = sum(len(s.photos) for s in all_choices)
        extra = sum(len(s.photos) for s in backfills)
        self.send_plan = selected
        if restores:
            self.commit.setText(f"确认恢复并提交（{count} 项）")
        elif count and len(backfills) == count:
            self.commit.setText(f"确认补传（{extra} 张）")
        else:
            self.commit.setText(f"确认提交（{count} 项）")
        self.commit.setEnabled(bool(count) and not errors and not self.submitting)
        actions = [f"{len(selected)} 位客户"]
        health = sum(len(fb.pending(v)) for v in selected.values())
        if creates:
            actions.append(f"新建跟进 {creates} 条")
        if appends:
            actions.append(f"追加跟进 {appends} 条")
        if restores:
            actions.append(f"恢复并更新 {restores} 条")
        if health:
            actions.append(f"血压表 {health} 条")
        if photos > extra:
            actions.append(f"随记录上传 {photos - extra} 张")
        if extra:
            actions.append(f"原跟进补传 {extra} 张")
        self.message.setText(
            errors[0] if errors else "　".join(actions) if count else "没有可提交的勾选项，请查看各组提示。"
        )
        self.notice.setText(
            "照片上传后，持有直链的人无需登录即可查看。"
            if photos
            else "未勾选、重复和匹配失败的项目不会写入。"
        )

    def submit(self):
        if self.submitting or self.phase != 2 or not self.commit.isEnabled():
            return
        self.update_state()
        if not self.commit.isEnabled():
            return
        self.commit.setEnabled(False)
        self.submitting = True
        plan = self.send_plan

        def send():
            results = {}
            for i, choices in plan.items():
                try:
                    receipt = fb.submit(
                        self.groups[i].review, self.plans[i][0], choices, self.cache.setdefault(i, {})
                    )
                    results[i] = (True, receipt.summary())
                except crm.CrmError as exc:
                    results[i] = (False, str(exc))
                except Exception:
                    results[i] = (False, "未能确认写入结果，请重新查重。")
            return results

        try:
            self.results = crm_ui.query(self, "正在提交并按客户回查…", send)
        except crm.CrmError as exc:
            self.results = {i: (False, str(exc)) for i in plan}
        finally:
            self.submitting = False
        for i, (ok, message) in self.results.items():
            if ok:
                self.groups[i].mark_sent(plan[i], message)
                self.issues.pop(i, None)
            else:
                self.issues[i] = message
        self.selected.clear()
        self.goto(3)

    def footer(self, r):
        bar, l = h(r, 11, (23, 0, 23, 0), "background:white;border-top:1px solid #DDE7E5;")
        bar.setFixedHeight(80)
        _, desc = box(l, gap=5, grow=1)
        desc.parentWidget().setFixedHeight(47)
        exc = sum(self.in_filter(i, "异常") for i in range(len(self.groups))) if self.phase else 0
        if self.phase == 0:
            n = len(self.exports)
            self.message = label(desc, self.batch_summary(), 15, INK, True)
            hidden = len(self.exports.difference(self.visible_ids()))
            scope = f"含筛选外已勾选的 {hidden} 个客户。 " if hidden else ""
            hint = "文字和全部原图发往华数，按用量计费。" if self.cloud else "仅在本机识别。"
            label(desc, scope + hint, 13, ORANGE if self.cloud else MID)
            if any(g.state == "已识别" for g in self.groups):
                btn(l, "返回核对", lambda: self.goto(1), "link")
            action = "付费识别" if self.cloud else "本地识别"
            btn(l, f"{action}（{n}）", self.recognize, "primary", enabled=bool(n))
        elif self.phase == 1:
            visible = set(self.visible_ids())
            chosen = set(k for k in self.selected if k[0] in visible and k in self.available(k[0]))
            hidden = len(self.selected - chosen)
            a = len(chosen)
            n = sum(i in visible for i, j in self.items("已确认"))
            m = sum(self.get(k).kind == "工单" for k in chosen)
            label(
                desc,
                f"已选 {len(set(k[0] for k in chosen))} 位客户　·　工单 {m} 条　测量 {a - m} 条",
                15,
                INK,
                True,
            )
            label(
                desc,
                (
                    f"另有 {hidden} 条在筛选外，本次不确认"
                    if hidden
                    else f"已确认 {n} 条　·　仅预览当前筛选内的已确认项"
                ),
                13,
                MID,
            )
            btn(l, "导出结果", lambda: self.goto(0), "link", "back")
            if exc:
                btn(l, f"处理异常（{exc}）", lambda: self.goto(1, "异常"), "link")
            btn(
                l,
                f"批量确认（{a}）",
                lambda: self.confirm(chosen),
                "primary" if a else "soft",
                "check" if a else "",
                bool(a),
            )
            btn(l, f"预览提交（{n}）", self.preview, "primary" if not a else "soft", enabled=bool(n))
        elif self.phase == 2:
            self.message = label(desc, "", 14, INK, True, wrap=True)
            self.notice = label(desc, "", 13, ORANGE, wrap=True)
            btn(l, "返回核对", lambda: self.goto(1), "link", "back")
            self.commit = btn(l, "确认提交", self.submit, "primary", enabled=False)
            self.update_state()
        else:
            n = sum(ok for ok, _ in self.results.values())
            label(desc, f"已回查 {n} 位客户，需核对 {len(self.results) - n} 位", 15, INK, True)
            label(desc, "未选中的记录仍保留在本机。", 13, MID)
            btn(l, "返回核对", lambda: self.goto(1), "soft")
            btn(l, "完成", self.accept, "primary")
