"""Exercise the real PNG + OCR pipeline without any Android device or private data."""
import io
import sys
import tempfile
import threading
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from batch import Job, run_job
from capture import offset
from check import make_frames
from local_ocr import LocalOCR, TEST_FONT
from phone import CHAT, MAIN, SIZE, Phone
from openpyxl import load_workbook


class Screen(Phone):
    def __init__(self, reader, size):
        super().__init__("simulated", reader.lines, threading.Event())
        self.size = size
        self.activity = CHAT
        self.shots = 0
        self.actions = []

    def connect(self):
        return "模拟手机"

    def _focus(self):
        return self.activity

    def _device(self, *args):
        if args == ("exec-out", "screencap", "-p"):
            frame = self.image.resize(self.size, Image.Resampling.BILINEAR)
            raw = io.BytesIO()
            frame.save(raw, format="PNG")
            self.shots += 1
            return raw.getvalue()
        self.actions.append(args)
        return b""


def expect_rejection(action):
    try:
        action()
    except RuntimeError:
        return
    raise AssertionError("unexpected capture")


def test_export(reader, root, size):
    frames = make_frames("导出测试群")
    for frame in frames:
        ImageDraw.Draw(frame).ellipse((26, 2323, 97, 2394), outline="black", width=4)
    phone = Screen(reader, size)
    phone.image = frames[0]
    events = []
    result = run_job(
        Job((), root, 1, current_only=True), phone, phone.stop, lambda *e: events.append(e)
    )
    assert phone.shots == 1 and not phone.actions
    assert "导出测试群" not in str(events) and "测试消息" not in str(events)
    assert result["texts"] == 8 and result["rows"] == 9, result
    assert "第8条测试消息" in Path(result["md"]).read_text(encoding="utf-8-sig")
    book = load_workbook(result["xlsx"])
    assert book.active["E5"].value == "第8条测试消息"
    book.close()
    assert not list(root.rglob(".pages-*"))
    current = phone.frame()
    for i, expected in [(1, 825), (2, 845)]:
        phone.image = frames[i]
        previous = phone.frame()
        assert offset(previous, current) == expected
        assert offset(current, previous) == -expected
        current = previous
    phone.swipe(600, 650)
    x = str(round(541 * size[0] / SIZE[0]))
    y = str(round(950 * size[1] / SIZE[1]))
    assert phone.actions[0][:5] == ("shell", "input", "swipe", x, y)
    print(size, "1 screenshot, no input, 8 text messages, offsets & scaling OK")


def test_rejection(reader):
    phone = Screen(reader, SIZE)
    phone.activity = ""
    expect_rejection(phone.current_group)
    assert phone.shots == 0
    phone.activity = MAIN
    for title in ("微信(12)", "模拟联系人", "没有人数的标题"):
        phone.image = Image.new("RGB", SIZE, "#ededed")
        draw = ImageDraw.Draw(phone.image)
        draw.text((400, 174), title, font=ImageFont.truetype(TEST_FONT, 48), fill="black")
        draw.ellipse((26, 2323, 97, 2394), outline="black", width=4)
        expect_rejection(phone.current_group)
    phone.image = make_frames("导出测试群")[0]
    expect_rejection(phone.current_group)  # Missing toolbar
    phone.size = (2400, 1080)
    expect_rejection(phone.current_group)
    assert not phone.actions
    print("non-WeChat, home, unmarked chats, missing toolbar and landscape rejected")


if __name__ == "__main__":
    with LocalOCR() as reader, tempfile.TemporaryDirectory() as temp:
        for dims in (SIZE, (1080, 2400), (720, 1600), (1440, 3200)):
            test_export(reader, Path(temp), dims)
        test_rejection(reader)
