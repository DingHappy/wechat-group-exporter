"""Native photo and measurement review for a single local batch."""
import hashlib
import io
import re
from functools import partial

from PIL import Image, ImageOps
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QImage, QImageReader, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout,
                               QLineEdit, QVBoxLayout)

from work_orders import alerts
from work_orders.photo_review import image_bytes
from work_orders.review_store import CONFIRMED
from work_orders.review_widgets import HistoryBox, ScrollList, button, divider, frame, label, row
from work_orders.vitals import validate_reading


def reminder_settings(parent):
    dialog = QDialog(parent)
    dialog.setWindowTitle("血压与体温提醒")
    dialog.setMinimumWidth(375)
    dialog.setStyleSheet("QDialog {background:#F3F7F7} QDoubleSpinBox {background:white;"
                          "color:#173B3B;padding:7px;border:1px solid #BBD4D0;border-radius:6px}")
    box = QVBoxLayout(dialog)
    box.setContentsMargins(18, 18, 18, 16)
    box.setSpacing(12)
    box.addWidget(label("血压提醒", "section"))
    box.addWidget(label(alerts.PRESSURE_RULE, "body"))
    box.addWidget(label("任一项达到就提醒，两项同时达到只提醒一次。", "small", True))
    divider(box)
    box.addWidget(label("体温达到以下数值时，提示核对", "section"))
    value = QDoubleSpinBox()
    value.setAccessibleName("体温提醒值")
    value.setRange(30, 45)
    value.setDecimals(1)
    value.setSuffix(" ℃")
    value.setSingleStep(0.1)
    value.setValue(alerts.temperature_limit())
    box.addWidget(value)
    box.addWidget(label("体温设置应用于本机所有群。群里明确提到的发热或升温仍会列出。"
                        "提醒供人工核对，不能用来诊断。", "tip", True))
    issue = label("", "bad", True)
    issue.hide()
    box.addWidget(issue)

    def save():
        try:
            alerts.set_limit(value.value())
        except (ValueError, OSError):
            issue.setText("未能保存设置，请检查本机配置目录。")
            issue.show()
            return
        dialog.accept()

    line = row(box)
    line.addWidget(button("恢复默认值", lambda: value.setValue(alerts.DEFAULT_LIMIT), "link"))
    line.addStretch()
    line.addWidget(button("取消", dialog.reject))
    line.addWidget(button("保存到本机", save, "action"))
    return dialog.exec() == QDialog.Accepted


def _image(path, width, height):
    if path:
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        size = reader.size()
        if size.isValid() and 0 < size.width() * size.height() <= 40_000_000:
            size.scale(width, height, Qt.KeepAspectRatio)
            reader.setScaledSize(size)
            return QPixmap.fromImage(reader.read())
    return QPixmap()


def picture_button(panel, source, *, large=False):
    message = panel.review.data["messages"][source-1]
    path = panel.review.picture(source)
    title = message["photo_kind"] + f"  ·  消息 {source:02d}"
    return local_picture(panel, path, title, large=large)


def local_picture(panel, path, title, *, large=False):
    preview = _image(path, 156 if large else 100, 118 if large else 74)

    def view():
        dialog = QDialog(panel)
        dialog.setWindowTitle(title)
        layout = QVBoxLayout(dialog)
        area = panel.screen().availableGeometry()
        photo = label("")
        photo.setPixmap(_image(path, min(1050, area.width()-120), min(810, area.height()-160)))
        layout.addWidget(photo)
        layout.addWidget(button("关闭", dialog.accept, "action"), 0, Qt.AlignRight)
        dialog.exec()

    control = button(title if not preview.isNull() else "图片不可用", view, "ref")
    control.setEnabled(not preview.isNull())
    control.setIcon(QIcon(preview))
    control.setIconSize(preview.size())
    control.setToolTip("查看本机保存的照片")
    return control


