"""Native Qt controls for comparing immutable chat evidence with local drafts."""
import re
from functools import partial

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from work_orders.meal_requests import progress_kind
from work_orders.review_store import CONFIRMED, FIELDS

THEME = """
QWidget#review, QDialog { background: #F2F5F6; color: #1B3032; }
QDialog#measurement QLabel#fieldName { color: #234441; font-size: 13px; font-weight: 600; }
QDialog#measurement QLineEdit, QDialog#measurement QComboBox {
  background: white; color: #183533; border: 1px solid #C7D9D7; border-radius: 8px;
  padding: 8px 10px; font-size: 13px; }
QDialog#measurement QLineEdit { placeholder-text-color: #59706D; }
QDialog#measurement QLineEdit:focus, QDialog#measurement QComboBox:focus {
  border-color: #008367; }
QDialog#measurement QComboBox:disabled { background: #E7EFEE; color: #385754; }
QDialog#measurement QLabel#tip { background: #E1F2EE; color: #285C55; }
QFrame#bar, QFrame#foot { background: white; border: none; }
QFrame#bar { border-bottom: 1px solid #DDE7E6; }
QFrame#foot { border-top: 1px solid #DDE7E6; }
QLabel#title { font-size: 19px; font-weight: 700; color: #163738; }
QLabel#groupTitle { font-size: 21px; font-weight: 700; color: #112F35; }
QLabel#lead { color: #526869; font-size: 14px; }
QLabel#name { color: #415D61; font-size: 13px; font-weight: 600; }
QLabel#meta { color: #687D82; font-size: 12px; }
QLabel#type { color: #40726C; font-size: 13px; font-weight: 500; }
QLabel#muted { color: #465F63; font-size: 13px; }
QLabel#body { font-size: 14px; color: #273E43; }
QLabel#number { font-size: 13px; color: #00755F; font-weight: 700; }
QLabel#count { font-size: 12px; background: #ECF1F1; color: #4B6367;
  border-radius: 6px; padding: 2px 7px; font-weight: 600; }
QLabel#pending, QLabel#verified { font-size: 12px; font-weight: 500;
  border-radius: 6px; padding: 3px 8px; }
QLabel#pending { background: #FFF1D7; color: #975906; }
QLabel#verified { background: #DEF5EB; color: #087155; }
QLabel#face { font-weight: 600; font-size: 13px; border-radius: 15px; }
QLabel#bubble { background: #F1F4F5; border-radius: 9px; padding: 9px 11px;
  color: #253C40; font-size: 14px; }
QLabel#bubble[active="true"] { background: #DBF4EA; color: #105243; }
QFrame#updates { background: #F1F8F6; border-radius: 8px; }
QFrame#order { background: white; border: 1px solid #D9E3E3; border-radius: 11px; }
QFrame#order[active="true"] { border-color: #3AAB92; background: #FBFEFD; }
QPushButton#action, QPushButton#confirm, QPushButton#revert { border-radius: 7px;
  padding: 6px 13px; font-size: 13px; }
QPushButton#action, QPushButton#confirm { color: white; background: #008167; border: none; }
QPushButton#action:hover, QPushButton#confirm:hover { background: #006C55; }
QPushButton#action:disabled { background: #AFCAC2; }
QPushButton#revert { background: #F2F6F6; color: #47625F; border: none; }
QPushButton#revert:hover { background: #E6F0EF; }
QPushButton#deleteOrder, QPushButton#editOrder, QPushButton#locate {
  background: transparent; border: none; padding: 5px 6px; font-weight: 500; }
QPushButton#locate { color: #057B65; }
QPushButton#editOrder { color: #335D5A; }
QPushButton#deleteOrder { color: #A1433B; }
QPushButton#deleteOrder:hover { background: #FCF0ED; }
QPushButton#editOrder:hover, QPushButton#locate:hover { background: #E4F5EF; }
QPushButton#ref { font-size: 12px; padding: 1px 5px; color: #08765C;
  background: #E9F7F2; border: none; border-radius: 5px; }
QPushButton#ref:hover { background: #D2F0E5; }
QLineEdit#search { padding: 5px 9px; background: #F6F9F9; border-color: #E4EBEB; }
QLineEdit#search:focus { border-color: #46AF98; background: white; }
QComboBox { background: white; border: 1px solid #D0DEDD; padding: 6px 10px;
  border-radius: 8px; color: #284947; font-size: 13px; }
QComboBox::drop-down { width: 24px; border: none; }
QComboBox:hover { border-color: #5AA995; }
QComboBox QAbstractItemView { background: white; color: #1E3739; font-size: 13px;
  selection-background-color: #DEF2EA; selection-color: #006C57; padding: 5px; }
QProgressBar#done { background: #E4EEED; border: none; border-radius: 3px; }
QProgressBar#done::chunk { background: #149478; border-radius: 3px; }
"""


