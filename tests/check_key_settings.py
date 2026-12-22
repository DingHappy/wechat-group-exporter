"""Mock local settings, phone and WASU. Verify the UI never persists credentials in JSON."""

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from main import application
from ui import KeyDialog, Window


def wait_for_model(dialog):
    deadline = time.monotonic() + 5
    while dialog.worker and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert not dialog.worker


if __name__ == "__main__":
    app = application()
    app.setQuitOnLastWindowClosed(False)
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.dict(os.environ, {"WASU_API_KEY": "", "DEEPSEEK_API_KEY": "unused"}),
        patch("api_key.has_saved_key", return_value=False) as saved,
        patch("api_key.save_key") as store,
        patch("api_key.configured_key", return_value="fake-key") as read,
        patch("api_key.clear_key") as clear,
        patch("http.client.HTTPSConnection") as network,
        patch.object(QMessageBox, "question", return_value=QMessageBox.Yes),
    ):
        win = Window(Path(tmp) / "groups.json")
        win.setAttribute(Qt.WA_DontShowOnScreen)
        win.show()
        assert win.key_settings.isVisible() and win.key_settings.isEnabled()
        dialog = KeyDialog(win)
        assert not dialog.secret.text() and not dialog.check.isEnabled()
        assert not dialog.save.isEnabled() and not dialog.remove.isEnabled()
        dialog.secret.setText("fake-key")
        assert dialog.check.isEnabled() and dialog.save.isEnabled() and not network.called
        conn = network.return_value
        reply = conn.getresponse.return_value
        reply.status = 200
        reply.read.return_value = json.dumps({"data": [{"id": "deepseek-v4.1-flash"}]}).encode()
        dialog.check.click()
        wait_for_model(dialog)
        assert "连接成功" in dialog.note.text()
        network.assert_called_once_with("token.wasu.cn", timeout=10)
        conn.request.assert_called_once_with("GET", "/v1/models",
                                            headers={"Authorization": "Bearer fake-key"})
        assert not store.called
        dialog.save.click()
        store.assert_called_once_with("fake-key")
        assert not dialog.secret.text() and not read.called
        saved.return_value = True
        dialog = KeyDialog(win)
        assert not dialog.secret.text() and dialog.check.isEnabled()
        assert not dialog.save.isEnabled() and dialog.remove.isEnabled()
        reply.status = 401
        dialog.check.click()
        wait_for_model(dialog)
        assert "401" in dialog.note.text() and read.call_count == 1
        dialog.remove.click()
        clear.assert_called_once()
        dialog.reject()
        win.close()
        assert "fake-key" not in (Path(tmp) / "groups.json").read_text()
        print("WASU settings, model list check, 401, clear and JSON isolation OK")