def approve_photos(panel, rows, folder):
    """Bind each selection to the same file contents used for its thumbnail."""
    dialog = QDialog(panel)
    dialog.setWindowTitle("付费识别 · 核对上传内容")
    count = sum(bool(msg.get("photo")) for msg in rows)
    dialog.resize(560, min(260 + count * 102, 640, panel.screen().availableGeometry().height() - 70))
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(22, 18, 22, 18)
    layout.setSpacing(12)
    layout.addWidget(label("华数 DeepSeek V4.1 Flash", "title"))
    layout.addWidget(label(
        f"将向 token.wasu.cn 发送 {len(rows)} 条消息的正文、时间和发言人代号，以及勾选的照片。"
        "文字和照片分开请求，按用量计费。照片可能含健康信息，请确认有权上传。", "lead", True))
    scroll = ScrollList(8)
    layout.addWidget(scroll, 1)
    options = {}
    for msg in rows:
        if not msg.get("photo"):
            continue
        mid = msg["id"]
        try:
            data = image_bytes(folder, msg["photo"])
            with Image.open(io.BytesIO(data)) as src:
                src.thumbnail((108, 84))
                small = ImageOps.exif_transpose(src).convert("RGB")
            preview = QImage(small.tobytes(), small.width, small.height, small.width * 3,
                             QImage.Format_RGB888).copy()
            if preview.isNull():
                raise ValueError
        except (OSError, ValueError, Image.DecompressionBombError, SyntaxError, EOFError):
            scroll.box.addWidget(label(f"消息 {mid:02d}   照片无法读取，不会上传", "muted"))
            continue
        line = row(scroll.box, 12)
        check = QCheckBox()
        check.setAccessibleName(f"将消息 {mid:02d} 的照片发送给华数")
        check.setChecked(True)
        options[mid] = (check, hashlib.sha256(data).hexdigest())
        line.addWidget(check)
        thumbnail = label("")
        thumbnail.setFixedSize(112, 88)
        thumbnail.setAlignment(Qt.AlignCenter)
        thumbnail.setPixmap(QPixmap.fromImage(preview))
        line.addWidget(thumbnail)
        line.addWidget(label(f"消息 {mid:02d}   {msg['time']}\n{msg['sender']}", "body", True), 1)
    layout.addWidget(label("取消勾选的照片只在本机识别。结果先保存为待核实草稿。", "tip", True))
    foot = row(layout)
    foot.addStretch()
    foot.addWidget(button("取消", dialog.reject))
    confirm = button("", dialog.accept, "action")
    foot.addWidget(confirm)

    def update_count():
        count = sum(check.isChecked() for check, _ in options.values())
        confirm.setText(f"识别文字和 {count} 张照片" if count else "仅上传文字")

    for check, _ in options.values():
        check.toggled.connect(update_count)
    update_count()
    try:
        if dialog.exec() != QDialog.Accepted:
            return None
        return {mid: digest for mid, (check, digest) in options.items() if check.isChecked()}
    finally:
        dialog.deleteLater()


def select_photo_ids(panel, number):
    dialog = QDialog(panel)
    dialog.setWindowTitle(f"工单 {number:02d} · 关联图片")
    dialog.resize(485, 465)
    layout = QVBoxLayout(dialog)
    layout.addWidget(label("勾选与这项服务相关的照片。取消关联不会删除原图。", "lead", True))
    scroll = ScrollList(10)
    layout.addWidget(scroll)
    selected = panel.review.order(number).get("photo_ids", [])
    options = {}
    for msg in panel.review.data["messages"]:
        if not msg.get("photo_sha256"):
            continue
        key = msg["id"]
        line = row(scroll.box)
        check = QCheckBox()
        check.setAccessibleName(f"关联消息 {key} 的图片")
        check.setChecked(key in selected)
        options[key] = check
        line.addWidget(check)
        line.addWidget(picture_button(panel, key))
        line.addWidget(label(msg["sender"] + "\n" + msg["time"], "meta", True), 1)
    foot = row(layout)
    foot.addStretch()
    foot.addWidget(button("取消", dialog.reject))
    foot.addWidget(button("保存关联", dialog.accept, "action"))
    try:
        if dialog.exec() == QDialog.Accepted:
            return [key for key, c in options.items() if c.isChecked()]
        return None
    finally:
        dialog.deleteLater()


def choose_photos(panel, number):
    ids = select_photo_ids(panel, number)
    if ids is not None:
        if panel.apply_change(panel.review.attach, number, ids):
            panel.render_chat()
            panel.render_orders(True)
            panel.select_order(number)
            panel.info.setText(f"工单 {number:02d} 已关联 {len(ids)} 张本地图片。")


