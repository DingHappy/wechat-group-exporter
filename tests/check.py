"""Offline smoke checks. Use --report to exercise Excel and Markdown generation."""

import sys
import tempfile
import threading
from datetime import date
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from batch import Job, run_job, split_names
from capture import offset
from local_ocr import LocalOCR, TEST_FONT
from main import application
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from ui import Window


def make_frames(name):
    screens = []
    canvas = Image.new("RGB", (1156, 3960), "#ededed")
    draw = ImageDraw.Draw(canvas)
    small = ImageFont.truetype(TEST_FONT, 34)
    normal = ImageFont.truetype(TEST_FONT, 48)
    for i in range(15):
        y = 120 + i * 216 + (i // 5) * 137
        if i % 5 == 0:
            draw.text((400, y - 97), f"12月{i + 1}日 15:08", fill="#a0a0a0", font=small)
        draw.rounded_rectangle((34, y, 149, y + 115), 12, fill="#235569")
        draw.text((191, y - 3), "模拟用户", font=small, fill="#858585")
        draw.rounded_rectangle((181, y + 56, 825, y + 173), 10, fill="#ffffff")
        draw.text(
            (222, y + 81),
            "收到" if i in [5, 6] else f"第{i + 1}条测试消息",
            font=normal,
            fill="#111111",
        )
    for start in [1670, 845, 0]:
        im = Image.new("RGB", (1156, 2510), "#ededed")
        d = ImageDraw.Draw(im)
        d.text((304, 173), name + "(16)", font=normal, fill="#111111")
        d.rectangle((125, 2310, 892, 2415), fill="white")
        im.paste(canvas.crop((0, start, 1156, start + 1980)), (0, 298))
        screens.append(im)
    return screens


class Mock:
    def __init__(self):
        self.opened = []

    def connect(self):
        return "模拟设备"

    def local_date(self):
        return date(2026, 1, 2)

    def open_group(self, group):
        self.opened.append(group)
        self.pos = 0
        self.frames = make_frames(group)
        return self.frame()

    def frame(self):
        return self.frames[self.pos]

    def swipe(self, delta, duration):
        if delta > 0:
            self.pos = min(self.pos + 1, len(self.frames) - 1)


def fake_writer(folder, group, pages, reason, notify):
    assert len(pages) > 0
    return {"rows": len(pages)}


def run():
    assert split_names(" 甲 群\n乙群\n 甲 群\r\n\n") == ["甲 群", "乙群"]
    name = "导出测试群"
    frames = make_frames(name)
    print("offsets", offset(frames[1], frames[0]), offset(frames[2], frames[1]))
    assert offset(frames[1], frames[0]) == 825
    assert offset(frames[2], frames[1]) == 845
    assert offset(frames[0], frames[0]) == 0
    assert offset(Image.new("RGB", (1156, 2510), "#ededed"), frames[0]) is None
    with LocalOCR() as o:
        assert name in str(o.lines(frames[0].crop((115, 130, 1060, 280))))
        if (Path(__file__).resolve().parents[1] / "phone.py").is_file():
            from phone import Phone

            ph = Phone("no-device", o.lines, threading.Event())
            assert ph.verify_title(frames[0], name)
            assert not ph.verify_title(frames[0], "另一个测试群")
    app = application()
    with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as d:
        root = Path(d)
        window = Window(root / "config.json")
        window.setAttribute(Qt.WA_DontShowOnScreen)
        window.show()
        app.processEvents()
        assert not window.start.isEnabled()
        window.editor.setPlainText("模拟甲群\n模拟乙群\n模拟甲群")
        QTest.mouseClick(window.add, Qt.LeftButton)
        assert window.selected() == ("模拟甲群", "模拟乙群")
        QTest.mouseClick(window.all_button, Qt.LeftButton)
        assert not window.selected()
        QTest.mouseClick(window.all_button, Qt.LeftButton)
        window.entries["模拟乙群"].check.click()
        assert window.selected() == ("模拟甲群",)
        window.limited.click()
        assert window.limit.isEnabled()
        window.limit.setValue(6)
        window.close()
        w = Window(root / "config.json")
        assert w.selected() == ("模拟甲群",)
        assert w.limit.value() == 6 and w.limited.isChecked()
        w.discard("模拟甲群")
        assert not w.selected()
        w.close()
        print("GUI OK")
        phone = Mock()
        stop = threading.Event()
        job = Job(("模拟甲群", "模拟乙群"), root, 0)
        writer = None if "--report" in sys.argv else fake_writer
        events = []

        def emit(*args):
            events.append(args)

        run_job(job, phone, stop, emit, writer)
        print("batch events", events[-4:])
        assert len(phone.opened) == 2 and len([x for x in events if x[0] == "saved"]) == 2
        assert not list(root.rglob(".pages-*"))
        phone.opened.clear()

        def finish_early(*args):
            events.append(args)
            if args[-1] == "已采集 1 屏":
                stop.set()

        run_job(job, phone, stop, finish_early, writer)
        assert len(phone.opened) == 1 and events[-2][0] == "partial", events[-3:]
        if "--report" in sys.argv:
            import openpyxl

            files = list(root.rglob("*.xlsx"))
            assert len(files) == 3 and len(list(root.rglob("*.md"))) == 3
            for file in files:
                wb = openpyxl.load_workbook(file)
                assert wb.active.max_row > 2
                print("verified workbook", file.parent.name, wb.active.max_row)
                wb.close()
            docs = [f.read_text(encoding="utf-8-sig") for f in root.rglob("*.md")]
            print("test report", docs[0][:380])
            assert all("测试" in doc for doc in docs)
            assert sum(doc.count("收到") == 2 for doc in docs) == 2
            for md in root.rglob("*.md"):
                import re

                for ref in re.findall(r"\]\((图片/[^)]+)\)", md.read_text(encoding="utf-8-sig")):
                    assert (md.parent / ref).is_file()
        print("Offline smoke OK")


if __name__ == "__main__":
    run()
