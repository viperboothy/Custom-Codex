"""3.0 regression cases using disposable accounts, clocks, folders and workers."""
from pathlib import Path
from unittest.mock import Mock, patch
from copy import deepcopy
import json
import os
import threading
import time
import unittest

import approval_policy as auth
import test_workspace
import workspace as w


class Queue(unittest.TestCase):
    def setUp(self):
        self.f = test_workspace.QueueTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.ws = self.f.ws
        self.job = self.ws.jobs[0]
        self.job.update(thread="saved")
        self.folder = self.f.folder

    def start(self):
        self.f.schedule(True)
        run = self.ws.active
        run.turn = "turn"
        run.client = Mock()
        return run


class Decisions(Queue):
    def setUp(self):
        super().setUp()
        self.run1 = self.start()
        self.params = dict(threadId="saved", turnId="turn", itemId="item", cwd=self.folder,
                           command="school-garden check local", startedAtMs=5)
        self.identity = auth.command_identity(self.run1, self.params)
        self.assertIsNotNone(self.identity)

    def prompt(self, scope, allow=True, command=None):
        run = self.run1
        result = []
        def call():
            try:
                result.append(run.approve("Command outside sandbox", "Preview", command=command or self.identity))
            except ValueError as e:
                result.append(str(e))
        t = threading.Thread(target=call, daemon=True)
        t.start()
        end = time.monotonic() + 2
        while not self.ws.approvals and t.is_alive() and time.monotonic() < end:
            time.sleep(0.003)
        self.assertTrue(self.ws.approvals)
        key = next(iter(self.ws.approvals))
        if scope == "cancel":
            run.cancel()
        else:
            self.ws.change(dict(op="answer", id=key, allow=allow, scope=scope, title="Garden check"))
        t.join(2)
        self.assertFalse(t.is_alive())
        return result[0]

    def test_new_request_and_deny_then_once(self):
        self.assertFalse(self.prompt("project", False))
        self.assertTrue(self.prompt("once"))
        self.assertFalse(list(auth.active_rules(self.run1)))
        self.assertEqual([row["outcome"] for row in self.ws.settings["approvalHistory"]], ["Denied", "Approved"])

    def test_run_grant_exact_and_discarded(self):
        self.assertTrue(self.prompt("run"))
        self.assertTrue(auth.matched(self.run1, self.identity))
        self.assertFalse(auth.matched(w.Run(self.ws, self.job), self.identity))
        self.assertNotIn(self.identity["digest"], self.ws.file.read_text())
        self.run1.request(dict(method="item/commandExecution/requestApproval", id=55,
                           params=dict(self.params, itemId="other", startedAtMs=70)))
        self.run1.client.send.assert_called_once_with(dict(id=55, result=dict(decision="accept")))
        self.assertEqual(self.ws.events[-1]["kind"], "Reused")
        self.assertEqual(self.run1.command_rules[self.identity["digest"]]["uses"], 1)

    def test_other_folder_command_profile_or_permissions_do_not_match(self):
        self.prompt("project")
        sub = Path(self.folder) / "nested"
        sub.mkdir()
        for detail in [dict(command="different"), dict(cwd=str(sub)), dict(environmentId="staging"),
                       dict(turnId="older"), dict(cwd=str(sub.parent.parent)), dict(threadId="different"),
                       dict(additionalPermissions={"extra": True}), dict(kind="network"),
                       dict(networkApprovalContext={"name": "other"}), dict(command=None)]:
            with self.subTest(detail):
                fingerprint = auth.command_identity(self.run1, dict(self.params, **detail))
                self.assertFalse(auth.matched(self.run1, fingerprint))
        self.job["profile"] = "different"
        self.assertIsNone(auth.matched(self.run1, self.identity))

    def test_saved_reopen_disable_rename_remove_reset(self):
        self.prompt("project")
        self.assertNotIn(self.params["command"], self.ws.file.read_text())
        ws = w.Workspace()
        run = w.Run(ws, ws.jobs[0])
        r = auth.matched(run, self.identity)
        self.assertEqual(r["label"], "Garden check")
        def manage(action, **opts):
            ws.change(dict(op="permissions", action=action, id=r["id"], **opts))
        manage("rename", title="Checks")
        self.assertEqual(r["label"], "Checks")
        manage("toggle")
        self.assertFalse(auth.matched(run, self.identity))
        manage("toggle")
        self.assertTrue(auth.matched(run, self.identity))
        manage("remove")
        self.assertFalse(auth.matched(run, self.identity))
        ws.active = run
        auth.save_rule(run, self.identity, "run", "temporary")
        manage("reset")
        self.assertFalse(list(auth.active_rules(run)))

    def test_ask_every_time_and_wait_override(self):
        self.prompt("run")
        self.ws.change(dict(op="permissions", action="configure", profile="ChatGPT",
                            folder=self.folder, mode="ask", timeout=0))
        self.assertFalse(auth.matched(self.run1, self.identity))
        self.assertEqual(auth.policy(self.ws, self.job)["timeout"], 0)
        self.assertTrue(self.prompt("once"))
        self.assertEqual(auth.remaining({"deadline": 0}), "Waiting for you")

    def test_expiration_is_not_denial(self):
        with patch.object(threading.Event, "wait", return_value=False) as wait:
            self.assertFalse(self.run1.approve("File change", "test"))
        wait.assert_called_once_with(110)
        self.assertEqual(self.ws.events[-1]["kind"], "Expired")
        self.assertFalse(self.ws.approvals)

    def test_cancellation_wakes_indefinite_review(self):
        self.job.update(unattended=True)
        self.assertIn("stopped", self.prompt("cancel"))
        self.assertFalse(self.ws.approvals)
        self.assertEqual(self.ws.settings["approvalHistory"][-1]["outcome"], "Cancelled")

    def test_sensitive_and_managed_requests_are_every_time(self):
        self.assertTrue(self.prompt("project"))
        for extra in (dict(kind="humanCommand"), dict(kind="writeStdin"),
                      dict(additionalPermissions={"fileSystem": {}}),
                      dict(networkApprovalContext={"host":"example.invalid"}),
                      dict(proposedNetworkPolicyAmendments=[{}])):
            self.assertIsNone(auth.command_identity(self.run1, dict(self.params, **extra)))

    def test_stop_disables_project_permissions(self):
        self.prompt("project")
        self.assertTrue(auth.matched(self.run1, self.identity))
        self.ws.change(dict(op="stop"))
        self.assertFalse(auth.matched(self.run1, self.identity))
        self.assertFalse(next(iter(self.ws.settings["commandPermissions"].values()))["enabled"])

    def test_remove_folder_forgets_grants_and_project_notes(self):
        from types import SimpleNamespace
        from deletion import _forget_project
        from project_spend import key
        self.prompt("project")
        self.ws.settings["releasePlans"] = {key(self.job): {"instructions": "demo"}}
        _forget_project(self.ws.settings, SimpleNamespace(profile=self.job["profile"], key="example",
            ident="project", kind="project", shared=[], paths=[self.folder]))
        self.assertFalse(self.ws.settings["commandPermissions"] or self.ws.settings["releasePlans"])

    def test_payment_and_desktop_are_independent(self):
        self.prompt("project")
        with patch.object(threading.Event, "wait", return_value=False):
            self.assertFalse(self.run1.approve("Charge", "test", payment=True))
            self.assertFalse(self.run1.approve("Desktop click", "test"))
        self.assertEqual(self.ws.settings["approvalHistory"][-1]["scope"], "once")

