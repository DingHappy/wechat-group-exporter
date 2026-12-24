"""Preview confirmed work and measurements separately before one explicit submission."""
from datetime import datetime

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox, QDateEdit, QDialog, QListWidget, QListWidgetItem,
    QPlainTextEdit, QVBoxLayout,
)

import crm
import crm_ui
from work_orders import followup as service, followup_batch as batch, health_sync
from work_orders.evidence_ui import picture_button
from work_orders.review_widgets import HistoryBox, ScrollList, button, divider, frame, label, row


class EntryCard:
    def __init__(self, dialog, entry, targets, photos, *, prefer_photos):
        self.entry = entry
        self.targets = targets
        self.view, box = frame("order", (14, 12, 14, 12), 8)
        top = row(box)
        self.check = QCheckBox(entry.title)
        selected = not entry.blocked and not entry.review_id
        self.check.setChecked(selected and (not prefer_photos or bool(entry.photo_target)))
        self.check.setEnabled(not entry.blocked)
        top.addWidget(self.check)
        if entry.blocked:
            self.badge = label(entry.blocked, "count", True)
            top.addWidget(self.badge, 1)
        else:
            self.badge = (label("请核对时间", "pending") if entry.review_id
                          else label("已确认", "verified"))
            top.addWidget(self.badge)
            top.addStretch()
        self.target = HistoryBox()
        self.target.setAccessibleName(entry.title + "提交方式")
        self.target.setMinimumWidth(142)
        self.target.setMaximumWidth(220)
        self.target.addItem("新建工单跟进")
        if entry.photo_target:
            self.target.hide()
            top.addWidget(label(f"仅补传至跟进 #{entry.photo_target.id}", "type"))
        elif entry.kind == "工单" and targets and not (entry.blocked or entry.review_id):
            for rec in targets:
                self.target.addItem(f"追加至 #{rec.id}　{rec.note.splitlines()[0][:12]}")
            top.addWidget(self.target)
        else:
            self.target.hide()
            if not entry.blocked:
                action = "新建工单跟进"
                if entry.kind == "测量":
                    action = ("新建跟进和血压表记录" if entry.vital else "新建测量跟进")
                    if not entry.needs_service:
                        action = "仅补血压表"
                top.addWidget(label(action, "type"))
        divider(box)
        text = entry.note.splitlines()[0] if entry.photo_target else entry.note
        box.addWidget(label(text, "body", True))
        if entry.hint:
            box.addWidget(label(entry.hint, "bad" if entry.review_id else "small", True))
        self.images = []
        for mid in photos:
            line = row(box, 9)
            view = picture_button(dialog, mid)
            view.setStyleSheet(f"min-height: {max(26, view.iconSize().height()+4)}px;")
            line.addWidget(view)
            action = "补传照片" if entry.photo_target else "随记录上传"
            selected = QCheckBox(action if view.isEnabled() else "本机原图不可用")
            selected.setAccessibleName(f"{entry.title} 上传消息 {mid:02d} 的图片")
            selected.setChecked(view.isEnabled() and not entry.blocked and not entry.review_id)
            selected.setVisible(not entry.blocked)
            self.images.append((mid, selected, view.isEnabled()))
            line.addWidget(selected)
            line.addStretch()
            selected.toggled.connect(dialog.update_state)
        self.hint = label("", "bad", True)
        self.hint.hide()
        box.addWidget(self.hint)
        self.check.toggled.connect(dialog.update_state)
        self.target.currentIndexChanged.connect(dialog.update_state)

    def selection(self):
        enabled = self.check.isChecked() and not self.entry.blocked
        self.target.setEnabled(enabled)
        self.hint.hide()
        for _, check, available in self.images:
            check.setEnabled(enabled and available)
        if not enabled:
            return None
        photos = tuple(mid for mid, check, available in self.images if available and check.isChecked())
        idx = self.target.currentIndex()
        target = self.entry.photo_target or (self.targets[idx - 1] if idx > 0 else None)
        return batch.Selection(self.entry, photos, target)


