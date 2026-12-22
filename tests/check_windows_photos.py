"""Replay an Android save menu on Windows. The phone, photo and OCR word boxes are synthetic."""

import base64
import json
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if len(sys.argv) == 2:
    # Only used in CI to compare an explicitly checked-out previous version.
    sys.path.insert(0, str(Path(sys.argv[1]).resolve()))

from batch import Job, run_job
from chat_photos import GALLERY, _save_point
from local_ocr import WindowsOCR
from phone import CHAT, SIZE
from test_chat_photos import photo_bytes, scene
from work_orders.intake import read_transcript


def make_scene():
    frame, box = scene()
    thumb = frame.crop(box)
    viewer = Image.new("RGB", SIZE, "black")
    viewer.paste(thumb.resize((1156, 1156)), (0, 677))
    menu = viewer.copy()
    menu.paste("#f7f7f7", (0, 1300, 1156, 2300))
    # Grayscale text rendered from five generic labels. No phone screenshot.
    with Image.open(Path(__file__).with_name("photo_menu_labels.png")) as labels:
        menu.paste(labels, (0, 1940))
    return frame, viewer, menu, photo_bytes(thumb)


def merged_reader():
    # Replay a Windows.Media.Ocr response with several actions on one baseline.
    rows = [
        [["收藏", 478, 1627, 65, 48]],
        [["保存图片", 48, 1950, 141, 35], ["编辑", 286, 1950, 72, 35],
         ["翻译", 510, 1950, 72, 35], ["提取文字", 800, 1950, 142, 35]],
        [["取消", 468, 2014, 72, 35]],
    ]
    engine = WindowsOCR()
    engine.engine = Mock()
    engine.replies.put(base64.b64encode(json.dumps(rows).encode()))
    return engine.lines


def replay(reader, name):
    frame, viewer, menu, data = make_scene()
    phone = Mock()
    phone.stop = threading.Event()
    phone._activity = CHAT
    phone.current_group.return_value = ("模拟群", frame)
    phone.frame.return_value = frame
    phone._focus.side_effect = [GALLERY, GALLERY, CHAT]
    phone._screen.side_effect = [viewer, menu, menu]
    phone.lines = reader
    saved = False

    def tap(activity, action, *args):
        nonlocal saved
        if activity == GALLERY and action == "tap":
            x, y = map(int, args)
            assert not saved and 48 <= x <= 190 and 1950 <= y <= 1988, (x, y)
            saved = True

    def shell(*args):
        if args[0] == "stat":
            return str(len(data))
        assert args[0].startswith("for d in ")
        return "/sdcard/Pictures/WeiXin/mmexport1234567891234.jpg" if saved else ""

    phone._input.side_effect = tap
    phone._shell.side_effect = shell
    phone._device.return_value = data
    with tempfile.TemporaryDirectory() as folder:
        report = run_job(Job((), Path(folder), current_only=True, download_photos=True),
                         phone, phone.stop, Mock())
        files = list(Path(folder).rglob("*.jpg"))
        count = report["photos"]
        assert report["attempts"] == 1 and count == len(files) == int(saved)
        if count:
            assert files[0].read_bytes() == data
            assert read_transcript(Path(report["xlsx"]))[1][0]["photo"] == files[0].name
            assert files[0].name in Path(report["md"]).read_text(encoding="utf-8-sig")
        print(f"PHOTO {name}: attempted=1, saved={count}, matching JPEG+Excel+Markdown={count}")
        return count


def check_meter():
    """Use a synthetic display and the real bundled OCR without the OS language pack."""
    from work_orders import photo_review
    from work_orders.meter_ocr import read_display
    from work_orders.vitals import draft, reading

    with tempfile.TemporaryDirectory() as folder:
        album = Path(folder) / "图片" / "聊天图片"
        album.mkdir(parents=True)
        photo = album / "微信图片-0001.png"
        with Image.open(Path(__file__).with_name("meter_display.png")) as image:
            image.rotate(-9, expand=True, fillcolor=255,
                         resample=Image.Resampling.BICUBIC).save(photo)
            unlabeled = image.copy()
        messages = [dict(id=1, sender="A", time="08:12", text="聊天图片", photo=photo.name),
                    dict(id=2, sender="A", time="08:12", text="今日测量")]
        with patch.object(photo_review, "LocalOCR") as native:
            lines = native.return_value.__enter__.return_value.lines
            lines.side_effect = RuntimeError("No system OCR")
            result = photo_review.analyze(dict(messages=messages, orders=[]), folder)
            assert result["vital_signs"] == [draft(1, reading(128, 76, heart_rate=82), "图片")]
            assert messages[0]["photo_kind"] == "血压计"
            lines.assert_not_called()
        for x in (110, 370, 610):
            unlabeled.paste(192, (x-50, 160, x, 211))
        assert read_display(unlabeled) is None
        print("PHOTO meter: tilted display, pressure + pulse draft, unlabeled rejection passed")


if __name__ == "__main__":
    baseline = len(sys.argv) == 2
    assert replay(merged_reader(), "merged OCR " + ("baseline" if baseline else "current")) == int(not baseline)
    if sys.platform == "win32" and not baseline:
        check_meter()
        with WindowsOCR() as engine:
            try:
                lines = engine.lines(make_scene()[2])
            except RuntimeError:
                print("PHOTO native zh-CN OCR unavailable; checking offline fallback")
                assert replay(engine.lines, "native unavailable + local model") == 1
            else:
                print("PHOTO native zh-CN OCR distinct save label:", bool(_save_point(lines)))
                assert replay(lambda _: lines, "native zh-CN OCR") == 1
