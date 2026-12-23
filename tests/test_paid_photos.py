"""No network or private images. Exercise selection, payloads and persisted evidence."""

import base64
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PIL import Image
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QCheckBox

from work_orders import intake, photo_review, wasu_photos
from work_orders.panel import Generate, OrderDialog
from work_orders.review_store import Review
from work_orders.vitals import preview_line, reading


def reply(kind, values=None, finish="stop"):
    item = {"kind": kind, **(values or reading())}
    return json.dumps(
        {"choices": [{"finish_reason": finish, "message": {"content": json.dumps(item)}}]}
    )


class PaidPhotoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        album = self.root / "图片" / "聊天图片"
        album.mkdir(parents=True)
        self.rows = intake.normalize(
            [
                {"sender": "示例昵称", "time": "08:10", "text": text}
                for text in ("2月1日\n青菜\n豆腐汤\n主食：米饭\n辅食：玉米", "聊天图片", "聊天图片")
            ]
        )
        self.approved = {}
        for i, color in ((2, "green"), (3, "blue")):
            file = album / f"微信图片-{i:04d}.jpg"
            exif = Image.Exif()
            exif[270] = "private metadata"
            Image.new("RGB", (92, 60), color).save(file, exif=exif)
            self.rows[i - 1]["photo"] = file.name
            self.approved[i] = hashlib.sha256(file.read_bytes()).hexdigest()
        answer = {"summary": "示例摘要", "orders": [intake.menu_entry(self.rows[0]["text"], 1)]}
        self.chat = self.enterContext(patch.object(intake, "ask", return_value=(answer, {})))
        self.enterContext(patch.object(wasu_photos, "configured_key", return_value="example"))
        self.api = self.enterContext(patch.object(wasu_photos, "_request"))
        self.local = self.enterContext(
            patch.object(photo_review, "recognize", return_value=("待核对", None))
        )

    def generate(self, approved, local=False):
        worker = Generate("示例群", self.rows, self.root, local=local, approved=approved)
        worker.run()
        self.assertFalse(worker.error)
        return worker.result

    def test_distant_meal_and_monitor_go_to_separate_followups(self):
        from work_orders import followup, followup_batch

        menu, meal, monitor = self.rows
        replies = [dict(menu, id=i, text=text) for i, text in enumerate(
            ("明天米饭多带一碗", "今天太咸，明天做淡一点", "今日测量"), 2)]
        self.rows = [menu, *replies, dict(monitor, id=5), dict(meal, id=6)]
        self.api.side_effect = [reply("血压计", reading(128, 76, heart_rate=82)), reply("餐食")]
        data = self.generate({5: self.approved[3], 6: self.approved[2]})
        review = Review.create(self.root, data, photo_source=self.root)
        self.assertEqual(review.order(1)["photo_ids"], [6])
        self.assertEqual(review.data["vital_signs"][0]["source_id"], 5)
        review.confirm(1)
        review.confirm_vital(0)
        day = followup.Day("示例群", "2026-02-01", 1, 1, "示例", (),
                           vital_times=("2026-02-01T08:10:00.000+08:00",))
        order, measurement = followup_batch.entries(Review.load(review.file), day)
        self.assertFalse(order.blocked or measurement.blocked)
        self.assertEqual(order.photos, (6,))
        self.assertEqual(measurement.photos, (5,))

    def test_photo_results_precede_summary_and_values_follow_edits(self):
        values = reading(128, 76, heart_rate=82)
        self.api.side_effect = [reply("餐食"), reply("血压计", values)]
        answer, meta = self.chat.return_value

        def summarize(rows):
            self.assertEqual(self.api.call_count, 2)
            wire, _ = intake._model_input(rows)
            self.assertEqual([r["photo_kind"] for r in wire[1:]], ["餐食", "血压计"])
            self.assertNotIn("photo_sha256", str(wire))
            self.assertNotIn("heart_rate_bpm", str(wire))
            return dict(answer, summary="已安排备餐。" * 30), meta

        self.chat.side_effect = summarize
        data = self.generate(self.approved)
        self.chat.assert_called_once()
        self.assertIn("血压 128/76 mmHg，心率 82 次/分", preview_line(data))
        self.assertIn("微信消息 08:10", data["summary"])
        self.assertNotIn("体温", data["summary"])
        review = Review.create(self.root, data, photo_source=self.root)
        review.confirm_vital(0)
        self.assertIn("已确认", review.data["summary"])
        review.save_vital(0, 3, reading(126, 75, heart_rate=79))
        saved = Review.load(review.file)
        self.assertNotIn("128/76", saved.data["summary"])
        self.assertEqual(saved.data["summary"].count("心率 79 次/分"), 1)
        self.assertIn("待核实", saved.data["summary"])
        saved.delete_vital(0)
        self.assertEqual(saved.data["summary"], saved.data["service_summary"])
        self.assertEqual(self.api.call_count, 2)

    def test_private_readings_are_in_local_summary_only(self):
        self.local.side_effect = [("血压计", reading(127, 71)), ("体温计", reading(temperature=36.7))]
        data = self.generate({})
        wire, _ = intake._model_input(data["messages"])
        self.assertFalse(any("photo_kind" in m for m in wire))
        self.assertNotIn("127", str(wire))
        self.assertIn("血压 127/71 mmHg", data["summary"])
        self.assertIn("体温 36.7 ℃", data["summary"])
        self.assertNotIn("心率", data["summary"])
        self.api.assert_not_called()

    def test_unreadable_monitor_has_no_invented_measurement(self):
        self.api.side_effect = [reply("餐食"), reply("血压计")]
        data = self.generate(self.approved)
        self.assertFalse(data["vital_signs"])
        self.assertEqual(data["summary"], "示例摘要")

    def test_meal_and_monitor_use_separate_photos_and_reopen_unconfirmed(self):
        values = reading(128, 76, heart_rate=82)
        self.api.side_effect = [reply("餐食"), reply("血压计", values)]
        data = self.generate(self.approved)
        self.local.assert_not_called()
        self.assertEqual(self.api.call_count, 2)
        for call in self.api.call_args_list:
            payload = call.args[1]
            self.assertEqual(payload["model"], "deepseek-v4.1-flash")
            self.assertNotIn("示例", str(payload))
            self.assertNotIn("微信图片", str(payload))
            blocks = payload["messages"][1]["content"]
            self.assertEqual([b["type"] for b in blocks], ["text", "image_url"])
            image = base64.b64decode(blocks[1]["image_url"]["url"].split(",")[1])
            self.assertNotIn(b"private metadata", image)
            with Image.open(io.BytesIO(image)) as pixels:
                self.assertFalse(pixels.getexif())
        record = Review.load(Review.create(self.root, data, photo_source=self.root).file)
        self.assertEqual(record.data["orders"][0]["photo_ids"], [2])
        self.assertEqual(record.data["messages"][2]["photo_engine"], "deepseek")
        self.assertEqual(len(record.data["vital_signs"]), 1)
        item = record.data["vital_signs"][0]
        self.assertEqual(item["preview_status"], "待核实")
        self.assertEqual(item["source_id"], 3)
        self.assertEqual({k: item[k] for k in values}, values)

    def test_unselected_and_free_mode_do_not_upload(self):
        self.generate(self.approved, local=True)
        self.chat.assert_not_called()
        self.generate({})
        self.api.assert_not_called()
        self.api.return_value = reply("餐食")
        messages = self.generate({2: self.approved[2]})["messages"]
        self.api.assert_called_once()
        self.assertEqual([m["photo_engine"] for m in messages[1:]], ["deepseek", "local"])

    def test_changed_image_cannot_be_uploaded(self):
        data = self.generate({2: "0" * 64})
        self.api.assert_not_called()
        self.assertEqual(data["messages"][1]["photo_engine"], "changed")
        self.assertNotIn("photo_sha256", data["messages"][1])

    def test_outage_preserves_work_and_labels_local_fallback(self):
        self.api.side_effect = RuntimeError("offline")
        data = self.generate(self.approved)
        self.api.assert_called_once()
        self.assertEqual(self.local.call_count, 2)
        self.assertEqual(len(data["orders"]), 1)
        self.assertTrue(all(m["photo_engine"] == "fallback" for m in data["messages"][1:]))

    def test_uncertain_and_invalid_values(self):
        self.assertEqual(wasu_photos._decode(reply("血压计")), ("血压计", None))
        self.assertEqual(
            wasu_photos._decode(reply("体温计", reading(temperature=36.7))),
            ("体温计", reading(temperature=36.7)),
        )
        for raw in (
            reply("餐食", reading(123, 72)),
            reply("血压计", reading(75, 101)),
            reply("血压计", reading(125)),
            reply("心率计", reading(heart_rate=True)),
            reply("体温计", reading(heart_rate=86)),
            reply("餐食", finish="length"),
            reply("不支持"),
            "{}",
        ):
            with self.assertRaises(ValueError):
                wasu_photos._decode(raw)

    def test_duplicate_photo_only_charged_once(self):
        self.rows[2]["photo"] = self.rows[1]["photo"]
        self.api.return_value = reply("餐食")
        self.generate({2: self.approved[2], 3: self.approved[2]})
        self.api.assert_called_once()

    def test_cancel_stops_before_even_the_text_request(self):
        panel = OrderDialog(None, self.root)
        panel.photo_source = self.root
        panel.set_input("示例群", self.rows, "测试")
        checks = []

        def cancel():
            modal = self.app.activeModalWidget()
            if modal:
                checks.extend(check.isChecked() for check in modal.findChildren(QCheckBox))
                modal.reject()

        QTimer.singleShot(0, cancel)
        panel.generate.click()
        self.assertEqual(checks, [True, True])
        self.assertIsNone(panel.worker)
        self.chat.assert_not_called()
        self.api.assert_not_called()
        panel.close()