class TaskOperations(Queue):
    def change(self, op="configure", **kw):
        self.ws.change(dict(op=op, id=self.job["id"], **kw))

    def test_pause_after_turn_keeps_done_complete(self):
        self.job=self.f.checklist_job()
        self.f.schedule(True)
        active = self.ws.active
        self.change("pause_after")
        self.assertFalse(active.cancelled)
        self.f.finish_item()
        self.assertEqual(self.job["state"],"Paused")
        self.assertEqual(self.job["approved"][1]["status"],"completed")
        self.f.schedule(True)
        self.assertIsNone(self.ws.active)
        self.change("run")
        self.f.schedule(True)
        self.change("pause_after")
        self.f.finish_item()
        self.assertEqual(self.job["state"],"Done")
        self.assertEqual(len(self.job["turnHistory"]),2)

    def test_settings_wait_until_turn_boundary(self):
        self.job=self.f.checklist_job()
        self.f.schedule(True)
        self.change(auto=False, checkpoint=True, instructions="Verify all labels", taskPriority="High")
        self.assertTrue(self.job["auto"])
        self.assertFalse(self.job["checkpoint"])
        self.assertIn("nextSettings",self.job)
        self.assertNotIn("Verify all labels",self.f.finish_item())
        self.assertEqual(self.job["taskPriority"],"High")
        self.assertTrue(self.job["checkpoint"])
        self.assertFalse(self.job["auto"])
        self.f.schedule(True)
        self.assertIsNone(self.ws.active)
        self.change("run")
        self.f.schedule(True)
        self.assertIn("Verify all labels", self.f.finish_item())
        self.assertNotIn("instructions", self.job)
        self.assertEqual(self.job["state"],"Done")

    def test_long_running_job_new_instruction_is_a_manual_followup(self):
        self.start()
        self.change(instructions="Review later")
        status, _ = w.task_control.boundary(self.ws,self.job,"Done","Complete.")
        self.assertEqual(status,"Paused")
        self.assertNotIn("nextSettings",self.job)
        self.assertEqual(self.job["instructions"],"Review later")
        self.assertFalse(self.job["sent"])

    def test_last_checklist_item_holds_followup_without_restarting_completed_steps(self):
        self.job = self.f.checklist_job()
        self.f.rules("never")
        self.f.schedule(True)
        self.f.finish_item()
        self.f.schedule(True)
        self.change(instructions="List the files you edited")
        self.assertIn("Final test", self.f.finish_item())
        self.assertEqual(self.job["state"],"Paused")
        self.assertNotIn("continuous",self.job)
        self.assertTrue(all(i["status"]=="completed" for i in self.ws.settings["checklists"][self.f.key]))
        self.f.schedule(True)
        self.assertFalse(self.ws.active)
        self.change("run")
        self.f.schedule(True)
        prompt = self.f.finish_item()
        self.assertIn("List the files you edited",prompt)
        self.assertNotIn("Write sample",prompt)
        self.assertNotIn("CHECKLIST_DONE",prompt)
        self.assertEqual(self.job["state"],"Done")

    def test_stale_settings_or_permissions_are_rejected(self):
        self.start()
        self.change(taskPriority="High")
        with self.assertRaisesRegex(ValueError,"task changed"):
            self.change(expected=[1,0,"Running"],taskPriority="Low")
        self.f.rules("empty")
        state,msg = w.task_control.boundary(self.ws,self.job,"Queued","Next")
        self.assertEqual(state,"Review")
        self.assertIn("allowance",msg)
        self.assertNotIn("taskPriority",self.job)
        self.change("clear_changes")
        self.assertNotIn("nextSettings",self.job)
        with self.assertRaises(ValueError):
            self.change(expectedRule="never",payment="api_only")

    def test_held_task_honours_dependencies_and_rejects_cycles(self):
        b = self.f.add(title="Prerequisite",auto=False)
        self.change(dependsOn=[b["id"]])
        with self.assertRaisesRegex(ValueError, "depend"):
            self.ws.change(dict(op="configure", id=b["id"],dependsOn=[self.job["id"]]))
        with self.assertRaisesRegex(ValueError,"prerequisite"):
            self.ws.change(dict(op="remove",id=b["id"]))
        self.f.schedule(True)
        self.assertIsNone(self.ws.active)
        self.assertIn("Prerequisite", self.ws.route(self.job).reason)
        b["state"]="Done"
        self.f.schedule(True)
        self.assertIs(self.ws.active.job,self.job)

    def test_priority_override_and_duplicate_keep_permissions_separate(self):
        self.job.update(pc=True)
        other = self.f.add()
        self.ws.change(dict(op="configure",id=other["id"],taskPriority="High"))
        self.assertEqual(w.ordered(self.ws.jobs,self.ws.settings)[0]["id"],other["id"])
        self.change("duplicate")
        copy=self.ws.jobs[-1]
        self.assertFalse(copy["thread"] or copy["pc"] or copy["once"] or copy["auto"])
        self.assertEqual(copy["approvalPolicy"]["mode"],"ask")
        self.assertNotEqual(self.job["id"],copy["id"])

    def test_unattended_requires_auto_and_checkpoint(self):
        with self.assertRaises(ValueError):
            self.change(unattended=True,auto=False)
        with self.assertRaises(ValueError):
            self.change(unattended=True,auto=True,checkpoint=False)
        self.change(unattended=True,auto=True,checkpoint=True,reportEnabled=True)
        self.assertEqual(auth.policy(self.ws,self.job)["timeout"],0)
        self.change("auto")
        self.assertFalse(self.job["unattended"])

    def test_failed_test_prevents_checklist_advance(self):
        self.job=self.f.checklist_job()
        self.change(testCommand="python3 -m unittest",reportEnabled=True)
        self.f.schedule(True)
        self.assertIn("python3 -m unittest",self.f.finish_item())
        self.assertEqual(self.job["state"],"Review")
        self.assertEqual(self.job["approved"][1]["status"],"pending")
        self.assertIn("No matching successful test",self.job["lastReport"])

    def test_require_matching_test_after_file_edit(self):
        c = w.task_control
        self.change(testCommand="python3 -m unittest")
        result = dict(type="commandExecution", cwd=self.folder, status="completed",
                      command="/bin/bash -lc 'python3 -m unittest'",exitCode=0)
        for kw in [dict(command="another"),dict(cwd=self.folder+"/elsewhere")]:
            c.observe(self.job,dict(result,**kw),True)
            self.assertNotIn("testResult",self.job)
        c.observe(self.job,result,True)
        self.assertEqual(c.gate(self.job,"Done","ok")[0],"Done")
        item=dict(type="fileChange",changes=[dict(path="grow.py",kind=dict(type="add"))])
        c.observe(self.job,item,True)
        self.assertEqual(self.job["turnFiles"],{"grow.py":"Added"})
        self.assertEqual(c.gate(self.job,"Done","ok")[0],"Review")
        with self.assertRaises(ValueError):
            self.change(testCommand="npm test && another command")

    def test_repair_cannot_charge_api_or_exceed_limit(self):
        self.f.rules("empty")
        self.ws._project_key="test"
        self.change(auto=True,unattended=True,checkpoint=True,retryTests=True,testCommand="npm test",
                    maxFailures=2,maxFixes=1)
        self.job.update(testResult="Failed", source="codex")
        self.assertEqual(w.task_control.gate(self.job,"Done","Test")[0],"Queued")
        self.f.schedule(False)
        self.assertIsNone(self.ws.active)
        self.assertIn("included",self.ws.route(self.job).reason)
        self.job.update(testRepairs=1)
        self.assertEqual(w.task_control.gate(self.job,"Done","Test")[0],"Review")
        self.job.update(testRepairs=0,source="api",failureCount=0)
        self.assertEqual(w.task_control.gate(self.job,"Done","Test")[0],"Review")

    def test_paid_meter_and_reviewed_task_cost(self):
        self.change(limitUSD=.01)
        self.f.rules("api_only")
        self.ws._project_key="test"
        meter=w.project_spend.Meter(self.ws,self.job,self.ws.settings["apiModel"])
        meter.begin()
        self.assertIn("unpriced",self.ws.route(self.job).reason)
        meter.update(dict(last=dict(inputTokens=1000,cachedInputTokens=0,outputTokens=9000),
                          total=dict(totalTokens=10000)))
        meter.finish(True)
        self.assertIn("budget",self.ws.route(self.job).reason)
        self.change("task_spend",dollars=.005)
        self.assertEqual(self.ws.route(self.job).source,"api")
        self.assertIn("confirmed",w.task_stats.spend(self.job))

    def test_waiting_intervals_and_forecast_reset(self):
        self.job.update(startedAt=100,approvalSeconds=10,waitingSince=140)
        self.assertEqual(w.task_stats.durations(self.job,160),(30,30))
        for t,left in [(1000,84),(1200,80),(1400,76)]:
            self.ws.limits=dict(windows=[dict(left=left, minutes=300,reset=5000)])
            w.task_stats.limits(self.ws,t)
        self.assertIn("to reserve",w.task_stats.forecast(dict(settings=self.ws.settings,limits=self.ws.limits),1400))
        self.ws.limits["windows"][0]["left"]=99
        w.task_stats.limits(self.ws,1500)
        self.assertIn("Learning",w.task_stats.forecast(dict(settings=self.ws.settings,limits=self.ws.limits),1500))

    def test_stall_is_a_warning_never_a_duplicate_run(self):
        self.start()
        self.job["heartbeat"]=time.time()-1000
        w.task_stats.attention(self.ws)
        w.task_stats.attention(self.ws)
        self.assertEqual(sum(e["kind"]=="Check activity" for e in self.ws.events),1)
        self.assertEqual(self.job["runs"],1)
        w.task_stats.action(self.job)
        self.assertFalse(self.job["stalled"])