def icon(name, color="#087B64"):
    pix = QPixmap(96, 96)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(4, 4)
    p.setPen(QPen(QColor(color), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))

    def line(*points):
        p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))

    if name == "chat":
        line((4, 4), (20, 4), (21, 5), (21, 16), (20, 17), (9, 17), (4, 21),
             (4, 17), (3, 16), (3, 5), (4, 4))
        line((7, 9), (17, 9))
        line((7, 13), (13, 13))
    elif name == "orders":
        p.drawRoundedRect(QRectF(4, 4, 16, 18), 2.4, 2.4)
        p.setBrush(QColor("#FFFFFF"))
        p.drawRoundedRect(QRectF(8, 2, 8, 4), 1, 1)
        line((8, 12), (11, 15), (16, 10))
    elif name == "history":
        p.drawArc(QRectF(3, 3, 18, 18), 177*16, -310*16)
        line((2, 6), (3, 12), (8, 10))
        line((12, 7), (12, 12), (16, 14))
    elif name == "check":
        line((4, 12), (10, 18), (20, 6))
    elif name == "back":
        line((9, 5), (3, 11), (9, 17))
        line((3, 11), (15, 11), (18, 12), (20, 15), (20, 20))
    elif name == "plus":
        line((5, 12), (19, 12))
        line((12, 5), (12, 19))
    elif name == "search":
        p.drawEllipse(QRectF(3, 3, 14, 14))
        line((15.5, 15.5), (21, 21))
    p.end()
    return QIcon(pix)


def label(text, role="key", wrap=False):
    view = QLabel()
    view.setTextFormat(Qt.PlainText)
    view.setObjectName(role)
    if wrap:
        # Qt treats entire long URLs as one word. Keep the saved message intact.
        text = re.sub(r"([!-~]{14})(?=[!-~])", r"\1" + "\u200b", text)
    view.setText(text)
    if wrap:
        view.setWordWrap(True)
        view.setTextInteractionFlags(Qt.TextSelectableByMouse)
        policy = QSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        view.setSizePolicy(policy)
        view.setMinimumWidth(0)
    return view


def glyph(name, size=19):
    view = label("")
    view.setPixmap(icon(name).pixmap(size, size))
    return view


def button(text, fn, style="", image=None, ink="#087B64"):
    control = QPushButton(text)
    control.setObjectName(style)
    control.setAutoDefault(False)
    control.clicked.connect(lambda _checked=False: fn())
    control.setCursor(Qt.PointingHandCursor)
    if image:
        control.setIcon(icon(image, ink))
        control.setIconSize(QSize(16, 16))
    return control


def row(layout, gap=8):
    line = QHBoxLayout()
    line.setSpacing(gap)
    layout.addLayout(line)
    return line


def divider(layout):
    line = QFrame()
    line.setObjectName("line")
    line.setFixedHeight(1)
    layout.addWidget(line)


def frame(name="panel", margins=(16, 14, 16, 14), gap=11):
    view = QFrame()
    view.setObjectName(name)
    layout = QVBoxLayout(view)
    layout.setContentsMargins(*margins)
    layout.setSpacing(gap)
    return view, layout


def active(widget, value):
    if bool(widget.property("active")) != value:
        widget.setProperty("active", value)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()