class FollowupDialog(QDialog):
    def __init__(self, panel):
        super().__init__(panel)
        self.setWindowTitle("提交已确认跟进 · 微信群聊导出助手")
        self.setObjectName("followup")
        self.setStyleSheet("""
          QDialog#followup {background:#F3F7F7}
          QListWidget {background:white; border:none; outline:0; font-size:13px}
          QListWidget::item {padding:9px 8px; border-radius:7px; margin:2px 0}
          QListWidget::item:selected {background:#DEF5ED;color:#005E4C}
          QListWidget::item:hover:!selected {background:#F2F7F6}
          QDateEdit {background:white;border:1px solid #CFDCDC;padding:6px;border-radius:7px}
          QPlainTextEdit {font-size:13px; border:0; background:#F3F7F7; color:#456062}
          QCheckBox {font-size:13px; font-weight:600}
        """)
        area = self.screen().availableGeometry()
        self.resize(min(1000, area.width()-40), min(765, area.height()-60))
        self.setMinimumSize(760, 540)
        self.review = panel.review
        self.group = self.review.data["customer_name"]
        self.day = self.sent = None
        self.cache = {}
        self.cards = []
        self.busy = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)
        top = row(layout, 10)
        top.addWidget(label("跟进预览", "title"))
        name = label(self.group, "key", True)
        name.setToolTip(self.group)
        name.setMaximumHeight(42)
        top.addWidget(name, 1)
        top.addWidget(label("跟进日期", "key"))
        self.date = QDateEdit()
        self.date.setAccessibleName("跟进日期（北京时间）")
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("yyyy-MM-dd")
        self.date.setMaximumDate(QDate(datetime.now(service.BJ).date()))
        self.date.setDate(self.date.maximumDate())
        self.date.setMinimumWidth(142)
        self.date.dateChanged.connect(self.invalidate)
        top.addWidget(self.date)
        self.reload = button("查询", self.refresh, "soft")
        top.addWidget(self.reload)
        body = row(layout, 12)
        layout.setStretchFactor(body, 1)
        left, stack = frame("panel", (14, 14, 14, 14), 9)
        self.existing = left
        body.addWidget(left, 4)
        self.heading = label("当天已有跟进", "section")
        stack.addWidget(self.heading)
        self.owner = label("按完整群名匹配客户", "type", True)
        stack.addWidget(self.owner)
        divider(stack)
        self.targets = QListWidget()
        self.targets.setAccessibleName("查看当天已有跟进")
        self.targets.currentRowChanged.connect(self.view_existing)
        self.targets.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        stack.addWidget(self.targets, 2)
        self.original_title = label("原记录", "key")
        stack.addWidget(self.original_title)
        self.original = QPlainTextEdit()
        self.original.setReadOnly(True)
        self.original.setAccessibleName("已保存的跟进内容")
        stack.addWidget(self.original, 3)
        right, content = frame("panel", (14, 14, 12, 10), 9)
        body.addWidget(right, 7)
        self.identity = label("", "key", True)
        self.identity.hide()
        content.addWidget(self.identity)
        line = row(content)
        line.addWidget(label("已确认内容", "section"))
        orders, readings = batch.counts(self.review)
        line.addWidget(label(f"工单 {orders}　测量 {readings}", "counter"))
        line.addStretch()
        line.addWidget(label("每项单独保存", "type"))
        self.options = ScrollList(10)
        content.addWidget(self.options, 1)
        self.notice = label("", "small", True)
        content.addWidget(self.notice)
        foot = row(layout)
        self.status = label("", "key", True)
        foot.addWidget(self.status, 1)
        foot.addWidget(button("取消", self.reject))
        self.commit = button("确认提交", self.send, "action")
        foot.addWidget(self.commit)
        self.invalidate()

    def start(self):
        day = crm_ui.query(self, "正在核对聊天日期…", lambda: service.source_date(self.review))
        if day and QDate(day) <= self.date.maximumDate():
            self.date.setDate(QDate(day))
            self.refresh()
        else:
            self.status.setText("无法确定原始聊天日期，请核实跟进日期后点「查询」。")

    def invalidate(self):
        self.day = None
        self.existing.show()
        self.identity.hide()
        self.targets.clear()
        self.cards.clear()
        self.options.reset()
        self.original.clear()
        self.original_title.setText("原记录")
        self.heading.setText("当天已有跟进")
        self.owner.setText("按完整群名匹配客户")
        self.reload.setText("查询")
        self.notice.setText("")
        self.commit.setEnabled(False)
        self.commit.setText("确认提交")
        self.status.setText("请核对跟进日期后点「查询」。")

    def refresh(self):
        self.invalidate()
        date = self.date.date().toString("yyyy-MM-dd")

        def preview():
            day = batch.lookup(self.review, date)
            return day, batch.preview_cards(self.review, day)

        try:
            day, cards = crm_ui.query(self, "正在核对客户、跟进、照片与血压表…", preview)
        except crm.CrmError as exc:
            self.status.setText(str(exc))
            return
        self.display_day(day, cards)

    def display_day(self, day, cards=None):
        self.day = day
        self.reload.setText("刷新")
        self.heading.setText(f"当天已有跟进  {len(day.records)}")
        self.owner.setText(f"客户 ID {day.lead}　负责人 {day.name}（{day.owner}）")
        self.existing.setVisible(bool(day.records))
        self.identity.setVisible(not day.records)
        self.identity.setText(self.owner.text() + "　·　当天暂无跟进")
        for rec in day.records:
            title = " ".join(rec.note.split())
            item = QListWidgetItem(f"#{rec.id}　{rec.name}　·　{len(rec.photos)} 张照片\n{title[:26]}")
            self.targets.addItem(item)
        self.targets.setVisible(bool(day.records))
        self.original_title.setVisible(bool(day.records))
        self.original.setPlaceholderText("当天还没有跟进记录。右侧每项将分别新建一条。")
        targets = batch.appendable(day)
        if cards is None:
            cards = batch.preview_cards(self.review, day)
        first = next((entry.photo_target for entry, _ in cards if entry.photo_target), None)
        for entry, photos in cards:
            card = EntryCard(self, entry, targets, photos, prefer_photos=bool(first))
            self.cards.append(card)
            self.options.box.addWidget(card.view)
        if day.records:
            review_id = first.id if first else next(
                (c.entry.review_id for c in self.cards if c.entry.review_id), None)
            selected = next((i for i, rec in enumerate(day.records) if rec.id == review_id), 0)
            self.targets.setCurrentRow(selected)
        self.update_state()

    def view_existing(self, index):
        if self.day and index >= 0:
            rec = self.day.records[index]
            self.original_title.setText(f"原记录 #{rec.id}　·　{len(rec.photos)} 张照片")
            self.original.setPlainText(rec.note)

    def update_state(self):
        if not self.day:
            return
        self.commit.setEnabled(False)
        self.commit.setText("确认提交")
        choices = []
        errors = []
        identities = set()
        for card in self.cards:
            selection = card.selection()
            if not selection:
                continue
            choices.append(selection)
            try:
                batch.validate(self.day, selection)
                if not selection.entry.needs_service:
                    continue
                identity = selection.identity
                if identity in identities:
                    raise crm.CrmError("内容或追加目标重复，请取消一项或选择新建。")
                identities.add(identity)
            except crm.CrmError as exc:
                errors.append(str(exc))
                card.hint.setText(str(exc))
                card.hint.show()
        images = sum(len(s.photos) for s in choices)
        vitals = batch.pending(choices)
        tips = []
        if any(s.entry.kind == "测量" for s in choices):
            tips.append("血压、体温和心率同步保存到血压表，照片随跟进保存。")
        if images:
            tips.append("所选照片随跟进上传，持有直链的人无需登录即可查看。")
        self.notice.setText(" ".join(tips))
        self.notice.setStyleSheet("color:#A1433B" if images else "")
        if not choices:
            if any(c.entry.review_id for c in self.cards):
                self.status.setText("有菜单无法核对发送时间，已默认跳过。")
            else:
                self.status.setText("没有待提交的记录。已跳过重复或未选中的内容。")
            return
        if errors:
            self.status.setText("请核对提示。需要修改时，返回编辑并重新确认。")
            return
        backfills = [s for s in choices if s.entry.photo_target]
        if backfills:
            if len(backfills) != len(choices):
                self.status.setText("餐食照片需单独补传，请取消其他项目或取消补传。")
                return
            ids = "、".join(f"#{s.target.id}" for s in backfills)
            self.status.setText(f"仅补传至原跟进 {ids}　·　不新建跟进，不写血压表")
            self.commit.setText(f"确认补传 {images} 张照片")
            self.commit.setEnabled(not self.busy)
            return
        try:
            health_sync.validate_pending(self.day.vital_times, self.day.health_rows, vitals)
        except crm.CrmError as exc:
            self.status.setText(str(exc) + " 请分开核对。")
            return
        edits = sum(s.target is not None for s in choices)
        creates = sum(s.entry.needs_service for s in choices) - edits
        actions = [f"新建跟进 {creates} 条"]
        if edits:
            actions.append(f"追加跟进 {edits} 条")
        actions.extend((f"新增血压表记录 {len(vitals)} 条", f"照片 {images} 张"))
        self.status.setText("　·　".join(actions))
        self.commit.setText(f"确认提交 {len(choices)} 条")
        self.commit.setEnabled(not self.busy)

    def send(self):
        if self.busy or not self.commit.isEnabled():
            return
        choices = [sel for card in self.cards if (sel := card.selection())]
        self.busy = True
        self.commit.setEnabled(False)
        try:
            self.sent = crm_ui.query(self, "正在提交并回查所选记录…",
                                     lambda: batch.submit(self.review, self.day, choices, self.cache))
        except crm.CrmError as exc:
            self.busy = False
            if service.UNCERTAIN in str(exc) or service.STALE in str(exc):
                self.invalidate()
            else:
                self.update_state()
            self.status.setText(str(exc))
            return
        self.accept()
