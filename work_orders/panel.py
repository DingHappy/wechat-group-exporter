"""Native history, recognition and work-order review inside WeChatGroupExporter."""
from collections import defaultdict
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from chat_history import exports
from work_orders import intake
from work_orders.review_store import CONFIRMED, FILENAME, Review, history
from work_orders.review_widgets import (
    THEME,
    EditForm,
    HistoryBox,
    OrderCard,
    ScrollList,
    active,
    button,
    divider,
    frame,
    glyph,
    icon,
    label,
    message_view,
    row,
)


class Generate(QThread):
    def __init__(self, group, rows):
        super().__init__()
        self.group = group
        self.rows = rows
        self.result = None
        self.error = ""

    def run(self):
        try:
            answer, meta = intake.ask(self.rows)
            self.result = intake.prepare(self.group, self.rows, answer, meta)
        except (ValueError, RuntimeError) as exc:
            self.error = str(exc)
        except Exception:  # noqa: BLE001 - Qt worker boundary, no payload in errors
            self.error = "无法生成预览，请核对输入和华数配置。"


def ask(parent, title, body, action):
    prompt = QMessageBox(parent)
    prompt.setWindowTitle("工单预览")
    prompt.setIcon(QMessageBox.Question)
    prompt.setTextFormat(Qt.PlainText)
    prompt.setText(title)
    prompt.setInformativeText(body)
    accept = prompt.addButton(action, QMessageBox.DestructiveRole)
    cancel = prompt.addButton("取消", QMessageBox.RejectRole)
    prompt.setDefaultButton(cancel)
    prompt.setEscapeButton(cancel)
    prompt.exec()
    return prompt.clickedButton() == accept