class HistoryBox(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor("#547572"), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        x, y = self.width()-15, self.height()/2
        p.drawPolyline(QPolygonF([QPointF(x-4, y-2), QPointF(x, y+2), QPointF(x+4, y-2)]))
        p.end()

    def wheelEvent(self, event):
        event.ignore()


class ListColumn(QWidget):
    """Keep wrapped rows tall enough even in very long Qt box layouts."""
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.oldSize().width() == event.size().width():
            return
        layout = self.layout()
        width = layout.contentsRect().width()
        if width <= 0:
            return
        for i in range(layout.count()):
            child = layout.itemAt(i).widget()
            if child and not isinstance(child, QPushButton) and child.hasHeightForWidth():
                child.setMinimumHeight(max(0, child.heightForWidth(width)))


class ScrollList(QScrollArea):
    def __init__(self, gap):
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.NoFrame)
        self.gap = gap
        self.reset()

    def reset(self):
        old = self.takeWidget()
        if old:
            old.hide()
            old.deleteLater()
        container = ListColumn()
        container.setObjectName("list")
        self.box = QVBoxLayout(container)
        self.box.setContentsMargins(1, 2, 5, 4)
        self.box.setSpacing(self.gap)
        self.box.setAlignment(Qt.AlignTop)
        self.setWidget(container)

    def reveal(self, widget):
        # Align a long item at the top instead of jumping to its middle.
        if widget.height() >= self.viewport().height() - 20:
            self.verticalScrollBar().setValue(widget.y() - 4)
        else:
            self.ensureWidgetVisible(widget, 0, 10)


def message_view(msg, links, jump, *, menu_action=None):
    view, box = frame("message", (0, 0, 0, 0), 4)
    line = row(box, 9)
    who = msg["sender"] or "消息"
    face = label(who[-1:] if who[-1:].isdigit() else who[:1], "face")
    face.setAlignment(Qt.AlignCenter)
    face.setFixedSize(30, 30)
    ink, bg = [("#14725E", "#DFF3EC"), ("#446CA5", "#E2ECFA"),
               ("#975E31", "#FBEDDF"), ("#77559F", "#EEE7F8")][sum(map(ord, who)) % 4]
    face.setStyleSheet(f"background: {bg}; color: {ink};")
    line.addWidget(face, 0, Qt.AlignTop)
    right = QVBoxLayout()
    right.setSpacing(5)
    line.addLayout(right, 1)
    meta = row(right, 8)
    author = label(who, "name")
    author.setToolTip(who)
    author.setMaximumWidth(260)
    meta.addWidget(author)
    if msg["time"]:
        meta.addWidget(label(msg["time"], "meta", True), 1)
    meta.addStretch()
    if msg.get("review"):
        meta.addWidget(label("请核对", "pending"))
    if menu_action is not None:
        meal = button("备餐工单…", partial(menu_action, msg), "ref")
        meal.setToolTip("以这条菜单为原单，带上相邻的加饭、少盐、回复和相关餐食照片")
        meta.addWidget(meal)
    if links:
        number, is_source = links[0]
        text = f"{'工单' if is_source else '关联'} {number:02d}"
        if len(links) > 1:
            text += f"  +{len(links)-1}"
        ref = button(text, partial(jump, msg["id"]), "ref")
        ref.setToolTip("定位相关工单，多张时点击切换")
        meta.addWidget(ref)
    bubble = label(msg["text"], "bubble", True)
    right.addWidget(bubble)
    return view, bubble


