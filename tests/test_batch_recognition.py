"""No phone, credentials or network. Verify multi-screen transcription and fallback."""

import io
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from openpyxl import load_workbook
from PIL import Image

from batch import Job, run_job
from capture import add_page
from report import Message
from work_orders.intake import load_chat


def collect_chats(phone, group, limit, folder, pages, stop, tell):
    # Both page boundaries cut through messages. A raw screen upload duplicates text.
    chat = Image.new("RGB", (1124, 3980), "#ededed")
    for index, color in enumerate(("red", "green", "blue")):
        top = 50 + 1300 * index
        chat.paste(color, (180, top, 800, top + 1200))
    for start in (2000, 1000, 0):
        frame = Image.new("RGB", (1156, 2510), "black")
        frame.paste(chat.crop((0, start, 1124, start + 1980)), (0, 298))
        add_page(frame, 0 if not pages else 1000, folder, pages)
    return "采集完成"


class BatchRecognition(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.phone = Mock()
        self.stop = threading.Event()
        self.events = []
        self.approved = []
        self.enterContext(patch("batch.collect", collect_chats))
        self.enterContext(patch("http.client.HTTPSConnection", side_effect=AssertionError))
        self.remote = self.enterContext(patch("deepseek_vision.transcribe"))
        self.remote.return_value = [Message("文字", "我", "收到", True)]
        self.ocr = self.enterContext(patch("report.Recognizer"))
        self.local = self.enterContext(patch("report._read", return_value=Message("文字", "我", "本地")))

    def approve(self, preview):
        self.approved.extend(image.read() for image in preview.images)
        return "dummy"

    def export(self, approve=None, *, cloud=True):
        job = Job(("模拟群",), self.folder, deepseek=cloud)
        run_job(job, self.phone, self.stop, lambda *event: self.events.append(event),
                approve_group=approve or self.approve)
        self.assertIn("saved", [event[0] for event in self.events], self.events)
        self.assertFalse(list(self.folder.rglob(".pages-*")))
        return next(self.folder.rglob("聊天记录.md")).read_text(encoding="utf-8-sig")

    def test_batch_requires_its_own_confirmation(self):
        with self.assertRaises(ValueError):
            run_job(Job(("群",), self.folder, deepseek=True), self.phone, self.stop,
                    Mock(), approve_image=self.approve)
        self.phone.connect.assert_not_called()
        self.remote.assert_not_called()

    def test_default_local(self):
        doc = self.export(cloud=False)
        self.assertFalse(self.approved)
        self.remote.assert_not_called()
        self.assertIn("本地 OCR", doc)
        self.assertEqual(self.local.call_count, 3)

    def test_local_instead_of_upload(self):
        doc = self.export(lambda _: "")
        self.remote.assert_not_called()
        self.assertNotIn("DeepSeek", doc)
        self.assertEqual(self.local.call_count, 3)

    def test_approved_bytes_in_order_once_per_sheet(self):
        doc = self.export()
        self.ocr.assert_not_called()
        self.assertEqual(len(self.approved), 3)
        self.assertEqual([c.args[0] for c in self.remote.call_args_list], self.approved)
        self.assertEqual(doc.count("收到"), 3)
        self.assertNotIn("dummy", doc)
        self.assertIn("DeepSeek V4.1 Flash", doc)
        for i, png in enumerate(self.approved):
            with Image.open(io.BytesIO(png)) as im:
                self.assertEqual(im.size, (1124, 1264))
                self.assertGreater(im.getpixel((200, 100))[i], 100)
                self.assertEqual(im.getpixel((0, 0)), (237, 237, 237))
            path = next(self.folder.rglob(f"华数{i + 1:06d}.png"))
            self.assertEqual(path.read_bytes(), png)
            self.assertIn(path.name, doc)
        xlsx = next(self.folder.rglob("*.xlsx"))
        group, chat = load_chat(xlsx)
        self.assertEqual(group, "模拟群")
        self.assertEqual([row["text"] for row in chat], ["收到"] * 3)
        book = load_workbook(xlsx)
        try:
            self.assertIn("DeepSeek", book.active["A2"].value)
            for i in range(3):
                self.assertEqual(book.active[f"E{i + 4}"].value, "收到")
                self.assertIn(f"华数{i + 1:06d}.png", book.active[f"G{i + 4}"].hyperlink.target)
        finally:
            book.close()

    def test_failure_skips_successful_blocks_not_model_rows(self):
        self.remote.side_effect = [
            [Message("时间", "", "09:37"), Message("文字", "模拟成员", "第一条")],
            RuntimeError("sensitive detail"),
        ]
        doc = self.export()
        self.assertEqual(self.remote.call_count, 2)
        self.assertEqual(self.local.call_count, 2)
        self.assertEqual(doc.count("第一条"), 1)
        self.assertIn("000002.png", doc)
        self.assertIn("000003.png", doc)
        self.assertIn("本地 OCR", doc)
        self.assertNotIn("sensitive detail", str(self.events) + doc)
        self.assertIn("fallback", [event[0] for event in self.events])

    def test_stopping_blocks_next_request(self):
        def stop_after_first(png, key):
            self.stop.set()
            return [Message("文字", "我", "完成")]

        self.remote.side_effect = stop_after_first
        doc = self.export()
        self.assertEqual(self.remote.call_count, 1)
        self.assertEqual(self.local.call_count, 2)
        self.assertIn("完成", doc)
        self.assertIn("本地 OCR", doc)

    def test_tampered_preview_never_sent(self):
        def change(preview):
            preview.images[0].path.write_bytes(b"changed")
            return "dummy"

        doc = self.export(change)
        self.remote.assert_not_called()
        self.assertEqual(self.local.call_count, 3)
        self.assertIn("本地 OCR", doc)


if __name__ == "__main__":
    unittest.main()
