"""Qt visual theme and original, scale-independent toolbar symbols."""

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF

STYLES = """
QWidget { color: #1B3032; font-size: 14px; }
QWidget#window { background: #F3F6F7; }
QMessageBox { background-color: #F3F6F7; color: #1B3032; }
QMessageBox QLabel { color: #1B3032; background: transparent; }
QMessageBox QLabel#qt_msgbox_label { color: #123432; font-size: 16px; font-weight: 600; }
QMessageBox QLabel#qt_msgbox_informativelabel { color: #274644; font-size: 14px; }
QMessageBox#exportNotice QLabel#qt_msgbox_informativelabel { min-width: 356px; padding: 4px 0 8px; }
QMessageBox QTextEdit { color: #1B3032; background-color: white;
  border: 1px solid #CFDCDC; selection-background-color: #087E69; selection-color: white; }
QMessageBox QPushButton:default { background: #008367; border-color: #008367; color: white; }
QMessageBox QPushButton:default:hover { background: #006F56; }
QFrame#panel { background: white; border: 1px solid #DFE7E7; border-radius: 14px; }
QLabel { background: transparent; }
QLabel#headline { font-size: 24px; font-weight: 700; color: #112F30; }
QLabel#section { font-size: 17px; font-weight: 700; }
QLabel#small { color: #637979; font-size: 13px; }
QLabel#key { color: #425757; font-size: 13px; font-weight: 600; }
QLabel#counter { background: #E3F5EF; color: #09765D; padding: 4px 9px; font-size: 12px; border-radius: 10px; }
QLabel#tip { color: #436866; font-size: 13px; background: #EFF7F5; padding: 11px; border-radius: 8px; }
QLabel#status { font-weight: 600; }
QLabel#good { color: #08745D; font-size: 13px; }
QLabel#bad { color: #AD4A24; font-size: 13px; }
QFrame#line { background: #E8EEEE; border: none; }
QPushButton { padding: 7px 13px; background: white; color: #244545;
  border: 1px solid #CFDCDC; border-radius: 8px; font-size: 13px; font-weight: 600; min-height: 17px; }
QPushButton:hover { background: #F3FBF8; border-color: #55A995; color: #086D55; }
QPushButton:pressed { background: #D9F1E9; }
QPushButton:disabled { color: #99ABAB; background: #EDF2F2; border-color: #E4EAEA; }
QPushButton#link { color: #087C63; padding: 3px 6px; border: 0; border-radius: 5px; background: transparent; }
QPushButton#link:hover { background: #E6F5F1; }
QPushButton#link:disabled { color: #98AEAA; }
QPushButton#soft { color: #08795F; border: 1px solid #C4E8DE; background: #E6F6F1; }
QPushButton#soft:hover { background: #D9F2E9; }
QPushButton#primary { background: #008367; border: none; padding: 12px 24px; color: white;
  font-size: 15px; border-radius: 10px; font-weight: 600; min-width: 116px; }
QPushButton#primary:hover { background: #006F56; }
QPushButton#primary:pressed { background: #005943; }
QPushButton#primary:disabled { background: #C6DCD5; color: #FFF; }
QPushButton#stop { padding: 11px 18px; font-size: 14px; border: 1px solid #D3DEDF; }
QPushButton#stop:enabled { color: #AF3C2E; border-color: #E7BEB4; }
QPushButton#remove { border: none; padding: 3px; background: transparent; }
QPushButton#remove:hover { background: #FFECE9; }
QPlainTextEdit, QLineEdit, QSpinBox {
  background: #FAFCFC; border: 1px solid #CFDCDC; border-radius: 8px; padding: 8px;
  selection-background-color: #087E69; color: #183533; }
QLineEdit { font-size: 13px; }
QComboBox#recognition { color: #08795F; background-color: #E6F6F1; font-size: 13px;
  padding-left: 6px; font-weight: 600; }
QComboBox#recognition:disabled { color: #68807E; background-color: #EDF2F2; }
QPlainTextEdit:focus, QSpinBox:focus { border: 1px solid #009577; background: #FFFFFF; }
QPlainTextEdit:disabled, QLineEdit:disabled, QSpinBox:disabled { color: #99AAAA; }
QScrollArea, QWidget#list { background: transparent; border: none; }
QFrame#entry { background: #F5F9F8; border: 1px solid #EAF1EF; border-radius: 8px; }
QFrame#entry[chosen="true"] { background: #F0F8F5; border-color: #D4EDE6; }
QCheckBox,QRadioButton { spacing: 8px; background: transparent; }
QCheckBox:disabled,QRadioButton:disabled{color: #68807E;}
QCheckBox::indicator, QRadioButton::indicator { width: 16px; height: 16px; }
QCheckBox::indicator:unchecked, QRadioButton::indicator:unchecked {
  border: 1px solid #93AAA6; background-color: white; border-radius: 4px;
}
QRadioButton::indicator:unchecked {border-radius: 9px;}
QCheckBox::indicator:checked {image: url("ASSET_DIR/checked.png");width:18px; height:18px;}
QRadioButton::indicator:checked {image: url("ASSET_DIR/radio.png");width:18px; height:18px;}
QCheckBox::indicator:unchecked:hover, QRadioButton::indicator:unchecked:hover {border-color:#008367;}
QScrollBar:vertical { background: transparent; width: 8px; }
QScrollBar::handle:vertical { background: #CCDAD8; border-radius: 4px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height: 0px;}
QProgressBar { background: #DFEAE7; border: none; border-radius: 3px; }
QProgressBar::chunk { background: #089D79; border-radius: 3px; }
QToolTip { background-color: #173B38; color: white; padding: 5px; border: none; }
""".replace("ASSET_DIR", Path(__file__).resolve().parent.as_posix())


def symbol(name, ink="#365F5B"):
    pix = QPixmap(96, 96)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(4, 4)
    p.setPen(QPen(QColor(ink), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))

    def line(points):
        p.drawPolyline(QPolygonF([QPointF(*point) for point in points]))

    if name == "logo":
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#008367"))
        p.drawRoundedRect(QRectF(0, 0, 24, 24), 6.3, 6.3)
        p.setBrush(QColor("#FFFFFF"))
        p.drawRoundedRect(QRectF(4, 5, 16, 12.5), 3.7, 3.7)
        p.drawPolygon(QPolygonF([QPointF(7, 16), QPointF(7, 20.5), QPointF(12, 16)]))
        p.setPen(QPen(QColor("#008367"), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        line([(12, 8), (12, 14.2)])
        line([(9, 11.5), (12, 14.5), (15, 11.5)])
    elif name == "delete":
        line([(6, 6), (18, 18)])
        line([(18, 6), (6, 18)])
    elif name == "add":
        line([(5, 12), (19, 12)])
        line([(12, 5), (12, 19)])
    elif name == "device":
        p.drawRoundedRect(QRectF(6, 2.5, 12, 19), 2.5, 2.5)
        line([(11, 18.2), (13, 18.2)])
    elif name == "folder":
        line([(3, 18), (3, 5), (9, 5), (11, 8), (20, 8), (20, 10)])
        line([(3, 19), (6, 11), (22, 11), (19, 19), (3, 19)])
    elif name == "save":
        line([(12, 3), (12, 15)])
        line([(7.5, 10.5), (12, 15), (16.5, 10.5)])
        line([(4, 15), (4, 20), (20, 20), (20, 15)])
    p.end()
    return QIcon(pix)
