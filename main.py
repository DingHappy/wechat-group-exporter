"""Windows launcher for the group export assistant."""

import sys
from pathlib import Path

from design import STYLES, symbol
from PySide6.QtCore import QLockFile, QStandardPaths, Qt
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QMessageBox
from ui import Window


def offline_test(app):
    """Check the frozen GUI, OCR and export libraries without a device."""
    import threading
    import zipfile
    from tempfile import TemporaryDirectory

    from capture import add_page
    from local_ocr import WindowsOCR
    from phone import Phone, _query
    from PIL import Image, ImageDraw, ImageFont
    from report import write_report

    group = "导出测试群"
    with TemporaryDirectory() as scratch:
        tmp = Path(scratch)
        window = Window(tmp / "test.json")
        window.setAttribute(Qt.WA_DontShowOnScreen)
        window.show()
        window.editor.setPlainText(group + "\n第二测试群")
        window.add.click()
        app.processEvents()
        assert len(window.selected()) == 2
        window.close()
        assert _query(group) == "daochuceshiqun"
        picture = Image.new("RGB", (1156, 2510), "#ededed")
        brush = ImageDraw.Draw(picture)
        font = ImageFont.truetype("msyh.ttc", 48)
        brush.text((315, 170), group + "(16)", fill="black", font=font)
        brush.rectangle((34, 460, 149, 575), fill="#223344")
        brush.text((190, 460), "测试", font=ImageFont.truetype("msyh.ttc", 34), fill="#868686")
        brush.rounded_rectangle((181, 516, 700, 633), 10, fill="white")
        brush.text((221, 542), "消息导出测试", font=font, fill="#161616")
        with WindowsOCR() as reader:
            phone = Phone("", reader.lines, threading.Event())
            assert phone.verify_title(picture, group)
        pages = []
        add_page(picture, 0, tmp, pages)
        result = write_report(tmp / "output", group, pages, "测试完成", lambda _: None)
        assert result["rows"] == 1
        assert "导出测试" in Path(result["md"]).read_text(encoding="utf-8-sig").split("**")[-1]
        with zipfile.ZipFile(result["xlsx"]) as book:
            assert book.testzip() is None
    return 0


def application():
    app = QApplication(sys.argv)
    app.setApplicationName("WeChatGroupExport")
    app.setApplicationDisplayName("微信群聊导出助手")
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    palette = app.style().standardPalette()
    palette.setColor(QPalette.Highlight, QColor("#008367"))
    palette.setColor(QPalette.HighlightedText, QColor("white"))
    palette.setColor(QPalette.PlaceholderText, QColor("#829996"))
    app.setPalette(palette)
    app.setStyleSheet(STYLES)
    app.setWindowIcon(symbol("logo"))
    return app


def main():
    app = application()
    if not Path(__file__).resolve().with_name("rec.onnx").is_file():
        raise FileNotFoundError("缺少中文识别模型，请在项目目录运行 python prepare_model.py 。")
    if sys.argv[1:] == ["--self-test"]:
        return offline_test(app)
    settings_dir = Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))
    settings_dir.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(settings_dir / "instance.lock"))
    if not lock.tryLock(0):
        QMessageBox.information(None, "微信群聊导出助手", "程序已在运行，请切换到已打开的窗口。")
        return 0
    settings = settings_dir / "groups.json"
    # Optional, local first-use list distributed separately from the binary.
    if not settings.exists():
        launch_dir = (
            Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
        )
        initial = launch_dir / "初始群聊.json"
        if initial.is_file():
            settings.write_bytes(initial.read_bytes())
    window = Window(settings)
    area = window.screen().availableGeometry()
    window.resize(min(window.width(), area.width() - 20), min(window.height(), area.height() - 50))
    window.show()
    return app.exec()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        if sys.argv[1:] == ["--self-test"]:
            import traceback

            if sys.stderr:
                traceback.print_exc()
            else:
                Path.cwd().joinpath("self-test-error.txt").write_text(
                    traceback.format_exc(), encoding="utf-8"
                )
            sys.exit(1)
        import ctypes

        ctypes.windll.user32.MessageBoxW(0, str(exc), "群聊导出助手启动失败", 16)
        sys.exit(1)