def measurement_form(panel, index=None, source=None):
    current = panel.review.data["vital_signs"][index] if index is not None else {}
    dialog = QDialog(panel)
    dialog.setObjectName("measurement")
    dialog.setAttribute(Qt.WA_StyledBackground)
    dialog.setMinimumWidth(480)
    dialog.setWindowTitle("核对测量值" if current else "补录测量值")
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(20, 18, 20, 18)
    layout.setSpacing(12)
    form = QFormLayout()
    form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
    form.setHorizontalSpacing(15)
    form.setVerticalSpacing(10)
    choice = HistoryBox()
    choice.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    for msg in panel.review.data["messages"]:
        snippet = msg.get("photo_kind") or msg["text"].replace("\n", " ")
        if len(snippet) > 16:
            snippet = snippet[:15] + "…"
        choice.addItem(f"{msg['id']:02d}  {msg['time']}  {snippet}", msg["id"])
    choice.setCurrentIndex(current.get("source_id", source or 1) - 1)
    choice.setEnabled(not current)
    choice.setAccessibleName("来源消息")
    form.addRow(label("来源消息", "fieldName"), choice)
    picture = label("")
    picture.setAlignment(Qt.AlignCenter)
    layout.addWidget(picture)

    def preview():
        pix = _image(panel.review.picture(choice.currentData()), 400, 210)
        picture.setVisible(not pix.isNull())
        picture.setPixmap(pix)

    choice.currentIndexChanged.connect(preview)
    preview()
    controls = {}
    for key, name, hint in (
        ("systolic_mmhg", "高压  mmHg", "和低压一起填写"),
        ("diastolic_mmhg", "低压  mmHg", "和高压一起填写"),
        ("heart_rate_bpm", "心率  次/分", "心率或仪器脉搏，填正整数"),
        ("temperature_c", "体温  ℃", "最多一位小数"),
        ("measured_at", "实测时间", "选填，如 2026-01-01 08:30+08:00"),
        ("lead_id", "潜客 ID", "未匹配时留空"),
    ):
        field = QLineEdit()
        field.setAccessibleName(name)
        field.setMaxLength(40)
        field.setPlaceholderText(hint)
        if current.get(key) is not None:
            field.setText(str(current[key]))
        controls[key] = field
        form.addRow(label(name, "fieldName"), field)
    layout.addLayout(form)
    notice = label("一次测量保存一条。请根据原图核实，未测的项目留空。", "tip", True)
    layout.addWidget(notice)

    def save():
        values = {}
        for key, field in controls.items():
            raw = field.text().strip()
            if not raw:
                values[key] = None
            elif key == "measured_at":
                values[key] = raw
            elif key == "temperature_c" and re.fullmatch(r"\d{1,3}(?:\.\d)?", raw):
                values[key] = float(raw)
            elif key != "temperature_c" and raw.isdecimal():
                values[key] = int(raw)
            else:
                notice.setText(f"请核对「{field.accessibleName()}」的数字格式。")
                return
        try:
            validate_reading(values)
            panel.review.save_vital(index, choice.currentData(), values)
        except ValueError as exc:
            notice.setText(str(exc))
            return
        except OSError:
            notice.setText("本机写入失败，请核对文件权限。")
            return
        dialog.accept()

    foot = row(layout)
    foot.addStretch()
    foot.addWidget(button("取消", dialog.reject))
    foot.addWidget(button("保存到本机", save, "action"))
    if dialog.exec() == QDialog.Accepted:
        panel.show_vitals()
        panel.info.setText("测量记录已保存在本机，未写入数据库。")


def vital_card(panel, index, item):
    source = item["source_id"]
    msg = panel.review.data["messages"][source-1]
    card, box = frame("order", (15, 13, 15, 11), 10)
    top = row(box)
    top.addWidget(label(f"{index+1:02d}", "number"))
    text_id = item.get("text_source_id")
    top.addWidget(label("图文合并" if text_id else item["origin"] + "记录", "name"))
    top.addStretch()
    done = item["preview_status"] == CONFIRMED
    top.addWidget(label(item["preview_status"], "verified" if done else "pending"))
    if item["systolic_mmhg"] is not None:
        box.addWidget(label(f"血压   {item['systolic_mmhg']} / {item['diastolic_mmhg']} mmHg", "section"))
    if item.get("heart_rate_bpm") is not None:
        title = "心率（脉搏）" if msg.get("photo_kind") == "血压计" else "心率"
        box.addWidget(label(f"{title}   {item['heart_rate_bpm']} 次/分", "section"))
    if item["temperature_c"] is not None:
        box.addWidget(label(f"体温   {item['temperature_c']:.1f} ℃", "section"))
    if msg.get("photo"):
        box.addWidget(picture_button(panel, source, large=True), 0, Qt.AlignLeft)
    box.addWidget(label(f"消息 {source:02d}   ·   {msg['sender']}   {msg['time']}", "muted", True))
    if text_id:
        text = panel.review.data["messages"][text_id - 1]
        box.addWidget(label(f"文字 {text_id:02d}   ·   {text['sender']}   {text['time']}", "muted", True))
    box.addWidget(label(f"实测时间   {item.get('measured_at') or '未提供'}      "
                        f"潜客 ID   {item.get('lead_id') or '未匹配'}", "meta", True))
    divider(box)
    actions = row(box, 5)
    actions.addWidget(button("定位图片" if text_id else "定位原话",
                             partial(panel.locate_vital, source), "locate"))
    if text_id:
        actions.addWidget(button("定位文字", partial(panel.locate_vital, text_id), "locate"))
    actions.addStretch()
    actions.addWidget(button("删除", partial(panel.change_vital, index, True), "deleteOrder"))
    actions.addWidget(button("编辑", partial(measurement_form, panel, index), "editOrder"))
    actions.addWidget(button("撤销确认" if done else "确认", partial(panel.change_vital, index, False),
                             "revert" if done else "confirm"))
    return card
