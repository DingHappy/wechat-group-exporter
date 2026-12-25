"""Desktop launcher for the group export assistant."""

import os
import sys
from pathlib import Path

from design import STYLES, symbol
from PySide6.QtCore import QLockFile, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QMessageBox
from ui import Window


def offline_test(app):
    """Check the frozen GUI, OCR and export libraries without a device."""
    import threading
    import zipfile
    from tempfile import TemporaryDirectory

    from capture import add_page
    from local_ocr import LocalOCR, TEST_FONT
    from phone import Phone
    from PIL import Image, ImageDraw, ImageFont
    from report import write_report

    group = "导出测试群"
    with TemporaryDirectory() as scratch:
        tmp = Path(scratch)
        window = Window(tmp / "test.json")
        assert window.download_photos.isChecked()
        window.setAttribute(Qt.WA_DontShowOnScreen)
        window.show()
        window.editor.setPlainText(group + "\n第二测试群")
        window.add.click()
        app.processEvents()
        assert len(window.selected()) == 2
        window.today.click()
        assert window.today.text() == "当日" and not window.limit.isEnabled()
        window.close()
        picture = Image.new("RGB", (1156, 2510), "#ededed")
        if sys.platform == "win32" and getattr(sys, "frozen", False):
            # Use synthetic text so the build machine need not have Chinese fonts.
            from batch import adb_location
            from portable_ocr import PortableOCR
            from windows_runtime import ADB_VERSION, ROOT, helper_apk
            import subprocess

            assert LocalOCR is PortableOCR
            assert window.install_helper.isEnabled()
            with zipfile.ZipFile(helper_apk()) as apk:
                assert {'AndroidManifest.xml', 'classes.dex'} <= set(apk.namelist())
            with Image.open(ROOT / "portable_sample.png") as labels:
                picture.paste(labels, (0, 140))
            version = subprocess.check_output(
                [adb_location(), "version"], timeout=10, creationflags=subprocess.CREATE_NO_WINDOW
            )
            assert ADB_VERSION.encode() in version, version
        else:
            brush = ImageDraw.Draw(picture)
            font = ImageFont.truetype(TEST_FONT, 48)
            brush.text((315, 170), group + "(16)", fill="black", font=font)
            brush.rectangle((34, 460, 149, 575), fill="#223344")
            brush.text((190, 460), "测试", font=ImageFont.truetype(TEST_FONT, 34), fill="#868686")
            brush.rounded_rectangle((181, 516, 700, 633), 10, fill="white")
            brush.text((221, 542), "消息导出测试", font=font, fill="#161616")
        with LocalOCR() as reader:
            phone = Phone("", reader.lines, threading.Event())
            assert phone.verify_title(picture, group)
            if sys.platform == "win32" and getattr(sys, "frozen", False):
                from chat_photos import _save_point

                menu = Image.new("RGB", picture.size, "#f7f7f7")
                with Image.open(ROOT / "photo_menu_labels.png") as labels:
                    menu.paste(labels, (0, 1940))
                assert _save_point(reader.lines(menu))
        pages = []
        add_page(picture, 0, tmp, pages)
        result = write_report(tmp / "output", group, pages, "测试完成", lambda _: None)
        assert result["rows"] == 1
        assert "导出测试" in Path(result["md"]).read_text(encoding="utf-8-sig").split("**")[-1]
        with zipfile.ZipFile(result["xlsx"]) as book:
            assert book.testzip() is None
    return 0


def key_settings_test(app):
    """Exercise the actual bundled UI and private file without network or user data."""
    import secrets
    from tempfile import TemporaryDirectory

    import api_key
    from ui import KeyDialog

    previous = api_key.KEY_FILE
    try:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            api_key.KEY_FILE = root / "credentials" / "sample.key"
            settings = root / "groups.json"
            host = Window(settings)
            host.setAttribute(Qt.WA_DontShowOnScreen)
            host.show()
            app.processEvents()
            assert host.key_settings.isVisible()
            for _ in range(2):
                value = secrets.token_hex(24)
                dlg = KeyDialog(host)
                assert not dlg.secret.text()
                dlg.secret.setText(value)
                dlg.save.click()
                assert dlg.result() == dlg.DialogCode.Accepted, dlg.note.text()
                assert not dlg.secret.text()
                assert api_key.configured_key() == value
                assert value not in settings.read_text(encoding="utf-8")
            again = KeyDialog(host)
            assert again.saved and again.check.isEnabled() and not again.secret.text()
            again.reject()
            api_key.clear_key()
            assert not api_key.has_saved_key()
            host.close()
    finally:
        api_key.KEY_FILE = previous
    return 0


