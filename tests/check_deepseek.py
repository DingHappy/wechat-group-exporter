"""No network, ADB, or private screenshots. Exercise the actual preview and worker."""

import base64
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook
from PIL import Image
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QDialog, QLabel, QLineEdit, QMessageBox, QPushButton

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check import application, make_frames
from deepseek_vision import _decode
from report import CHAT_BOX
from ui import Window


def response(items, finish="stop"):
    body = {"content": json.dumps({"messages": items})}
    return json.dumps({"choices": [{"finish_reason": finish, "message": body}]}).encode()


def test_api():
    for invalid in [
        b"not json", response([]), response([{}]), response([], "length"),
        response([{"kind": "文字", "sender": 2, "text": "x"}]),
    ]:
        try:
            _decode(invalid)
        except RuntimeError:
            continue
        raise AssertionError("unexpected API result")


def test_window():
    app = application()
    app.setQuitOnLastWindowClosed(False)
    frame = make_frames("模拟群")[0]
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.dict(os.environ, {"DEEPSEEK_API_KEY": "unused-official", "WASU_API_KEY": ""}),
        patch("api_key.has_saved_key", return_value=False) as saved,
        patch("api_key.configured_key", return_value="test-saved") as read_key,
        patch("ui.adb_location", return_value="dummy"),
        patch("phone.Phone") as device,
        patch("http.client.HTTPSConnection") as network,
        patch.object(QMessageBox, "exec", return_value=0),
    ):
        phone = device.return_value
        phone.connect.return_value = "模拟设备"
        phone.current_group.return_value = ("模拟群", frame)
        root = Path(tmp)
        w = Window(root / "test.json")
        w.setAttribute(Qt.WA_DontShowOnScreen)
        w.show()
        w.set_path(tmp)
        reply = network.return_value.getresponse.return_value
        reply.status = 200
        reply.read.return_value = response([
            {"kind": "时间", "sender": "", "text": "12:36"},
            {"kind": "文字", "sender": "成员一", "text": "=1+1"},
            {"kind": "文字", "sender": "我", "text": "收到"},
        ])

        assert not any("读屏" in b.text() for b in w.findChildren(QPushButton))
        assert w.recognition.currentData() is False
        with patch.object(w, "launch") as start:
            w.snapshot.click()
            job = start.call_args.args[0]
            assert job.current_only and not job.deepseek
        w.recognition.setCurrentIndex(1)

        def launch(approve):
            w.nav_group.click()
            def answer():
                dialog = app.activeModalWidget()
                if not isinstance(dialog, QDialog):
                    if w.worker:
                        QTimer.singleShot(20, answer)
                    return
                secret = dialog.findChild(QLineEdit)
                assert secret.echoMode() == QLineEdit.Password
                if not approve:
                    dialog.reject()
                    return
                assert not secret.text()
                if not saved.return_value:
                    secret.setText("fake-test-key")
                confirm = next(b for b in dialog.findChildren(QPushButton) if "上传" in b.text())
                confirm.click()

            w.snapshot.click()
            assert w.worker is not None
            QTimer.singleShot(20, answer)
            deadline = time.monotonic() + 12
            while w.worker and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)
            assert not w.worker and not w.failed, w.detail.text()

        launch(False)
        assert not network.called and not list(root.glob("群聊导出*"))
        launch(True)
        assert w.results_page.isVisible() and len(w.results_page.groups) == 1
        w.nav_history.click()
        assert w.exports_list.isVisible() and len(w.exports_list.items) == 1
        w.exports_list.items[0].click()
        assert w.transcript.isVisible() and len(w.transcript.messages) == 2
        w.transcript.back.click()
        network.assert_called_once_with("token.wasu.cn", timeout=60)
        conn = network.return_value
        assert conn.request.call_count == 1
        call = conn.request.call_args
        assert call.args == ("POST", "/v1/chat/completions")
        assert call.kwargs["headers"]["Authorization"] == "Bearer fake-test-key"
        assert not read_key.called
        payload = json.loads(call.kwargs["body"])
        assert payload["model"] == "deepseek-v4.1-flash"
        url = payload["messages"][1]["content"][1]["image_url"]["url"]
        assert url.startswith("data:image/png;base64,")
        image = Image.open(io.BytesIO(base64.b64decode(url.split(",")[1])))
        assert image.size == frame.crop(CHAT_BOX).size
        assert image.tobytes() == frame.crop(CHAT_BOX).tobytes()
        assert phone.current_group.call_count == 2
        book = load_workbook(next(root.rglob("*.xlsx")))
        assert book.active["E4"].data_type == "s" and book.active["E4"].value == "=1+1"
        assert book.active["B5"].value == "12:36" and book.active["E5"].value == "收到"
        assert book.active["F4"].value == "请核对"
        book.close()
        doc = next(root.rglob("*.md")).read_text(encoding="utf-8-sig")
        assert "DeepSeek" in doc and "收到" in doc
        assert len(list(root.rglob("画面.png"))) == 1
        saved.return_value = True
        launch(False)
        assert not read_key.called and conn.request.call_count == 1
        launch(True)
        assert read_key.call_count == 1 and conn.request.call_count == 2
        assert conn.request.call_args.kwargs["headers"]["Authorization"] == "Bearer test-saved"
        assert w.recognition.currentData() is True
        w.nav_group.click()
        # The simulated collector only supplies screenshot pages, no phone gallery.
        w.download_photos.setChecked(False)
        w.editor.setPlainText("第一模拟群\n第二模拟群")
        w.limit.setValue(3)
        confirmations = []

        def answer_batch(dialog):
            buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
            labels = dialog.findChildren(QLabel)
            group = next(text.text() for text in labels if text.objectName() == "section")
            confirmations.append((group, conn.request.call_count))
            assert any("最多请求 3 次" in text.text() for text in labels)
            assert not buttons["上一张"].isEnabled()
            buttons["下一张"].click()
            assert any(text.text() == "2 / 3" for text in labels)
            buttons["上一张"].click()
            assert any(text.text() == "1 / 3" for text in labels)
            action = "上传本群 3 张并识别" if len(confirmations) == 1 else "改用本地 OCR"
            buttons[action].click()
            return dialog.result()

        from test_batch_recognition import collect_chats
        with (
            patch("batch.collect", collect_chats),
            patch.object(QDialog, "exec", answer_batch),
            patch("report.Recognizer") as local,
        ):
            local.return_value.scan.return_value = ("本机识别", 1.0)
            w.start.click()
            assert w.worker.job.deepseek and not w.recognition.isEnabled()
            deadline = time.monotonic() + 15
            while w.worker and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)
            assert not w.worker and w.success == 2 and w.recognition.isEnabled(), w.messages
        assert w.nav_results.isChecked() and len(w.results_page.groups) == 2
        w.nav_history.click()
        assert w.exports_tab.isChecked() and len(w.exports_list.items) == 4
        assert "第二模拟群" in w.exports_list.items[0].accessibleName()
        assert "第一模拟群" in w.exports_list.items[1].accessibleName()
        assert confirmations == [("第一模拟群", 2), ("第二模拟群", 5)]
        assert read_key.call_count == 2 and conn.request.call_count == 5
        files = sorted(w.batch_folder.glob("*/聊天记录.md"))
        assert "DeepSeek" in files[0].read_text(encoding="utf-8-sig")
        assert "本地 OCR" in files[1].read_text(encoding="utf-8-sig")
        captures = sorted(w.batch_folder.glob("*/图片/华数*.png"))
        assert len(captures) == 3
        for request, path in zip(conn.request.call_args_list[-3:], captures):
            payload = json.loads(request.kwargs["body"])
            assert payload["model"] == "deepseek-v4.1-flash"
            url = payload["messages"][1]["content"][1]["image_url"]["url"]
            assert base64.b64decode(url.split(",")[1]) == path.read_bytes()
        w.close()
        again = Window(root / "test.json")
        assert again.recognition.currentData() is False
        again.close()
        print("Batch selector, preview navigation, per-group consent and exact image bytes OK")
        assert "fake-test-key" not in (root / "test.json").read_text()
        print("Preview cancel, confirmed crop, simulated API, XLSX and Markdown OK")


if __name__ == "__main__":
    test_api()
    test_window()