class OrderDialog(QWidget):
    closed = Signal()

    def __init__(self, parent, destination, recent=None, suggested_group="", *, menu_message=None):
        super().__init__(parent)
        self.setWindowTitle("工单预览 · 微信群聊导出助手")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setObjectName("review")
        self.setStyleSheet(THEME)
        self.setMinimumSize(830, 555)
        area = self.screen().availableGeometry()
        self.resize(min(1160, area.width() - 40), min(815, area.height() - 66))
        self.destination = Path(destination)
        self.recent = Path(recent) if recent else None
        self.suggested_group = suggested_group
        self.worker = self.imported = self.output = self.review = self.unsaved = None
        self.focused = None
        self.cards = {}
        self.bubbles = {}
        self.links = defaultdict(list)
        self.last_ref = None
        self.found = 0
        self._build()
        self.refresh_history()
        excel = self.recent / "聊天记录.xlsx" if self.recent else None
        preferred = self.recent / FILENAME if self.recent else None
        if menu_message is not None:
            self.new_form()
            self.set_input(suggested_group, intake.normalize([menu_message]), "所选菜单")
        elif excel and excel.is_file():
            self.new_form()
            self.load_file(excel)
        elif self.history_box.count():
            idx = self.history_box.findData(str(preferred))
            self.new_form()
            self.open_history(max(0, idx))
        else:
            self.new_form()
        if self.failures:
            self.info.setText(f"有 {self.failures} 份历史记录无法读取，已跳过。")

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        bar, top = frame("bar", (22, 13, 22, 13))
        layout.addWidget(bar)
        line = row(top, 10)
        if self.parent() is not None:
            self.back = button("返回", self.reject, "link", "back")
            line.addWidget(self.back)
        line.addWidget(glyph("orders", 24))
        line.addWidget(label("工单预览", "title"))
        line.addStretch()
        line.addWidget(glyph("history", 17))
        line.addWidget(label("历史记录", "key"))
        self.history_box = HistoryBox()
        self.history_box.setAccessibleName("历史记录")
        self.history_box.setPlaceholderText("选择已识别的群聊")
        self.history_box.setMinimumWidth(255)
        self.history_box.setMaximumWidth(460)
        self.history_box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.history_box.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.history_box.activated.connect(self.open_history)
        line.addWidget(self.history_box, 3)
        self.new = button("识别新对话", self.new_form, "action", "plus", "#FFFFFF")
        line.addWidget(self.new)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        self._build_input()
        self._build_review()
        foot, bottom = frame("foot", (22, 10, 22, 10))
        layout.addWidget(foot)
        actions = row(bottom, 12)
        self.info = label("", "small", True)
        actions.addWidget(self.info, 1)
        self.undo = button("撤销删除", self.restore_order, "link")
        self.open_folder = button("打开目录", self.show_folder, "link")
        self.dismiss = button("返回首页" if self.parent() is not None else "关闭", self.reject)
        self.generate = button("付费识别", self.start, "primary")
        for w in (self.undo, self.open_folder, self.dismiss, self.generate):
            actions.addWidget(w)
        self.group.textChanged.connect(self.update_buttons)
        self.editor.textChanged.connect(self.update_buttons)

    def _build_input(self):
        self.input_page = QWidget()
        self.pages.addWidget(self.input_page)
        box = QHBoxLayout(self.input_page)
        box.setContentsMargins(22, 18, 22, 18)
        box.setSpacing(16)
        left, content = frame("panel", (20, 20, 20, 20), 13)
        box.addWidget(left, 3)
        line = row(content)
        line.addWidget(glyph("chat"))
        line.addWidget(label("识别新对话", "section"))
        line.addStretch()
        self.pick = button("导入聊天记录…", self.select_file, "soft")
        line.addWidget(self.pick)
        content.addWidget(label("客户群名"))
        self.group = QLineEdit()
        self.group.setPlaceholderText("填写完整群名，作为本批工单的客户名")
        self.group.setMaxLength(240)
        self.group.setText(self.suggested_group)
        content.addWidget(self.group)
        head = row(content)
        self.source = label("聊天记录 · 每行一条", "key", True)
        head.addWidget(self.source, 1)
        self.clear = button("清空重填", self.reset_form, "link")
        head.addWidget(self.clear)
        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText("在这里粘贴同一个群的聊天记录，或导入聊天记录.xlsx。")
        content.addWidget(self.editor, 1)
        right, notes = frame("panel", (20, 18, 20, 18), 9)
        box.addWidget(right, 2)
        notes.addWidget(label("识别前核对", "section"))
        for title, desc in (
            ("消息范围", "每次分析一个群，最多 500 条、6 万字。"),
            ("整份菜单", "单独导入或粘贴含日期、菜品、主食和辅食的菜单，可在本机生成一张备餐工单。"),
            ("付费识别", "点击「付费识别」会将正文、时间和发言人代号发至华数 DeepSeek V4.1 Flash，按用量计费。请先检查个人信息。"),
            ("本地核对", "群名作为客户，按提出需求的原话填写群昵称。昵称字段留在本机，可在工单中修改，不入库、不派单。")):
            notes.addWidget(label(title, "name"))
            notes.addWidget(label(desc, "lead", True))
        notes.addStretch()
        notes.addWidget(label("查看历史记录无需重复付费。", "tip", True))

    def _build_review(self):
        self.review_page = QWidget()
        self.pages.addWidget(self.review_page)
        box = QVBoxLayout(self.review_page)
        box.setContentsMargins(22, 16, 22, 14)
        box.setSpacing(10)
        line = row(box, 12)
        line.addWidget(label("客户", "counter"))
        self.customer = label("", "groupTitle", True)
        line.addWidget(self.customer, 1)
        line.addWidget(label("仅本机核对  ·  不入库、不派单", "small"))
        self.customer.setMaximumHeight(56)
        self.summary = label("", "lead", True)
        self.summary.setMaximumHeight(56)
        self.more = button("展开摘要", self.full_summary, "link")
        desc = row(box)
        desc.addWidget(label("摘要", "type"), 0, Qt.AlignTop)
        desc.addWidget(self.summary, 1)
        desc.addWidget(self.more)
        self.split = QSplitter(Qt.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(14)
        box.addWidget(self.split, 1)
        left, chat = frame("panel", (16, 13, 11, 11), 10)
        left.setMinimumWidth(280)
        self.split.addWidget(left)
        chat_title = row(chat)
        chat_title.addWidget(glyph("chat"))
        chat_title.addWidget(label("聊天记录", "section"))
        self.chat_count = label("", "count")
        chat_title.addWidget(self.chat_count)
        chat_title.addStretch()
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("查找昵称或原话")
        self.search.setToolTip("输入关键词，按回车查找下一条")
        self.search.setMaximumWidth(170)
        self.search.setMinimumWidth(88)
        self.search.addAction(icon("search", "#6D8283"), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self.find_text)
        self.search.returnPressed.connect(lambda: self.find_text(next_match=True))
        chat_title.addWidget(self.search)
        divider(chat)
        self.chat_list = ScrollList(15)
        chat.addWidget(self.chat_list, 1)
        right, orders = frame("panel", (16, 13, 11, 11), 10)
        right.setMinimumWidth(406)
        self.split.addWidget(right)
        self.split.setSizes([460, 620])
        order_title = row(orders)
        order_title.addWidget(glyph("orders"))
        order_title.addWidget(label("识别工单", "section"))
        self.order_count = label("", "count")
        order_title.addWidget(self.order_count)
        order_title.addStretch()
        self.done_count = label("", "small")
        order_title.addWidget(self.done_count)
        self.progress = QProgressBar()
        self.progress.setObjectName("done")
        self.progress.setFixedSize(80, 6)
        self.progress.setTextVisible(False)
        order_title.addWidget(self.progress)
        order_title.addSpacing(6)
        order_title.addStrut(30)
        divider(orders)
        self.right = QStackedWidget()
        orders.addWidget(self.right, 1)
        self.order_list = ScrollList(11)
        self.form = EditForm(self)
        self.right.addWidget(self.order_list)
        self.right.addWidget(self.form)

    def full_summary(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("群聊摘要")
        dlg.resize(565, 345)
        box = QVBoxLayout(dlg)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText(self.review.data["summary"])
        box.addWidget(text)
        box.addWidget(button("关闭", dlg.accept), 0, Qt.AlignRight)
        dlg.exec()

    def refresh_history(self):
        entries, self.failures = history(self.destination)
        self.history_box.clear()
        for stamp, path, name, count, _pending in entries:
            text = f"{stamp:%Y-%m-%d %H:%M}    {name}   ·   {count} 张"
            self.history_box.addItem(text, str(path))
            self.history_box.setItemData(self.history_box.count() - 1, text, Qt.ToolTipRole)
        self.history_box.setCurrentIndex(-1)

    def open_history(self, index):
        if index < 0 or self.worker or self.unsaved is not None:
            return
        try:
            item = Review.load(self.history_box.itemData(index))
        except (ValueError, OSError, TypeError, RecursionError):
            self.history_box.setCurrentIndex(self.history_box.findData(
                str(self.review.file)) if self.review else -1)
            self.info.setText("记录无法读取或已被移动，请检查本地文件。")
            return
        self.history_box.setCurrentIndex(index)
        if self.review and self.review.file == item.file and self.review.stamp == item.stamp:
            return
        self.display(item)

    def new_form(self):
        self.review = None
        self.output = None
        self.pages.setCurrentWidget(self.input_page)
        self.history_box.setCurrentIndex(-1)
        self.history_box.setToolTip("查看已识别的群聊和工单")
        self.info.setText("可粘贴对话，或导入单群 Excel、JSON、UTF-8 文本。")
        self.update_buttons()

    def update_buttons(self):
        busy = self.worker is not None
        editing = self.form.number is not None
        saved = self.review is not None
        ready = not busy and not editing and self.unsaved is None
        self.history_box.setEnabled(ready and self.history_box.count() > 0)
        self.new.setVisible(saved)
        self.new.setEnabled(ready)
        self.undo.setVisible(bool(saved and self.review.undo and not editing))
        self.dismiss.setEnabled(not busy)
        if hasattr(self, "back"):
            self.back.setEnabled(not busy)
        for control in (self.pick, self.clear, self.group):
            control.setEnabled(ready)
        self.editor.setReadOnly(not ready or self.imported is not None)
        self.generate.setVisible(not saved)
        text = self.editor.toPlainText()
        if self.imported:
            text = self.imported[0]["text"] if len(self.imported) == 1 else ""
        local_menu = intake.menu_entry(text) is not None
        self.generate.setText("重试本地保存" if self.unsaved is not None else
                              "识别中…" if busy else
                              "本地生成备餐工单" if local_menu else "付费识别")
        self.generate.setEnabled(not saved and not busy and (
            self.unsaved is not None or bool(self.group.text().strip() and self.editor.toPlainText().strip())))
        self.open_folder.setVisible(saved)

    def reset_form(self):
        self.imported = None
        self.source.setText("聊天记录 · 每行一条")
        self.group.clear()
        self.editor.clear()
        self.group.setFocus()
        self.update_buttons()

    def select_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "导入一个群的聊天记录", str(self.recent or self.destination),
            "聊天记录 (*.xlsx *.txt *.json)")
        if path:
            self.load_file(Path(path))

    def load_file(self, path):
        if path.name == FILENAME:
            idx = self.history_box.findData(str(path))
            if idx >= 0:
                self.open_history(idx)
            else:
                try:
                    item = Review.load(path)
                    self.unsaved = item.data
                    self.save_result()
                except (OSError, ValueError, RecursionError):
                    self.info.setText("无法导入这份工单记录，请核对文件。")
            return
        try:
            group, rows = intake.load_chat(path)
            if len(group) > self.group.maxLength() or "\n" in group:
                raise ValueError("请核实表格中的群名。")
        except Exception:  # noqa: BLE001 - malformed workbook errors from parser backends
            self.info.setText("导入失败，请选择单群 Excel、JSON 或 UTF-8 文本。每次最多 500 条、6 万字。")
            return
        self.set_input(group, rows, path.name)

    def set_input(self, group, rows, source_name):
        self.imported = rows
        self.group.setText(group)
        self.editor.setPlainText("\n\n".join(
            f"{r['id']:02d}   {r['sender']}  {r['time']}\n{r['text']}" for r in rows))
        self.source.setText(f"已导入 {len(rows)} 条消息 · {source_name}")
        if len(rows) == 1 and intake.menu_entry(rows[0]["text"]):
            self.info.setText("已识别出完整菜单，可在本机生成一张备餐工单。")
        else:
            self.info.setText("工单识别只发送正文、时间和发言人代号，群名与昵称字段留在本机。")
        self.update_buttons()

    def start(self):
        if self.worker or self.review:
            return
        if self.unsaved is not None:
            self.save_result()
            return
        try:
            rows = self.imported or intake.from_text(self.editor.toPlainText())
            preview = intake.menu_preview(self.group.text(), rows)
            if preview is not None:
                self.unsaved = preview
                self.save_result()
                return
        except ValueError as exc:
            self.info.setText(str(exc))
            return
        self.worker = Generate(self.group.text().strip(), rows)
        self.worker.finished.connect(self.done_generating)
        self.update_buttons()
        self.info.setText(f"正在总结 {len(rows)} 条消息并提取工单…")
        self.worker.start()

    def done_generating(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        if worker.error:
            self.update_buttons()
            self.info.setText(worker.error)
            return
        self.unsaved = worker.result
        self.save_result()

    def save_result(self):
        try:
            item = Review.create(self.destination, self.unsaved)
        except OSError:
            self.info.setText("写入失败，请检查保存目录后重试。重试保存不会再次付费。")
            self.update_buttons()
            return
        except ValueError:
            self.unsaved = None
            self.info.setText("工单数据不完整，无法保存此批次。请核对输入。")
            self.update_buttons()
            return
        self.unsaved = None
        self.reset_form()
        self.group.setText(self.suggested_group)
        self.refresh_history()
        self.history_box.setCurrentIndex(self.history_box.findData(str(item.file)))
        self.display(item)

    def display(self, item):
        self.review = item
        self.output = item.file.parent
        self.pages.setCurrentWidget(self.review_page)
        self.customer.setText(item.data["customer_name"] if len(item.data["customer_name"]) <= 42
                              else item.data["customer_name"][:39] + "…")
        self.customer.setToolTip(item.data["customer_name"])
        text = item.data["summary"]
        self.summary.setText(text if len(text) < 112 and text.count("\n") <= 1
                             else text.replace("\n", " ")[:100] + "…")
        self.summary.setToolTip(text)
        self.more.setVisible(self.summary.text() != text)
        self.history_box.setToolTip("本机识别时间  ·  " + self.history_box.currentText())
        self.focused = self.last_ref = None
        self.search.clear()
        self.render_chat()
        self.render_orders()
        self.chat_list.verticalScrollBar().setValue(0)
        self.order_list.verticalScrollBar().setValue(0)
        self.info.setText("已保存在本机  ·  可点击「定位原话」核对来源和相关回复。")

    def render_chat(self):
        self.links.clear()
        for order in self.review.data["orders"]:
            for key in ("source_ids", "context_ids"):
                for i in order[key]:
                    self.links[i].append((order["index"], key == "source_ids"))
        self.bubbles.clear()
        self.chat_list.reset()
        for msg in self.review.data["messages"]:
            i = msg["id"]
            view, bubble = message_view(msg, self.links[i], self.jump_order)
            self.chat_list.box.addWidget(view)
            self.bubbles[i] = (view, bubble)
        self.chat_count.setText(str(len(self.bubbles)))

    def render_orders(self, keep_scroll=False):
        self.form.number = None
        self.right.setCurrentWidget(self.order_list)
        orders = self.review.data["orders"]
        count = len(orders)
        done = sum(o["preview_status"] == CONFIRMED for o in orders)
        self.order_count.setText(str(count))
        self.done_count.setText(f"已确认 {done} / {count}")
        self.progress.setRange(0, max(1, count))
        self.progress.setValue(done)
        self.progress.setVisible(bool(count))
        self.cards.clear()
        y = self.order_list.verticalScrollBar().value() if keep_scroll else 0
        self.order_list.reset()
        if not orders:
            self.order_list.box.addWidget(label(
                "本批次没有工单，群聊摘要和原话已保留。", "tip", True))
        for order in orders:
            card = OrderCard(order, self)
            self.cards[card.number] = card
            self.order_list.box.addWidget(card)
        if self.focused not in self.cards:
            self.focused = next(iter(self.cards), None)
        self.highlight(self.focused)
        if y:
            QTimer.singleShot(0, self, lambda: self.order_list.verticalScrollBar().setValue(y))
        self.update_buttons()

    def highlight(self, number, match=None):
        self.focused = number
        refs = set()
        for n, card in self.cards.items():
            active(card, n == number)
        if number is not None:
            order = self.review.order(number)
            refs = set(order["source_ids"] + order["context_ids"])
        for i, (_, bubble) in self.bubbles.items():
            active(bubble, i == match if match else i in refs)

    def select_order(self, number):
        self.search.clear()
        self.highlight(number)
        first = self.review.order(number)["source_ids"][0]
        self.chat_list.reveal(self.bubbles[first][0])
        self.last_ref = first

    def locate(self, number):
        order = self.review.order(number)
        ids = order["source_ids"] + order["context_ids"]
        i = (ids.index(self.last_ref)+1) % len(ids) if (
            self.focused == number and self.last_ref in ids) else 0
        self.search.clear()
        self.highlight(number)
        self.last_ref = ids[i]
        self.chat_list.reveal(self.bubbles[ids[i]][0])
        kind = "原话" if ids[i] in order["source_ids"] else "关联回复"
        self.info.setText(f"工单 {number:02d}  ·  {kind}  {i+1} / {len(ids)}"
                          + ("    再次点击可切换" if len(ids) > 1 else ""))

    def jump_order(self, msg_id):
        if self.form.number is not None:
            self.info.setText("请先保存或取消当前编辑。")
            return
        choices = [n for n, _ in self.links[msg_id]]
        if not choices:
            return
        idx = (choices.index(self.focused)+1) % len(choices) if self.focused in choices else 0
        self.search.clear()
        self.highlight(choices[idx])
        self.last_ref = msg_id
        self.order_list.reveal(self.cards[self.focused])
        self.info.setText(f"已定位工单 {self.focused:02d}。")

    def find_text(self, text=None, next_match=False):
        if not self.review:
            return
        q = self.search.text().strip().casefold()
        if not q:
            self.highlight(self.focused)
            self.info.setText("已保存在本机。")
            return
        matches = [m["id"] for m in self.review.data["messages"]
                   if q in m["text"].casefold() or q in m["sender"].casefold()]
        if not matches:
            self.info.setText("没有找到相关消息。")
            self.highlight(self.focused)
            return
        self.found = (self.found + 1) % len(matches) if next_match else 0
        msg_id = matches[self.found]
        self.highlight(self.focused, msg_id)
        self.chat_list.reveal(self.bubbles[msg_id][0])
        self.info.setText(f"匹配消息 {self.found+1} / {len(matches)}  ·  回车查找下一条")

    def begin_edit(self, number):
        self.select_order(number)
        self.right.setCurrentWidget(self.form)
        self.form.load(self.review.order(number))
        self.info.setText("正在编辑工单，请对照左侧原话核实。")
        self.update_buttons()

    def cancel_edit(self):
        self.right.setCurrentWidget(self.order_list)
        self.form.number = None
        self.info.setText("已取消编辑，原工单未改变。")
        self.update_buttons()

    def apply_change(self, fn, *args):
        try:
            fn(*args)
            return True
        except (OSError, ValueError) as exc:
            text = str(exc) if isinstance(exc, ValueError) else "本机保存失败，请检查文件权限和空间。"
            self.info.setText(text)
            if self.form.number is not None:
                self.form.notice.setText(text)
            return False

    def save_edit(self):
        n = self.form.number
        if not self.apply_change(self.review.edit, n, self.form.values()):
            return
        self.render_orders(True)
        QTimer.singleShot(0, self, lambda: self.order_list.reveal(self.cards[n]) if n in self.cards else None)
        self.info.setText(f"工单 {n:02d} 已保存在本机  ·  {self.review.order(n)['preview_status']}")

    def confirm_order(self, number):
        if not self.apply_change(self.review.confirm, number):
            return
        self.select_order(number)
        self.render_orders(True)
        status = self.review.order(number)["preview_status"]
        self.info.setText(f"工单 {number:02d} 已在本机确认，未入库、未派单。"
                          if status == CONFIRMED else f"工单 {number:02d} 已撤销确认。")

    def remove_order(self, number):
        order = self.review.order(number)
        if not ask(self, f"删除工单 {number:02d}「{order['title']}」？",
                   "仅从本批次移除这张工单，群聊原话会保留。切换批次或关闭前可以撤销。", "删除"):
            return
        if self.apply_change(self.review.delete, number):
            self.update_after_removal()
            self.info.setText(f"已删除工单 {number:02d}，原聊天记录已保留。")

    def restore_order(self):
        restored = self.review.undo[-1][1]["index"]
        if self.apply_change(self.review.restore):
            self.focused = restored
            self.update_after_removal()
            self.info.setText(f"已恢复工单 {self.focused:02d}。")

    def update_after_removal(self):
        self.search.clear()
        y = self.chat_list.verticalScrollBar().value()
        self.render_chat()
        self.render_orders(True)
        QTimer.singleShot(0, self, lambda: self.chat_list.verticalScrollBar().setValue(y))
        index = self.history_box.currentIndex()
        title = self.history_box.currentText().rsplit("   ·   ", 1)[0]
        title += f"   ·   {len(self.cards)} 张"
        self.history_box.setItemText(index, title)
        self.history_box.setItemData(index, title, Qt.ToolTipRole)
        self.history_box.setToolTip("本机识别时间  ·  " + title)

    def show_folder(self):
        if self.output:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.output)))

    def can_exit(self):
        if self.worker:
            return False
        if self.unsaved is not None:
            return ask(self, "识别结果尚未保存，仍要关闭？", "关闭后将丢失本次识别结果。", "放弃并关闭")
        if self.form.number is not None and self.form.changed(self.review.order(self.form.number)):
            return ask(self, "放弃这次修改？", "关闭后保留上一次保存的工单。", "放弃并关闭")
        return True

    def reject(self):
        self.close()

    def closeEvent(self, event):
        if self.can_exit():
            event.accept()
            self.closed.emit()
        else:
            event.ignore()


