"""Exercise alert drafts, local review controls and simulated CRM writes without a network."""
from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QDoubleSpinBox, QLabel, QPushButton
from PySide6.QtCore import QTimer

import api_key
import crm
from work_orders import alerts, evidence_ui, followup as api, followup_batch as fb
from work_orders import intake, multi_review, photo_review
from work_orders.followup_ui import FollowupDialog
from work_orders.panel import OrderDialog
from work_orders.results_page import ResultsPage
from work_orders.review_store import Review
from work_orders.vitals import draft, reading


class ChatAlertsTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(api_key, "KEY_FILE", self.root / "credentials" / "wasu.key"))
        self.network = self.enterContext(patch("http.client.HTTPSConnection", side_effect=AssertionError))
        self.addCleanup(self.network.assert_not_called)
        self.day = api.Day("测试群", "2026-04-01", 99, 23, "示例", ())

    def review(self, texts, *, items=None, answer=None):
        rows = intake.normalize([dict(sender="群友", time=clock, text=text) for clock, text in texts])
        for m in rows:
            m["export_day"] = self.day.date
        data = (intake.prepare(self.day.group, rows, answer, {}) if answer is not None
                else intake.local_preview(self.day.group, rows))
        if items is None:
            items = photo_review.collect(rows, None)
        return Review.create(self.root, photo_review.complete(data, items))

    def confirm(self, review):
        for a in alerts.find(review.data):
            if not a.confirmed(review.data):
                review.review_alert(a.key)
        return [fb.Selection(e, ()) for e in fb.entries(review, self.day) if not e.blocked]

    def test_positive_examples(self):
        samples = [
            ("体温升高了", "体温变化"), ("奶奶又发烧了", "体温变化"),
            ("爷爷开始升温了", "体温变化"), ("体温比早上高了", "体温变化"),
            ("老人发热", "体温变化"), ("这菜不太好吃", "餐食反馈"),
            ("老人没有胃口", "食欲下降"), ("午饭只吃了两口", "食欲下降"),
            ("胃口不好", "食欲下降"), ("睡眠不好", "睡眠问题"),
            ("半夜醒来就睡不着", "睡眠问题"), ("昨晚一夜没合眼", "睡眠问题"),
            ("菜难吃", "餐食反馈"), ("这顿饭菜不合胃口", "餐食反馈"),
            ("菜太咸了", "餐食反馈"), ("饭菜里有异物", "餐食反馈"),
            ("奶奶不小心摔倒了", "跌倒受伤"), ("早上的药忘吃了", "用药问题"),
            ("老人头晕", "身体不适"), ("老人血压偏高", "血压心率反馈"),
            ("午饭还没送到", "送餐异常"), ("电话一直没人接", "联系异常"),
            ("差评", "服务反馈"), ("护工迟到", "服务反馈"), ("情绪低落", "情绪变化"),
        ]
        for text, kind in samples:
            with self.subTest(text=text):
                self.assertIn(kind, alerts.classify(text)[0])
        self.assertEqual(alerts.classify("睡不好，吃不下")[0], ("睡眠问题", "食欲下降"))

    def test_negative_examples(self):
        for text in ("饭菜很好吃", "晚上睡得很好", "胃口好转了", "睡眠已经恢复正常",
                     "菜并不难吃", "药没有漏服", "没有发热", "体温没有升高", "没有不舒服",
                     "不发热", "天气升温了", "不头晕", "没摔倒", "昨天没出现头晕", "没有说胃口不好", "不要太咸",
                     "如果发烧要通知", "请问老人发烧了吗？", "有没有漏吃药",
                     "注意预防跌倒", "手机发热", "饭菜没有送错", "明天做淡一点", "明天多带一碗饭",
                     "好的收到\n引用或附加内容　昨天头晕", "体温 36.6 ℃", "气温升高到38度"):
            with self.subTest(text=text):
                self.assertFalse(alerts.classify(text)[0])
        self.assertEqual(alerts.classify("没有发烧，但是胃口不好")[0], ("食欲下降",))

    def test_temperature_limit_text_photo_manual_and_edited_evidence(self):
        r = self.review([("08:01", "体温 37.2 ℃"), ("08:02", "体温 37.3 ℃"),
                         ("08:03", "[图片]"), ("08:04", "今天发烧了")],
                        items=[draft(1, reading(temperature=37.2), "文字"),
                               draft(2, reading(temperature=37.3), "文字"),
                               draft(3, reading(temperature=37.6), "图片")])
        flags = alerts.find(r.data)
        self.assertEqual([a.source for a in flags], [2, 3, 4])
        self.assertEqual(flags[0].text, "体温 37.3 ℃")
        self.assertIn("图片记录体温 37.6", flags[1].line)
        r.review_alert(flags[1].key)
        r.save_vital(2, 3, reading(temperature=38.0))
        self.assertFalse(fb.alert_count(r))
        with self.assertRaises(ValueError):
            r.review_alert(flags[1].key)
        alerts.set_limit(38.1)
        self.assertEqual(alerts.temperature_limit(), 38.1)
        self.assertEqual([a.source for a in alerts.find(r.data)], [4])
        r.save_vital(None, 1, reading(temperature=38.1))
        self.assertIn("手动记录体温 38.1", alerts.find(r.data)[0].line)
        self.assertTrue((self.root/"alerts.ini").exists())

    def test_pressure_thresholds_are_inclusive_independent_and_not_heart_rate(self):
        r = self.review([("08:00", "血压139/89，心率140"), ("08:01", "血压 140/89"),
                         ("08:02", "高压139，低压90"), ("08:03", "血压１４０／９０"),
                         ("08:04", "血压 170/100，复测血压 138/85")])
        flags = alerts.find(r.data)
        self.assertEqual([a.source for a in flags], [2, 3, 4, 5])
        self.assertEqual(flags[0].line, "08:01　血压提醒　血压 140/89（高压≥140）")
        self.assertIn("高压139，低压90（低压≥90）", flags[1].line)
        self.assertIn("高压≥140、低压≥90", flags[2].line)
        self.assertIn("170/100", flags[3].line)
        self.assertEqual(fb.alert_count(r), 0)
        self.assertEqual(alerts.find(Review.load(r.file).data), flags)

    def test_pressure_chat_only_and_model_cannot_bypass_numeric_threshold(self):
        texts = ["今天高压140", "低压 90 mmHg", "高压139", "舒张压89", "心率140",
                 "140是高血压吗？", "如果高压达到140", "低压90吗？", "目标高压140",
                 "血压139/89", "血压140/90吗？", "不是高压140", "血压正常\n引用或附加内容 高压150",
                 "今天收到\n引用或附加内容 血压150/100", "不是血压 142/91"]
        hints = [dict(source_id=i, category="血压心率反馈", quote=texts[i-1])
                 for i in (3, 4, 10)]
        r = self.review([(f"09:{i:02d}", text) for i, text in enumerate(texts)],
                        answer={"summary": "测试", "orders": [], "alerts": hints})
        self.assertEqual([a.source for a in alerts.find(r.data)], [1, 2])
        self.assertFalse(any(v["source_id"] <= 4 for v in r.data["vital_signs"]))

    def test_pressure_photo_manual_and_edited_readings_keep_day_and_customer(self):
        r = self.review([("08:01", "[图片]"), ("09:15", "复测")],
                        items=[draft(1, reading(140, 75, 37.5), "图片")])
        pressure, temp = alerts.find(r.data)
        self.assertEqual(pressure.text, "图片记录血压 140/75 mmHg（高压≥140）")
        self.assertEqual(temp.kind, "体温提醒")
        r.review_alert(pressure.key)
        r.save_vital(0, 1, reading(137, 80))
        self.assertFalse(alerts.find(r.data))
        self.assertEqual(fb.alert_count(r), 0)
        r.save_vital(None, 2, dict(reading(136, 90), lead_id=99,
                                  measured_at="2026-04-01T01:10:00+00:00"))
        flag, = alerts.find(r.data)
        self.assertEqual(flag.line, "09:10　血压提醒　手动记录血压 136/90 mmHg（低压≥90）")
        self.assertEqual((flag.measured_day, flag.lead), ("2026-04-01", 99))
        self.assertFalse(flag.confirmed(r.data))
        self.assertEqual(len(self.confirm(r)), 1)
        for day in (replace(self.day, date="2026-04-02"), replace(self.day, lead=42)):
            self.assertTrue(all(e.blocked for e in fb.entries(r, day)))

    def test_merged_photo_text_pressure_alert_is_once_in_daily_note(self):
        r = self.review([("09:30", "[图片]"), ("09:31", "高压140，低压90，心率75")])
        data = r.data
        data["messages"][0]["photo_sha256"] = "a" * 64
        data["vital_signs"] = photo_review.merge_vital_evidence(
            data["messages"], [draft(1, reading(140, 90, heart_rate=75), "图片"),
                               *data["vital_signs"]])
        flag, = alerts.find(data)
        self.assertEqual(flag.source, 1)
        self.assertIn("图文合并记录血压 140/90", flag.line)
        r = self.review([("10:15", "胃口不好"), ("09:30", "血压140/90"),
                         ("11:20", "血压135/90")])
        group, = fb.plan(r, self.day, self.confirm(r))
        note = group.change.note
        self.assertEqual(note.count("血压提醒"), 2)
        self.assertLess(note.index("09:30"), note.index("10:15"))
        self.assertLess(note.index("10:15"), note.index("11:20"))
        rec = api.Record(7, 23, "示例", 1, note, (), alerts.day_key(self.day))
        self.assertTrue(all(e.blocked for e in fb.entries(r, replace(self.day, records=(rec,)))))

    def test_grounded_paid_hints_ignore_invented_quotes_and_negative_context(self):
        hints = [{"source_id": 1, "category": "食欲下降", "quote": "筷子都没动"},
                 {"source_id": 2, "category": "体温变化", "quote": "发热"},
                 {"source_id": 3, "category": "跌倒受伤", "quote": "摔倒"},
                 {"source_id": 1, "category": "其他异常", "quote": "虚构的内容"},
                 {"source_id": 8, "category": "其他异常", "quote": "筷子都没动"},
                 {"source_id": 1, "category": "乱写", "quote": "筷子都没动"}]
        r = self.review([("09:01", "中午筷子都没动"), ("09:02", "并没有发热"),
                         ("09:03", "摔倒了吗？")],
                        answer={"summary": "示例", "orders": [], "alerts": hints})
        a, = alerts.find(r.data)
        self.assertEqual((a.kind, a.text), ("食欲下降", "中午筷子都没动"))
        self.assertFalse(fb.entries(r, self.day))

    def test_time_and_model_cannot_override_the_adjusted_limit(self):
        alerts.set_limit(37.8)
        hints = [{"source_id": 1, "category": "体温变化", "quote": "体温37.6"},
                 {"source_id": 2, "category": "食欲下降", "quote": "胃口很好"}]
        r = self.review([("08:01", "体温37.6"), ("09:02", "胃口很好"),
                         ("4月1日 下午3:32", "体温升高了")],
                        answer={"summary": "示例", "orders": [], "alerts": hints})
        choice, = self.confirm(r)
        self.assertFalse(choice.entry.blocked)
        self.assertEqual(choice.entry.note, "15:32　体温变化　体温升高了")

    def test_confirm_ignore_reload_and_stale(self):
        r = self.review([("08:00", "老人胃口差")])
        a, = alerts.find(r.data)
        r.review_alert(a.key, ignore=True)
        self.assertFalse(fb.entries(Review.load(r.file), self.day))
        r.review_alert(a.key, ignore=True)
        choices = self.confirm(r)
        self.assertEqual(fb.alert_count(Review.load(r.file)), 1)
        r.review_alert(a.key)
        with self.assertRaises(crm.CrmError):
            fb.submit(r, self.day, choices, {})

    def test_daily_sorted_note_real_serialization_and_duplicate(self):
        r = self.review([("下午1:05", "菜不好吃"), ("上午7:35", "老人头晕"),
                         ("上午7:35", "老人头晕"), ("14:10", "睡眠差")])
        choices = self.confirm(r)
        self.assertEqual(len(choices), 3)
        group, = fb.plan(r, self.day, choices)
        note = group.change.note
        self.assertEqual(note, "【群聊异常跟进】\n07:35　身体不适　老人头晕\n"
                         "13:05　餐食反馈　菜不好吃\n14:10　睡眠问题　睡眠差")
        rec = api.Record(7, 23, "示例", 1, note, (), alerts.day_key(self.day), "abnormal")
        after = replace(self.day, records=(rec,))
        with patch.object(api, "lookup", side_effect=[self.day, after]), \
                patch.object(api, "graphql", return_value={"write":{"id":7}}) as graph, \
                patch.object(api, "upload") as upload:
            sent = fb.submit(r, self.day, choices, {})
        self.assertEqual(sent.services, (rec,))
        self.assertFalse(sent.health)
        upload.assert_not_called()
        self.assertEqual(graph.call_args.args[1]["record"]["request_id"], rec.request)
        self.assertEqual(graph.call_args.args[1]["record"]["status"], "abnormal")
        self.assertTrue(all(e.blocked for e in fb.entries(r, after)))
        self.assertFalse(fb.appendable(after))
        again = self.review([("上午7:35", "老人头晕"), ("09:20", "午餐送错了")])
        self.confirm(again)
        old, new = fb.entries(again, after)
        self.assertTrue(old.blocked)
        with patch.object(api, "lookup", side_effect=[after, replace(after, records=(
                replace(rec, note=note.replace("\n13:05", "\n09:20　送餐异常　午餐送错了\n13:05"),
                        version=2),))]), \
                patch.object(api, "graphql", return_value={"write":{"returning":[{"id":7}]}}) as graph:
            updated = fb.submit(again, after, [fb.Selection(new, ())], {})
        self.assertEqual(updated.services[0].id, 7)
        self.assertNotIn("insert_", graph.call_args.args[0])
        self.assertEqual(graph.call_args.args[1]["before"], rec.note)
        self.assertEqual(graph.call_args.args[1]["changes"]["status"], "abnormal")

    def test_mixed_batch_marks_only_daily_alerts_and_preserves_other_statuses(self):
        day = self.day
        normal = api.Record(5, 23, "示例", 2, "工单", (), "order", "normal")
        # An alert created before the migration can still have the database default.
        old = replace(normal, id=6, note=alerts.HEADER + "\n08:00　睡眠问题　睡不好",
                      request=alerts.day_key(day))
        note = alerts.merged(old, ["09:20　血压提醒　血压140/85（高压≥140）"])
        for target in (None, old):
            with self.subTest(append=bool(target)):
                prepared = [(None, "测量　血压140/85", [], ""),
                            (normal, normal.note + "\n补充工单", [], ""),
                            (target, note, [], "")]
                result = {"row0": {"id": 7}, "row1": {"returning": [{"id": 5}]},
                          "row2": {"returning": [{"id": 6}]} if target else {"id": 6}}
                with patch.object(api, "graphql", return_value=result) as graph:
                    self.assertEqual(api._write(day, prepared, ()), ([7, 5, 6], []))
                args = graph.call_args.args[1]
                self.assertNotIn("status", args["entry0"])
                self.assertNotIn("status", args["changes1"])
                self.assertEqual(args["changes2" if target else "entry2"]["status"], "abnormal")
        photo_update = api._append_vars(day, normal, normal.note, ["image.jpg"])
        self.assertNotIn("status", photo_update["changes"])

    def test_alert_status_must_be_verified_on_readback(self):
        r = self.review([("09:20", "血压140/85")])
        choices = self.confirm(r)
        note = fb.plan(r, self.day, choices)[0].change.note
        lead = dict(service_group_name=self.day.group, owner_site_user_id=23, stage="active",
                    site_user=dict(id=23, status="active", real_name="示例"))
        empty = dict(lead=[lead], records=[])
        row = dict(id=7, actor_site_user_id=23, actor_name_snapshot="示例", version=1,
                   note=note, photos=[], deleted_at=None, request_id=alerts.day_key(self.day))
        for status in ("abnormal", "normal", None):
            record = dict(row, status=status) if status else row
            replies = [empty, {"write": {"id": 7}}, dict(lead=[lead], records=[record]), empty]
            with (self.subTest(status=status), patch.object(crm, "lookup", return_value=99),
                  patch.object(api, "graphql", side_effect=replies) as graph):
                if status == "abnormal":
                    sent = fb.submit(r, self.day, choices, {})
                    self.assertEqual(sent.services[0].status, "abnormal")
                else:
                    with self.assertRaisesRegex(crm.CrmError, api.UNCERTAIN):
                        fb.submit(r, self.day, choices, {})
                self.assertIn("request_id status", graph.call_args_list[2].args[0])
                self.assertEqual(sum(bool(c.kwargs.get("writing")) for c in graph.call_args_list), 1)

    def test_guards_foreign_dates_oversize_and_unrelated_notes(self):
        r = self.review([("08:30", "忘记吃药")])
        choice, = self.confirm(r)
        self.assertTrue(fb.entries(r, replace(self.day, date="2026-04-02"))[0].blocked)
        rec = api.Record(7, 23, "示例", 1, "工单原文\n忘记吃药", (), "not-an-alert")
        other = replace(self.day, records=(rec,))
        self.assertFalse(fb.entries(r, other)[0].blocked)
        with self.assertRaises(crm.CrmError):
            fb.plan(r, other, [replace(choice, target=rec)])
        for row in (replace(rec, request=alerts.day_key(self.day)),
                    replace(rec, actor=44, request=alerts.day_key(self.day), note=alerts.HEADER+"\n"+choice.entry.note)):
            self.assertTrue(fb.entries(r, replace(self.day, records=(row,)))[0].blocked)
        long = self.review([("08:30", "老人胃口差"+"很"*140), ("08:42", "饭菜难吃"+"啊"*125)])
        with self.assertRaisesRegex(crm.CrmError, "240"):
            fb.plan(long, self.day, self.confirm(long))

    def test_single_and_batch_preview_no_alerts_in_bulk_check(self):
        r = self.review([("09:30", "4月1日\n青菜\n主食：米饭\n辅食：玉米"),
                         ("09:30", "体温37.6"), ("09:32", "饭不好吃")])
        g = multi_review.Group(self.day.group, "99", rows=r.data["messages"], day=self.day.date)
        g.chats = [(m["sender"], m["time"], m["text"]) for m in g.rows]
        g.bind(r)
        page = ResultsPage(None, self.root, [g], {})
        self.addCleanup(page.close)
        self.assertEqual([a.kind for a in g.items], ["工单", "测量", "异常", "异常"])
        page.review_all.click()
        self.assertEqual(fb.alert_count(r), 0)
        page.item_checks[0, 2].click()
        page.item_checks[0, 3].click()
        page.open_item(0, 3)
        self.assertEqual(fb.alert_count(r), 2)
        day = replace(self.day, vital_times=("2026-04-01T09:30:00.000+08:00",))
        with patch.object(api, "lookup", return_value=day), patch.object(api, "write_records") as write:
            page.preview()
            self.assertTrue(page.commit.isEnabled(), page.message.text())
            self.assertIn("新建跟进 2 条", page.message.text())
            self.assertIn("血压表 1 条", page.message.text())
            self.assertIn(alerts.HEADER, page.cards[0][2].body.text())
            first, last = page.cards[0][-2:]
            self.assertIs(first.body, last.body)
            first.check.click()
            self.assertIn("饭不好吃", last.body.text())
            self.assertNotIn("37.6", last.body.text())
            first.check.click()
            page.cards[0][-1].check.click()
            self.assertNotIn("饭不好吃", page.cards[0][2].body.text())
            write.assert_not_called()
        panel = OrderDialog(None, self.root, recent=r.file.parent)
        self.addCleanup(panel.close)
        panel.alerts_tab.click()
        self.assertEqual(panel.right.currentWidget(), panel.alert_list)
        panel.locate_alert(3)
        self.assertTrue(panel.followup.isEnabled())
        dialog = FollowupDialog(panel)
        self.addCleanup(dialog.close)
        dialog.display_day(day)
        self.assertTrue(dialog.commit.isEnabled())
        self.assertIn("新建跟进 2 条", dialog.status.text())
        self.assertIn("饭不好吃", dialog.cards[2].body.text())
        self.assertIn("37.6", dialog.cards[0].body.text())
        self.assertNotIn(alerts.HEADER, dialog.cards[0].body.text())

    def test_edit_reminder_setting_in_dialog(self):
        labels = []
        def change():
            dlg = self.app.activeModalWidget()
            labels.extend(v.text() for v in dlg.findChildren(QLabel))
            dlg.findChild(QDoubleSpinBox).setValue(37.7)
            next(b for b in dlg.findChildren(QPushButton) if b.text()=="保存到本机").click()
        QTimer.singleShot(0, change)
        self.assertTrue(evidence_ui.reminder_settings(None))
        self.assertIn("高压 ≥ 140 或低压 ≥ 90 mmHg", labels)
        self.assertEqual(alerts.temperature_limit(), 37.7)