def application():
    app = QApplication(sys.argv)
    app.setApplicationName("WeChatGroupExport")
    app.setApplicationDisplayName("微信群聊导出助手")
    app.setStyle("Fusion")
    if sys.platform == "win32":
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
    if sys.argv[1:] == ["--test-key-settings"]:
        return key_settings_test(app)
    if sys.argv[1:] == ["--test-order-preview"]:
        from ui import OrderDialog
        from work_orders import intake
        from tempfile import TemporaryDirectory
        from openpyxl import Workbook
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            book = Workbook()
            book.active["A1"] = "示例群 · 聊天记录"
            book.active["E3"] = "消息内容"
            book.active["A4"] = 1
            book.active["C4"] = "测试昵称"
            book.active["E4"] = "需要上门服务"
            book.save(path / "聊天记录.xlsx")
            book.close()
            dialog = OrderDialog(None, path, path)
            assert dialog.group.text() == "示例群" and dialog.generate.isEnabled()
            dialog.unsaved = intake.prepare(dialog.group.text(), dialog.imported, {
                "summary": "需要上门服务",
                "orders": [dict(title="上门", category="服务", service_type="上门服务",
                                description="需要上门服务", source_ids=[1], requester_message_id=1)],
            }, {})
            dialog.save_result()
            assert dialog.cards[1].requester.text() == "测试昵称"
            assert dialog.output and not (dialog.output / "工单预览.html").exists()
            dialog.cards[1].edit.click()
            dialog.form.controls["title"].setText("确认上门时间")
            dialog.form.controls["requester_name"].setText("核对后昵称")
            dialog.form.save.click()
            dialog.cards[1].confirm.click()
            from work_orders.followup_ui import FollowupDialog
            from work_orders.followup import Day, Record
            assert not dialog.followup.isHidden() and dialog.followup.isEnabled()
            preview = FollowupDialog(dialog)
            demo = Record(1, 2, "示例", 1, "原备注", (), "request")
            preview.display_day(Day("示例群", "2025-01-01", 1, 2, "示例", (demo,)))
            assert preview.commit.isEnabled() and preview.original.toPlainText() == "原备注"
            assert len(preview.cards) == 1 and "确认上门时间" in preview.cards[0].entry.note
            assert preview.cards[0].selection().target is None
            preview.cards[0].target.setCurrentIndex(1)
            assert preview.cards[0].selection().target == demo
            assert preview.commit.text() == "确认提交 1 条"
            preview.reject()
            from work_orders import health_sync, vitals
            value = dict(vitals.reading(110, 70, heart_rate=75),
                         measured_at="2025-01-01T01:30:00Z")
            dialog.review.save_vital(None, 1, value)
            dialog.review.confirm_vital(0)
            at = "2025-01-01T09:30:00.000+08:00"
            preview = FollowupDialog(dialog)
            preview.display_day(Day("示例群", "2025-01-01", 1, 2, "示例", (), (at,)))
            assert preview.commit.isEnabled() and len(preview.cards) == 2
            measurement = preview.cards[1].entry
            assert measurement.vital == health_sync.Reading(at, 110, 70, None, 75)
            assert "心率 75" in measurement.note
            assert measurement.vital.payload(1, 2)["heart_rate_bpm"] == 75
            assert "新增血压表记录 1 条" in preview.status.text()
            assert "新建跟进 1 条" in preview.status.text()
            assert "心率 75" in preview.cards[0].body.text()
            preview.cards[1].target.setCurrentIndex(1)
            assert "新建跟进 2 条" in preview.status.text()
            assert "心率 75" not in preview.cards[0].body.text()
            preview.reject()
            dialog.reject()
            again = OrderDialog(None, path)
            assert again.review.order(1)["title"] == "确认上门时间"
            assert again.review.order(1)["requester_name"] == "核对后昵称"
            assert again.review.data["messages"][0]["sender"] == "测试昵称"
            assert again.review.order(1)["preview_status"] == "已确认"
            again.reject()
            # Exercise time-based de-duplication in the installed bundle without any network.
            from work_orders import followup_batch
            from work_orders.review_store import Review
            from work_orders import alerts
            chat = intake.normalize([dict(text=text, sender="示例", time=t) for t, text in (
                ("下午2:05", "胃口不好"), ("上午8:15", "昨晚睡不好"), ("下午3:01", "没有发热"),
            )])
            record = Review.create(path / "alerts", intake.local_preview("示例群", chat))
            for item in alerts.find(record.data):
                record.review_alert(item.key)
            day = Day("示例群", "2025-01-01", 1, 2, "示例", ())
            choices = [followup_batch.Selection(e, ()) for e in followup_batch.entries(record, day)]
            merged, = followup_batch.plan(record, day, choices)
            assert merged.change.note == "【群聊异常跟进】\n08:15　睡眠问题　昨晚睡不好\n14:05　食欲下降　胃口不好"
            assert not merged.change.photos and not followup_batch.pending(choices)
            menu = "1月1日\n青菜\n主食：米饭\n辅食：玉米"
            rows = intake.normalize([dict(text=menu, sender="示例", time=t)
                                     for t in ("上午9:15", "下午5:35")])
            source = Review.create(path / "demo", intake.local_preview("示例群", rows))
            source.confirm(1)
            source.confirm(2)
            day = Day("示例群", "2025-01-01", 1, 2, "示例", ())
            a, b = followup_batch.entries(source, day)
            assert a.menu_key != b.menu_key and "09:15" in a.note and "17:35" in b.note
            saved = Record(2, 2, "示例", 1, a.note, (), a.menu_key)
            one, two = followup_batch.entries(source, Day("示例群", day.date, 1, 2, "示例", (saved,)))
            assert one.blocked and not two.blocked and not two.review_id
            # Re-recognizing a photo must target the original menu, even in the frozen app.
            import hashlib
            from PIL import Image
            from work_orders import photo_review
            album = path / "demo" / "图片" / "聊天图片"
            album.mkdir(parents=True)
            photo = album / "微信图片-0002.jpg"
            Image.new("RGB", (48, 36), "green").save(photo)
            rows = intake.normalize([dict(text=t, sender="示例", time="09:15")
                                     for t in (menu, "聊天图片")])
            data = intake.local_preview(day.group, rows)
            data["messages"][1].update(photo=photo.name, photo_kind="餐食",
                                       photo_sha256=hashlib.sha256(photo.read_bytes()).hexdigest())
            photo_review.complete(data, [])
            again = Review.create(path / "demo", data, photo_source=path / "demo")
            again.confirm(1)
            dialog.review = again
            preview = FollowupDialog(dialog)
            preview.display_day(Day(day.group, day.date, 1, 2, "示例", (saved,)))
            choice = preview.cards[0].selection()
            assert preview.commit.isEnabled() and "确认补传" in preview.commit.text()
            assert choice.target == saved and not choice.addition and choice.photos == (2,)
            preview.reject()
            host = Window(path / "window.json")
            host.setAttribute(Qt.WA_DontShowOnScreen)
            host.set_path(str(path))
            host.show()
            host.history_tab.click()
            app.processEvents()
            assert host.history_list.isVisible() and len(host.history_list.items) == 1
            tile = host.history_list.items[0]
            assert tile.height() >= 70 and tile.isEnabled()
            tile.click()
            app.processEvents()
            assert host.order_page is not None and host.order_page.window() == host
            assert host.order_page.review_page.isVisible() and not host.home.isVisible()
            assert host.order_page.review.order(1)["preview_status"] == "已确认"
            host.order_page.back.click()
            app.processEvents()
            assert host.home.isVisible() and host.history_list.isVisible()
            batch = path / "群聊导出_20260101_120000"
            batch.mkdir()
            (path / "聊天记录.xlsx").rename(batch / "聊天记录.xlsx")
            host.exports_tab.click()
            app.processEvents()
            assert host.exports_list.isVisible() and len(host.exports_list.items) == 1
            host.exports_list.items[0].click()
            app.processEvents()
            assert host.transcript.isVisible()
            assert host.transcript.messages[0]["text"] == "需要上门服务"
            host.transcript.back.click()
            assert host.exports_list.isVisible()
            host.close()
            menu = OrderDialog(None, path, suggested_group="示例群", menu_message={
                "sender": "菜单发布人",
                "text": "2月3日 周一\n炒青菜\n冬瓜汤\n主食：米饭一碗\n辅食：芋头",
            })
            assert menu.generate.text() == "本地生成备餐工单"
            menu.generate.click()
            assert menu.worker is None and len(menu.cards) == 1
            assert menu.cards[1].requester.text() == "菜单发布人"
            assert menu.review.order(1)["preview_status"] == "待核实"
            assert "炒青菜、冬瓜汤" in menu.review.order(1)["work_description"]
            menu.reject()
            from work_orders.batch_page import BatchPage
            from work_orders.multi_review import load_groups
            extra = batch / "另一个群"
            extra.mkdir()
            book = Workbook()
            sheet = book.active
            sheet.append(["另一个群 · 聊天记录"])
            sheet.append(["仅当日（2025-04-01）"])
            sheet["E3"] = "消息内容"
            sheet.append([1, "上午8:20", "测试用户", "文字", "血压 112/78 脉搏 72"])
            book.save(extra / "聊天记录.xlsx")
            groups, saved = load_groups(path, {})
            assert len(groups) == 2
            page = BatchPage(None, path, groups, saved)
            page.setAttribute(Qt.WA_DontShowOnScreen)
            page.show()
            from PySide6.QtWidgets import QRadioButton
            modes = page.surface.findChildren(QRadioButton)
            assert page.cloud and any("DeepSeek" in r.text() and r.isChecked() for r in modes)
            next(r for r in modes if "本地识别" in r.text()).click()
            if page.cloud:
                raise RuntimeError("无法切换到本地识别，自检已停止。")
            page.recognize()
            assert page.worker and page.worker.wait(30000)
            app.processEvents()
            assert page.phase == 1 and len(page.groupRows) == 2
            i = next(i for i, g in enumerate(groups) if g.name == "另一个群")
            page.detail(i)
            assert groups[i].items[0].vals == ("112", "78", "72")
            assert page.items("已确认") == []
            page.reject()
            host.set_path(path)
            host.show()
            host.open_multi()
            results = host.results_page
            assert results and results.window() is host and results.grid
            i = next(i for i, g in enumerate(results.groups) if g.name == "另一个群")
            results.open_item(i, 0)
            results.item_checks[i, 0].click()
            results.overview_tab.click()
            assert results.item_checks[i, 0].isChecked() and results.preview_button.isEnabled()
            host.close()
        return 0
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
    resume = "--batch-review" in sys.argv
    batch_start = resume or "--batch-select" in sys.argv
    # Only the updater supplies these names. Do not persist them or pass them on to ADB.
    pending = os.environ.pop("WECHAT_EXPORT_PENDING_GROUPS", "").splitlines()
    window = Window(settings, defer_online=batch_start)
    area = window.screen().availableGeometry()
    window.resize(min(window.width(), area.width() - 20), min(window.height(), area.height() - 50))
    window.show()
    if sys.platform in ("darwin", "win32") and "--api-key-settings" in sys.argv:
        QTimer.singleShot(0, window.configure_key)
    if batch_start:
        def resume_local():
            try:
                window.open_multi(last=resume)
            finally:
                window.defer_online = False
                if window.online:
                    window.load_online()
        QTimer.singleShot(0, resume_local)
    elif "--resume-pending" in sys.argv and pending:
        def restore():
            QTimer.singleShot(0, window, lambda: window.restore_pending(pending))

        if window.crm_query:
            window.crm_query.finished.connect(restore)
        else:
            restore()
    elif "--results" in sys.argv:
        QTimer.singleShot(0, window.open_results)
    elif "--order-preview" in sys.argv:
        QTimer.singleShot(0, window.preview_orders)
    return app.exec()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        if sys.argv[1:] in (["--self-test"], ["--test-order-preview"], ["--test-key-settings"]):
            import traceback

            if sys.stderr:
                traceback.print_exc()
            else:
                Path.cwd().joinpath("self-test-error.txt").write_text(
                    traceback.format_exc(), encoding="utf-8"
                )
            sys.exit(1)
        if QApplication.instance():
            QMessageBox.critical(None, "群聊导出助手启动失败", str(exc))
        else:
            print(str(exc), file=sys.stderr)
        sys.exit(1)