class HistoryList(ScrollList):
    """Clickable batches on the main page, independent of device selection."""
    requested = Signal(str)

    def __init__(self):
        super().__init__(8)
        self.setStyleSheet(THEME + """
            QPushButton#historyRow { background: #F6FAF9; border: 1px solid #DCE9E6;
              padding: 0; min-height: 71px; max-height: 71px; border-radius: 10px; text-align: left; }
            QPushButton#historyRow:hover, QPushButton#historyRow:focus {
              background: #EDF9F5; border-color: #58B39E; }
            QPushButton#historyRow:pressed { background: #E5F5EF; }
            QLabel#batchTitle { color: #193B3B; font-weight: 600; font-size: 14px; }
        """)
        self.items = []
        self.setMinimumHeight(76)

    def refresh(self, destination, *, chats=False):
        entries, failures = exports(destination) if chats else history(destination)
        self.reset()
        self.items = []
        action = "查看聊天" if chats else "查看工单"
        for stamp, path, name, total, detail in entries:
            if chats:
                summary = f"{stamp:%Y-%m-%d %H:%M}  ·  {total} 条"
                status = detail
                pending = False
            else:
                summary = f"{stamp:%Y-%m-%d %H:%M}    ·    {total} 张工单"
                pending = detail
                status = f"{pending} 张待核实" if pending else ("全部已确认" if total else "无工单")
            target = path if chats else path.parent
            tile = button("", lambda p=target: self.requested.emit(str(p)), "historyRow")
            tile.setAccessibleName(f"{name}  {summary}  {status}，{action}")
            tile.setToolTip(f"{name}\n{summary}  {status}" + (f"\n{path.parent}" if chats else ""))
            tile.setFixedHeight(73)
            box = QVBoxLayout(tile)
            box.setContentsMargins(13, 10, 13, 10)
            box.setSpacing(6)
            first = row(box)
            title = label(name, "batchTitle")
            title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            first.addWidget(title, 1)
            first.addWidget(label(action + "  ›", "good"))
            second = row(box, 10)
            second.addWidget(label(summary, "meta"))
            second.addWidget(label(status, "pending" if pending else "verified"))
            second.addStretch()
            for child in tile.findChildren(QWidget):
                child.setAttribute(Qt.WA_TransparentForMouseEvents)
            self.items.append(tile)
            self.box.addWidget(tile)
        if failures:
            self.box.addWidget(label(f"跳过 {failures} 份无法读取的记录。", "small", True))
        if not entries:
            hint = ("当前保存位置还没有聊天记录。单屏或批量导出完成后会显示在这里。"
                    if chats else "这里显示已识别的工单。可从右侧「工单预览」导入聊天。")
            self.box.addWidget(label(hint, "tip", True))
        self.verticalScrollBar().setValue(0)
        return len(entries)