@unittest.skipUnless(os.environ.get("CC_TEST_QT")=="1","Isolated desktop required")
class Windows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import test_project_setup
        cls.fixture = test_project_setup.ProjectWidgets
        cls.fixture.setUpClass()

    def setUp(self):
        f=self.f=self.fixture()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.home,self.ws,self.folder,self.profile=f.home,f.ws,f.folder,f.profile
        self.chat=self.home.chat

    def queue(self, **extra):
        data=dict(op="add", title="Community garden", prompt="Test new seeds", folder=self.folder,
                  auto=False, pc=False, thread="thread")
        data.update(extra)
        self.ws.change(data)
        self.home.refresh()
        self.home.go(1)
        self.home.queue.select_latest()
        self.f.pump()
        return self.ws.jobs[-1]

    def test_exact_queue_choices_survive_switch_from_unrelated_chat(self):
        from models import visible_models
        from test_models import SAMPLE
        self.ws.catalog[self.profile]["models"]=visible_models(SAMPLE)
        self.home.refresh()
        self.home.go(3)
        self.chat.picker.model.select("example-two")
        self.assertEqual(self.chat.picker.value()["model"],"example-two")
        j=self.queue(model="example-one",effort="low",fallback="reserve",priority="High",
                     checkpoint=True,webCheck="index.html")
        self.home.queue.open_chat.click()
        self.f.pump()
        self.assertEqual(self.chat.picker.value(),dict(model="example-one",effort="low"))
        self.assertEqual(self.chat.payment.currentData(),"auto")
        self.assertEqual(self.chat.checks.value(),dict(checkpoint=True,webCheck="index.html"))
        self.assertFalse(self.chat.send.isEnabled() or self.chat.pc.isChecked())
        j["state"]="Done"
        self.ws.chat.loading=False
        self.home.refresh()
        self.chat.prompt.setPlainText("Verify next")
        self.chat.send.click()
        self.assertEqual(self.ws.active.job["selectedModel"],"example-one")
        self.assertEqual(self.ws.active.job["payment"],"auto")
        self.assertTrue(self.ws.active.job["checkpoint"])
        self.assertEqual(self.ws.active.job["webCheck"],"index.html")
        self.ws.stop_message()
        with patch("workspace.Codex") as client:
            self.ws.active.execute()
            client.assert_not_called()

    def test_no_model_bleed_to_distinct_saved_conversation(self):
        from models import visible_models
        from test_models import SAMPLE
        self.ws.catalog[self.profile]["models"]=visible_models(SAMPLE)
        self.ws.threads.append(dict(self.ws.threads[0],id="second"))
        self.home.refresh()
        self.home.open_chat(thread="thread")
        self.chat.picker.model.select("example-two")
        self.home.open_chat(thread="second")
        self.assertEqual(self.chat.picker.value()["model"],"")
        self.home.open_chat(thread="thread")
        self.assertEqual(self.chat.picker.value()["model"],"example-two")

    def test_saved_chat_add_other_profile_folder_confirmation(self):
        folder=Path(self.folder)/"plants"
        folder.mkdir()
        other="Other"
        self.ws.catalog[other]=dict(threads=[],projects=[dict(id="oregano",name="Plant library",
                                                      roots=[dict(path=str(folder))])])
        self.ws.catalog_revision+=1
        self.home.refresh()
        self.home.open_chat(thread="thread")
        self.chat.prompt.setPlainText("Keep draft")
        key=next(k for k,v in self.chat.track_choices.items() if v[2]=="Plant library")
        before=deepcopy(self.ws.settings["projects"])
        with patch("chat_ui.message",return_value=False):
            self.chat.project.select(key)
        self.assertNotIn(str(folder),self.ws.settings["addedProjects"].get(self.profile,[]))
        with patch("chat_ui.message",return_value=True):
            self.chat.project.select(key)
        self.assertEqual(self.ws.chat.folder,self.folder)
        self.assertEqual(self.ws.chat.thread,"thread")
        self.assertEqual(self.chat.project.currentText(),"Plant library")
        self.assertEqual(self.ws.settings["projects"],before)
        self.assertEqual(self.chat.prompt.toPlainText(),"Keep draft")
        self.assertEqual(self.ws.settings["profile"],self.profile)

    def test_nested_queue_folder_visible_in_saved_chat(self):
        sub=Path(self.folder)/"nested"
        sub.mkdir()
        self.ws.threads[0]["cwd"]=str(sub)
        self.ws.catalog_revision+=1
        self.home.refresh()
        self.home.open_chat(thread="thread")
        self.assertGreater(self.chat.project.findData("track/"+str(sub)),0)
        with patch("chat_ui.message",return_value=True):
            self.chat.project.select("track/"+str(sub))
        self.assertEqual(self.ws.chat.project,"folder/"+str(sub))
        self.assertEqual(self.ws.chat.folder,str(sub))

    def test_compare_queue_options_and_copy_without_sending(self):
        from chat_ui import QueueComparison
        job=self.queue(checkpoint=True,webCheck="index.html")
        self.home.queue.open_chat.click()
        self.f.pump()
        self.assertTrue(self.chat.queue_link.isVisible())
        self.chat.payment.select("codex")
        self.chat.prompt.setPlainText("Keep this message")
        self.chat.checks.reset({})
        d = QueueComparison(self.home)
        self.assertEqual(d.choice.currentData(),job["id"])
        d.save_btn.click()
        self.assertEqual(self.chat.prompt.toPlainText(),"Keep this message")
        self.assertTrue(self.chat.checks.value()["checkpoint"])
        self.assertEqual(self.chat.payment.currentData(),"auto")
        self.assertFalse(self.ws.active or self.ws.chat.paid_approval)
        d = QueueComparison(self.home)
        self.ws.change(dict(op="configure", id=job["id"], pc=True))
        d.save_btn.click()
        self.assertIn("changed",d.error.text())
        self.assertFalse(self.chat.pc.isChecked())
        d.reject()

    def test_configure_and_pause_active_turn(self):
        from model_ui import TaskModel
        j=self.queue(auto=True)
        self.ws.settings["enabled"]=True
        self.ws.schedule(self.profile)
        self.home.refresh()
        self.assertTrue(self.home.queue.model.isEnabled())
        d=TaskModel(self.home,self.home.queue.selected)
        d.controls.instructions.setPlainText("Check new labels")
        d.controls.away.setChecked(True)
        d.controls.milestone.setText("RC1")
        with patch("task_panel.message",return_value=True):
            d.save()
        self.assertFalse(d.error.text(),d.error.text())
        self.assertTrue(j["nextSettings"]["checkpoint"])
        self.assertEqual(j["nextSettings"]["approvalPolicy"]["timeout"],0)
        self.assertNotIn("instructions",j)
        self.ws.change(dict(op="pause_after",id=j["id"]))
        self.assertFalse(self.ws.active.cancelled)
        self.assertTrue(j["pauseAfter"])
        self.ws.active.cancel()
        self.ws.active.execute()
        self.assertEqual(j["state"],"Paused")
        self.assertEqual(j["milestone"],"RC1")
        self.assertTrue(j["unattended"])

    def test_approval_dialog_and_permission_centre(self):
        from home import Approve
        from approval_ui import ApprovalCentre
        self.queue(auto=True)
        self.ws.settings["enabled"]=True
        self.ws.schedule(self.profile)
        run=self.ws.active
        run.turn="one"
        ident=auth.command_identity(run,dict(threadId="thread",turnId="one",itemId="abc",
                                            command="npm test",cwd=self.folder))
        user=threading.Thread(target=run.approve,args=("Command outside sandbox","npm test"),kwargs=dict(command=ident),daemon=True)
        user.start()
        self.f.wait(lambda: bool(self.ws.approvals))
        centre=ApprovalCentre(self.home)
        self.assertEqual(centre.pending.count(),1)
        dialog=Approve(self.home,centre.request())
        self.assertEqual(dialog.scope.currentData(),"once")
        dialog.scope.select("project")
        dialog.rule_title.setText("Garden tests")
        dialog.save_btn.click()
        user.join(2)
        self.assertFalse(user.is_alive())
        centre.refresh()
        self.assertEqual(centre.rules.count(),1)
        self.assertIn("Approved",centre.history.toPlainText())
        centre.toggle.click()
        self.assertFalse(auth.matched(run,ident))
        centre.forget.click()
        self.assertEqual(centre.rules.count(),0)
        self.ws.active.cancel()
        self.ws.active.execute()

    def test_live_monitor_and_private_diagnostics(self):
        from monitor_ui import Monitor,diagnostics
        job=self.queue(auto=True)
        self.ws.settings["enabled"]=True
        self.ws.schedule(self.profile)
        self.home.refresh()
        dialog=Monitor(self.home,job["id"])
        dialog.show()
        self.addCleanup(dialog.close)
        self.assertIn("Running",dialog.summary[0].text())
        dialog.tabs.setCurrentIndex(1)
        self.assertIn(job["title"],dialog.detail.toPlainText())
        dialog.tabs.setCurrentIndex(4)
        self.assertEqual(json.loads(dialog.tech.toPlainText())["task_states"]["Running"],1)
        for x in (job["title"],job["prompt"],job["folder"],job["profile"]):
            self.assertNotIn(x,dialog.tech.toPlainText())
        self.ws.active.cancel()
        self.ws.active.execute()
        self.home.refresh()
        dialog.tabs.setCurrentIndex(0)
        self.assertEqual(dialog.summary[0].text(),"Paused")

    def test_milestone_review_and_instructions_in_chat(self):
        import project_health
        from models import turn_params
        health=project_health.Health(self.home,self.profile,self.folder)
        health.select_tab(4)
        m=health.milestones
        m.name.setText("2.0 RC1")
        m.instructions.setPlainText("Keep translations in sync")
        m.notes.setPlainText("Check the installer")
        m.fields["build"].setChecked(True)
        m.apply.click()
        health.select_tab(0)
        self.assertIn("[x]  Build verified",health.report.toPlainText())
        self.assertIn("Check the installer", health.report.toPlainText())
        j=self.queue(thread="")
        self.assertEqual(j["milestone"],"2.0 RC1")
        self.home.open_chat(folder=self.folder)
        self.chat.prompt.setPlainText("Check logs")
        self.chat.send.click()
        request=turn_params(self.ws.active.job,"t","Check logs","codex")
        self.assertIn("Keep translations in sync",request["input"][0]["text"])
        self.ws.active.cancel()
        self.ws.active.execute()
        health.reject()

    def test_templates_are_editable_and_start_nothing(self):
        from project_wizard import ProjectWizard
        d=ProjectWizard(self.home)
        for template in ["web","desktop","game","repository"]:
            d.template.select(template)
            with patch("ui_parts.message",return_value=True):
                d.apply_template.click()
            self.assertGreater(len(d.steps.toPlainText().splitlines()),2)
            self.assertEqual(d.queue.currentData(),"none")
            self.assertEqual(d.checks.verify.isChecked(),template=="web")
            self.assertFalse(self.ws.jobs or self.ws.active)
        self.assertEqual(d.folder_choice.currentData(),"existing")
        d.reject()

    def test_tray_shows_usage_requests_and_pause_after(self):
        job=self.queue(auto=True)
        self.ws.settings["enabled"]=True
        self.ws.schedule(self.profile)
        self.f.win.tick()
        self.assertIn("50%",self.f.win.tray_status.text())
        self.assertTrue(self.f.win.pause_action.isEnabled())
        self.f.win.pause_action.trigger()
        self.assertTrue(job["pauseAfter"])
        self.ws.active.cancel()
        self.ws.active.execute()
        self.f.win.tick()
        self.assertFalse(self.f.win.pause_action.isEnabled())

    def test_update_safely_widget_and_queue_copy(self):
        import recovery
        from recovery_ui import RecoveryCopies,UpdateSafely
        job=self.queue(auto=False)
        self.ws.change(dict(op="pause",id=job["id"]))
        with patch("updates.unpack",return_value=("3.1.0",{})):
            dialog=UpdateSafely(self.home,Mock(),b"signed")
            dialog.show()
            self.addCleanup(dialog.close)
            dialog.save_btn.click()
            self.f.wait(lambda:dialog.prepared)
            self.assertIn("Queue",dialog.log.toPlainText())
            self.assertFalse(self.ws.maintenance or self.ws.settings["enabled"])
            choices=RecoveryCopies(self.home)
            self.assertIn(job["title"],choices.info.toPlainText())
            self.assertTrue(recovery.expected(self.ws.file))
            choices.reject()

    def test_running_auto_button_changes_only_next_turn(self):
        j = self.queue(auto=True)
        self.ws.settings["enabled"] = True
        self.ws.schedule(self.profile)
        self.home.refresh()
        self.home.queue.auto.click()
        self.assertTrue(j["auto"])
        self.assertFalse(j["nextSettings"]["auto"])
        self.assertEqual(j["state"], "Running")
        self.ws.active.cancel()
        self.ws.active.execute()
        self.assertFalse(j["auto"])

    def test_review_after_update_does_not_start_work(self):
        from recovery_ui import RestartReview
        j = self.queue()
        self.ws.change(dict(op="pause",id=j["id"]))
        self.ws.recovery_notice="Verified saved tasks"
        self.home.refresh()
        dialog=RestartReview(self.home)
        self.assertIn(j["title"],dialog.details.toPlainText())
        dialog.save_btn.click()
        self.assertEqual(j["state"],"Paused")
        self.assertEqual(self.home.queue.selected["id"],j["id"])
        self.assertFalse(self.ws.active)

    def test_close_hides_but_confirmed_exit_and_restart_end_the_event_loop(self):
        import recovery_ui
        from PySide6.QtWidgets import QApplication
        win = self.f.win
        with patch.object(QApplication,"exit") as finish:
            win.close()
            finish.assert_not_called()
            self.assertFalse(win.ending)
            win.present()
            win.quit_requested()
            finish.assert_called_once_with(0)
            self.assertTrue(win.ending)
            win.ending = False
            finish.reset_mock()
            with patch("recovery_ui.message",return_value=True):
                self.assertTrue(recovery_ui.restart(self.home))
            self.f.pump()
            finish.assert_called_once_with(0)
            self.assertTrue(win.ending and win.restart)
            win.restart = False

    def test_recover_at_signin_only_after_review(self):
        import recovery
        job = self.queue()
        ws, win = self.ws, self.f.win
        owner, file = ws.owner, ws.file
        recovery.snapshot(ws, "Manual queue copy")
        win.finish_session()
        file.write_text("incomplete")
        with patch("application.message", return_value=False) as consent:
            win.connect_account(self.profile, owner, True)
            consent.assert_called_once()
        self.assertIsNone(win.ws)
        self.assertEqual(file.read_text(), "incomplete")
        with patch("application.message", return_value=True) as consent:
            win.connect_account(self.profile, owner, True)
            consent.assert_called_once()
        self.assertIsNotNone(win.ws)
        self.assertEqual(win.ws.jobs[0]["id"], job["id"])
        self.assertEqual(win.ws.jobs[0]["state"], "Review")
        self.assertFalse(win.ws.settings["enabled"] or win.ws.active)
        self.assertTrue(win.hosted.recovery_button.isVisible())

    def test_task_reports_and_resources_local(self):
        from monitor_ui import Monitor
        m=Monitor(self.home)
        m.show()
        self.addCleanup(m.close)
        m.tabs.setCurrentIndex(2)
        self.f.wait(lambda:m.counters is not None, timeout=12)
        self.assertGreater(m.processes.count(),0)
        m.sort.select("family")
        self.assertIn(os.getpid(),m.counters["family"])
        self.assertGreater(m.processes.count(),0)


