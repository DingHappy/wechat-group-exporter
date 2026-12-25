"""No live clients or customer data. Exercise both branches and the write boundary."""
from dataclasses import replace
from datetime import date
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PIL import Image
from PySide6.QtWidgets import QApplication

import crm
from work_orders import followup as f, followup_batch as batch, health_sync as health, intake
from work_orders.followup_ui import FollowupDialog
from work_orders.panel import OrderDialog
from work_orders.review_store import Review
from work_orders.vitals import draft, reading


class FollowupTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        data = intake.prepare("示例群", intake.from_text("灯坏了\n帮忙看一下\n好的"),
                              {"summary": "检查", "orders": [
                                  dict(title="灯泡", category="维修", service_type="电工", when="",
                                       description="检查灯泡", source_ids=[1], context_ids=[2, 3])]}, {})
        data["messages"][0]["time"] = "上午9:20"
        v = reading()
        v.update(systolic_mmhg=108, diastolic_mmhg=69, heart_rate_bpm=72)
        data["vital_signs"] = [draft(1, v, "文字")]
        self.review = Review.create(self.root, data)
        self.old = f.Record(31, 7, "小张", 2, "检查开关", ("upload/service/service-a.jpg",), "req")
        self.time = "2025-04-01T09:20:00.000+08:00"
        self.day = f.Day("示例群", "2025-04-01", 55, 7, "小张", (self.old,), (self.time,))
        self.saved = health.Stored(42, health.Reading(self.time, 108, 69, None, 72), 7, 7)
        self.net = patch("http.client.HTTPSConnection").start()
        self.addCleanup(patch.stopall)

    def dialog(self):
        panel = OrderDialog(None, self.root)
        self.addCleanup(panel.close)
        d = FollowupDialog(panel)
        self.addCleanup(d.close)
        with patch.object(f, "lookup", return_value=self.day), patch.object(
                f, "source_date", return_value=date.fromisoformat(self.day.date)):
            d.start()
        return d

    def confirm_both(self):
        self.review.confirm(1)
        self.review.confirm_vital(0)

    def test_preview_only_confirmed_and_date_invalidation(self):
        self.confirm_both()
        d = self.dialog()
        self.assertEqual(len(d.cards), 2)
        self.assertEqual(d.original.toPlainText(), self.old.note)
        self.assertTrue(d.original.isReadOnly())
        self.assertEqual(d.commit.text(), "确认提交 2 项")
        self.assertIn("新建跟进 1 条", d.status.text())
        self.assertTrue(d.commit.isEnabled())
        order, vital = d.cards
        self.assertIn("后续进展", order.entry.note)
        self.assertNotIn("心率", order.entry.note)
        self.assertIn("心率 72", vital.entry.note)
        self.assertIn("心率 72", order.body.text())
        self.assertIn("工单 01", vital.association.text())
        vital.target.setCurrentIndex(vital.target.findData(0))
        self.assertNotIn("心率", order.body.text())
        self.assertIn("新建跟进 2 条", d.status.text())
        vital.target.setCurrentIndex(vital.target.findData(1))
        self.assertIn("心率 72", order.body.text())
        order.check.click()
        self.assertFalse(d.commit.isEnabled())
        order.check.click()
        vital.target.setCurrentIndex(0)
        self.assertIsNone(order.selection().target)
        order.target.setCurrentIndex(1)
        self.assertEqual(order.selection().target, self.old)
        self.assertIsNone(vital.selection().target)
        order.check.click()
        self.assertEqual(d.commit.text(), "确认提交 1 条")
        d.date.setDate(d.date.date().addDays(-1))
        self.assertFalse(d.commit.isEnabled())
        self.assertFalse(d.cards)
        d.reject()
        self.net.assert_not_called()

    def test_confirmation_changes_on_both_tabs(self):
        panel = OrderDialog(None, self.root)
        self.addCleanup(panel.close)
        self.assertFalse(panel.followup.isEnabled())
        panel.confirm_order(1)
        self.assertEqual(batch.counts(panel.review), (1, 0))
        self.assertEqual([e.kind for e in batch.entries(panel.review, self.day)], ["工单"])
        panel.show_vitals()
        panel.change_vital(0, False)
        self.assertIn("（2）", panel.followup.text())
        self.assertEqual(len(batch.entries(panel.review, self.day)), 2)
        panel.change_vital(0, False)
        self.assertIn("（1）", panel.followup.text())
        panel.confirm_order(1)
        self.assertFalse(panel.followup.isEnabled())
        self.net.assert_not_called()

    def test_confirm_only(self):
        self.review.confirm_vital(0)
        receipt = f.Receipt((self.old,), (self.saved,))
        with patch.object(batch, "submit", return_value=receipt) as submit:
            d = self.dialog()
            self.assertEqual(len(d.cards), 1)
            self.assertEqual(d.cards[0].entry.kind, "测量")
            submit.assert_not_called()
            d.commit.click()
            submit.assert_called_once()
            self.assertEqual(submit.call_args.args[2][0].entry.kind, "测量")
            self.assertEqual(d.sent, receipt)

    def test_recheck_after_preview(self):
        self.confirm_both()
        items = [batch.Selection(e, ()) for e in batch.entries(self.review, self.day)]
        self.review.confirm_vital(0)
        with self.assertRaises(crm.CrmError):
            batch.submit(self.review, self.day, items, {})
        self.net.assert_not_called()

    def test_no_mixed_photos_or_unconfirmed_readings(self):
        self.confirm_both()
        messages = self.review.data["messages"]
        messages[0].update(photo_kind="血压计", photo="微信图片-0001.jpg", photo_sha256="f"*64)
        messages[1].update(photo_kind="餐食", photo="微信图片-0002.jpg", photo_sha256="a"*64)
        self.review.order(1)["photo_ids"] = [1, 2]
        order, reading = batch.entries(self.review, self.day)
        self.assertEqual(order.photos, (2,))
        self.assertEqual(reading.photos, (1,))
        with self.assertRaises(crm.CrmError):
            batch.validate(self.day, batch.Selection(order, (1,)))
        with self.assertRaises(crm.CrmError):
            batch.validate(self.day, batch.Selection(reading, (1,), self.old))
        self.review.data["vital_signs"][0]["preview_status"] = "待核实"
        order, = batch.entries(self.review, self.day)
        self.assertEqual(order.photos, (2,))

    def test_legacy_combined_record_and_foreign_lead(self):
        self.confirm_both()
        a, b = batch.entries(self.review, self.day)
        rec = replace(self.old, note=a.note + "\n" + b.note)
        day = replace(self.day, records=(rec,), health_rows=(self.saved,))
        self.assertFalse(batch.appendable(day))
        self.assertTrue(all(e.blocked for e in batch.entries(self.review, day)))
        self.review.data["vital_signs"][0]["lead_id"] = 23
        self.assertIn("客户 ID", batch.entries(self.review, self.day)[1].blocked)

    def test_explicit_separate_service_records(self):
        self.confirm_both()
        entries = batch.entries(self.review, self.day)
        sent = [replace(self.old, id=i+78, version=1, note=e.note, photos=())
                for i, e in enumerate(entries)]
        result = {"row0": {"id": "78"}, "row1": {"id": "79"}, "health0": {"id": "42"}}
        with patch.object(f, "lookup", side_effect=[self.day, replace(self.day, records=tuple(sent), health_rows=(self.saved,))]), \
                patch.object(f, "graphql", return_value=result) as graph:
            records = batch.submit(self.review, self.day, [batch.Selection(entries[0], ()),
                                   batch.Selection(entries[1], (), join_order=0)], {})
        self.assertEqual(records, f.Receipt(tuple(sent), (self.saved,)))
        graph.assert_called_once()
        op, vars_ = graph.call_args.args
        self.assertEqual(op.count("insert_auth_crm_service_records_one"), 2)
        self.assertEqual(op.count("insert_auth_crm_lead_vital_signs_one"), 1)
        self.assertNotIn("update_", op)
        self.assertEqual(vars_["vital0"], dict(
            lead_id=55, measured_at=self.time, systolic_mmhg=108, diastolic_mmhg=69,
            temperature_c=None, heart_rate_bpm=72, created_by_site_user_id=7, updated_by_site_user_id=7))
        self.assertNotIn("心率", vars_["entry0"]["note"])
        self.assertIn("心率 72", vars_["entry1"]["note"])
        self.assertNotEqual(vars_["entry1"]["request_id"],vars_["entry0"]["request_id"])

    def test_one_service_and_independent_vitals_round_trip(self):
        self.confirm_both()
        self.review.save_vital(None, 1, reading(temperature=36.7))
        self.review.confirm_vital(1)
        choices = [batch.Selection(e, ()) for e in batch.entries(self.review, self.day)]
        combined, = batch.plan(self.review, self.day, choices)
        self.assertEqual(combined.change.note, choices[0].entry.note +
                         "\n测量　微信 09:20　血压 108/69 mmHg，心率 72 次/分，体温 36.7 ℃")
        sent = replace(self.old, id=78, version=1, note=combined.change.note, photos=())
        temp = replace(self.saved, id=43, reading=choices[2].entry.vital)
        after = replace(self.day, records=(sent,), health_rows=(self.saved, temp))
        reply = {"row0": {"id": 78}, "health0": {"id": 42}, "health1": {"id": 43}}
        with patch.object(f, "lookup", side_effect=[self.day, after]), \
                patch.object(f, "graphql", return_value=reply) as graph:
            receipt = batch.submit(self.review, self.day, choices, {})
        self.assertEqual(receipt, f.Receipt((sent,), (self.saved, temp)))
        query, params = graph.call_args.args
        self.assertEqual(query.count("insert_auth_crm_service_records_one"), 1)
        self.assertEqual(query.count("insert_auth_crm_lead_vital_signs_one"), 2)
        self.assertNotIn("update_", query)
        self.assertEqual(params["entry0"]["note"], sent.note)
        self.assertEqual(params["vital1"]["temperature_c"], 36.7)
        self.assertTrue(all(e.blocked for e in batch.entries(self.review, after)))
        only = batch.entries(self.review, replace(after, health_rows=(self.saved,)))[2]
        self.assertFalse(only.needs_service)
        self.assertEqual(only.vital, temp.reading)
        self.assertEqual(batch.plan(self.review, after, []), [])
        self.net.assert_not_called()

    def test_multiple_orders_use_source_times_and_keep_their_photos(self):
        self.confirm_both()
        data = self.review.data
        first = data["orders"][0]
        data["orders"].append(dict(first, index=2, title="第二张", source_ids=[2], context_ids=[]))
        messages = data["messages"]
        messages[1]["time"] = "下午4:28"
        messages[2]["time"] = "16:28"
        data["vital_signs"].append(dict(data["vital_signs"][0], source_id=3))
        other = health.source_time(self.day.date, "16:28")
        day = replace(self.day, vital_times=(self.time, other))
        messages[0].update(photo_sha256="a"*64, photo_kind="血压计")
        messages[1].update(photo_sha256="b"*64, photo_kind="餐食")
        messages[2].update(photo_sha256="c"*64, photo_kind="血压计")
        first["photo_ids"] = [2]
        choices = [batch.Selection(e, e.photos) for e in batch.entries(self.review, day)]
        a, b, x, y = choices
        plan = batch.plan(self.review, day, choices)
        self.assertEqual([g.change.photos for g in plan], [(2, 1), (3,)])
        self.assertIn("09:20", plan[0].change.note)
        self.assertIn("16:28", plan[1].change.note)
        self.assertEqual(len(batch.plan(self.review, day, [a, y])), 2)
        messages[1]["time"] = "上午9:20"
        self.assertEqual(len(batch.plan(self.review, day, [a, b, x])), 3)
        plan = batch.plan(self.review, day, [a, b, replace(x, join_order=2)])
        self.assertEqual([g.change.photos for g in plan], [(2,), (1,)])
        with self.assertRaises(crm.CrmError):
            batch.plan(self.review, day, [a, replace(x, join_order=2)])
        with self.assertRaises(crm.CrmError):
            batch.plan(self.review, replace(day, group="其他群"), choices)

    def test_sole_order_keeps_other_times_but_not_other_days_or_overflow(self):
        self.confirm_both()
        item = self.review.data["vital_signs"][0]
        item["source_id"] = 2
        self.review.data["messages"][1]["time"] = "16:28"
        item["measured_at"] = "2025-04-01T16:30:23+08:00"
        day = replace(self.day, vital_times=(health.instant(item["measured_at"]),))
        a, x = [batch.Selection(e, ()) for e in batch.entries(self.review, day)]
        joined, = batch.plan(self.review, day, [a, x])
        self.assertIn("04-01 16:30:23", joined.change.note)
        for entry in [replace(a.entry, note="长"*220), replace(a.entry, photos=tuple(range(6)))]:
            big = batch.Selection(entry, entry.photos)
            with self.assertRaisesRegex(crm.CrmError, "合并后"):
                batch.plan(self.review, day, [big, batch.Selection(replace(x.entry, photos=(9,)), (9,))])
        item["measured_at"] = "2025-04-02T16:30:23+08:00"
        day = replace(day, vital_times=(health.instant(item["measured_at"]),))
        a, x = [batch.Selection(e, ()) for e in batch.entries(self.review, day)]
        self.assertEqual(len(batch.plan(self.review, day, [a, x])), 2)
        with self.assertRaises(crm.CrmError):
            batch.plan(self.review, day, [a, replace(x, join_order=1)])

    def test_append_order_create_measurement(self):
        self.confirm_both()
        a, b = batch.entries(self.review, self.day)
        choices = [batch.Selection(a, (), self.old), batch.Selection(b, ())]
        after = replace(self.day, health_rows=(self.saved,), records=(replace(self.old, note=self.old.note+"\n"+a.note, version=3),
                                           replace(self.old, id=89, version=1, photos=(), note=b.note)))
        result = {"row0":{"returning":[{"id": self.old.id}]}, "row1":{"id": 89}, "health0":{"id":42}}
        with patch.object(f, "lookup", side_effect=[self.day,after]), \
                patch.object(f, "graphql", return_value=result) as graph:
            rows = batch.submit(self.review, self.day, choices, {})
        self.assertEqual([row.id for row in rows.services], [self.old.id,89])
        query, variables = graph.call_args.args
        self.assertIn("update_auth_crm_service_records", query)
        self.assertEqual(variables["filter0"]["version"],{"_eq":self.old.version})
        self.assertEqual(variables["entry1"]["note"],b.note)

    def single(self, review, day, old, addition, photos, cache):
        row, = f.write_records(review, day, [(old, addition, photos)], cache).services
        return row

    def test_validation(self):
        self.assertEqual(f.validate(self.day, self.old, "修好", 0), "检查开关\n修好")
        self.assertEqual(f.validate(self.day, self.old, "", 1), self.old.note)
        for old, text, count in [(None, "检查开关", 0), (self.old, "修", 6),
                                 (None, "🐈" * 121, 0), (None, "", 1),
                                 (self.old, self.old.note, 0), (replace(self.old, actor=8), "修", 0)]:
            with self.subTest(text=text), self.assertRaises(crm.CrmError):
                f.validate(self.day, old, text, count)

    def test_append_preserves_photos_and_version_guard(self):
        updated = replace(self.old, version=3, note="检查开关\n已修")
        with patch.object(f, "lookup", side_effect=[self.day, replace(self.day, records=(updated,))]), \
                patch.object(f, "graphql", return_value={"write": {"returning": [{"id": 31}]}}) as graph:
            self.assertEqual(self.single(self.review, self.day, self.old, "已修", [], {}), updated)
        query, variables = graph.call_args.args
        self.assertIn("update_auth_crm_service_records", query)
        self.assertEqual(variables["version"], 2)
        self.assertEqual(variables["changes"]["photos"], variables["photos"])
        self.assertEqual(variables["changes"]["note"], updated.note)
        self.assertNotIn("vital_signs", query)

    def test_create_correct_actor_and_receipt(self):
        created = replace(self.old, id=45, version=1, note="复查", photos=())
        after = replace(self.day, records=(created, self.old))
        with patch.object(f, "lookup", side_effect=[self.day, after]), \
                patch.object(f, "graphql", return_value={"write": {"id": "45"}}) as graph:
            self.assertEqual(self.single(self.review, self.day, None, "复查", [], {}), created)
        values = graph.call_args.args[1]["record"]
        self.assertEqual(values, f.new_row(self.day, "复查", []))
        self.assertEqual(values["actor_site_user_id"], 7)
        self.assertEqual(values["service_date"], "2025-04-01")
        self.assertEqual(values["lead_id"], 55)
        self.assertEqual(values["photos"], "{}")

    def test_stale_and_uncertain(self):
        with patch.object(f, "lookup", return_value=replace(self.day, owner=2)), \
                patch.object(f, "graphql") as graph, self.assertRaisesRegex(crm.CrmError, "刷新"):
            self.single(self.review, self.day, self.old, "修好", [], {})
        graph.assert_not_called()
        with patch.object(f, "lookup", return_value=self.day), patch.object(
                f, "graphql", return_value={"write": {"returning": []}}), \
                self.assertRaisesRegex(crm.CrmError, "刷新"):
            self.single(self.review, self.day, self.old, "修好", [], {})

    def test_photo_round_trip_and_no_secret(self):
        cache = {}
        key = "upload/service/service-opaque.jpg"
        value = json.dumps({"code": 0, "data": "https://" + f.BUCKET + "/" + key}).encode()
        conn = self.net.return_value
        conn.getresponse.side_effect = [Mock(status=s, read=Mock(return_value=b)) for s, b in
                                        [(404, b""), (201, value), (200, b"picture"), (200, b"picture")]]
        with patch.object(f.uuid, "uuid4", return_value=Mock(hex="opaque")):
            self.assertEqual(f.upload(b"picture", cache), key)
            self.assertEqual(f.upload(b"picture", cache), key)
        calls = conn.request.call_args_list
        self.assertEqual([c.args[0] for c in calls], ["GET", "POST", "GET", "GET"])
        self.assertEqual(set(calls[1].args[3]), {"Content-Type"})
        self.assertEqual(f.photo_list(f.array([key, "a,b"])), (key, "a,b"))

    def test_photo_duplicate_and_changed_source(self):
        raw = b"picture"
        self.net.return_value.getresponse.return_value = Mock(status=200, read=Mock(return_value=raw))
        with self.assertRaisesRegex(crm.CrmError, "重复"):
            f.check_existing(self.old.photos, {hashlib.sha256(raw).hexdigest()})
        folder = self.review.file.parent / "图片" / "聊天图片"
        folder.mkdir(parents=True)
        path = folder / "微信图片-0001.jpg"
        Image.new("RGB", (23, 12), "blue").save(path)
        msg = self.review.data["messages"][0]
        msg.update(photo=path.name, photo_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertTrue(f.jpeg(self.review, 1).startswith(b"\xff\xd8"))
        Image.new("RGB", (23, 12), "red").save(path)
        with self.assertRaises(crm.CrmError):
            f.jpeg(self.review, 1)

    def test_forbidden_photo_upload_and_checked_merge(self):
        key = "upload/service/service-random.jpg"
        perms = {"__schema": {"mutationType": {"fields": []}}}
        with patch.object(f, "lookup", return_value=self.day), patch.object(f, "jpeg", return_value=b"pic"), \
                patch.object(f, "graphql", return_value=perms), patch.object(f, "upload") as upload:
            with self.assertRaisesRegex(crm.CrmError, "权限"):
                self.single(self.review, self.day, None, "换灯", [1], {})
            upload.assert_not_called()
        self.review.data["messages"][0]["photo_sha256"] = "a" * 64
        row = replace(self.old, version=3, photos=self.old.photos + (key,))
        perms["__schema"]["mutationType"]["fields"].append({"name": "update_auth_crm_service_records"})
        with patch.object(f, "lookup", side_effect=[self.day, self.day, replace(self.day, records=(row,))]), \
                patch.object(f, "jpeg", return_value=b"pic"), patch.object(f, "check_existing"), \
                patch.object(f, "graphql", side_effect=[perms, {"write": {"returning": [{"id": 31}]}}]), \
                patch.object(f, "upload", return_value=key):
            self.assertEqual(self.single(self.review, self.day, self.old, "", [1], {}), row)


    def test_only_missing_health_no_media_or_service_mutation(self):
        self.review.confirm_vital(0)
        e, = batch.entries(self.review, self.day)
        old = replace(self.old, note="旧备注\n" + e.note.replace("上午9:20", "09:20"))
        day = replace(self.day, records=(old,))
        self.review.data["messages"][0].update(photo_kind="血压计", photo_sha256="a"*64)
        e, = batch.entries(self.review, day)
        self.assertFalse(e.needs_service)
        self.assertFalse(e.photos)
        self.assertIn("仅补血压表", e.hint)
        after = replace(day, health_rows=(self.saved,))
        with patch.object(f, "lookup", side_effect=[day, after]), patch.object(
                f, "graphql", return_value={"health0": {"id": 42}}) as graph:
            receipt = batch.submit(self.review, day, [batch.Selection(e, ())], {})
        op, args = graph.call_args.args
        self.assertIn("insert_auth_crm_lead_vital_signs_one", op)
        self.assertNotIn("service_records", op)
        self.assertNotIn("update_", op)
        self.assertEqual(set(args), {"vital0"})
        self.assertEqual(receipt, f.Receipt((), (self.saved,)))
        self.assertIn("血压表 1 条 #42", receipt.summary())
        self.assertTrue(batch.entries(self.review, after)[0].blocked)
        self.net.assert_not_called()

    def test_only_missing_service_preserves_existing_health(self):
        self.review.confirm_vital(0)
        day = replace(self.day, health_rows=(replace(self.saved, creator=99),))
        e, = batch.entries(self.review, day)
        self.assertIsNone(e.vital)
        self.assertIn("血压表 #42 已有", e.hint)
        new = replace(self.old, id=54, version=1, note=e.note, photos=())
        after = replace(day, records=(new, self.old))
        with patch.object(f, "lookup", side_effect=[day, after]), patch.object(
                f, "graphql", return_value={"write": {"id": 54}}) as graph:
            receipt = batch.submit(self.review, day, [batch.Selection(e, ())], {})
        op, args = graph.call_args.args
        self.assertNotIn("vital_signs", op)
        self.assertIn("心率 72", args["record"]["note"])
        self.assertEqual(receipt, f.Receipt((new,), ()))
        self.assertTrue(batch.entries(self.review, after)[0].blocked)

    def test_health_changed_after_preview_no_automatic_retry(self):
        self.review.confirm_vital(0)
        e, = batch.entries(self.review, self.day)
        after = replace(self.day, health_rows=(self.saved,))
        with patch.object(f, "lookup", return_value=after), patch.object(f, "graphql") as graph, \
                self.assertRaisesRegex(crm.CrmError, "刷新"):
            batch.submit(self.review, self.day, [batch.Selection(e, ())], {})
        graph.assert_not_called()
        day = replace(self.day, records=(replace(self.old, note=e.note),))
        e, = batch.entries(self.review, day)
        for bad in [(), (replace(self.saved, creator=99),), (replace(self.saved, id=44),),
                    (replace(self.saved, reading=replace(self.saved.reading, low=65)),),
                    (replace(self.saved, reading=replace(self.saved.reading, heart_rate_bpm=None)),)]:
            with patch.object(f, "lookup", side_effect=[day, replace(day, health_rows=bad)]), \
                    patch.object(f, "graphql", return_value={"health0":{"id":42}}) as graph, \
                    self.assertRaisesRegex(crm.CrmError, "尚未确认"):
                batch.submit(self.review, day, [batch.Selection(e, ())], {})
            graph.assert_called_once()

    def test_health_conflict_and_missing_time_are_blocked(self):
        self.confirm_both()
        other = replace(self.saved, reading=replace(self.saved.reading, high=123))
        day = replace(self.day, health_rows=(other,))
        order, e = batch.entries(self.review, day)
        self.assertIn("同一时刻", e.blocked)
        self.assertFalse(order.blocked)
        with self.assertRaises(crm.CrmError):
            batch.submit(self.review, day, [batch.Selection(e, ())], {})
        self.review.data["messages"][0]["time"] = ""
        self.assertIn("补填实测时间", batch.entries(self.review, self.day)[1].blocked)
        self.net.assert_not_called()

    def test_only_confirmed_readings_including_pulse_query_health(self):
        def get_times():
            with patch.object(f, "lookup") as get:
                batch.lookup(self.review, self.day.date)
                return get.call_args.kwargs["vital_times"]
        self.assertEqual(get_times(), ())
        self.review.confirm_vital(0)
        self.assertEqual(get_times(), (self.time,))
        self.review.save_vital(0, 1, reading(heart_rate=88))
        self.review.confirm_vital(0)
        self.assertEqual(get_times(), (self.time,))
        e, = batch.entries(self.review, self.day)
        self.assertTrue(e.needs_service)
        self.assertIn("心率 88", e.note)
        self.assertFalse(e.blocked)
        self.assertEqual(e.vital, health.Reading(self.time, None, None, None, 88))
        self.net.assert_not_called()

    def test_heart_rate_conflict_or_partial_old_pressure_is_not_overwritten(self):
        self.review.confirm_vital(0)
        for rate in (None, 73):
            old = replace(self.saved, reading=replace(self.saved.reading, heart_rate_bpm=rate))
            day = replace(self.day, health_rows=(old,))
            entry, = batch.entries(self.review, day)
            self.assertIn("同一时刻", entry.blocked)
            self.assertIsNone(entry.vital)
        self.assertEqual(health.existing((self.saved,), replace(self.saved.reading, heart_rate_bpm=None)), 42)
        self.net.assert_not_called()

    def test_confirmed_measurement_round_trip_and_repeat(self):
        for values in (reading(temperature=36.7), reading(heart_rate=78), reading(108, 69, 36.7, 78)):
            with self.subTest(values=values):
                self.review.save_vital(0, 1, values)
                self.review.confirm_vital(0)
                entry, = batch.entries(self.review, self.day)
                sent = replace(self.old, id=54, version=1, note=entry.note, photos=())
                row = dict(values, lead_id=55, measured_at=self.time, id=42,
                           created_by_site_user_id=7, updated_by_site_user_id=7)
                query = Mock(side_effect=[{"rows": [row]}, {"rows": []}])
                stored = health.fetch(query, 55, (self.time,))
                after = replace(self.day, records=(sent,), health_rows=stored)
                with patch.object(f, "lookup", side_effect=[self.day, after]), patch.object(
                        f, "graphql", return_value={"row0": {"id": 54}, "health0": {"id": 42}}) as graph:
                    receipt = batch.submit(self.review, self.day, [batch.Selection(entry, ())], {})
                operation, args = graph.call_args.args
                self.assertIn("insert_auth_crm_lead_vital_signs_one", operation)
                self.assertEqual(args["vital0"], {k: v for k, v in row.items() if k != "id"})
                self.assertEqual(receipt.health, stored)
                self.assertTrue(batch.entries(self.review, after)[0].blocked)
        self.net.assert_not_called()

    def test_temperature_and_explicit_time_override(self):
        value = dict(reading(temperature=36.7), measured_at="2025-04-01T04:03:27Z")
        self.review.save_vital(0, 1, value)
        self.review.confirm_vital(0)
        at = "2025-04-01T12:03:27.000+08:00"
        day = replace(self.day, vital_times=(at,))
        e, = batch.entries(self.review, day)
        self.assertEqual(e.vital, health.Reading(at, None, None, 36.7))
        self.assertIn("实测时间", e.hint)
        self.assertNotIn("心率", e.note)
        self.assertIn("12:03:27", e.note)
        self.assertEqual(e.vital.payload(55, 7)["temperature_c"], 36.7)

    def test_source_and_offset(self):
        for stamp, value in [("上午9:20", "09:20"), ("今天 13:04", "13:04"),
                             ("中午12：28", "12:28"), ("凌晨12:21", "00:21"),
                             ("下午3:20", "15:20"), ("晚上 8:00", "20:00")]:
            self.assertEqual(health.source_time(self.day.date, stamp)[11:16], value)
        for stamp in ["昨晚9:00", "", "24:00", "体温 9:30", "下午13:00"]:
            with self.assertRaises(ValueError):
                health.source_time(self.day.date, stamp)
        self.assertEqual(health.instant("2025-04-01T01:20:00Z"), self.time)

    def test_local_duplicate_and_collision(self):
        self.review.confirm_vital(0)
        item, = self.review.data["vital_signs"]
        self.review.data["vital_signs"].append(dict(item))
        a, b = batch.entries(self.review, self.day)
        self.assertFalse(a.blocked)
        self.assertIn("本批次重复", b.blocked)
        self.assertEqual(batch.pending([batch.Selection(a, ()), batch.Selection(a, ())]), (a.vital,))
        with self.assertRaisesRegex(crm.CrmError, "同一时刻"):
            health.validate_pending(self.day.vital_times, (), [a.vital, replace(a.vital, high=123)])
        self.assertEqual(health.existing((self.saved,), a.vital), 42)
        self.assertIsNone(health.existing((self.saved,), replace(a.vital, at="another-time")))

    def test_keyset_query_limited_to_lead_and_requested_times(self):
        row = dict(self.saved.reading.payload(55, 7), id=42)
        row["measured_at"] = "2025-04-01T01:20:00Z"
        query = Mock(side_effect=[{"rows":[row]}, {"rows":[]}])
        self.assertEqual(health.fetch(query, 55, ()), ())
        query.assert_not_called()
        self.assertEqual(health.fetch(query, 55, (self.time,)), (self.saved,))
        self.assertIn("heart_rate_bpm", query.call_args.args[0])
        self.assertIn("temperature_c", query.call_args.args[0])
        self.assertEqual(query.call_args.args[1], dict(lead=55, after=42, times=(self.time,)))
        for changes in [dict(lead_id=78), dict(measured_at="2025-04-01T02:20:00Z")]:
            bad = Mock(return_value={"rows":[dict(row, **changes)]})
            with self.assertRaises(crm.CrmError):
                health.fetch(bad, 55, (self.time,))

    def test_missing_health_permission_blocks_photo_upload(self):
        perms = {"__schema":{"mutationType":{"fields":[{"name":"insert_auth_crm_service_records_one"}]}}}
        with patch.object(f, "lookup", return_value=self.day), patch.object(f, "jpeg", return_value=b"pic"), \
                patch.object(f, "graphql", return_value=perms), patch.object(f, "upload") as upload, \
                self.assertRaisesRegex(crm.CrmError, "权限"):
            f.write_records(self.review, self.day, [(None, "测量", [1])], {}, (self.saved.reading,))
        upload.assert_not_called()
