import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import phone
import ui
from check import Mock, Qt, Window, application
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox


class Model(Mock):
    def __init__(self, *args):
        super().__init__()
        models.append(self)


models = []
ui.adb_location = lambda: "dummy"
phone.Phone = Model
QMessageBox.exec = lambda self: print("notice", self.text())
app = application()
app.setQuitOnLastWindowClosed(False)
with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as d:
    root = Path(d)
    w = Window(root / "config.json")
    w.setAttribute(Qt.WA_DontShowOnScreen)
    w.show()
    w.set_path(str(root))
    w.editor.setPlainText("模拟甲群\n模拟乙群\n模拟甲群")
    app.processEvents()
    w.limited.click()
    w.limit.setValue(2)
    w.start.click()
    assert w.worker is not None

    def first():
        if w.worker:
            QTimer.singleShot(100, first)
            return
        print("finished", w.status.text(), w.detail.text(), flush=True)
        print("states", [v.note.text() for v in w.entries.values()], flush=True)
        if w.success != 2:
            app.exit(2)
            return
        assert len(list(root.rglob("*.xlsx"))) == 2
        assert w.nav_results.isChecked() and len(w.results_page.groups) == 2
        w.nav_group.click()
        w.all_pages.click()
        w.start.click()
        QTimer.singleShot(50, second)

    def second():
        if w.worker:
            if w.entries["模拟甲群"].note.text().startswith("已采集 1") and w.stop.isEnabled():
                w.stop.click()
            QTimer.singleShot(50, second)
            return
        print("stopped", w.status.text(), w.detail.text(), flush=True)
        print("states", [v.note.text() for v in w.entries.values()], flush=True)
        result = (
            w.partial == 1
            and len(models[-1].opened) == 1
            and len(list(root.rglob("*.xlsx"))) == 3
            and w.start.isEnabled()
            and w.nav_results.isChecked() and len(w.exports_list.items) == 3
        )
        w.close()
        app.exit(0 if result else 3)

    QTimer.singleShot(100, first)
    QTimer.singleShot(45000, lambda: app.exit(9))
    code = app.exec()
    print("exit", code)
    sys.exit(code)
