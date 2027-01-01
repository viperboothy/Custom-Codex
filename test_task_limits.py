"""Disposable task budgets, interactive edits and provider limits. Never use a live account."""
from copy import deepcopy
import json
import time
import unittest
from unittest.mock import patch

import recovery
import task_control
import task_limits as caps
import test_queue_projects
import test_workspace
import workspace as w


def limits(left, weekly=80, reset=5000):
    return dict(allowed=left > 0, exhausted=left == 0, windows=[
        dict(minutes=300, left=left, reset=reset), dict(minutes=10080, left=weekly, reset=90000)])


def tokens(n=40, total=1040, turn="turn", thread="saved", **counts):
    usage = dict(last=dict(totalTokens=n, inputTokens=n-1, outputTokens=1, cachedInputTokens=0),
                 total=dict(totalTokens=total))
    usage["last"].update(counts)
    return dict(method="thread/tokenUsage/updated", params=dict(threadId=thread, turnId=turn, tokenUsage=usage))


class Limits(unittest.TestCase):
    def setUp(self):
        self.f = f = test_workspace.QueueTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.ws, self.j = f.ws, f.ws.jobs[0]
        self.j["thread"] = "saved"
        self.ws.limits = limits(70)
        self.ws.checked = time.time()

    def configure(self, **attrs):
        self.ws.change(dict(op="task_limits", id=self.j["id"], expected=task_control.revision(self.j), **attrs))

    def schedule(self):
        self.ws.schedule("ChatGPT")
        return self.ws.active

    def finish(self, *events, status="interrupted", answer=None):
        run = self.ws.active
        with patch.object(w, "Codex") as factory:
            client = factory.return_value
            client.run_model = "fixture"
            client.account_type.return_value = "chatgpt"
            client.start.return_value = "saved"
            client.limits.return_value = self.ws.limits
            client.call.return_value = {"turn": {"id": "turn"}}
            def stream():
                for event in events:
                    yield event() if callable(event) else event
                if answer:
                    yield dict(method="item/completed", params=dict(threadId="saved", turnId="turn",
                               item=dict(type="agentMessage", text=answer(run), phase="final_answer")))
                yield dict(method="turn/completed", params=dict(threadId="saved",
                           turn=dict(id="turn", status=status)))
            client.events.get.side_effect = stream()
            run.execute()
            self.assertIsNone(self.ws.active)
            return run

    def test_validation_and_no_mutation(self):
        before = self.ws.file.read_bytes()
        for bad in (dict(limitTokens=1.0),dict(limitTokens=-1),dict(limitTokens=True),
                    dict(limitTokens=2**31), dict(limitPercent=101),dict(limitPercent=-5),
                    dict(limitPercent="20"), dict(limitPercent=0.1), dict(limitUSD=1.111),
                    dict(limitUSD=float("nan")),dict(limitUSD=float("inf")),dict(limitUSD=1_000_001),
                    dict(limitUSD=True),dict(limitUSD=-1)):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.f.add(**bad)
                with self.assertRaises(ValueError):
                    self.configure(**bad)
                self.assertEqual(before, self.ws.file.read_bytes())
        self.assertEqual(len(self.ws.jobs),1)

    def test_token_stop_wins_even_with_an_active_paid_fallback(self):
        self.f.rules("reserve")
        self.ws._project_key = "fixture"
        self.ws.settings["reserve"] = 10
        self.configure(limitTokens=120, limitPercent=8, limitUSD=.05)
        self.assertEqual(self.schedule().source,"codex")
        run = self.finish(tokens(turn="previous"), tokens(thread="another"), tokens(),
                          tokens(), tokens(80,1120))
        self.assertIn("token", run.hold)
        self.assertEqual(self.j["codexTokens"],120)
        self.assertEqual(self.j["turnHistory"][-1]["tokens"],120)
        self.assertFalse(self.j["once"])
        self.assertEqual(self.j["state"],"Paused")
        self.ws.limits = limits(0)
        self.assertIsNone(self.schedule())
        self.assertFalse(self.ws.route(self.j).source)
        with self.assertRaisesRegex(ValueError, "limit"):
            self.ws.change(dict(op="run", id=self.j["id"]))
        self.configure(limitTokens=200)
        self.assertIsNone(self.schedule())
        self.assertEqual(self.j["state"],"Paused")
        self.ws.change(dict(op="run", id=self.j["id"]))
        self.assertEqual(self.schedule().source,"api")

    def test_no_double_count_reset_rollback_and_gaps(self):
        j = {}
        meter = caps.WindowMeter(limits(77, 42))
        for sample in (limits(74,41),limits(74,41),limits(75,41),limits(73,40)):
            meter.update(j, sample, now=4000)
        self.assertEqual(j["codexDrops"], {"300":4, "10080":2})
        self.assertEqual(caps.points(j),4)
        meter.update(j, limits(99,39,10000),now=5100)
        meter.update(j, limits(72,39,5000),now=5101)
        self.assertEqual(caps.points(j),5)
        # Spending in another window between turns is outside this task.
        meter = caps.WindowMeter(limits(30,20,10000))
        meter.update(j, limits(29,19,10000), now=7000)
        self.assertEqual(caps.points(j),6)
        self.assertFalse(meter.update(j,None))

    def test_live_account_event_wins_over_reserve_on_continuous_work(self):
        self.j = self.f.checklist_job()
        self.ws._project_key="fixture"
        self.f.rules("reserve")
        self.ws.settings["reserve"] = 65
        self.configure(limitPercent=5)
        self.assertEqual(self.schedule().source, "codex")
        def event(name):
            return dict(method="account/rateLimits/updated", params=dict(rateLimits=dict(limitId=name,
                   primary=dict(usedPercent=35,windowDurationMins=300,resetsAt=5000),
                   secondary=dict(usedPercent=22,windowDurationMins=10080,resetsAt=90000))))
        def before():
            self.assertFalse(self.ws.active.hold)
            return event("codex")
        run = self.finish(event("unrelated"), before)
        self.assertIn("percentage", run.hold)
        self.assertEqual(caps.points(self.j),5)
        self.assertEqual(self.j["approved"][1]["status"],"pending")
        self.assertEqual(self.j["state"],"Paused")
        for left in (65,0,98):
            self.ws.limits = limits(left)
            self.assertIsNone(self.schedule())
        self.assertNotIn("paidTurns",self.j)

    def test_active_cap_and_personal_reserve_in_same_monitor_sample(self):
        self.f.rules("reserve")
        self.ws._project_key="fixture"
        self.ws.settings["reserve"] = 65
        self.configure(limitPercent=5)
        self.schedule()
        def sample():
            self.ws.limits = limits(65,78)
            self.schedule()
            return tokens()
        run = self.finish(sample)
        self.assertIn("percentage", run.hold)
        self.assertEqual(self.j["state"], "Paused")
        self.assertIsNone(self.schedule())

    def test_cumulative_over_turns_then_completion_race_never_repeats(self):
        self.j = self.f.checklist_job()
        self.configure(limitTokens=70,limitPercent=6)
        self.schedule()
        answer = lambda run: "Verified\n" + run.marker
        self.finish(tokens(), status="completed", answer=answer)
        self.assertEqual(self.j["state"],"Queued")
        self.assertEqual(self.j["approved"][1]["status"],"completed")
        self.schedule()
        self.finish(tokens(30,1070), status="completed", answer=answer)
        self.assertEqual(self.j["codexTokens"], 70)
        self.assertTrue(self.j["limitComplete"])
        self.assertTrue(all(i["status"]=="completed" for i in self.j["approved"]))
        self.assertEqual(self.j["state"],"Paused")
        with self.assertRaisesRegex(ValueError, "finished"):
            self.ws.change(dict(op="run", id=self.j["id"]))
        self.configure(limitTokens=70, acceptComplete=True)
        self.assertEqual(self.j["state"],"Done")
        self.assertIsNone(self.schedule())
        self.assertEqual(self.j["runs"],2)

    def test_verified_item_preserved_and_remaining_work_paused(self):
        self.j = self.f.checklist_job()
        self.configure(limitTokens=30)
        self.schedule()
        self.finish(tokens(), status="completed", answer=lambda run: "Verified\n" + run.marker)
        self.assertFalse(self.j.get("limitComplete"))
        self.assertEqual([i["status"] for i in self.j["approved"]], ["completed","completed","pending"])
        self.assertEqual(self.j["state"], "Paused")
        self.assertIsNone(self.schedule())
        self.configure(limitTokens=0)
        self.assertIsNone(self.schedule())

    def test_paid_only_api_cost_exact_interrupt_unknown_and_other_tasks(self):
        self.f.rules("api_only")
        self.ws._project_key = "fixture"
        self.configure(limitUSD=.01)
        run = self.schedule()
        self.assertEqual(run.source, "api")
        self.finish(tokens(12000,12000,inputTokens=3000,outputTokens=9000))
        self.assertIn("budget",run.hold)
        self.assertEqual(self.j["state"],"Paused")
        self.assertGreater(self.j["spentMicros"],10_000)
        self.assertFalse(self.j.get("codexTokens") or caps.points(self.j))
        self.assertIsNone(self.schedule())
        self.configure(limitUSD=.5)
        self.assertIn("unpriced",self.j["limitReason"])
        self.ws.change(dict(op="task_spend", id=self.j["id"], dollars=.05))
        self.assertNotIn("limitReason",self.j)
        self.assertEqual(self.j["state"],"Paused")
        second = self.f.add(title="Next")
        self.assertIs(self.schedule().job,second)

    def test_paid_cap_unknown_costs_and_missing_rates_block_safely(self):
        self.f.rules("api_only")
        self.ws._project_key = "fixture"
        self.configure(limitUSD=.20)
        old = self.ws.settings["apiModel"]
        self.ws.settings["apiModel"] = "unpriced-test-model"
        self.assertFalse(self.schedule())
        self.assertIn("prices", self.ws.route(self.j).reason)
        self.ws.settings["apiModel"] = old
        self.schedule()
        self.finish(tokens(8,8,cachedInputTokens=50), status="interrupted")
        self.assertIn("unpriced", self.j["limitReason"])
        self.assertEqual(self.j["state"], "Paused")

    def test_disabling_resuming_and_reloading_preserve_usage(self):
        self.configure(limitUSD=2,limitPercent=4,limitTokens=70)
        self.schedule()
        self.finish(tokens(70,70))
        self.ws = w.Workspace()
        self.j = self.ws.jobs[0]
        self.assertEqual(caps.usage(self.j),(0,70,0))
        self.assertEqual(self.j["state"],"Paused")
        self.assertIn("limitTokens",recovery.identity(json.loads(self.ws.file.read_bytes()))["tasks"][0])
        self.assertIn("70/70",w.task_stats.report(self.j))
        self.ws.change(dict(op="duplicate",id=self.j["id"]))
        duplicate = self.ws.jobs[-1]
        self.assertEqual((duplicate["limitTokens"],duplicate["limitUSD"],duplicate["limitPercent"]),(70,2,4))
        self.assertEqual(caps.usage(duplicate),(0,0,0))
        self.assertFalse(duplicate.get("limitReason") or duplicate["once"] or duplicate["auto"])
        self.configure(limitTokens=0)
        self.assertEqual(caps.usage(self.j),(0,70,0))

    def test_missing_readings_need_review_before_another_turn(self):
        self.configure(limitTokens=100)
        self.schedule()
        self.finish(status="failed")
        self.assertTrue(self.j.get("missingTokens"))
        self.assertEqual(self.j["state"],"Paused")
        self.assertFalse(self.schedule())
        self.configure(limitTokens=100,acceptUnknown=True)
        self.assertFalse(self.j.get("missingTokens"))
        self.ws.change(dict(op="run",id=self.j["id"]))
        self.configure(limitPercent=4,limitTokens=0)
        self.schedule()
        def missing():
            self.ws.active.sample_allowance(None)
            return tokens()
        self.finish(missing)
        self.assertIn("incomplete",self.j["limitReason"])
        self.assertIsNone(self.schedule())

    def test_tightening_live_stop_stale_edit_and_failed_save(self):
        self.configure(limitTokens=80)
        run = self.schedule()
        run.turn = "turn"
        run.use_tokens(tokens()["params"]["tokenUsage"])
        previous = task_control.revision(self.j)
        before = deepcopy(self.j)
        with patch.object(self.ws,"save",side_effect=OSError("write failed")), self.assertRaises(OSError):
            self.configure(limitTokens=20)
        self.assertEqual(self.j,before)
        self.assertFalse(run.hold)
        self.configure(limitTokens=40)
        self.assertIn("token",run.hold)
        self.assertFalse(self.j.get("nextSettings"))
        with self.assertRaisesRegex(ValueError, "changed"):
            self.ws.change(dict(op="task_limits",id=self.j["id"],expected=previous,limitTokens=500))
        self.assertEqual(self.j["limitTokens"],40)

    def test_preexisting_spend_pauses_even_before_eligible_and_never_resets(self):
        self.j.update(codexDrops={"300":12}, codexTokens=800, queuedAt=time.time()-45)
        self.configure(limitPercent=10)
        self.assertEqual(self.j["state"], "Paused")
        self.assertGreaterEqual(self.j["waitingSeconds"],45)
        self.assertFalse(self.schedule())
        self.configure(limitPercent=0,limitTokens=800)
        self.assertIn("token",self.j["limitReason"])
        self.configure(limitPercent=0,limitTokens=900)
        self.assertEqual(self.j["state"], "Paused")
        self.assertIsNone(self.schedule())


