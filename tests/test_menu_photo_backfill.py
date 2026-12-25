"""Offline checks for photo-only updates after another recognition of a saved menu."""
from dataclasses import replace
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PIL import Image
from PySide6.QtWidgets import QApplication

from crm import CrmError
from work_orders import followup as api, followup_batch as batch, intake, menu_sync
from work_orders.followup_ui import FollowupDialog
from work_orders.panel import OrderDialog
from work_orders.review_store import Review
from work_orders.vitals import reading


MENU = "4月1日\n西红柿炒蛋\n炒青菜\n主食：米饭一份\n辅食：红薯"
OLD = "upload/service/old.jpg"
NEW = "upload/service/new.jpg"
PERMS = {"__schema": {"mutationType": {"fields": [{"name": "update_auth_crm_service_records"}]}}}


class MenuPhotoBackfillTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("http.client.HTTPSConnection", side_effect=AssertionError("offline")))
        self.day = api.Day("演示群", "2025-04-01", 60, 7, "测试", ())
        initial = self.review()
        original, = batch.entries(initial, self.day)
        self.old = api.Record(55, 7, "测试", 2, original.note + "\n原有进展", (), original.menu_key)
        self.other = replace(self.old, id=56, note="测量 血压 123/76", request="other")
        self.day = replace(self.day, records=(self.other, self.old))

    def review(self, *colors, clock="09:15"):
        rows = intake.normalize([dict(sender="示例", time=clock, text=t)
                                 for t in [MENU] + ["聊天图片"] * len(colors)])
        data = intake.local_preview(self.day.group, rows)
        album = self.root / "图片" / "聊天图片"
        album.mkdir(parents=True, exist_ok=True)
        for i, color in enumerate(colors, 2):
            path = album / f"微信图片-{i:04d}.jpg"
            Image.new("RGB", (55, 44), color).save(path)
            data["messages"][i-1].update(photo=path.name, photo_kind="餐食",
                                         photo_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        data["orders"][0]["photo_ids"] = list(range(2, len(colors) + 2))
        review = Review.create(self.root, data, photo_source=self.root)
        review.confirm(1)
        return review

    def dialog(self, review, day):
        panel = OrderDialog(None, self.root, recent=review.file.parent)
        self.addCleanup(panel.close)
        dialog = FollowupDialog(panel)
        self.addCleanup(dialog.close)
        with patch.object(batch, "lookup", return_value=day):
            dialog.refresh()
        return dialog

    def test_reexport_preserves_note_and_never_creates_or_writes_health(self):
        review = self.review("blue")
        review.edit(1, {"title": "重新识别的标题"})
        review.confirm(1)
        self.day = replace(self.day, vital_times=(batch.health.source_time(self.day.date, "09:15"),))
        review.save_vital(None, 1, reading(heart_rate=78))
        review.confirm_vital(0)
        dialog = self.dialog(review, self.day)
        card, vitals = dialog.cards
        self.assertTrue(card.target.isHidden())
        self.assertEqual(dialog.original.toPlainText(), self.old.note)
        self.assertEqual(card.selection().target, self.old)
        self.assertFalse(vitals.check.isChecked())
        vitals.check.click()
        self.assertFalse(dialog.commit.isEnabled())
        vitals.check.click()
        card.images[0][1].click()
        self.assertFalse(dialog.commit.isEnabled())
        card.images[0][1].click()
        self.assertEqual(dialog.commit.text(), "确认补传 1 张照片")
        updated = replace(self.old, photos=(NEW,), version=3)
        after = replace(self.day, records=(self.other, updated))
        with patch.object(api, "lookup", side_effect=[self.day, self.day, after]), \
                patch.object(api, "graphql", side_effect=[PERMS, {"write": {"returning": [{"id": 55}]}}]) as graph, \
                patch.object(api, "upload", return_value=NEW) as upload:
            dialog.commit.click()
        upload.assert_called_once()
        self.assertEqual(dialog.sent.services, (updated,))
        self.assertIn("已补传", dialog.sent.summary())
        query, variables = graph.call_args.args
        self.assertEqual(query, api.APPEND)
        self.assertNotIn("insert_", query)
        self.assertEqual(variables["id"], self.old.id)
        self.assertEqual(variables["version"], self.old.version)
        self.assertEqual(variables["before"], self.old.note)
        self.assertEqual(set(variables["changes"]), {"photos", "updated_at"})
        self.assertEqual(api.photo_list(variables["changes"]["photos"]), (NEW,))
        with patch.object(api, "existing_photo_digests", return_value={
                hashlib.sha256(api.jpeg(review, 2)).hexdigest()}):
            again = self.dialog(review, after)
            self.assertIn("已齐全", again.cards[0].entry.blocked)
            self.assertFalse(again.cards[0].check.isEnabled())

    def test_keyed_combined_followup_allows_only_meal_photo_repair(self):
        review = self.review("blue")
        review.save_vital(None, 1, reading(heart_rate=77))
        review.confirm_vital(0)
        at = batch.health.source_time(self.day.date, "09:15")
        day = replace(self.day, records=(), vital_times=(at,))
        selections = [batch.Selection(e, ()) for e in batch.entries(review, day)]
        combined, = batch.plan(review, day, selections)
        self.assertEqual(combined.change.menu_key, self.old.request)
        old = replace(self.old, note=combined.change.note)
        after = replace(day, records=(old,))
        self.assertFalse(batch.appendable(after))
        menu, vital = batch.entries(review, after)
        self.assertFalse(vital.needs_service)
        self.assertEqual(menu.photo_target, old)
        repair, = batch.plan(review, after, [batch.Selection(menu, (2,), old)])
        self.assertEqual(repair.change, api.Change(old, "", (2,), old.request))

    def test_prior_attachment_and_local_duplicate_are_skipped(self):
        review = self.review("blue", "green", "green")
        old = replace(self.old, photos=(OLD,))
        day = replace(self.day, records=(old,))
        after = replace(day, records=(replace(old, photos=(OLD, NEW), version=3),))
        response = Mock(status=200, length=0, read=Mock(return_value=api.jpeg(review, 2)))
        with patch("http.client.HTTPSConnection") as conn, \
                patch.object(api, "lookup", side_effect=[day, day, after]), \
                patch.object(api, "graphql", side_effect=[PERMS, {"write": {"returning": [{"id": 55}]}}]), \
                patch.object(api, "upload", return_value=NEW) as upload:
            conn.return_value.getresponse.return_value = response
            dialog = self.dialog(review, day)
            self.assertEqual(dialog.cards[0].selection().photos, (3,))
            dialog.commit.click()
        upload.assert_called_once_with(api.jpeg(review, 3), dialog.cache)
        self.assertEqual(dialog.sent.services[0].photos, (OLD, NEW))
        self.assertEqual(dialog.sent.added_photos, 1)

    def test_ambiguous_owner_measurement_limit_or_legacy_block(self):
        review = self.review("blue")
        legacy = replace(self.old, request="legacy",
                         note="群聊导入 4月1日上午9:15 · 备餐\n" + api.summary(review, 1))
        for records in ((self.old, replace(self.old, id=57)), (replace(self.old, actor=9),),
                        (replace(self.old, note="心率 77"),), (legacy,),
                        (replace(self.old, photos=(OLD,) * api.MAX_PHOTOS),)):
            entry, = batch.entries(review, replace(self.day, records=records))
            self.assertTrue(entry.blocked)
            self.assertIsNone(entry.photo_target)
        for kind in ("待核对", "血压计"):
            review.data["messages"][1]["photo_kind"] = kind
            self.assertTrue(batch.entries(review, self.day)[0].blocked)
        review.confirm(1)
        self.assertFalse(batch.entries(review, self.day))

    def test_appended_source_and_other_mealtime(self):
        review = self.review("green")
        tagged = replace(self.old, note="原跟进\n" + menu_sync.append_tag(self.old.request),
                         request="original")
        day = replace(self.day, records=(tagged,))
        entry, = batch.entries(review, day)
        self.assertEqual(entry.photo_target, tagged)
        later, = batch.entries(self.review("blue", clock="18:10"), day)
        self.assertFalse(later.blocked or later.photo_target)

    def test_batch_backfill_and_new_measurement_same_customer(self):
        review = self.review("blue")
        review.save_vital(None, 1, reading(118, 72, heart_rate=80))
        review.confirm_vital(0)
        at = batch.health.source_time(self.day.date, "09:15")
        day = replace(self.day, vital_times=(at,))
        order, vital = batch.entries(review, day)
        choices = [batch.Selection(order, (2,), self.old), batch.Selection(vital, ())]
        updated = replace(self.old, photos=(NEW,), version=3)
        created = api.Record(57, 7, "测试", 1, vital.note, (), "new")
        health = batch.health.Stored(42, vital.vital, 7, 7)
        after = replace(day, records=(self.other, updated, created), health_rows=(health,))
        perms = {"__schema": {"mutationType": {"fields": [
            {"name": "update_auth_crm_service_records"},
            {"name": "insert_auth_crm_service_records_one"},
            {"name": "insert_auth_crm_lead_vital_signs_one"},
        ]}}}
        result = {"row0": {"returning": [{"id": 55}]}, "row1": {"id": 57}, "health0": {"id": 42}}
        with (patch.object(api, "lookup", side_effect=[day, day, after]),
              patch.object(api, "graphql", side_effect=[perms, result]) as graph,
              patch.object(api, "upload", return_value=NEW) as upload):
            receipt = batch.submit(review, day, choices, {})
        upload.assert_called_once()
        self.assertEqual(graph.call_count, 2)
        query, variables = graph.call_args.args
        self.assertIn("update_auth_crm_service_records", query)
        self.assertEqual(variables["filter0"]["id"], {"_eq": 55})
        self.assertEqual(set(variables["changes0"]), {"photos", "updated_at"})
        self.assertEqual(variables["entry1"]["note"], vital.note)
        self.assertEqual(variables["vital0"]["systolic_mmhg"], 118)
        self.assertEqual(receipt.photo_targets, (55,))
        self.assertEqual(receipt.health, (health,))
        self.assertIn("原跟进 #55", receipt.summary())
        self.assertIn("跟进 1 条 #57", receipt.summary())
        self.assertIn("血压表 1 条 #42", receipt.summary())
        self.assertNotIn("未新建", receipt.summary())

    def test_unavailable_existing_photos_block_update(self):
        review = self.review("green")
        for path in (OLD, "https://invalid.example/photo.jpg"):
            day = replace(self.day, records=(replace(self.old, photos=(path,)),))
            with patch("http.client.HTTPSConnection") as conn:
                conn.return_value.getresponse.return_value = Mock(status=404)
                dialog = self.dialog(review, day)
                self.assertFalse(dialog.commit.isEnabled())
                self.assertIn("无法核对原照片", dialog.cards[0].entry.blocked)
                if path != OLD:
                    conn.assert_not_called()

    def test_no_fallback_to_insert_or_another_target_or_stale_record(self):
        review = self.review("green")
        entry, = batch.entries(review, self.day)
        stale = replace(self.day, records=(replace(self.old, version=3),))
        with patch.object(api, "lookup", return_value=stale), patch.object(api, "upload") as upload, \
                patch.object(api, "graphql") as graph:
            for target in (None, self.other, self.old):
                with self.assertRaises(CrmError):
                    batch.submit(review, self.day, [batch.Selection(entry, (2,), target)], {})
            with self.assertRaises(CrmError):
                api.write_records(review, self.day, [api.Change(self.old, "", (2,), entry.menu_key),
                                                      api.Change(None, "额外跟进", ())], {})
            upload.assert_not_called()
            graph.assert_not_called()
