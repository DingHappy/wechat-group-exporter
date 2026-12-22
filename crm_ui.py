"""Opt-in CRM connection settings and foreground tasks for the desktop app."""
from PySide6.QtCore import QRectF, Qt, QThread
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QLineEdit, QMessageBox, QVBoxLayout

import api_key
import crm
from work_orders.review_widgets import button, label, row


class SourceSwitch(QCheckBox):
    """One keyboard-accessible switch with both destinations visible."""

    def __init__(self):
        super().__init__()
        self.setAccessibleName("使用线上群名")
        self.setToolTip("打开时自动加载 CRM 群名，关闭时恢复手动清单。下次启动会记住此选择。")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setStyleSheet("font-size: 13px; font-weight: 600;")
        self.ensurePolished()
        self.side = max(self.fontMetrics().horizontalAdvance(s) for s in ("手动输入", "线上群名")) + 2
        self.setFixedSize(2 * self.side + 58, 32)

    def hitButton(self, point):
        if not self.rect().contains(point):
            return False
        # Clicking a label selects that mode. Clicking the track toggles it.
        if point.x() < self.side:
            return self.isChecked()
        if point.x() >= self.width() - self.side:
            return not self.isChecked()
        return True

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(.5)
        online = self.isChecked()
        for right, text in ((False, "手动输入"), (True, "线上群名")):
            p.setPen(QColor("#00765E" if online == right else "#607776"))
            x = self.width() - self.side if right else 0
            p.drawText(QRectF(x, 0, self.side, self.height()), Qt.AlignCenter, text)
        x = self.side + 9
        if self.hasFocus():
            p.setPen(QPen(QColor("#55BCA4"), 1.5))
            p.drawRoundedRect(QRectF(x - 3, 2, 46, 28), 14, 14)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#008367" if online else "#9BAFAF"))
        p.drawRoundedRect(QRectF(x, 5, 40, 22), 11, 11)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(x + (21 if online else 3), 8, 16, 16))
        p.end()


class Query(QThread):
    def __init__(self, request):
        super().__init__()
        self.request = request
        self.result = None
        self.error = ""

    def run(self):
        try:
            self.result = self.request()
        except crm.CrmError as exc:
            self.error = str(exc)
        except Exception:
            self.error = "CRM 操作未确认，请先刷新核对。"
        finally:
            self.request = None


class Busy(QDialog):
    def reject(self):
        if not self.worker.isRunning():
            super().reject()


def query(parent, message, request):
    dialog = Busy(parent)
    dialog.setWindowTitle("CRM")
    dialog.setMinimumWidth(320)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(24, 24, 24, 24)
    layout.addWidget(label(message, "key"))
    dialog.worker = worker = Query(request)
    worker.finished.connect(dialog.accept)
    worker.start()
    dialog.exec()
    worker.wait()
    dialog.deleteLater()
    if worker.error:
        raise crm.CrmError(worker.error)
    return worker.result


class CrmSettings(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedWidth(490)
        self.setWindowTitle("CRM 密钥设置")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(12)
        layout.addWidget(label("线上群名", "section"))
        layout.addWidget(label(f"https://{crm.HOST}{crm.PATH}", "small"))
        layout.addWidget(label("群名查询可用只读令牌。提交需查询客户和负责人并读写跟进。保存血压、体温还需血压表查询和新增权限。密钥与华数分开，以明文保存在本机，仅当前用户可读写。", "tip", True))
        self.status = label("", "key", True)
        layout.addWidget(self.status)
        self.kind = QComboBox()
        self.kind.setAccessibleName("CRM 认证方式")
        self.kind.addItem("Bearer 令牌", "bearer")
        self.kind.addItem("Hasura 管理密钥（高权限）", "hasura")
        layout.addWidget(self.kind)
        self.secret = QLineEdit()
        self.secret.setEchoMode(QLineEdit.Password)
        self.secret.setMaxLength(8193)
        self.secret.setPlaceholderText("输入独立的 CRM 密钥或令牌")
        self.secret.setAccessibleName("CRM 密钥")
        layout.addWidget(self.secret)
        self.note = label("", "small", True)
        layout.addWidget(self.note)
        actions = row(layout)
        self.remove = button("清除", self.clear)
        self.test = button("测试连接", self.check, "soft")
        self.save = button("保存", self.store, "primary")
        for control in (self.remove, self.test, button("取消", self.reject), self.save):
            control.setAutoDefault(False)
            actions.addWidget(control)
        actions.insertStretch(2)
        self.secret.textChanged.connect(self.actions)
        self.kind.currentIndexChanged.connect(self.actions)
        self.refresh()

    def refresh(self):
        self.saved = None
        try:
            if api_key.has_saved_key(crm=True):
                self.saved = crm.configured()[0]
                self.kind.setCurrentIndex(self.kind.findData(self.saved))
            self.status.setText("CRM 密钥已保存" if self.saved else "尚未配置 CRM 密钥")
        except (RuntimeError, OSError):
            self.status.setText("无法读取本机 CRM 密钥")
        self.actions()

    def actions(self):
        typed = bool(self.secret.text().strip())
        self.save.setEnabled(typed)
        self.test.setEnabled(typed or self.saved == self.kind.currentData())
        self.remove.setEnabled(bool(self.saved))
        self.note.setText("管理密钥权限较高，请优先使用只读令牌。" if self.kind.currentData() == "hasura"
                          else "输入令牌本身，无需填写 Bearer 前缀。")

    def store(self):
        try:
            crm.save(self.kind.currentData(), self.secret.text())
        except crm.CrmError as exc:
            self.note.setText(str(exc))
        except (RuntimeError, OSError):
            self.note.setText("保存失败，请检查本机密钥文件权限。")
        else:
            self.secret.clear()
            self.accept()

    def check(self):
        try:
            key = self.secret.text().strip()
            auth = crm.credential(self.kind.currentData(), key) if key else crm.configured()
            query(self, "正在检查群名读取权限…", lambda: crm.check(auth))
        except crm.CrmError as exc:
            self.note.setText(str(exc))
        else:
            self.note.setText("连接成功，可以读取线上群名。")

    def clear(self):
        if QMessageBox.question(self, "清除 CRM 密钥", "从本机清除独立的 CRM 密钥？",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            api_key.clear_key(crm=True)
        except (RuntimeError, OSError):
            self.note.setText("清除失败，请检查本机密钥文件权限。")
            return
        self.secret.clear()
        self.accept()
