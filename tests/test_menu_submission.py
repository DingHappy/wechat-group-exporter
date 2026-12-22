"""Menu de-duplication using local review files and a simulated CRM only."""
from dataclasses import replace
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

import crm
from work_orders import followup as api, followup_batch as batch, intake
from work_orders.followup_ui import FollowupDialog
from work_orders.panel import OrderDialog
from work_orders.review_store import Review


MENU = "4月1日\n西红柿炒蛋\n炒青菜\n主食：米饭一份\n辅食：红薯"


class MenuSubmissionTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.day = api.Day("演示群", "2025-04-01", 60, 7, "测试", ())
        offline = patch("http.client.HTTPSConnection", side_effect=AssertionError("Offline only"))
        offline.start()
        self.addCleanup(offline.stop)

    def review(self, *items, sender="发菜单的人"):
        messages = [dict(sender=sender, time=clock, text=raw) for clock, raw in items]
        r = Review.create(self.root, intake.local_preview(self.day.group, intake.normalize(messages)))
        for order in r.data["orders"]:
            r.confirm(order["index"])
        return r

    def dialog(self, review, day):
        panel = OrderDialog(None, self.root, recent=review.file.parent)
        self.addCleanup(panel.close)
        dialog = FollowupDialog(panel)
        self.addCleanup(dialog.close)
        dialog.display_day(day)
        return dialog

    @staticmethod
    def record(note, key, number=55):
        return api.Record(number, 7, "测试", 1, note, (), key)

    def test_same_menu_two_times_and_second_export(self):
        review = self.review(("上午9:15", MENU), ("下午5:35", MENU))
        dialog = self.dialog(review, self.day)
        self.assertTrue(dialog.commit.isEnabled())
        self.assertEqual(dialog.commit.text(), "确认提交 2 条")
        one, two = [c.entry for c in dialog.cards]
        self.assertIn("09:15", one.note)
        self.assertIn("17:35", two.note)
        self.assertNotEqual(one.menu_key, two.menu_key)
        first = self.record(one.note, one.menu_key)
        second = self.record(two.note, two.menu_key, 56)
        after = replace(self.day, records=(second, first))
        response = {"row0":{"id":55}, "row1":{"id":56}}
        with patch.object(api, "lookup", side_effect=[self.day, after]), \
                patch.object(api, "graphql", return_value=response) as graph:
            dialog.commit.click()
        self.assertEqual(dialog.sent.services, (first, second))
        op, args = graph.call_args.args
        self.assertEqual(op.count("insert_auth_crm_service_records_one"), 2)
        self.assertNotIn("update_", op)
        for i, e in enumerate((one, two)):
            self.assertEqual(args[f"entry{i}"]["request_id"], e.menu_key)
            self.assertEqual(args[f"entry{i}"]["note"], e.note)
        again = self.review(("17:35", MENU), ("09:15", MENU))
        self.assertTrue(all(e.blocked for e in batch.entries(again, after)))
        self.assertFalse(self.dialog(again, after).commit.isEnabled())

    def test_same_day_new_time_only_sends_second_menu(self):
        r = self.review(("8:00", MENU), ("17:30", MENU))
        a, b = batch.entries(r, self.day)
        old = self.record(a.note, a.menu_key)
        day = replace(self.day, records=(old,))
        dialog = self.dialog(r, day)
        self.assertFalse(dialog.cards[0].check.isEnabled())
        self.assertTrue(dialog.cards[1].check.isChecked())
        self.assertEqual(dialog.commit.text(), "确认提交 1 条")
        new = self.record(b.note, b.menu_key, 56)
        with patch.object(api, "lookup", side_effect=[day, replace(day, records=(old, new))]), \
                patch.object(api, "graphql", return_value={"write":{"id":56}}) as graph:
            dialog.commit.click()
        self.assertEqual(dialog.sent.services, (new,))
        op, args = graph.call_args.args
        self.assertIn("insert_auth_crm_service_records_one", op)
        self.assertNotIn("update_", op)
        self.assertEqual(args["record"]["request_id"], b.menu_key)

    def test_same_message_different_export_ids_nickname_edits_and_progress(self):
        first = self.review(("上午 9：15", MENU))
        old, = batch.entries(first, self.day)
        day = replace(self.day, records=(self.record(old.note, old.menu_key),))
        again = self.review(("08:00", "早上好"), ("09:15", MENU.replace("\n", "\n\n")),
                            ("09:15", "米饭明天多带一碗"), sender="昵称已改变")
        again.edit(1, {"title":"标题已修改", "follow_up":"有补充"})
        again.confirm(1)
        e, = batch.entries(again, day)
        self.assertEqual(e.menu_key, old.menu_key)
        self.assertIn("#55", e.blocked)
        with patch.object(api, "write_records") as write, self.assertRaises(crm.CrmError):
            batch.submit(again, day, [batch.Selection(e, ())], {})
        write.assert_not_called()

    def test_same_minute_different_raw_menu_and_meal(self):
        lunch = MENU.replace("1日", "1日午餐")
        dinner = MENU.replace("1日", "1日晚餐")
        r = self.review(("09:15", lunch), ("09:15", dinner), ("09:15", MENU.replace("炒青菜", "青豆")))
        rows = batch.entries(r, self.day)
        self.assertEqual(len({e.menu_key for e in rows}), 3)
        self.assertIn("午餐", rows[0].note)
        self.assertIn("晚餐", rows[1].note)
        self.assertTrue(all(not e.blocked for e in rows))

    def test_duplicate_in_batch_and_scope(self):
        r = self.review(("09:15", MENU), ("上午9:15", MENU))
        a, b = batch.entries(r, self.day)
        self.assertFalse(a.blocked)
        self.assertIn("同一条菜单", b.blocked)
        self.assertEqual(self.dialog(r, self.day).commit.text(), "确认提交 1 条")
        self.assertEqual(a.menu_key, batch.entries(r, replace(self.day, group="改过的群名"))[0].menu_key)
        for day in (replace(self.day, lead=61), replace(self.day, date="2025-04-02")):
            self.assertNotEqual(a.menu_key, batch.entries(r, day)[0].menu_key)

    def test_explicit_append_remembers_origin_on_reexport(self):
        r = self.review(("上午9:15", MENU))
        old = self.record("原记录", "existing")
        day = replace(self.day, records=(old,))
        entry, = batch.entries(r, day)
        choice = batch.Selection(entry, (), old)
        note = batch.validate(day, choice)
        self.assertTrue(note.startswith(old.note + "\n"))
        updated = replace(old, note=note, version=2)
        after = replace(day, records=(updated,))
        with patch.object(api, "lookup", side_effect=[day, after]), \
                patch.object(api, "graphql", return_value={"write":{"returning":[{"id":55}]}}):
            batch.submit(r, day, [choice], {})
        again = self.review(("09:15", MENU), ("17:50", MENU), sender="其他昵称")
        a, b = batch.entries(again, after)
        self.assertTrue(a.blocked)
        self.assertFalse(b.blocked or b.review_id)

    def test_legacy_header_time_is_respected(self):
        raw = "\n".join((self.day.group, MENU, self.day.date))
        old = self.record("群聊导入 4月1日上午9:15 · 备餐\n原菜单", hashlib.sha256(raw.encode()).hexdigest())
        r = self.review(("09:15", MENU), ("下午5:35", MENU))
        a, b = batch.entries(r, replace(self.day, records=(old,)))
        self.assertTrue(a.blocked)
        self.assertFalse(b.blocked or b.review_id)

    def test_legacy_without_time_is_not_auto_submitted(self):
        r = self.review(("09:15", MENU))
        text = api.summary(r, 1)
        old = self.record(text, api.new_row(self.day, text, [])["request_id"])
        day = replace(self.day, records=(old,))
        d = self.dialog(r, day)
        card, = d.cards
        self.assertFalse(d.commit.isEnabled())
        self.assertTrue(card.entry.review_id)
        self.assertIn("默认跳过", card.entry.hint)
        card.check.click()
        self.assertTrue(d.commit.isEnabled())
        self.assertIsNone(card.selection().target)
        with self.assertRaises(crm.CrmError):
            batch.validate(day, batch.Selection(card.entry, (), old))

    def test_unknown_time_is_never_inferred_from_menu_or_export(self):
        r = self.review(("", MENU))
        a, = batch.entries(r, self.day)
        self.assertIn("时间未显示", a.note)
        day = replace(self.day, records=(self.record(a.note, a.menu_key),))
        self.assertTrue(batch.entries(r, day)[0].blocked)

    def test_wrong_request_id_not_accepted_as_receipt(self):
        r = self.review(("09:15", MENU))
        e, = batch.entries(r, self.day)
        wrong = replace(self.day, records=(self.record(e.note, "mismatch"),))
        with patch.object(api, "lookup", side_effect=[self.day, wrong]), \
                patch.object(api, "graphql", return_value={"write":{"id":55}}), \
                self.assertRaisesRegex(crm.CrmError, "尚未确认"):
            batch.submit(r, self.day, [batch.Selection(e, ())], {})

    def test_multiple_complete_direct_sources_in_one_model_entry(self):
        rows = intake.normalize([dict(sender="家属", time=t, text=MENU) for t in ("08:00", "18:00")])
        model = dict(category="备餐安排", source_ids=[1, 2], context_ids=[], follow_up="")
        output = intake.prepare("演示群", rows, {"summary":"备餐", "orders":[model]}, {})
        self.assertEqual([o["source_ids"] for o in output["orders"]], [[1], [2]])
        omitted = intake.prepare("演示群", rows, {"summary":"取消", "orders":[]}, {})
        self.assertEqual(omitted["orders"], [])

    def test_missing_timestamp_on_either_side_requires_review(self):
        with_clock = self.review(("上午9:15", MENU))
        unknown = self.review(("", MENU))
        for old, other in ((with_clock, unknown), (unknown, with_clock)):
            a, = batch.entries(old, self.day)
            day = replace(self.day, records=(self.record("其他服务", "other", 56),
                                             self.record(a.note, a.menu_key)))
            dialog = self.dialog(other, day)
            self.assertEqual(dialog.targets.currentRow(), 1)
            self.assertFalse(dialog.cards[0].check.isChecked())
            self.assertEqual(dialog.cards[0].entry.review_id, 55)
            self.assertFalse(dialog.commit.isEnabled())

    def test_same_text_same_clock_different_source_time_format(self):
        r = self.review(("2025年4月1日 下午5:35", MENU))
        entry, = batch.entries(r, self.day)
        self.assertIn("17:35", entry.note)
        day = replace(self.day, records=(self.record(entry.note, entry.menu_key),))
        again = self.review(("17：35", MENU))
        self.assertTrue(batch.entries(again, day)[0].blocked)
