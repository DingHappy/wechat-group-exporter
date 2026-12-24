"""Offline replay through the batch writer, history browser and work-order intake."""

import json
import os
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
from openpyxl import load_workbook
from PIL import Image, ImageDraw
from PySide6.QtWidgets import QApplication

from batch import Job, run_job
from chat_history import exports, find_previous
from report import Message
from ui import Window, Worker
from work_orders.intake import read_transcript


DAY = date(2026, 1, 2)
SCOPE = f"仅当日（{DAY}）"
GROUP = "示例群 A"


class MergeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.phone = Mock()
        self.phone.connect.return_value = "模拟设备"
        self.phone.local_date.return_value = DAY
        self.enterContext(patch("http.client.HTTPSConnection", side_effect=AssertionError))
        self.enterContext(patch("report.Recognizer"))
        self.enterContext(patch("batch.collect", side_effect=self.collect))
        self.enterContext(patch("day_filter.DayFilter.restrict", side_effect=lambda pages: pages))
        self.enterContext(patch("report._local_items", side_effect=self.items))
        self.enterContext(patch("chat_photos.PhotoCollector", return_value=self))
        self.events = []
        self.attempts = []

    def collect(self, phone, group, limit, folder, pages, *args, **kwargs):
        screen = folder / "frame.png"
        Image.new("RGB", (10, 10)).save(screen)
        pages.append((screen, 0))
        self.lines = self.chats[group]
        return "已采集。"

    def restrict(self, first):
        pass

    def summary(self, saved):
        return ""

    def publish(self, pages, staging):
        (staging / "图片/聊天图片").mkdir()
        photos = {}
        for i, line in enumerate(self.lines, 1):
            if line.startswith("图"):
                photos[i] = f"图片/聊天图片/微信图片-{i:04d}.png"
                Image.new("RGB", (30, 20), line[1:]).save(staging / photos[i])
        return photos

    def items(self, pages, notify, staging, links):
        for i, line in enumerate(self.lines, 1):
            if line.startswith("@"):
                src = f"图片/{i:06d}.png"
                Image.new("RGB", (6, 4), "gray").save(staging / src)
                yield Message("时间", "", line[1:]), src, None
                continue
            media = line.startswith("图")
            src = f"图片/{i:06d}.png"
            Image.new("RGB", (6, 4), line[1:] if media else "white").save(staging / src)
            if media:
                message = Message("图文或其他", "甲", "聊天图片" if links else "对照截图")
            else:
                message = Message("文字", "乙" if line.startswith("乙") else "甲",
                                  line.removeprefix("乙"), True)
            yield message, src, links.get(i)

    def export(self, lines, *, other=None, merge=True, today=True, photos=False):
        self.chats = {GROUP: lines, **(other or {})}
        self.events.clear()
        job = Job(tuple(self.chats), self.root, merge_history=merge, today_only=today,
                  download_photos=photos)
        run_job(job, self.phone, threading.Event(), lambda *args: self.events.append(args))
        self.assertFalse(list(self.root.rglob(".merge-*")))
        self.assertFalse(list(self.root.rglob(".pages-*")))
        self.assertFalse([e for e in self.events if e[0] in ("error", "partial")], self.events)
        return [(ev, name) for ev, name, _ in self.events if ev in ("saved", "duplicate")]

    def recent(self):
        return find_previous(self.root, (GROUP,), SCOPE)[GROUP]

    def test_local_crop_allows_vertical_resampling_but_not_a_changed_digit(self):
        from history_merge import _same_crop

        path = self.root / "message.png"
        image = Image.new("RGB", (1124, 210), "#ededed")
        ImageDraw.Draw(image).text((210, 78), "36.7", fill="black")
        image.save(path)
        pixels = np.asarray(image)
        # Model a fractional vertical displacement after resizing Android's frame.
        other = (pixels.astype(float) * .7 + np.roll(pixels, 1, axis=0) * .3).astype(np.uint8)
        self.assertTrue(_same_crop(path, other))
        changed = Image.new("RGB", image.size, "#ededed")
        ImageDraw.Draw(changed).text((210, 78), "36.9", fill="black")
        self.assertFalse(_same_crop(path, np.asarray(changed)))

    def test_replay_then_overlap_and_another_replay(self):
        self.export(["@上午9:05", "早", "收到", "收到"])
        old = self.recent()
        original = old.read_bytes()
        self.assertEqual(self.export(["@09:05", "早", "收到", "收到"]), [("duplicate", GROUP)])
        self.assertEqual(len(list(self.root.iterdir())), 1)
        self.export(["@09:05", "收到", "收到", "收到", "@10:01", "早"])
        new = self.recent()
        self.assertNotEqual(new, old)
        self.assertEqual(old.read_bytes(), original)
        _, rows = read_transcript(new)
        self.assertEqual([r["text"] for r in rows], ["早", "收到", "收到", "收到", "早"])
        self.assertTrue(all(r["export_day"] == str(DAY) and r["review"] for r in rows))
        self.assertEqual(self.export(["@10:01", "早"]), [("duplicate", GROUP)])
        self.assertEqual(len(exports(self.root)[0]), 2)

    def test_day_group_and_scope_are_independent(self):
        self.export(["@09:00", "昨天的菜单"])
        self.phone.local_date.return_value = date(2026, 1, 3)
        similar = GROUP.replace(" ", "")
        self.export(["@09:00", "今天的菜单"], other={similar: ["@09:00", "另一个群"]})
        self.export(["@09:00", "全量"], today=False)
        self.assertEqual(self.export(["@09:00", "今天的菜单"],
                                     other={similar: ["@09:01", "另一条"]}),
                         [("duplicate", GROUP), ("saved", similar)])
        self.assertEqual(sorted(record[3] for record in exports(self.root)[0]), [1, 1, 1, 1, 2])
        self.assertEqual(self.export(["@09:00", "今天的菜单"], merge=False), [("saved", GROUP)])

    def test_fill_gaps_order_and_different_senders(self):
        self.export(["@09:00", "收到", "@10:00", "乙收到"])
        self.export(["@08:00", "之前", "@09:00", "乙收到", "@09:30", "中间"])
        _, rows = read_transcript(self.recent())
        self.assertEqual([r["time"] for r in rows], ["08:00", "09:00", "09:00", "09:30", "10:00"])
        self.assertEqual([r["sender"] for r in rows[1:3]], ["甲", "乙"])

    def test_photo_upgrade_and_colliding_filenames_are_portable(self):
        self.export(["@09:00", "图red"])
        self.assertEqual(self.export(["@09:00", "图red"], photos=True), [("saved", GROUP)])
        self.assertTrue(read_transcript(self.recent())[1][0].get("photo"))
        self.assertEqual(self.export(["@09:00", "图red"]), [("duplicate", GROUP)])
        self.export(["@09:00", "图blue"], photos=True)
        new = self.recent()
        for index, (_, path, *_) in enumerate(exports(self.root)[0]):
            if path != new:
                path.parent.rename(self.root / f"已移走{index}")
        _, rows = read_transcript(new)
        self.assertEqual(len(rows), 2)
        md = new.with_suffix(".md").read_text(encoding="utf-8-sig")
        self.assertIn("[时间截图](图片/000001.png)", md)
        book = load_workbook(new)
        for i, color in enumerate(((255, 0, 0), (0, 0, 255))):
            for column in ("G", "H"):
                link = book.active[f"{column}{i + 4}"].hyperlink.target.replace("\\", "/")
                self.assertIn(link, md)
                with Image.open(new.parent / link) as image:
                    self.assertEqual(image.getpixel((0, 0)), color)
        book.close()

    def test_missing_screenshot_preserves_fresh_capture(self):
        self.export(["@09:00", "原消息"])
        old = self.recent()
        (old.parent / "图片/000002.png").unlink()
        self.export(["@10:00", "新消息"])
        self.assertTrue(any("独立保存" in msg for _, _, msg in self.events))
        self.assertEqual(read_transcript(self.recent())[1][0]["text"], "新消息")
        self.assertTrue(old.is_file())

    def test_unknown_date_partial_and_snapshot_cannot_be_used_as_day_history(self):
        self.export(["@09:00", "消息"])
        old = self.recent()
        for context in ("采集于 2026-01-02", f"{SCOPE}。本次部分保存。", f"{SCOPE}，从当前屏开始"):
            book = load_workbook(old)
            book.active["A2"] = context
            book.save(old)
            book.close()
            self.assertFalse(find_previous(self.root, (GROUP,), SCOPE))

    def test_ui_replay_is_finished_and_setting_persists(self):
        app = QApplication.instance() or QApplication([])
        settings = self.root / "config.json"
        settings.write_text(json.dumps({"groups": [[GROUP, True]], "destination": str(self.root)}))
        self.enterContext(patch.object(Worker, "start"))
        host = Window(settings)
        self.addCleanup(host.close)
        host.show()
        host.start.click()
        self.assertTrue(host.worker.job.merge_history)
        self.assertFalse(host.merge_history.isEnabled())
        host.on_event("duplicate", GROUP, "无新增")
        host.on_event("end", "", "任务结束")
        host.finished()
        app.processEvents()
        self.assertEqual((host.progress.value(), host.error_groups, host.success), (1, 0, 0))
        self.assertFalse(host.messages or host.pending_groups)
        self.assertIn("已跳过重复导出", host.detail.toolTip())
        host.merge_history.click()
        host.store_state()
        self.assertFalse(json.loads(settings.read_text())["merge_history"])
