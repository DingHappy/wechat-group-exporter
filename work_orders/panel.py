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

import crm
import crm_ui
from chat_history import exports
from work_orders import alerts, evidence_ui, followup_batch, intake, photo_review
from work_orders.followup_ui import FollowupDialog
from work_orders.evidence_ui import (
    approve_photos, choose_photos, measurement_form, picture_button, vital_card,
)
from work_orders.review_store import CONFIRMED, FILENAME, Review, history
from work_orders.vitals import preview_line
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
    # Stage description and number of photo rows already processed.
    progress = Signal(str, int)

    def __init__(self, group, rows, folder=None, *, local=False, menu_only=False, online=False,
                 approved=None):
        super().__init__()
        self.group = group
        self.rows = [dict(row) for row in rows]
        self.folder = folder
        self.local = local
        self.approved = {} if local else dict(approved or {})
        self.menu_only = menu_only
        self.online = online
        self.match_note = ""
        self.result = None
        self.error = ""

    def run(self):
        try:
            items = photo_review.collect(self.rows, self.folder, approved=self.approved,
                                         photo_progress=self.progress.emit)
            photos = photo_review.photo_count(self.rows)
            self.progress.emit("正在整理工单和测量摘要…" if self.local else
                               f"正在用华数总结 {len(self.rows)} 条消息并提取工单…", photos)
            if self.local:
                result = intake.local_preview(self.group, self.rows)
            else:
                answer, meta = intake.ask(self.rows)
                result = intake.prepare(self.group, self.rows, answer, meta)
            self.result = photo_review.complete(result, items)
            if self.menu_only:
                self.result = photo_review.only_menu(self.result)
            if self.online and self.result.get("vital_signs"):
                self.progress.emit("正在按完整群名匹配潜客 ID…", photos)
                try:
                    lead = crm.lookup(self.result["customer_name"])
                except crm.CrmError as exc:
                    self.match_note = str(exc)
                else:
                    for item in self.result["vital_signs"]:
                        if item.get("lead_id") is None:
                            item["lead_id"] = lead
                    self.match_note = f"已按完整群名匹配潜客 ID {lead}，请核对测量来源。"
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

    def __init__(self, parent, destination, recent=None, suggested_group="", *, menu_message=None, online=False):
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
        self.online = online
        self.photo_source = None
        self.menu_only = False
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
            rows = intake.normalize([menu_message])
            if excel and excel.is_file():
                rows = photo_review.menu_context(excel, menu_message, rows)
                self.photo_source = excel.parent
            self.menu_only = True
            self.set_input(suggested_group, rows, "所选菜单")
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
        self.followup = button("提交跟进…", self.open_followup, "action", "plus", "#FFFFFF")
        self.followup.setToolTip("按完整群名查询 CRM 当天记录。先预览，确认后才写入。")
        self.open_folder = button("打开目录", self.show_folder, "link")
        self.dismiss = button("返回首页" if self.parent() is not None else "关闭", self.reject)
        self.generate = button("付费识别", self.start, "primary")
        self.local = button("本地识图与测量", lambda: self.start(local=True), "soft")
        self.local.setToolTip("在本机免费提取菜单、相关回复和仪表读数。餐食照片可以在工单中关联。")
        for w in (self.undo, self.open_folder, self.dismiss, self.local, self.generate, self.followup):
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
        content.addWidget(label("客户群名  ·  有测量时，仅将完整群名发至 CRM 匹配潜客 ID"
                                if self.online else "客户群名", "key", True))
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
            ("本地识图与测量", "免费提取菜单、相关回复、体温、血压和心率。导入 Excel 时请保留旁边的「图片」文件夹。餐食照片可在工单中关联。"),
            ("核对测量", "每次测量单独保存。对照原图确认，未测项目留空。"),
            ("付费识别", "华数 DeepSeek V4.1 Flash 分析消息正文、时间、发言人代号和勾选的照片。按用量计费，请先核对个人信息。"),
            ("本地核对", "群名作为客户，按提出需求的原话填写群昵称。可在工单中修改，核对后可单独提交跟进。")):
            notes.addWidget(label(title, "name"))
            notes.addWidget(label(desc, "lead", True))
        notes.addStretch()
        notes.addWidget(label("付费识别前可预览并取消勾选照片。选择本地识图时不上传消息和图片。", "tip", True))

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
        line.addWidget(label("只提交已确认项  ·  血压、体温和心率同步到血压表", "small"))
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
        self.orders_tab = button("工单", self.show_orders, "action")
        order_title.addWidget(self.orders_tab)
        self.vitals_tab = button("体温、血压与心率", self.show_vitals, "revert")
        order_title.addWidget(self.vitals_tab)
        self.alerts_tab = button("异常", self.show_alerts, "revert")
        order_title.addWidget(self.alerts_tab)
        order_title.addStretch()
        self.done_count = label("", "small")
        order_title.addWidget(self.done_count)
        self.progress = QProgressBar()
        self.progress.setObjectName("done")
        self.progress.setMaximumWidth(80)
        self.progress.setFixedHeight(6)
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
        self.vital_list = ScrollList(11)
        self.right.addWidget(self.vital_list)
        self.alert_list = ScrollList(11)
        self.right.addWidget(self.alert_list)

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
        entries, self.failures = history(self.destination, with_vitals=True)
        self.history_box.clear()
        for stamp, path, name, count, _pending, vitals, _unchecked in entries:
            text = f"{stamp:%Y-%m-%d %H:%M}    {name}   ·   {count} 张"
            if vitals:
                text += f" / {vitals} 次测量"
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
        self.orders_tab.setEnabled(not editing)
        self.vitals_tab.setEnabled(not editing)
        self.alerts_tab.setEnabled(not editing)
        self.local.setEnabled(ready and bool(self.group.text().strip() and self.editor.toPlainText().strip()))
        text = self.editor.toPlainText()
        if self.imported:
            text = self.imported[0]["text"] if len(self.imported) == 1 else ""
        local_menu = self.menu_only or intake.menu_entry(text) is not None
        self.local.setVisible(not saved and not local_menu and self.unsaved is None)
        self.generate.setText("重试本地保存" if self.unsaved is not None else
                              "识别中…" if busy else
                              "本地生成备餐工单" if local_menu else "付费识别")
        self.generate.setToolTip("仅在本机处理" if local_menu or self.unsaved is not None else
                                 "华数 DeepSeek 识别聊天文字和勾选的照片，按用量计费。")
        self.generate.setEnabled(not saved and not busy and (
            self.unsaved is not None or bool(self.group.text().strip() and self.editor.toPlainText().strip())))
        self.open_folder.setVisible(saved)
        self.followup.setVisible(saved)
        orders, measures = followup_batch.counts(self.review) if saved else (0, 0)
        flagged = followup_batch.alert_count(self.review) if saved else 0
        total = orders + measures + flagged
        self.followup.setText(f"提交已确认（{total}）…" if total else "提交已确认…")
        self.followup.setToolTip(f"预览已确认的 {orders} 张工单、{measures} 次测量、{flagged} 项异常。"
                                 if total else "请先确认工单、测量或异常，待核实的内容不会提交。")
        self.followup.setEnabled(ready and total > 0)

    def open_followup(self):
        if (self.worker or not self.review or self.form.number is not None
                or not self.followup.isEnabled()):
            return
        try:
            crm.configured()
        except crm.CrmError:
            if crm_ui.CrmSettings(self).exec() != QDialog.Accepted:
                return
        dialog = FollowupDialog(self)
        try:
            dialog.setWindowModality(Qt.ApplicationModal)
            dialog.show()
            dialog.start()
            if dialog.exec() == QDialog.Accepted and dialog.sent:
                self.info.setText(dialog.sent.summary())
        except crm.CrmError as exc:
            self.info.setText(str(exc))
        finally:
            dialog.close()
            dialog.deleteLater()


    def reset_form(self):
        self.imported = None
        self.photo_source = None
        self.menu_only = False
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
                    self.photo_source = path.parent
                    self.unsaved = item.data
                    self.save_result()
                except (OSError, ValueError, RecursionError):
                    self.info.setText("无法导入这份工单记录，请核对文件。")
            return
        try:
            group, rows = intake.load_chat(path, include_photos=True)
            if len(group) > self.group.maxLength() or "\n" in group:
                raise ValueError("请核实表格中的群名。")
        except Exception:  # noqa: BLE001 - malformed workbook errors from parser backends
            self.info.setText("导入失败，请选择单群 Excel、JSON 或 UTF-8 文本。每次最多 500 条、6 万字。")
            return
        self.menu_only = False
        self.photo_source = path.parent if path.suffix.lower() == ".xlsx" else None
        self.set_input(group, rows, path.name)

    def set_input(self, group, rows, source_name):
        self.imported = rows
        self.group.setText(group)
        self.editor.setPlainText("\n\n".join(
            f"{r['id']:02d}   {r['sender']}  {r['time']}\n{r['text']}" for r in rows))
        images = sum(bool(r.get("photo")) for r in rows)
        self.source.setText(f"已导入 {len(rows)} 条消息 · {images} 张照片 · {source_name}")
        if self.menu_only or (len(rows) == 1 and intake.menu_entry(rows[0]["text"])):
            self.info.setText("已识别出完整菜单，可在本机生成一张备餐工单。")
        else:
            self.info.setText(f"付费识别会先预览 {images} 张照片，可取消勾选。" if images else
                              "本地识图免费。付费识别将正文、时间和发言人代号发送给华数。")
        self.update_buttons()

    def start(self, *, local=False):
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
        local = local or self.menu_only
        approved = {}
        if not local and any(r.get("photo") for r in rows):
            approved = approve_photos(self, rows, self.photo_source)
            if approved is None:
                self.info.setText("已取消本次识别，未发送文字或照片。")
                return
        self.worker = Generate(self.group.text().strip(), rows, self.photo_source,
                               local=local, menu_only=self.menu_only, online=self.online,
                               approved=approved)
        self.worker.progress.connect(self.info.setText)
        self.worker.finished.connect(self.done_generating)
        self.update_buttons()
        self.info.setText("正在核对图片和测量值…" if any(r.get("photo") for r in rows) else
                          "正在整理聊天记录…")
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
        if self.review and worker.match_note:
            hint = self.info.text() if any(m.get("photo") for m in self.review.data["messages"]) else ""
            self.info.setText("  ".join(filter(None, (worker.match_note, hint))))

    def save_result(self):
        try:
            item = Review.create(self.destination, self.unsaved, photo_source=self.photo_source)
        except OSError:
            self.info.setText("写入失败，请检查保存目录与原图后重试。重试保存不会再次付费。")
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

    def refresh_summary(self):
        data = self.review.data
        self.summary.setText(preview_line(data))
        self.summary.setToolTip(data["summary"])
        self.more.setVisible(self.summary.text() != data["summary"])

    def display(self, item):
        self.review = item
        self.output = item.file.parent
        self.pages.setCurrentWidget(self.review_page)
        self.customer.setText(item.data["customer_name"] if len(item.data["customer_name"]) <= 42
                              else item.data["customer_name"][:39] + "…")
        self.customer.setToolTip(item.data["customer_name"])
        self.refresh_summary()
        self.history_box.setToolTip("本机识别时间  ·  " + self.history_box.currentText())
        self.focused = self.last_ref = None
        self.search.clear()
        self.render_chat()
        self.render_orders()
        self.chat_list.verticalScrollBar().setValue(0)
        self.order_list.verticalScrollBar().setValue(0)
        if item.data.get("vital_signs") and not item.data["orders"]:
            self.show_vitals()
        elif not item.data["orders"] and alerts.find(item.data):
            self.show_alerts()
        unread = sum(m.get("photo_kind") in ("待核对", "无法读取") or
                     (m.get("photo_kind") in photo_review.DEVICES and not any(
                         v["source_id"] == m["id"] for v in item.data.get("vital_signs", [])))
                     for m in item.data["messages"])
        engines = [m.get("photo_engine") for m in item.data["messages"]]
        notes = []
        if "deepseek" in engines:
            notes.append(f"DeepSeek 已识别 {engines.count('deepseek')} 张照片")
        if "fallback" in engines:
            notes.append(f"{engines.count('fallback')} 张未获华数结果，已改用本机")
        if "changed" in engines:
            notes.append("已跳过预览后变更的照片")
        if unread:
            notes.append(f"有 {unread} 张图片需人工核对，可在左侧补录测量。")
        self.info.setText(" · ".join(notes) or "仅保存在本机  ·  点击照片查看原图，确认前请核对读数。")

    def render_chat(self):
        self.links.clear()
        for order in self.review.data["orders"]:
            for i in self.order_refs(order):
                self.links[i].append((order["index"], i in order["source_ids"]))
        self.bubbles.clear()
        self.chat_list.reset()
        for msg in self.review.data["messages"]:
            i = msg["id"]
            view, bubble = message_view(msg, self.links[i], self.jump_order)
            if msg.get("photo"):
                source = {"deepseek": "DeepSeek", "local": "本机识别", "fallback": "华数未返回结果，改用本机"}
                engine = source.get(msg.get("photo_engine"), "")
                caption = f"聊天图片  ·  {engine}" if engine else "聊天图片"
                bubble.setText(caption if msg.get("photo_sha256") else "原图不可用，请对照导出记录")
                line = row(view.layout(), 5)
                line.addWidget(picture_button(self, i))
                line.addWidget(button("补录测量", lambda n=i: measurement_form(self, source=n), "link"))
                line.addStretch()
            self.chat_list.box.addWidget(view)
            self.bubbles[i] = (view, bubble)
        self.chat_count.setText(str(len(self.bubbles)))

    def render_orders(self, keep_scroll=False):
        self.form.number = None
        self.right.setCurrentWidget(self.order_list)
        orders = self.review.data["orders"]
        count = len(orders)
        done = sum(o["preview_status"] == CONFIRMED for o in orders)
        self.orders_tab.setText(f"工单  {count}")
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
        self.show_orders()
        self.update_buttons()

    @staticmethod
    def order_refs(order):
        return list(dict.fromkeys(order["source_ids"] + order["context_ids"] + order.get("photo_ids", [])))

    def order_photos(self, box, order):
        if not any(m.get("photo_sha256") for m in self.review.data["messages"]):
            return
        ids = order.get("photo_ids", [])
        line = row(box)
        line.addWidget(label(f"相关图片  {len(ids)}", "meta"))
        line.addStretch()
        line.addWidget(button("选择图片", lambda: choose_photos(self, order["index"]), "ref"))
        for source in ids:
            box.addWidget(picture_button(self, source, large=True), 0, Qt.AlignLeft)

    def set_mode(self, vitals, *, flagged=False):
        self.right.setCurrentWidget(self.alert_list if flagged else
                                    self.vital_list if vitals else self.order_list)
        count = len(self.review.data.get("vital_signs", []))
        self.vitals_tab.setText(f"体温、血压与心率  {count}")
        self.alerts_tab.setText(f"异常跟进  {len(alerts.find(self.review.data))}")
        for control, selected in ((self.vitals_tab, vitals), (self.alerts_tab, flagged),
                                  (self.orders_tab, not flagged and not vitals)):
            control.setObjectName("action" if selected else "revert")
            control.style().unpolish(control)
            control.style().polish(control)
        self.done_count.setVisible(not (vitals or flagged))
        self.progress.setVisible(not (vitals or flagged) and bool(self.cards))

    def show_alerts(self):
        self.set_mode(False, flagged=True)
        self.update_buttons()
        pos = self.alert_list.verticalScrollBar().value()
        self.alert_list.reset()
        box = self.alert_list.box
        data = self.review.data
        flagged = alerts.find(data)
        line = row(box)
        done = sum(a.confirmed(data) for a in flagged)
        line.addWidget(label(f"已确认 {done} / {len(flagged)}", "small"))
        line.addStretch()
        line.addWidget(button("血压与体温提醒", self.adjust_reminder, "link"))
        box.addWidget(label(f"{alerts.PRESSURE_RULE}，体温 ≥ {alerts.temperature_limit():.1f} ℃ 时提醒核对。\n"
                            "请逐项对照原话或照片。已确认的异常按时间汇总为一条独立跟进，"
                            "不会重复上传照片或写入血压表。", "tip", True))
        if not flagged:
            box.addWidget(label("这份聊天中没有捕捉到需核对的异常。", "body", True))
        for a in flagged:
            state = data.get("alert_checks", {}).get(a.key, "待核实")
            view, body = frame("order", (13, 12, 13, 12), 9)
            box.addWidget(view)
            header = row(body)
            header.addWidget(label(a.kind, "section", True), 1)
            header.addWidget(label(state, "pending" if state == "待核实" else "count"))
            msg = data["messages"][a.source-1]
            header = "实测" if a.measured_day else "微信"
            body.addWidget(label(f"{header} {a.clock}　{msg['sender']}　·　消息 {a.source:02d}", "small", True))
            body.addWidget(label(a.text, "body", True))
            if self.review.picture(a.source):
                body.addWidget(picture_button(self, a.source), 0, Qt.AlignLeft)
            line = row(body)
            line.addWidget(button("定位原话", lambda a=a: self.locate_alert(a.source), "link"))
            line.addStretch()
            if state != CONFIRMED:
                line.addWidget(button("恢复" if state == "已忽略" else "忽略",
                                      lambda a=a: self.change_alert(a.key, True), "link"))
            if state != "已忽略":
                line.addWidget(button("撤销确认" if state == CONFIRMED else "确认异常",
                                      lambda a=a: self.change_alert(a.key), "soft"))
        QTimer.singleShot(0, self, lambda: self.alert_list.verticalScrollBar().setValue(pos))

    def adjust_reminder(self):
        if evidence_ui.reminder_settings(self):
            self.show_alerts()

    def change_alert(self, key, ignore=False):
        if self.apply_change(lambda: self.review.review_alert(key, ignore=ignore)):
            self.show_alerts()
            self.info.setText("已更新本机异常核对状态，未提交。")

    def locate_alert(self, source):
        self.search.clear()
        self.highlight(None, source)
        self.chat_list.reveal(self.bubbles[source][0])
        self.info.setText(f"已定位异常来源  ·  消息 {source:02d}")

    def show_orders(self):
        self.set_mode(False)

    def show_vitals(self):
        self.refresh_summary()
        self.set_mode(True)
        self.update_buttons()
        index = self.history_box.currentIndex()
        if index >= 0:
            title = self.history_box.currentText()
            if title.endswith("次测量"):
                title = title.rsplit(" / ", 1)[0]
            if self.review.data.get("vital_signs"):
                title += f" / {len(self.review.data['vital_signs'])} 次测量"
            self.history_box.setItemText(index, title)
            self.history_box.setToolTip(title)
        self.vital_list.reset()
        box = self.vital_list.box
        items = self.review.data.get("vital_signs", [])
        top = row(box)
        done = sum(v["preview_status"] == CONFIRMED for v in items)
        top.addWidget(label(f"已确认 {done} / {len(items)}", "small"))
        top.addStretch()
        if self.online and any(v["preview_status"] != CONFIRMED and v.get("lead_id") is None
                               for v in items):
            match = button("按群名匹配", self.match_customer, "soft")
            match.setToolTip("仅将本批完整群名发至 CRM，补全待核实记录中的空白潜客 ID。")
            top.addWidget(match)
        top.addWidget(button("补录测量", lambda: measurement_form(self), "revert"))
        box.addWidget(label("请对照原话和仪表核实。提交测量时，实测时间留空会使用微信消息时间。", "tip", True))
        for i, item in enumerate(items):
            box.addWidget(vital_card(self, i, item))
        if not items:
            box.addWidget(label("暂无测量记录。若照片未能读清，可以手动补录。", "lead", True))

    def match_customer(self):
        if not self.online or not self.review:
            return
        group = self.review.data["customer_name"]
        try:
            lead = crm_ui.query(self, "正在按完整群名匹配潜客 ID…", lambda: crm.lookup(group))
        except crm.CrmError as exc:
            self.info.setText(str(exc))
            return
        if self.apply_change(self.review.match_vitals, group, lead):
            self.show_vitals()
            self.info.setText(f"已补全待核实测量的潜客 ID {lead}，仅保存到本机。")

    def locate_vital(self, source):
        self.search.clear()
        self.highlight(None, source)
        self.chat_list.reveal(self.bubbles[source][0])
        self.info.setText(f"已定位测量来源  ·  消息 {source:02d}")

    def change_vital(self, index, remove):
        if remove and not ask(self, "删除这条测量记录？", "仅移除本机测量记录，保留原始消息和照片。", "删除"):
            return
        action = self.review.delete_vital if remove else self.review.confirm_vital
        if self.apply_change(action, index):
            self.show_vitals()
            self.info.setText("已更新本机测量记录，未写入数据库。")

    def highlight(self, number, match=None):
        self.focused = number
        refs = set()
        for n, card in self.cards.items():
            active(card, n == number)
        if number is not None:
            order = self.review.order(number)
            refs = set(self.order_refs(order))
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
        ids = self.order_refs(order)
        i = (ids.index(self.last_ref)+1) % len(ids) if (
            self.focused == number and self.last_ref in ids) else 0
        self.locate_message(number, ids[i])
        kind = "原话" if ids[i] in order["source_ids"] else "关联回复"
        self.info.setText(f"工单 {number:02d}  ·  {kind}  {i+1} / {len(ids)}"
                          + ("    再次点击可切换" if len(ids) > 1 else ""))

    def locate_message(self, number, msg_id, *, progress=False):
        self.search.clear()
        self.highlight(number, match=msg_id if progress else None)
        self.last_ref = msg_id
        self.chat_list.reveal(self.bubbles[msg_id][0])
        if progress:
            self.info.setText(f"工单 {number:02d}  ·  后续进展  ·  消息 {msg_id:02d}")

    def jump_order(self, msg_id):
        if self.form.number is not None:
            self.info.setText("请先保存或取消当前编辑。")
            return
        self.show_orders()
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
        if self.review.data.get("vital_signs"):
            title += f" / {len(self.review.data['vital_signs'])} 次测量"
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
        entries, failures = exports(destination) if chats else history(destination, with_vitals=True)
        self.reset()
        self.items = []
        action = "查看聊天" if chats else "查看工单"
        for stamp, path, name, total, detail, *measurements in entries:
            if chats:
                summary = f"{stamp:%Y-%m-%d %H:%M}  ·  {total} 条"
                status = detail
                pending = False
            else:
                summary = f"{stamp:%Y-%m-%d %H:%M}    ·    {total} 张工单"
                vitals, unchecked = measurements
                if vitals:
                    summary += f" / {vitals} 次测量"
                pending = detail + unchecked
                unit = "项" if vitals else "张"
                status = f"{pending} {unit}待核实" if pending else ("全部已确认" if total or vitals else "无工单")
            target = path if chats else path.parent
            tile = button("", lambda p=target: self.requested.emit(str(p)), "historyRow")
            tile.setProperty("group_name", name)
            tile.setProperty("source_path", str(path))
            tile.setProperty("needs_review", bool(pending))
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