class Backups(Queue):
    def test_before_update_held_and_verified(self):
        import recovery
        self.job["state"]="Paused"
        client=Mock()
        src = Path(self.folder)/"src"
        src.mkdir()
        self.job["folder"] = self.folder = str(src)
        (src/"test.py").write_text("print('demo')")
        with patch("updates.unpack",return_value=("3.1.0",{})):
            name,captured=recovery.prepare(self.ws,client,b"signed",[self.folder])
        self.assertEqual(captured[0]["count"],1)
        self.assertEqual(name,"3.1.0")
        self.assertFalse(self.ws.settings["enabled"])
        client.stage.assert_called_once_with(b"signed")
        state=json.loads(self.ws.file.read_text())
        with patch("locations.VERSION","3.1.0"):
            self.assertIn("Verified 1",recovery.verify_start(self.ws.file,state))
        self.assertEqual(state["jobs"][0]["state"],"Paused")
        self.assertFalse(recovery.marker(self.ws.file).exists())

    def test_private_storage_is_never_project_content(self):
        import project_history
        src = Path(self.folder) / "app"
        private = src / "settings"
        private.mkdir(parents=True)
        (private/"queue.json").write_text("{}")
        (src/"index.html").write_text("project")
        store = src.parent / "recovery"
        with patch("locations.STATE", private):
            data, skipped = project_history.scan(str(src),store)
            self.assertEqual(list(data), ["index.html"])
            self.assertEqual(skipped, 1)
            with self.assertRaises(ValueError):
                project_history.scan(str(private),store)

    def test_invalid_install_restores_dispatch_setting(self):
        import recovery
        client=Mock()
        client.stage.side_effect=ValueError("invalid update")
        with patch("updates.unpack",return_value=("3.1.0",{})), self.assertRaises(ValueError):
            recovery.prepare(self.ws,client,b"signed")
        self.assertTrue(self.ws.settings["enabled"])
        self.assertFalse(self.ws.maintenance or recovery.marker(self.ws.file).exists())

    def test_automatic_update_waits_until_next_launch_to_hold(self):
        import recovery
        with patch("updates.unpack",return_value=("3.1.0",{})):
            recovery.prepare(self.ws,Mock(),b"signed",automatic=True)
        self.assertTrue(self.ws.settings["enabled"])
        on_disk=json.loads(self.ws.file.read_text())
        with patch("locations.VERSION","3.1.0"):
            self.assertIn("Verified", recovery.verify_start(self.ws.file,on_disk))
        self.assertFalse(on_disk["settings"]["enabled"])

    def test_changed_conversation_holds_the_queue(self):
        import recovery
        with patch("updates.unpack",return_value=("3.1.0",{})):
            recovery.prepare(self.ws,Mock(),b"signed")
        state=json.loads(self.ws.file.read_text())
        state["jobs"][0]["thread"]="other"
        state["settings"]["enabled"]=True
        with patch("locations.VERSION","3.1.0"):
            self.assertIn("changed",recovery.verify_start(self.ws.file,state))
        self.assertFalse(state["settings"]["enabled"])

    def test_active_request_blocks_install(self):
        import recovery
        self.start()
        with patch("updates.unpack",return_value=("3.1.0",{})),self.assertRaises(ValueError):
            recovery.prepare(self.ws,Mock(),b"signed")
        self.assertFalse(self.ws.active.cancelled)

    def test_recover_bad_queue_without_auto_permission(self):
        import recovery
        self.job.update(nextSettings=dict(pc=True, auto=True, unattended=True), pendingRule="never")
        self.ws.settings.update(commandPermissions={"rule":{}},briefs={"external":"fixture"}, keyStorage={"fixture":True})
        before=recovery.snapshot(self.ws,"Ready")
        self.ws.file.write_text("broken file")
        self.assertEqual(recovery.recover(self.ws.file,before),1)
        restored=json.loads(self.ws.file.read_text())
        self.assertEqual(restored["jobs"][0]["state"],"Review")
        self.assertFalse(restored["jobs"][0]["auto"] or restored["settings"]["enabled"])
        self.assertNotIn("nextSettings", restored["jobs"][0])
        self.assertFalse(restored["settings"].get("briefs") or restored["settings"]["commandPermissions"])
        self.assertEqual(next(before.parent.glob("*.bak")).read_text(),"broken file")

    def test_corrupt_or_foreign_copy_never_overwrites(self):
        import recovery
        fresh=recovery.snapshot(self.ws,"Fresh")
        old=self.ws.file.read_bytes()
        with self.assertRaises(ValueError):
            recovery.load_point(self.ws.file.with_name("someone.json"),fresh)
        fresh.write_bytes(b"bad")
        with self.assertRaises(ValueError):
            recovery.recover(self.ws.file,fresh)
        self.assertEqual(self.ws.file.read_bytes(),old)

    def test_restart_interrupted_work_is_review_only(self):
        self.start()
        ws=w.Workspace()
        ws.schedule("ChatGPT")
        self.assertIsNone(ws.active)
        self.assertEqual(ws.jobs[0]["state"],"Review")
        self.assertTrue(ws.jobs[0]["recovered"])
