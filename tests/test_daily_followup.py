"""Synthetic service days, guarded restore and UI tests. No online clients."""
from dataclasses import replace
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PIL import Image
from PySide6.QtWidgets import QApplication, QPushButton

from crm import CrmError
from work_orders import alerts, daily, followup as api, followup_batch as fb
from work_orders import health_sync as health, intake, multi_review
from work_orders.followup_ui import FollowupDialog
from work_orders.panel import OrderDialog
from work_orders.results_page import ResultsPage
from work_orders.review_store import Review
from work_orders.vitals import draft, reading


class DailyTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("http.client.HTTPSConnection", side_effect=AssertionError("offline")))
        self.day = api.Day("春和苑测试群", "2026-04-01", 71, 3, "测试", (),
                           ("2026-04-01T10:21:00.000+08:00", "2026-04-01T15:47:00.000+08:00"))

    def review(self, photos=False, flagged=False):
        items = [
            ("10:21", "4月1日午餐\n清蒸鱼\n凉拌黄瓜\n青菜\n豆腐汤\n主食：米饭一份\n辅食：玉米、橙子"),
            ("10:21", "聊天图片"), ("10:21", "聊天图片"), ("10:21", "聊天图片"),
            ("15:47", "4月1日晚餐\n小炒肉\n烧茄子\n炒虾仁\n排骨汤\n主食：米饭一份\n辅食：地瓜、火龙果"),
            ("15:47", "聊天图片"), ("15:47", "聊天图片"), ("15:47", "护工迟到"),
            ("10:21", "菜不好吃"), ("10:21", "服务太差了"), ("10:21", "昨天没睡好"),
            ("15:47", "晚餐太油腻，明天少放油"),
        ]
        messages = intake.normalize([dict(time=t, text=text, sender="测试") for t, text in items])
        for m in messages:
            m["export_day"] = self.day.date
        data = intake.local_preview(self.day.group, messages)
        data["orders"] = data["orders"][:2]
        self.assertEqual([o["source_ids"] for o in data["orders"]], [[1], [5]])
        data["orders"].append(dict(data["orders"][0], index=3, title="明天少放油",
                                   category="服务反馈", source_ids=[12], context_ids=[],
                                   work_description="家属反馈晚餐太油腻，要求明天少放点油。",
                                   follow_up="确认哪一餐需要少放油和执行方式。"))
        for o in data["orders"][:2]:
            o.update(context_ids=[], follow_up="")
        if photos:
            album = self.root / "图片" / "聊天图片"
            album.mkdir(parents=True, exist_ok=True)
            for mid, kind in [(2, "餐食"), (3, "血压计"), (4, "体温计"), (6, "餐食"), (7, "体温计")]:
                file = album / f"微信图片-{mid:04d}.jpg"
                Image.new("RGB", (32, 42), (mid*30, 60, 80)).save(file)
                data["messages"][mid-1].update(photo=file.name, photo_kind=kind,
                                               photo_sha256=hashlib.sha256(file.read_bytes()).hexdigest())
            data["orders"][0]["photo_ids"] = [2]
            data["orders"][1]["photo_ids"] = [6]
        basis = "图片" if photos else "手动"
        data["vital_signs"] = [draft(3, reading(145, 82, heart_rate=81), basis),
                               draft(4, reading(temperature=38.2), basis),
                               draft(7, reading(temperature=36.8), basis)]
        review = Review.create(self.root, data, photo_source=self.root)
        for i in range(3):
            review.confirm(i+1)
            review.confirm_vital(i)
        if flagged:
            for a in alerts.find(review.data)[:6]:
                review.review_alert(a.key)
        return review

    def record(self, note, key, *, deleted=False, photos=(), rid=31):
        return api.Record(rid, 3, "测试", 2, note, photos, key,
                          deleted_at="2026-04-02T10:00:00Z" if deleted else None)

    def choices(self, r, day):
        return [fb.Selection(e, e.photos, e.photo_target) for e in fb.entries(r, day)
                if not e.blocked and not e.restore_target]

    def page(self, review):
        g = multi_review.Group(self.day.group, "71", rows=review.data["messages"], day=self.day.date)
        g.originals = {m["id"]:m["photo_sha256"] for m in g.rows if m.get("photo_sha256")}
        g.chats = [(m["sender"], m["time"], m["text"]) for m in g.rows]
        g.bind(review)
        page = ResultsPage(None, self.root, [g], {})
        self.addCleanup(page.close)
        return page

    def test_summary_photos_health_and_alerts_roundtrip(self):
        review = self.review(photos=True, flagged=True)
        choices = self.choices(review, self.day)
        self.assertEqual(len(choices), 12)
        normal, flags = fb.plan(review, self.day, choices)
        self.assertEqual([len(group.members) for group in (normal, flags)], [6, 6])
        self.assertEqual(set(normal.change.photos), {2, 3, 4, 6, 7})
        self.assertFalse(flags.change.photos)
        self.assertTrue(flags.change.note.startswith(alerts.HEADER))
        note = normal.change.note
        self.assertLessEqual(api.units(note), 240)
        for label in ("午餐", "晚餐", "少放油", "145/82", "心率81", "38.2", "36.8"):
            self.assertIn(label, note)
        self.assertLess(note.index("38.2"), note.index("晚餐"))
        self.assertNotIn("服务太差", note)
        self.assertEqual(len(fb.pending(choices)), 3)
        paths = tuple(f"upload/service/p{n}.jpg" for n in range(5))
        services = (self.record(note, daily.day_key(self.day), photos=paths),
                    replace(self.record(flags.change.note, alerts.day_key(self.day), rid=32),
                            status="abnormal"))
        saved = tuple(health.Stored(41+i, v, 3, 3) for i, v in enumerate(fb.pending(choices)))
        after = replace(self.day, records=services, health_rows=saved)
        reply = dict(row0={"id":31}, row1={"id":32}, health0={"id":41},
                     health1={"id":42}, health2={"id":43})
        perms = {"__schema":{"mutationType":{"fields":[{"name":s} for s in
                 ("insert_auth_crm_service_records_one", "insert_auth_crm_lead_vital_signs_one")]}}}
        with (patch.object(api, "lookup", side_effect=[self.day, self.day, after]),
              patch.object(api, "graphql", side_effect=[perms, reply]) as graph,
              patch.object(api, "upload", side_effect=paths) as uploads):
            receipt = fb.submit(review, self.day, choices, {})
        self.assertEqual(receipt.services, services)
        self.assertEqual(uploads.call_count, 5)
        query, params = graph.call_args.args
        self.assertEqual(query.count("insert_auth_crm_service_records_one"), 2)
        self.assertNotIn("status", params["entry0"])
        self.assertEqual(params["entry1"]["status"], "abnormal")
        self.assertEqual(params["entry0"]["request_id"], daily.day_key(self.day))
        with patch.object(api, "existing_photo_digests", return_value={
                hashlib.sha256(api.jpeg(review, i)).hexdigest() for i in (2, 6)}):
            self.assertTrue(all(e.blocked for e, _ in fb.preview_cards(review, after)))

    def test_incremental_same_id_preserves_reads_and_unselected_items(self):
        r = self.review()
        choices = self.choices(r, self.day)
        early, = fb.plan(r, self.day, [choices[i] for i in (0, 3, 4)])
        self.assertNotIn("晚餐", early.change.note)
        old = self.record(early.change.note, early.change.menu_key)
        day = replace(self.day, records=(old,), health_rows=tuple(
            health.Stored(21+i, c.entry.vital, 3, 3) for i, c in enumerate(choices[3:5])))
        late = self.choices(r, day)
        self.assertEqual([c.entry.title for c in late], ["工单 02", "工单 03", "测量 03"])
        merged, = fb.plan(r, day, late)
        self.assertEqual(merged.change.target, old)
        self.assertEqual(merged.change.note.count("午餐"), 1)
        self.assertIn("晚餐", merged.change.note)
        self.assertIn("少放油", merged.change.note)
        self.assertEqual(len(fb.pending(late)), 1)
        with self.assertRaises(CrmError):
            api.checked_note(day, merged.change._replace(note=daily.HEADER+"\n只有晚餐"))
        updated = replace(old, version=3, note=merged.change.note)
        after = replace(day, records=(updated,),
                        health_rows=(*day.health_rows, health.Stored(23, late[-1].entry.vital, 3, 3)))
        with (patch.object(api, "lookup", side_effect=[day, after]),
              patch.object(api, "graphql", return_value={
                  "row0":{"returning":[{"id":31}]}, "health0":{"id":23}}) as graph):
            fb.submit(r, day, late, {})
        self.assertEqual(graph.call_args.args[1]["filter0"]["id"], {"_eq":31})
        self.assertNotIn("insert_auth_crm_service_records", graph.call_args.args[0])
        self.assertFalse(self.choices(r, after))
        self.assertNotEqual(daily.day_key(day), daily.day_key(replace(day, lead=7)))
        self.assertNotEqual(daily.day_key(day), daily.day_key(replace(day, date="2026-04-02")))

    def test_soft_delete_opt_in_and_guarded_update(self):
        r = self.review(photos=True)
        menu = fb.entries(r, self.day)[0]
        old = self.record(menu.note, menu.menu_key, deleted=True, photos=("upload/service/old.jpg",))
        day = replace(self.day, deleted=(old,))
        page = self.page(r)
        with (patch.object(api, "lookup", return_value=day),
              patch.object(api, "existing_photo_digests", return_value=set()),
              patch.object(api, "upload") as upload, patch.object(api, "graphql") as graph):
            page.preview()
            restore = page.cards[0][0]
            self.assertFalse(restore.check.isChecked())
            self.assertIn("恢复并更新 #31", restore.check.text())
            self.assertNotIn(restore.entry, [c.entry for c in page.send_plan[0]])
            self.assertTrue(page.commit.isEnabled(), page.message.text())
            self.assertIn("新建跟进 1 条", page.message.text())
            restore.check.click()
            self.assertIn("恢复并更新 1 条", page.message.text())
            self.assertIn("确认恢复", page.commit.text())
            self.assertFalse(restore.images[0][1].isChecked())
            restore.images[0][1].click()
            selected = restore.selection()
            self.assertEqual(selected.target, old)
            self.assertEqual(selected.photos, (2,))
            with self.assertRaises(CrmError):
                fb.submit(r, day, [replace(selected, target=None)], {})
            with self.assertRaisesRegex(CrmError, "已删除"):
                api.write_records(r, day, [api.Change(None, menu.note, (2,), menu.menu_key)], {})
            upload.assert_not_called()
            graph.assert_not_called()
        new = "upload/service/new.jpg"
        active = replace(old, version=3, deleted_at=None, photos=(*old.photos, new))
        after = replace(day, records=(active,), deleted=())
        perms = {"__schema":{"mutationType":{"fields":[{"name":"update_auth_crm_service_records"}]}}}
        with (patch.object(api, "lookup", side_effect=[day, day, after]),
              patch.object(api, "graphql", side_effect=[perms, {"row0":{"returning":[{"id":31}]}}]) as graph,
              patch.object(api, "existing_photo_digests", return_value=set()),
              patch.object(api, "upload", return_value=new) as upload):
            receipt = fb.submit(r, day, [selected], {})
        self.assertEqual(receipt.restored, (31,))
        self.assertIn("已恢复原跟进 #31", receipt.summary())
        query, args = graph.call_args.args
        self.assertNotIn("insert_", query)
        self.assertEqual(args["filter0"]["deleted_at"], {"_eq":old.deleted_at})
        self.assertEqual(args["filter0"]["version"], {"_eq":2})
        self.assertEqual(args["filter0"]["request_id"], {"_eq":old.request})
        self.assertIsNone(args["changes0"]["deleted_at"])
        self.assertNotIn("note", args["changes0"])
        self.assertEqual(api.photo_list(args["changes0"]["photos"]), active.photos)
        upload.assert_called_once()

    def test_soft_deleted_stale_or_other_actor_never_uploads(self):
        r = self.review(photos=True)
        e = fb.entries(r, self.day)[0]
        gone = self.record(e.note, e.menu_key, deleted=True)
        day = replace(self.day, deleted=(gone,))
        choice = fb.Selection(fb.entries(r, day)[0], (2,), gone)
        for removed in ((replace(gone, actor=8),), (gone, replace(gone, id=39))):
            self.assertTrue(fb.entries(r, replace(day, deleted=removed))[0].blocked)
        with (patch.object(api, "lookup", return_value=replace(day, deleted=())),
              patch.object(api, "graphql") as graph, patch.object(api, "upload") as upload):
            with self.assertRaisesRegex(CrmError, "刷新"):
                fb.submit(r, day, [choice], {})
            graph.assert_not_called()
            upload.assert_not_called()

    def test_deleted_alert_preserves_old_lines_and_status(self):
        r = self.review(flagged=True)
        old = self.record(alerts.HEADER+"\n07:20　睡眠问题　没有睡好", alerts.day_key(self.day),
                          deleted=True)
        day = replace(self.day, deleted=(old,))
        panel = OrderDialog(None, self.root, recent=r.file.parent)
        self.addCleanup(panel.close)
        dialog = FollowupDialog(panel)
        self.addCleanup(dialog.close)
        dialog.display_day(day)
        card = dialog.cards[-1]
        self.assertFalse(card.check.isChecked())
        self.assertIn("恢复并更新", card.check.text())
        card.check.click()
        group, = fb.plan(r, day, [card.selection()])
        self.assertIn(old.note, group.change.note)
        self.assertIn(card.entry.note, group.change.note)
        self.assertTrue(group.change.restore)
        restored = replace(old, version=3, deleted_at=None, note=group.change.note, status="abnormal")
        with (patch.object(api, "lookup", side_effect=[day, replace(day, records=(restored,), deleted=())]),
              patch.object(api, "graphql", return_value={"row0":{"returning":[{"id":31}]}}) as graph):
            fb.submit(r, day, [card.selection()], {})
        self.assertEqual(graph.call_args.args[1]["changes0"]["status"], "abnormal")

    def test_tombstones_never_enter_active_record_list(self):
        lead = dict(service_group_name=self.day.group, owner_site_user_id=3, stage="active",
                    site_user=dict(id=3, status="active", real_name="测试"))
        raw = dict(id=2, actor_site_user_id=3, actor_name_snapshot="测试", version=2,
                   note="内容", photos=[], request_id="source", deleted_at=None)
        removed = dict(raw, id=9, request_id="other", deleted_at="2026-04-02T10:00:00Z")
        with (patch("crm.lookup", return_value=71),
              patch.object(api, "graphql", side_effect=[dict(lead=[lead], records=[raw, removed]),
                                                        dict(lead=[lead], records=[])]) as query):
            result = api.lookup(self.day.group, self.day.date)
        self.assertEqual([r.id for r in result.records], [2])
        self.assertEqual([r.id for r in result.deleted], [9])
        self.assertEqual(query.call_args.args[1]["after"], 9)
        self.assertNotIn("deleted_at:{_is_null:true}", query.call_args.args[0])

    def test_request_conflict_does_not_leak_server_error_or_retry(self):
        r = self.review()
        choice = self.choices(r, self.day)[0]
        error = b'{"errors":[{"message":"crm_service_records_actor_site_user_id_request_id_key EXTRA"}]}'
        with (patch.object(api, "lookup", return_value=self.day),
              patch("crm.configured", return_value=("bearer", "mock")),
              patch("http.client.HTTPSConnection") as net):
            net.return_value.getresponse.return_value = Mock(status=200, read=Mock(return_value=error))
            with self.assertRaisesRegex(CrmError, "重新查重") as raised:
                fb.submit(r, self.day, [choice], {})
            self.assertNotIn("EXTRA", str(raised.exception))
            net.return_value.request.assert_called_once()

    def test_recheck_sent_keeps_history_and_never_auto_restores(self):
        r = self.review(flagged=True)
        page = self.page(r)
        choices = self.choices(r, self.day)
        page.groups[0].mark_sent(choices, "模拟回执")
        page.render()
        self.assertFalse(page.item_checks)
        button = lambda name: next(b for b in page.surface.findChildren(QPushButton) if b.text() == name)
        button("展开明细").click()
        self.assertEqual(len(page.item_checks), 12)
        button("收起明细").click()
        before = r.file.read_bytes()
        old = self.record(choices[0].entry.note, choices[0].entry.menu_key, deleted=True)
        day = replace(self.day, deleted=(old,))
        with (patch.object(api, "lookup", return_value=day), patch.object(api, "write_records") as write):
            button("重新查重").click()
            self.assertEqual(page.phase, 2)
            self.assertFalse(page.commit.isEnabled())
            page.cards[0][0].check.click()
            self.assertTrue(page.commit.isEnabled())
            self.assertEqual(page.send_plan[0][0].target.id, old.id)
            write.assert_not_called()
        self.assertEqual(before, r.file.read_bytes())

    def test_deleted_daily_does_not_duplicate_old_measurements_on_partial_restore(self):
        r = self.review()
        original = self.choices(r, self.day)
        group, = fb.plan(r, self.day, [original[i] for i in (0, 3, 4)])
        gone = self.record(group.change.note, daily.day_key(self.day), deleted=True)
        day = replace(self.day, deleted=(gone,))
        self.assertFalse(self.choices(r, day))
        cards = fb.entries(r, day)
        partial = fb.Selection(cards[4], (), gone)
        restored, = fb.plan(r, day, [partial])
        self.assertEqual(restored.change.note, gone.note)
        dinner = fb.Selection(cards[1], (), gone)
        restored, = fb.plan(r, day, [partial, dinner])
        self.assertTrue(restored.change.restore)
        self.assertEqual(restored.change.note.count("38.2"), 1)
        self.assertEqual(restored.change.note.count("晚餐"), 1)
        self.assertIn(gone.note, restored.change.note)
        with patch.object(api, "lookup", side_effect=[day, day]), patch.object(
                api, "graphql", return_value={"row0":{"returning":[]}}) as graph:
            with self.assertRaisesRegex(CrmError, api.UNCERTAIN):
                fb.submit(r, day, [dinner], {})
        self.assertEqual(graph.call_count, 1)
        self.assertNotIn("insert_", graph.call_args.args[0])

    def test_different_times_same_menu_and_limits(self):
        r = self.review()
        r.data["messages"][4]["text"] = r.data["messages"][0]["text"]
        r.order(2).update(work_description=r.order(1)["work_description"])
        choices = self.choices(r, self.day)[:2]
        plan, = fb.plan(r, self.day, choices)
        self.assertEqual(plan.change.note.count("清蒸鱼"), 2)
        self.assertIn("10:21", plan.change.note)
        self.assertIn("15:47", plan.change.note)
        day = replace(self.day, records=(self.record(plan.change.note, daily.day_key(self.day)),))
        r.order(2)["title"] = "修改了标题"
        self.assertTrue(all(e.blocked for e in fb.entries(r, day)[:2]))
        with self.assertRaisesRegex(CrmError, "240"):
            api.checked_note(self.day, plan.change._replace(note=plan.change.note + "长"*240))
        with self.assertRaisesRegex(CrmError, "/6"):
            api.checked_note(self.day, plan.change._replace(photos=tuple(range(7))))
        r.data["messages"][4]["export_day"] = "2026-03-31"
        self.assertTrue(fb.entries(r, self.day)[1].blocked)

    def test_new_dinner_and_photo_backfill_share_one_day_update(self):
        r = self.review(photos=True)
        first = self.choices(r, self.day)[0]
        initial, = fb.plan(r, self.day, [replace(first, photos=())])
        old = self.record(initial.change.note, initial.change.menu_key)
        day = replace(self.day, records=(old,))
        repair, dinner = self.choices(r, day)[:2]
        self.assertEqual(repair.target, old)
        merged, = fb.plan(r, day, [repair, dinner])
        self.assertEqual(merged.change.target, old)
        self.assertEqual(merged.change.photos, (2, 6))
        self.assertIn(initial.change.note, merged.change.note)
        self.assertEqual(merged.change.note.count("清蒸鱼"), 1)
        self.assertIn("晚餐", merged.change.note)