class OrderCard(QFrame):
    selected = Signal(int)

    def __init__(self, order, panel):
        super().__init__()
        self.setObjectName("order")
        self.number = n = order["index"]
        self.selected.connect(panel.select_order)
        box = QVBoxLayout(self)
        box.setContentsMargins(16, 15, 16, 12)
        box.setSpacing(11)
        head = row(box)
        head.addWidget(label(f"{n:02d}", "number"))
        head.addWidget(label(order["title"], "section", True), 1)
        done = order["preview_status"] == CONFIRMED
        head.addWidget(label(order["preview_status"], "verified" if done else "pending"))
        desc = "   ·   ".join(s for s in (order["service_type"], order["category"],
                                       order["time_mention"]) if s)
        box.addWidget(label(desc, "type", True))
        person = row(box, 10)
        person.addWidget(label("需求提出人", "meta"), 0, Qt.AlignTop)
        self.requester = label(order["requester_name"] or "待核实", "body", True)
        self.requester.setAccessibleName("需求提出人")
        person.addWidget(self.requester, 1)
        menu = order["category"] == "备餐安排"
        for key, word in (("work_description", "原始菜单" if menu else "内容"),
                          ("follow_up", "跟进事项" if menu else "跟进")):
            if order[key]:
                item = row(box, 10)
                item.addWidget(label(word, "meta"), 0, Qt.AlignTop)
                item.addWidget(label(order[key], "body", True), 1)
        replies = panel.review.progress(n)
        if replies:
            updates, timeline = frame("updates", (12, 10, 12, 12), 5)
            timeline.addWidget(label("后续进展", "type"))
            for idx, msg in enumerate(replies):
                if idx:
                    divider(timeline)
                mid = msg["id"]
                meta = row(timeline)
                if menu and (kind := progress_kind(msg["text"])):
                    meta.addWidget(label(kind, "count"))
                author = msg["sender"] or "发言人待核实"
                meta.addWidget(label(author, "name", True), 1)
                if msg["time"]:
                    meta.addWidget(label(msg["time"], "meta"))
                jump = button(f"消息 {mid:02d}", partial(
                    panel.locate_message, n, mid, progress=True), "ref", "back")
                jump.setAccessibleName(f"工单 {n} 后续进展 定位消息 {mid:02d}")
                jump.setToolTip("在左侧查看这条回复")
                meta.addWidget(jump)
                timeline.addWidget(label(msg["text"], "body", True))
            box.addWidget(updates)
        panel.order_photos(box, order)
        divider(box)
        foot = row(box, 6)
        self.locate = button("定位原话", partial(panel.locate, n), "locate", "back")
        self.remove = button("删除", partial(panel.remove_order, n), "deleteOrder")
        self.edit = button("编辑", partial(panel.begin_edit, n), "editOrder")
        self.confirm = button("撤销确认" if done else "确认", partial(panel.confirm_order, n),
                              "revert" if done else "confirm", None if done else "check", "#FFFFFF")
        self.confirm.setToolTip("仅修改本机核对状态，不会入库或派单")
        for b in (self.locate, self.remove, self.edit, self.confirm):
            b.setAccessibleName(f"工单 {n} {b.text()}")
        foot.addWidget(self.locate)
        foot.addStretch()
        for b in (self.remove, self.edit, self.confirm):
            foot.addWidget(b)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.selected.emit(self.number)
        super().mousePressEvent(event)


class EditForm(QWidget):
    """Keep the original chat visible while the user edits one order."""
    def __init__(self, panel):
        super().__init__()
        self.number = None
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)
        self.scroll = scroll = ScrollList(10)
        box.addWidget(scroll, 1)
        self.heading = label("", "section")
        scroll.box.addWidget(self.heading)
        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        scroll.box.addLayout(form)
        self.controls = {}
        for (key, (name, limit, required)), (y, x, span) in zip(
                FIELDS.items(), [(0, 0, 2), (0, 2, 1), (2, 0, 1), (2, 1, 1), (2, 2, 1),
                                 (4, 0, 3), (6, 0, 3)], strict=True):
            multiline = key in ("work_description", "follow_up")
            control = QPlainTextEdit() if multiline else QLineEdit()
            if multiline:
                control.setFixedHeight(86)
                control.setTabChangesFocus(True)
            else:
                control.setMaxLength(limit * 2)
            control.setAccessibleName(name)
            control.setPlaceholderText("请输入" + name if required else "未明确可留空")
            if key == "requester_name":
                control.setPlaceholderText("填写群昵称")
            field = label(name + ("" if required or key == "requester_name" else "  ·  选填"), "key")
            field.setBuddy(control)
            form.addWidget(field, y, x, 1, span)
            form.addWidget(control, y + 1, x, 1, span)
            self.controls[key] = control
        self.notice = label("", "small", True)
        box.addWidget(self.notice)
        actions = row(box)
        actions.addStretch()
        self.cancel = button("取消", panel.cancel_edit)
        self.save = button("保存修改", panel.save_edit, "action")
        actions.addWidget(self.cancel)
        actions.addWidget(self.save)

    def load(self, order):
        self.scroll.verticalScrollBar().setValue(0)
        self.number = order["index"]
        self.heading.setText(f"编辑工单 {self.number:02d}")
        for key, control in self.controls.items():
            if isinstance(control, QLineEdit):
                control.setText(order[key])
                control.setCursorPosition(0)
            else:
                control.setPlainText(order[key])
        self.notice.setText("内容修改后需要重新确认。原聊天记录保持不变。"
                            if order["preview_status"] == CONFIRMED else "修改仅保存在本机。")
        self.controls["title"].setFocus()

    def values(self):
        return {k: w.text() if isinstance(w, QLineEdit) else w.toPlainText()
                for k, w in self.controls.items()}

    def changed(self, old):
        return any(old[k] != v for k, v in self.values().items())
