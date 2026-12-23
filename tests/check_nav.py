import io
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from local_ocr import LocalOCR, TEST_FONT
from phone import CHAT, MAIN, SEARCH, Phone, _results
from PIL import Image, ImageDraw, ImageFont


def check_frequent_results():
    name = "123模拟运营群"
    rows = [
        ("最常使用", 48, 48, 203, 84),
        (name + "(16)", 209, 200, 711, 243),
        ("关注的服务号", 48, 380, 271, 424),
        (name + "(16)", 209, 440, 711, 483),
    ]
    assert _results(rows, name) == [(460, 221)]


check_frequent_results()


class Simulator(Phone):
    def _has_export_ime(self):
        return True

    def _enter_full_name(self, name):
        assert self.activity == SEARCH
        assert name in self.names
        self.search = self.group = name

    def __init__(self, ocr):
        super().__init__("SIMULATED", ocr.lines, threading.Event())
        self.activity = MAIN
        self.names = ["123模拟运营群", "模拟学习群"]
        self.search = ""
        self.group = None
        self.serial = "simulated"
        self.actions = []

    def _wait(self, delay=0):
        if self.stop.is_set():
            raise InterruptedError

    def _focus(self):
        return self.activity

    def _device(self, *args):
        if args == ("exec-out", "screencap", "-p"):
            im = Image.new("RGB", (1156, 2510), "#ededed")
            d = ImageDraw.Draw(im)
            font = ImageFont.truetype(TEST_FONT, 49)
            if self.activity == MAIN:
                d.text((495, 175), "微信(3)", font=font, fill="#171717")
            elif self.activity == CHAT:
                d.text((560, 216), self.group + "(16)", font=font, fill="#111111", anchor="mm")
                d.ellipse((26, 2323, 97, 2394), outline="black", width=4)
            elif self.activity == SEARCH:
                d.rectangle((0, 120, 1156, 2509), fill="white")
                d.rectangle((115, 165, 1105, 307), fill="#f0f0f0")
                d.text(
                    (217, 207),
                    self.search or "搜索本地或网络结果",
                    fill="#a6a6a6" if not self.search else "#111111",
                    font=font,
                )
                if self.search:
                    d.text(
                        (48, 372), "群聊", font=ImageFont.truetype(TEST_FONT, 38), fill="#555555"
                    )
                    d.text((209, 510), self.group + "(16)", font=font, fill="#111111")
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            return buf.getvalue()
        assert args[0:2] == ("shell", "input"), args
        action = args[2:]
        self.actions.append(action)
        if action == ("keyevent", "4"):
            self.activity = SEARCH if self.activity == CHAT else MAIN
        elif self.activity == MAIN and action == ("tap", "960", "212"):
            self.activity = SEARCH
            self.search = ""
        elif self.activity == SEARCH and action[0] == "tap" and 480 < int(action[2]) < 610:
            self.activity = CHAT
        elif self.activity == CHAT and action[0] == "swipe":
            pass
        else:
            raise AssertionError(action)
        return b""


with LocalOCR() as ocr:
    sim = Simulator(ocr)
    for group in sim.names:
        im = sim.open_group(group)
        assert sim.verify_title(im, group)
        sim.swipe(600, 650)
        sim.frame()
    print("navigation OK", len(sim.actions))
    sim.group = "模拟其他群"
    try:
        sim.frame()
    except RuntimeError as e:
        print("changed title rejected", e)
    else:
        raise ValueError("unexpected frame")
    assert (
        len(
            _results(
                [
                    ("群聊", 48, 50, 120, 80),
                    ("同名群（16）", 209, 102, 319, 169),
                    ("同名群(4)", 209, 200, 320, 250),
                ],
                "同名群",
            )
        )
        == 2
    )
