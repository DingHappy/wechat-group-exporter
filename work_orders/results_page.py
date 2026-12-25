"""One in-window workspace for a batch of real exports and its local drafts."""

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLineEdit, QVBoxLayout

from work_orders import alerts, daily, evidence_ui, followup_batch as fb
from work_orders.batch_page import (
    INK,
    MID,
    ORANGE,
    PANEL,
    TEAL,
    BatchPage,
    Row,
    box,
    btn,
    check,
    chip,
    h,
    label,
    rule,
    scroll,
    short,
)
from work_orders.photo_review import photo_path

SWITCH = """
QPushButton#view {color:#436262; border:1px solid transparent; background:transparent;
    padding:7px 15px; font-size:14px; border-radius:8px;}
QPushButton#view:hover {background:#F0F7F5;}
QPushButton#view:checked {color:#00745D; background:white; border-color:#C5DCD6;}
"""


class ResultsPage(BatchPage):
    """Use the existing review, recognition, write guards and CRM preview in the main window."""

    embedded = True
    busy_changed = Signal(bool)
    retry_group = Signal(str)
    retry_batch = Signal(tuple)

    def __init__(self, parent, destination, groups, saved, *, history=False,
                 batch_retryable=(), **kwargs):
        self.history_mode = history
        self.batch_retryable = set() if history else set(batch_retryable)
        self.retry_checked = self.batch_retryable.copy()
        self.positions = {}
        self.areas = {}
        self.jump = False
        self.previous_view = True
        self.expanded_days = set()
        super().__init__(parent, destination, groups, saved, **kwargs)
        self.setAccessibleName("历史核对" if history else "本次结果")

    def render(self, restore=None):
        # A rebuild changes the card heights. Restore after Qt has laid out the new page.
        for key, widget in self.areas.items():
            self.positions[key] = widget.verticalScrollBar().value()
        self.areas = {}
        self.chat_area = self.result_area = None
        self.item_checks = {}
        self.group_buttons = {}
        self.pending_checks = {}
        self.retry_checks = {}
        self.retry_all = self.retry_button = None
        self.identify = self.preview_button = None
        super().render(restore)
        if self.chat_area:
            self.areas[("chat", self.focused)] = self.chat_area
        if self.result_area:
            self.areas[("cards", self.focused)] = self.result_area
        for key, widget in self.areas.items():
            if self.jump and isinstance(key, tuple):
                continue
            if key in self.positions:
                pos = self.positions[key]
                QTimer.singleShot(
                    0, widget, lambda a=widget, y=pos: a.verticalScrollBar().setValue(y)
                )
        self.jump = False

    def switch_view(self, on):
        if self.grid != on:
            self.grid = on
            self.render()
        else:
            self.overview_tab.setChecked(on)
            self.compare_tab.setChecked(not on)

    def open_item(self, i, j=None):
        # A group selected in the overview may be outside an old detail search.
        if i not in super().visible_ids():
            self.query = ""
        self.focused = i
        self.grid = False
        self.source = j
        self.source_row = None
        self.jump = j is not None
        self.render()

    def locate(self, idx, source_row=None):
        self.jump = True
        super().locate(idx, source_row)

    def search(self, text):
        self.positions.pop("clients", None)
        self.areas.pop("clients", None)
        super().search(text)

    def visible_ids(self):
        if self.grid:
            return sorted(self.scope)
        return super().visible_ids()

    def goto(self, phase, mode="全部"):
        if phase >= 2 and self.phase < 2:
            self.previous_view = self.grid
        if phase == 1 and self.phase >= 2:
            self.grid = self.previous_view
        self.phase = phase
        self.render()

    def _header(self, root):
        _, bar = h(root, 13, (19, 12, 19, 11))
        if self.phase >= 2:
            label(bar, "提交预览" if self.phase == 2 else "处理结果", 20, INK, True)
            bar.addStretch()
            chip(bar, "CRM 跟进", "mute")
            return
        label(bar, "历史核对" if self.history_mode else "本次导出结果", 20, INK, True)
        _, tabs = h(bar, 2, 3, "background:#DFEBE8;border-radius:10px;")
        self.overview_tab = btn(tabs, "总览", lambda: self.switch_view(True), "view")
        self.compare_tab = btn(
            tabs, "三栏核对", lambda: self.switch_view(False), "view", "chat"
        )
        for button, active in [
            (self.overview_tab, self.grid),
            (self.compare_tab, not self.grid),
        ]:
            button.setStyleSheet(SWITCH)
            button.setCheckable(True)
            button.setChecked(active)
        bar.addStretch()
        ids = self.visible_ids()
        if any(self.groups[i].review for i in ids):
            btn(bar, "血压与体温提醒", self.change_reminder, "link").setToolTip(
                f"{alerts.PRESSURE_RULE}，体温 ≥ {alerts.temperature_limit():.1f} ℃")
        rows = sum(len(self.groups[i].rows) for i in ids)
        photos = sum(self.groups[i].photos for i in ids)
        prefix = "筛选出 " if len(ids) != len(self.groups) else ""
        label(
            bar,
            f"{prefix}{len(ids)} 个群   ·   {rows} 条消息   ·   {photos} 张原图",
            13,
            MID,
        )
        keys = [key for i in ids for key in self.bulk_keys(i)]
        self.review_all = self.toggle_button(bar, keys) if keys else None

    def bulk_keys(self, i):
        group = self.groups[i]
        if not group.review or group.warning or i in self.issues:
            return []
        return [
            (i, j)
            for j, item in enumerate(group.items)
            if item.kind != "异常" and item.state in ("待确认", "已确认")
        ]

    def toggle_button(self, layout, keys, i=None):
        full = all(self.get(key).state == "已确认" for key in keys)
        caption = (
            ("取消全选" if full else f"全选（{len(keys)} 项）")
            if i is None
            else ("取消本群全选" if full else "全选本群")
        )
        change = [key for key in keys if full or self.get(key).state == "待确认"]
        control = btn(layout, caption, lambda: self.confirm(change), "soft")
        control.setToolTip("只修改本机确认状态，跳过需逐项核对或已提交的内容。")
        if i is not None:
            control.setAccessibleName(self.groups[i].name + " " + caption)
        return control

    def group_toggle(self, layout, i):
        keys = self.bulk_keys(i)
        if keys:
            self.group_buttons[i] = self.toggle_button(layout, keys, i)
        elif self.groups[i].warning or i in self.issues:
            chip(layout, "请逐项核对", "warn")

    def item_check(self, layout, key):
        item = self.get(key)
        enabled = item.state in ("待确认", "已确认")
        name = self.groups[key[0]].name + " 确认" + item.title
        self.item_checks[key] = check(
            layout,
            name,
            item.state in ("已确认", "已提交"),
            lambda: self.confirm([key]),
            enabled,
        )

    def pending(self, i):
        g = self.groups[i]
        return bool(g.rows and not g.review)

    def toggle_exports(self, ids):
        ids = set(ids)
        if ids <= self.exports:
            self.exports.difference_update(ids)
        else:
            self.exports.update(ids)
        self.render()

    def reprocess_button(self, layout, i):
        active = i in self.exports
        b = btn(
            layout,
            "取消重识别" if active else "重新识别",
            lambda: self.toggle_exports([i]),
            "link",
        )
        b.setToolTip("加入下方识别范围，点击识别后另存新草稿。已有记录保留。")

    def sync_retries(self):
        self.retry_checked = {name for name, c in self.retry_checks.items() if c.isChecked()}
        count = len(self.retry_checked)
        full = count == len(self.retry_checks)
        self.retry_all.setText("取消全选" if full else "全选待补导")
        self.retry_button.setText(f"批量补导（{count}）")
        self.retry_button.setEnabled(bool(count))

    def toggle_retries(self):
        checked = len(self.retry_checked) < len(self.retry_checks)
        for c in self.retry_checks.values():
            with QSignalBlocker(c):
                c.setChecked(checked)
        self.sync_retries()

    def retry_panel(self, cards, groups):
        _, panel = box(cards, margin=(16, 12, 16, 6), style=PANEL)
        _, bar = h(panel, 10, (0, 0, 0, 10))
        label(bar, "待补导", 16, INK, True)
        chip(bar, str(len(groups)), "warn")
        self.retry_all = btn(bar, "", self.toggle_retries, "link")
        self.retry_all.setToolTip("只更改待补导群的勾选状态。")
        label(bar, "只补导勾选的群，已完成的群不会重复导出。", 13, MID, wrap=True, grow=1)
        self.retry_button = btn(
            bar, "", lambda: self.retry_batch.emit(tuple(
                name for name in self.retry_checks if name in self.retry_checked
            )), "primary",
        )
        self.retry_button.setToolTip("按列表顺序自动进群，无法核对时再提示手动打开。")
        for group in groups:
            name = group.name
            rule(panel)
            row = Row(panel, lambda n=name: self.retry_checks[n].click())
            line = QHBoxLayout(row)
            line.setSpacing(10)
            line.setContentsMargins(0, 10, 0, 10)
            self.retry_checks[name] = check(
                line, "补导 " + name, name in self.retry_checked, self.sync_retries
            )
            short(line, name, 15, name=True)
            label(line, group.error or "未完成导出。", 13, MID, wrap=True, grow=2)
            btn(line, "单独补导", lambda n=name: self.retry_group.emit(n), "soft")
        self.sync_retries()

    def table(self, root, ids):
        _, body = box(root, margin=(16, 0, 13, 14), grow=1)
        area, cards = scroll(body, (0, 0, 3, 0), 11)
        self.areas["overview"] = area
        failed = [self.groups[i] for i in ids if self.groups[i].name in self.batch_retryable
                  and not self.groups[i].rows]
        if len(failed) > 1:
            self.retry_panel(cards, failed)
        for i in ids:
            g = self.groups[i]
            if g.rows or g.name in self.retry_checks:
                continue
            _, line = h(cards, 10, (16, 12, 16, 12), PANEL)
            chip(line, g.state, "warn" if g.error else "mute")
            short(line, g.name, 15, name=True)
            note = g.error or (
                "与已有记录重复，已跳过。"
                if g.state == "无新增"
                else "未采集到当日消息。"
            )
            label(line, note, 13, MID, wrap=True, grow=2)
            if g.name in self.retryable:
                btn(line, "单独补导", lambda n=g.name: self.retry_group.emit(n), "soft")
            if g.files and self.history_mode:
                btn(line, "选择版本", lambda n=i: self.open_item(n), "link")
        ready = [i for i in ids if self.pending(i)]
        if ready:
            _, panel = box(cards, margin=(18, 12, 18, 7), style=PANEL)
            _, line = h(panel, 9, (0, 0, 0, 8))
            self.queue_heading = label(line, "待识别", 16, INK, True)
            chip(line, str(len(ready)))
            normal = [i for i in ready if not self.groups[i].warning]
            if normal:
                btn(
                    line,
                    "取消选择" if set(normal) <= self.exports else "全选待识别",
                    lambda: self.toggle_exports(normal),
                    "link",
                )
            line.addStretch()
            label(line, "只识别勾选的群聊，保留原有草稿。", 13, MID)
            for i in ready:
                group = self.groups[i]
                rule(panel)
                _, line = h(panel, 10, (0, 9, 0, 9))
                self.pending_checks[i] = check(
                    line,
                    "识别 " + group.name,
                    i in self.exports,
                    lambda n=i: self.toggle_exports([n]),
                )
                short(line, group.name, 15, name=True)
                if group.warning:
                    short(line, group.warning, 13, False).setToolTip(group.warning)
                label(
                    line, f"{len(group.rows)} 条消息　 {group.photos} 张原图", 13, MID
                )
                self.queue_labels[i] = chip(line, "排队中", "mute")
                self.queue_labels[i].hide()
                btn(line, "查看聊天", lambda n=i: self.open_item(n), "link", "chat")
        for i in ids:
            if self.groups[i].review:
                self.review_card(cards, i)
        cards.addStretch()

    def review_card(self, cards, i):
        g = self.groups[i]
        _, card = box(cards, margin=(18, 12, 18, 8), style=PANEL)
        _, header = h(card, 11, (0, 0, 0, 9))
        short(header, g.name, 16, name=True)
        orders = sum(a.kind == "工单" for a in g.items)
        measurements = sum(a.kind == "测量" for a in g.items)
        flagged = sum(a.kind == "异常" and a.state != "已忽略" for a in g.items)
        count = sum(a.state in ("已确认", "已提交") for a in g.items)
        dated = bool(g.day and g.items and daily.verified(g.review, g.day))
        caption = f"{g.day}   ·   {orders} 项服务" if dated else f"{orders} 张工单"
        label(header, f"{caption}   ·   {measurements} 次测量", 13, MID)
        if flagged:
            chip(header, f"异常 {flagged}", "warn").setToolTip("请逐项核对，批量全选会跳过异常。")
        total = sum(a.state != "已忽略" for a in g.items)
        sent = sum(a.state == "已提交" for a in g.items)
        done = bool(sent and sent == total)
        status = f"已提交 {sent} 项" if done else f"已确认 {count} / {total}"
        label(header, status, 13, TEAL, True)
        if sent and g.day:
            btn(header, "重新查重", lambda: self.preview(recheck=i), "link").setToolTip(
                "只查询本群已提交项，核对是否被删除。不会自动恢复。")
        btn(header, "查看聊天", lambda: self.open_item(i), "link", "chat")
        self.group_toggle(header, i)
        warning = self.issues.get(i) or g.warning
        if warning:
            label(card, warning, 13, ORANGE, wrap=True, pad="4px 0px 8px 0px")
        if dated:
            self.day_summary(card, g)
            if done:
                _, bar = h(card, 8, (0, 4, 0, 0))
                label(bar, "本机按日汇总，历史跟进保留原编号。", 12, MID)
                bar.addStretch()
                expanded = i in self.expanded_days
                btn(bar, "收起明细" if expanded else "展开明细", lambda: self.toggle_day(i), "link")
                if not expanded:
                    return
        for j, item in enumerate(g.items):
            rule(card)
            _, line = h(card, 10, (0, 11, 0, 11))
            self.item_check(line, (i, j))
            title = item.title
            if item.vals:
                kinds = [
                    k
                    for k, v in zip(
                        ("血压", "心率", "体温"),
                        (item.vals[0], item.vals[2], item.temperature),
                    )
                    if v
                ]
                title = "与".join(kinds) or item.title
            heading = label(line, title, 14, ORANGE if item.alert_key else INK, True)
            heading.setFixedWidth(132)
            heading.setToolTip(title)
            if not item.alert_key:
                heading.setText(heading.fontMetrics().elidedText(title, Qt.ElideRight, 130))
            if item.vals:
                high, low, pulse = item.vals
                text = "    ·    ".join(
                    filter(
                        None,
                        (
                            f"{high}/{low} mmHg" if high else "",
                            f"心率 {pulse} 次/分" if pulse else "",
                            f"{item.temperature} ℃" if item.temperature else "",
                        ),
                    )
                )
            else:
                text = "\n".join(filter(None, (item.desc, item.hint)))
            label(line, text, 14, INK, wrap=True, grow=1)
            if item.receipt or item.state == "已提交":
                chip(line, "已提交").setToolTip(item.receipt)
            elif item.alert_key and item.state != "已确认":
                btn(line, "恢复" if item.state == "已忽略" else "忽略",
                    lambda j=j: self.toggle_alert(i, j), "link")
            elif item.photos:
                label(line, f"{len(item.photos)} 张图", 12, MID)
            btn(
                line, "对照原话", lambda n=j: self.open_item(i, n), "link"
            ).setAccessibleName(f"{g.name} {title} 对照原话")

    def toggle_day(self, i):
        self.expanded_days.symmetric_difference_update({i})
        self.render()

    def day_summary(self, card, group):
        normal, flagged = fb.draft_summary(group.review, group.day)
        for name, lines, tone in (("当日工单", normal, "good"), ("异常跟进", flagged, "warn")):
            if not lines:
                continue
            rule(card)
            _, section = h(card, 16, (0, 14, 0, 14))
            badge = chip(section, name, tone)
            section.setAlignment(badge, Qt.AlignTop)
            _, rows = box(section, gap=8, grow=1)
            for line in lines:
                clock, _, text = line.partition("　")
                _, row = h(rows, 12)
                time = label(row, clock, 13, MID, True)
                time.setMinimumWidth(66)
                row.setAlignment(time, Qt.AlignTop)
                label(row, text or line, 14, INK, wrap=True, grow=1)
        if any(a.state in ("已确认", "待确认") for a in group.items):
            label(card, "逐项核对　·　以上为本机草稿，提交预览只汇总已确认项。",
                  12, MID, pad="4px 0px 8px 0px")

    def left(self, body, ids):
        _, bar = h(body, 5, (14, 13, 10, 8))
        label(bar, "本批客户", 16, INK, True)
        chip(bar, str(len(ids)))
        bar.addStretch()
        if len(ids) > 1:
            btn(
                bar,
                "下一群",
                lambda: self.choose_group(
                    ids[(ids.index(self.focused) + 1) % len(ids)]
                ),
                "link",
            )
        _, line = h(body, margin=(11, 0, 11, 10))
        self.searchbox = QLineEdit()
        self.searchbox.setPlaceholderText("搜索群名或客户 ID")
        self.searchbox.setClearButtonEnabled(True)
        self.searchbox.setText(self.query)
        self.searchbox.textEdited.connect(self.search)
        line.addWidget(self.searchbox)
        rule(body)
        area, rows = scroll(body, 8, 6)
        self.areas["clients"] = area
        for i in ids:
            g = self.groups[i]
            tile = Row(rows, lambda n=i: self.choose_group(n), i == self.focused)
            tile.setAccessibleName(g.name)
            tile.setToolTip(g.name)
            content = QVBoxLayout(tile)
            content.setContentsMargins(12, 10, 12, 10)
            content.setSpacing(5)
            short(content, g.name, 15, name=True)
            if g.review:
                orders = sum(a.kind == "工单" for a in g.items)
                readings = sum(a.kind == "测量" for a in g.items)
                detail = f"{orders} 张工单   ·   {readings} 次测量"
            else:
                detail = f"{len(g.rows)} 条消息   ·   {g.photos} 张原图"
            label(content, detail, 13, MID)
            status = self.status(i)
            if g.review and not (g.warning or i in self.issues):
                count = sum(a.state in ("已确认", "已提交") for a in g.items)
                flagged = sum(a.kind == "异常" and a.state == "待确认" for a in g.items)
                total = sum(a.state != "已忽略" for a in g.items)
                status = f"{flagged} 项异常待核对" if flagged else f"已确认 {count} / {total} 项"
            label(content, status, 13, ORANGE if g.warning else TEAL, True)
            tile.setFixedHeight(88)
            if i == self.focused:
                QTimer.singleShot(
                    0, area, lambda w=tile: area.ensureWidgetVisible(w, 0, 5)
                )
        rows.addStretch()

    def original_picture(self, layout, mid):
        g = self.groups[self.focused]
        try:
            path = photo_path(g.path.parent, g.rows[mid - 1]["photo"])
        except (ValueError, OSError):
            return
        if path:
            layout.addWidget(
                evidence_ui.local_picture(self, path, f"聊天图片  ·  消息 {mid:02d}"),
                0,
                Qt.AlignLeft,
            )

    def right(self, body):
        i = self.focused
        g = self.groups[i]
        if g.review:
            return super().right(body)
        _, line = h(body, 8, (15, 16, 15, 15))
        label(line, "识别结果", 16, INK, True)
        line.addStretch()
        chip(line, "待识别" if g.rows else g.state, "warn")
        rule(body)
        self.result_area, panel = scroll(body, 16, 12)
        short(panel, g.name, 16, grow=0, name=True)
        if g.warning:
            label(panel, g.warning, 13, ORANGE, wrap=True)
        if g.rows:
            label(panel, f"{len(g.rows)} 条消息  ·  {g.photos} 张原图", 13, MID)
            _, line = h(panel)
            self.pending_checks[i] = check(
                line,
                "识别 " + g.name,
                i in self.exports,
                lambda: self.toggle_exports([i]),
            )
            label(line, "勾选本群参与识别", 14, INK, True)
            line.addStretch()
            label(
                panel,
                "在下方选择识别方式。识别完成后，工单和测量会直接显示在这里。",
                14,
                MID,
                wrap=True,
            )
            if g.screenshot_only:
                label(
                    panel,
                    self.missing_photo_tip(g.screenshot_only),
                    13,
                    ORANGE,
                    wrap=True,
                )
        elif g.name in self.retryable:
            btn(panel, "单独补导", lambda: self.retry_group.emit(g.name), "soft")
        else:
            label(panel, "没有可供识别的新消息。", 14, MID)
        panel.addStretch()

    def recognize(self):
        if self.worker or not self.exports:
            return
        self.busy_changed.emit(True)
        self.recognition_actions.hide()
        if self.queue_labels:
            self.queue_heading.setText("识别队列")
        self.source = self.source_row = None
        super().recognize()

    def recognized(self):
        self.busy_changed.emit(False)
        super().recognized()

    def accept(self):
        if not self.worker and not self.submitting:
            self.goto(1)

    def reject(self):
        if not self.worker and not self.submitting:
            if self.phase >= 2:
                self.goto(1)
            elif not self.grid:
                self.switch_view(True)

    def footer(self, root):
        if self.phase >= 2:
            return super().footer(root)
        self.recognition_actions, bar = h(
            root, 11, (20, 12, 20, 12), "background:white;border-top:1px solid #DDE7E5;"
        )
        _, notes = box(bar, gap=5, grow=1)
        visible = set(self.visible_ids())
        confirmed = sum(i in visible for i, j in self.items("已确认"))
        total = confirmed + sum(i in visible for i, j in self.items("待确认"))
        show_recognition = self.exports or any(self.pending(i) for i in self.scope)
        summary = f"已确认 {confirmed} / {total} 项" if total else ""
        if show_recognition:
            if total:
                summary += f"   ·   选中 {len(self.exports)} 个群待识别"
            else:
                summary = self.batch_summary()
            self.engine_choice = QComboBox()
            self.engine_choice.setAccessibleName("工单和测量识别方式")
            self.engine_choice.addItems(
                ["华数 DeepSeek V4.1 Flash（付费）", "本地识别（免费）"]
            )
            self.engine_choice.setCurrentIndex(0 if self.cloud else 1)
            self.engine_choice.setMinimumHeight(33)
            self.engine_choice.currentIndexChanged.connect(
                lambda idx: self.set_cloud(idx == 0)
            )
            bar.addWidget(self.engine_choice)
            hidden = len(self.exports - visible)
            action = "付费识别" if self.cloud else "本地识别"
            self.identify = btn(
                bar,
                f"{action}（{len(self.exports)} 群）",
                self.recognize,
                "soft" if confirmed else "primary",
                enabled=bool(self.exports),
            )
            tip = (
                "消息正文、时间、发言人代号及全部原图会发给华数，可能含健康信息，按量计费。"
                if self.cloud
                else "在本机识别，不上传消息或照片。"
            )
            if hidden:
                tip = f"含筛选外 {hidden} 个群。" + tip
            self.identify.setToolTip(self.batch_summary() + "。" + tip)
        else:
            tip = "勾选仅在本机确认。预览时查询 CRM，确认提交后才写入。"
            if any(a.kind == "异常" and a.state == "待确认" for i in visible for a in self.groups[i].items):
                tip = "异常需逐项勾选，全选会跳过。已确认的异常按客户和日期单独汇总。"
            if not total and self.retry_checks:
                summary = f"{len(self.retry_checks)} 个群待补导"
                tip = "请解锁手机并打开微信，点击「批量补导」后将依次自动进群。"
            elif not total and any(i in visible for i, _ in self.items("已提交")):
                summary = "已提交项已保存在本机历史"
                tip = "查看原话请展开明细。若在 CRM 删除过跟进，可点「重新查重」。"
            elif not total:
                summary = "暂无待核对项"
                tip = "请查看各群处理状态。"
        if total:
            self.preview_button = btn(
                bar,
                f"查看提交预览（{confirmed}）",
                self.preview,
                "primary",
                enabled=bool(confirmed),
            )
        if len(visible) != len(self.scope):
            summary = (
                "当前筛选内  " + summary
                if not show_recognition
                else summary + " · 仅预览筛选内确认项"
            )
        self.message = label(notes, summary, 14, INK, True, wrap=True)
        label(
            notes,
            tip,
            12,
            ORANGE if show_recognition and self.cloud else MID,
            wrap=True,
        )