class LimitWidgets(test_queue_projects.DesktopCase):
    def choose(self, control, *, cancel=False, decline=False, values=(5, 10000, 2.5)):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication
        from task_panel import TaskLimits
        result = []
        def fill():
            d = QApplication.activeModalWidget()
            if not isinstance(d, TaskLimits):
                if d:
                    d.reject()
                return
            for field, value in zip(d.boxes,values):
                field.setValue(value)
            result.append([s.text() for s in d.readings])
            if cancel:
                d.cancel_btn.click()
            else:
                d.save_btn.click()
            if d.isVisible() != decline or d.error.text():
                result.append(d.error.text())
            if d.isVisible():
                d.reject()
        QTimer.singleShot(0, fill)
        control.click()
        self.assertEqual(len(result),1,result)
        return result[0]

    def test_compact_queue_create_track_edit_cancel_and_reset(self):
        self.home.go(1)
        self.q.enabled.click()
        self.case.pump()
        f = self.form
        f.thread.select("thread")
        f.auto.setChecked(False)
        f.prompt.setPlainText("Build the test release")
        self.assertTrue(f.limits.button.isVisible())
        self.choose(f.limits.button, cancel=True)
        self.assertFalse(f.limits.values)
        self.choose(f.limits.button)
        self.assertIn("10,000", f.limits.button.toolTip())
        f.send.click()
        j, = self.ws.jobs
        self.assertEqual(caps.values(j),dict(limitPercent=5,limitTokens=10000,limitUSD=2.5))
        self.assertFalse(f.limits.values)
        self.assertTrue(self.q.limits.isVisible())
        j.update(codexTokens=9000, codexDrops={"300":4}, spentMicros=1200000)
        self.refresh()
        self.assertIn("9,000",self.q.limits.toolTip())
        used = self.choose(self.q.limits, values=(5,9000,2.5))
        self.assertIn("Limit reached",used[1])
        self.assertEqual(j["state"], "Paused")
        self.assertFalse(self.q.run.isEnabled())
        self.assertIn("Review",self.q.limits.text())
        with patch("task_panel.message",return_value=False):
            self.choose(self.q.limits,values=(5,0,2.5),decline=True)
        self.assertEqual(j["limitTokens"],9000)
        with patch("task_panel.message",return_value=True):
            self.choose(self.q.limits,values=(5,0,2.5))
        self.assertEqual(j["limitTokens"],0)
        self.assertNotIn("limitReason",j)
        self.assertEqual(j["state"],"Paused")
        self.assertFalse(self.ws.active)

    def test_usage_never_obscures_approval_or_limit_reason_on_resize(self):
        j = self.existing("Running")
        j.update(title="A long task name " * 15, limitPercent=100, limitTokens=2000000000,
                 limitUSD=1000000, codexTokens=1987654321, spentMicros=987654321000, waitingSince=time.time())
        self.move(self.remote)
        for width in (980, 1430, 980):
            self.case.win.resize(width, 700)
            self.refresh()
            line = self.q.reason
            self.assertTrue(line.text().startswith("Waiting for"))
            self.assertIn("approval", line.accessibleName())
            self.assertIn("1,987,654,321", line.toolTip())
            self.assertIn(j["folder"], line.toolTip())
            self.assertIn("…", self.q.caption.text())
            self.assertEqual(self.q.caption.toolTip(), j["title"])
        j.pop("waitingSince")
        self.refresh()
        self.assertTrue(line.text().startswith("Codex"))
        j.update(state="Paused", limitReason="Task Codex token limit reached")
        self.refresh()
        self.assertTrue(line.text().startswith("Task Codex"))
        self.assertIn("Review limits", line.accessibleName())

    def test_wizard_review_back_and_commit(self):
        from test_project_setup import fake_project
        box = self.case.wizard()
        box.save_btn.click()
        box.save_btn.click()
        box.queue.select("manual")
        self.choose(box.limits.button)
        box.prompt.setPlainText("Prepare the draft")
        box.save_btn.click()
        self.assertIn("10,000",box.review.toPlainText())
        box.back.click()
        self.assertEqual(box.limits.values["limitUSD"],2.5)
        box.save_btn.click()
        with patch("project_setup.matches",return_value=True), patch("project_setup.Codex") as factory:
            factory.return_value.projects.return_value = []
            factory.return_value.call.side_effect = fake_project
            box.save_btn.click()
            self.case.wait(lambda: not box.working)
        self.assertTrue(box.result(),box.error.text())
        job, = self.ws.jobs
        self.assertEqual(caps.values(job),box.limits.values)
        self.assertEqual(job["queueProject"],self.profile+"/project/native-project")
        self.assertFalse(job["auto"] or self.ws.active)

    def test_existing_task_settings_use_live_totals_and_do_not_restart(self):
        from model_ui import TaskModel
        from task_panel import TaskLimits
        job = self.existing("Running")
        self.ws.active = run = w.Run(self.ws, job)
        run.turn = "turn"
        try:
            d = TaskModel(self.home,self.q.selected)
            d.show()
            self.addCleanup(d.reject)
            self.choose(d.controls.limits)
            self.assertEqual(job["limitTokens"],10000)
            self.assertIs(self.ws.active,run)
            self.assertFalse(job.get("nextSettings"))
            dialog = TaskLimits(self.home,self.q.selected)
            self.addCleanup(dialog.reject)
            run.use_tokens(tokens(800,1000)["params"]["tokenUsage"])
            dialog.refresh()
            self.assertIn("9,200 left",dialog.readings[1].text())
            job["state"] = "Paused"
            dialog.refresh()
            self.assertFalse(dialog.save_btn.isEnabled())
        finally:
            self.ws.active = None

    def test_completed_turn_is_accepted_without_a_new_turn(self):
        job = self.existing()
        job.update(limitTokens=100,codexTokens=100,limitComplete=True,limitReason="Limit reached")
        self.refresh()
        self.assertFalse(self.q.run.isEnabled())
        self.choose(self.q.limits,values=(0,100,0))
        self.assertEqual(job["state"],"Done")
        self.assertFalse(self.ws.active)
