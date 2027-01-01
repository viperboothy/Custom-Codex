"""Splitting a local task is one reviewed operation with no additional source dispatch."""
from copy import deepcopy
import os
import unittest
from unittest.mock import patch

import queue_policy
import recovery
import roadmap
import task_control
import task_limits
import test_roadmap
import test_project_setup
from models import turn_params


class SplitTests(unittest.TestCase):
    def setUp(self):
        case = self.case = test_roadmap.ProjectBoard()
        self.addCleanup(case.doCleanups)
        case.setUp()
        ws = self.ws = case.ws
        self.folder = case.folders[0]
        self.key = case.key
        ws.settings.update(maxRunning=3)
        ws.change(dict(op="add", folder=self.folder, queueProject=self.key, auto=False, pc=False,
                       limitTokens=4000, title="Review layout", prompt="Assess keyboard and scaling."))
        self.job = ws.jobs[0]
        self.expected = queue_policy.selection_token(self.job,ws.settings)
        self.roles = [dict(role="Keyboard",work="Check keyboard",folder=self.folder,readOnly=True),
                      dict(role="Scale",work="Check sizes",folder=self.folder,readOnly=True)]

    def split(self,**updates):
        options = dict(key=self.key, ident=self.job["id"], expected=self.expected, roles=self.roles,
                       parallel=2, budget=3600, automatic=False)
        return roadmap.split_task(self.ws, **dict(options,**updates))

    def test_one_task_replaced_once_with_reviewed_manually_scheduled_roles(self):
        ids = self.split()
        self.assertEqual(len(ids),4)
        self.assertEqual(ids[-1],self.job["id"])
        self.assertEqual([j["id"] for j in self.ws.jobs], ids)
        self.assertEqual([j["boardStage"] for j in self.ws.jobs], ["lead","step","step","combine"])
        self.assertTrue(all(not j["once"] and not j["auto"] and not j["pc"] for j in self.ws.jobs))
        self.assertTrue(all(j["limitTokens"]==900 and self.job["prompt"] in j["prompt"] for j in self.ws.jobs))
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)
        self.assertEqual(recovery.read_queue(self.ws.file.read_bytes())["jobs"], self.ws.jobs)
        with self.assertRaises(ValueError): self.split()

    def test_unlimited_requires_explicit_choice_and_cannot_replace_existing_cap(self):
        for change in (dict(budget=0), dict(budget=0,no_limit=True), dict(budget=500,no_limit=True)):
            with self.assertRaises(ValueError):
                self.split(**change)
        self.split()
        item = next(iter(self.case.rows.values()))
        for limit, unlimited in ((0,True), (4500,False)):
            with self.assertRaises(ValueError):
                roadmap.raise_budget(self.ws,self.key,item,limit,no_limit=unlimited)
        self.assertEqual(item["budget"],3600)

    def test_unlimited_staged_team_keeps_daily_limit_reserve_and_approval(self):
        original = self.staged_checklist()
        ws = self.ws
        ws.settings.update(dailyTokens=1000, reserve=15)
        for limit,unlimited in ((0,False), (False,True), (0,1), (0,None), (100,True), (2,False)):
            with self.assertRaises(ValueError):
                self.split(budget=limit,no_limit=unlimited)
        self.split(budget=0,no_limit=True,automatic=True)
        item=next(iter(self.case.rows.values()))
        self.assertTrue(item["noLimit"])
        self.assertEqual(item["budget"],0)
        self.assertEqual((ws.settings["dailyTokens"],ws.settings["reserve"]), (1000,15))
        for role in ws.jobs[:4]:
            self.assertEqual(role["limitTokens"],0)
            self.assertEqual((role["payment"],role["pc"],role["approvalPolicy"]["mode"]),("legacy",False,"ask"))
        self.assertEqual(recovery.read_queue(ws.file.read_bytes())["jobs"],ws.jobs)
        saved=deepcopy(item)
        for value in (None,1,False,"yes"):
            item["noLimit"]=value
            with self.assertRaises(ValueError):
                roadmap.validate(ws.settings,ws.jobs)
            self.assertTrue(roadmap.hold(ws,ws.jobs[0]))
        item.update(saved)
        ws.schedule("Local")
        self.case.complete(ws.active,tokens=1400)
        self.assertEqual(ws.jobs[0].get("boardPending"),"Delegation")
        roadmap.confirm_step(ws,self.key,self.case.rows[item["id"]],ws.jobs[0]["id"],1,"Review",["One","Two"])
        ws.schedule("Local")
        self.assertFalse(ws.runs)
        self.assertEqual(ws.jobs[-1],dict(original,reviewTeam=item["id"]))

    def test_idle_team_limit_can_be_removed_and_restored_without_losing_reduced_shares(self):
        self.job.pop("limitTokens")
        self.expected=queue_policy.selection_token(self.job,self.ws.settings)
        self.split()
        ident=next(iter(self.case.rows))
        item=self.case.rows[ident]
        self.ws.jobs[2]["limitTokens"]=50
        with patch.object(self.ws,"save",side_effect=OSError("Full")), self.assertRaises(OSError):
            roadmap.raise_budget(self.ws,self.key,item,0,no_limit=True)
        self.assertEqual(self.case.rows[ident]["budget"],3600)
        self.assertEqual([j["limitTokens"] for j in self.ws.jobs],[900,900,50,900])
        roadmap.raise_budget(self.ws,self.key,item,0,no_limit=True)
        self.assertEqual([j["limitTokens"] for j in self.ws.jobs],[0,0,50,0])
        self.assertTrue(self.case.rows[ident]["noLimit"])
        with self.assertRaises(ValueError):
            roadmap.raise_budget(self.ws,self.key,item,4000)
        roadmap.raise_budget(self.ws,self.key,self.case.rows[ident],4000)
        self.assertEqual([j["limitTokens"] for j in self.ws.jobs],[1000,1000,50,1000])
        self.assertFalse(self.case.rows[ident].get("noLimit"))
        roadmap.validate(self.ws.settings,self.ws.jobs)

    def test_small_team_share_cannot_erase_an_explicit_role_cap(self):
        self.job.pop("limitTokens")
        self.expected = queue_policy.selection_token(self.job, self.ws.settings)
        self.split(budget=0, no_limit=True)
        ident = next(iter(self.case.rows))
        def change_team(amount):
            roadmap.raise_budget(self.ws, self.key, self.case.rows[ident], amount, no_limit=not amount)
        def change_role(amount):
            role = self.ws.jobs[1]
            self.ws.change(dict(op="task_limits", id=role["id"], expected=task_control.revision(role),
                                limitTokens=amount))
        change_role(125)
        change_team(400)
        self.assertEqual(self.ws.jobs[1]["limitTokens"], 100)
        saved = recovery.read_queue(self.ws.file.read_bytes())["jobs"][1]
        change_team(0)
        self.assertEqual(self.ws.jobs[1]["limitTokens"], 125)
        change_role(75)
        task_limits.recover_usage(saved, self.ws.jobs[1])
        self.assertEqual((saved["limitTokens"], saved["roleTokenLimit"]), (75,75))
        change_team(300)
        change_team(0)
        self.assertEqual(self.ws.jobs[1]["limitTokens"], 75)
        change_role(0)
        change_team(400)
        change_team(0)
        self.assertEqual(self.ws.jobs[1]["limitTokens"], 0)
        self.assertNotIn("roleTokenLimit", self.ws.jobs[1])

    def test_safe_parallel_readers_in_one_folder_and_one_combined_answer(self):
        ws = self.ws
        ws.set_project("Local",self.folder,"Normal","empty")
        self.expected = queue_policy.selection_token(self.job,ws.settings)
        self.split(automatic=True)
        ws.schedule("Local")
        self.assertEqual([r.job["boardStage"] for r in ws.runs],["lead"])
        lead=ws.active
        self.case.complete(lead,answer="Keyboard and scaling")
        ws.schedule("Local")
        self.assertFalse(ws.runs)
        item = self.case.rows[lead.job["boardTask"]]
        roadmap.confirm_step(ws,self.key,item,lead.job["id"],1,"Reviewed",["Keyboard","Scaling"])
        ws.schedule("Local")
        self.assertEqual(len(ws.runs),2)
        for i,run in enumerate(tuple(ws.runs)):
            self.assertEqual(run.job["chatMode"],"inspect")
            params=turn_params(run.job,"thread","Inspect","codex")
            self.assertEqual(params["sandboxPolicy"],dict(type="readOnly",networkAccess=False))
            self.case.complete(run,answer=f"Report {i}")
        ws.schedule("Local")
        self.assertEqual(ws.active.job["boardStage"],"combine")
        self.assertIn("Report 0",roadmap.prompt(ws,ws.active.job))
        self.assertIn("Report 1",roadmap.prompt(ws,ws.active.job))
        self.case.complete(ws.active)
        self.assertTrue(all(j["state"]=="Done" for j in ws.jobs))

    def test_write_roles_cannot_overlap_and_unrelated_tasks_never_share_folder(self):
        self.roles[1]["readOnly"]=False
        self.split(automatic=True)
        ws = self.ws
        ws.schedule("Local")
        lead=ws.active
        self.case.complete(lead)
        item=self.case.rows[lead.job["boardTask"]]
        roadmap.confirm_step(ws,self.key,item,lead.job["id"],1,"Checked",["Keys","Resize"])
        ws.schedule("Local")
        self.assertEqual(len(ws.runs),1)
        self.assertIn("Folder in use",queue_policy.conflict(ws,ws.jobs[2],"codex",{}))
        self.assertIn("Folder in use",queue_policy.conflict(ws,dict(ws.jobs[1],thread="",boardTask="other"),"codex",{}))

    def test_failed_save_preserves_original_queue_and_board(self):
        before=deepcopy((self.ws.jobs,self.ws.settings))
        with patch.object(self.ws,"save",side_effect=OSError("Full")):
            with self.assertRaises(OSError):self.split()
        self.assertEqual(before,(self.ws.jobs,self.ws.settings))

    def test_guardrails_and_changed_review(self):
        ws = self.ws
        original = self.job.copy()
        for change in (dict(state="Running"),dict(ownerHold=True),dict(continuous="key"),
                       dict(auto=True),dict(payment="api_only"),dict(runs=1),dict(sharedChat={"id":"batch"}),
                       dict(pc=True),dict(testCommand="python -m unittest"),dict(limitPercent=2)):
            self.job.clear()
            self.job.update(original,**change)
            with self.subTest(change=change),self.assertRaises(ValueError):
                self.split(expected=queue_policy.selection_token(self.job,ws.settings))
        self.job.clear()
        self.job.update(original)
        for change in (dict(budget=4200),dict(expected=()),dict(parallel=4),
                       dict(roles=self.roles[:1]),dict(roles=[self.roles[0]]*2),
                       dict(roles=[self.roles[0],dict(self.roles[1],folder="/moved")])):
            with self.subTest(change=change),self.assertRaises(ValueError):
                self.split(**change)
        self.assertEqual(ws.jobs,[original])
        self.assertFalse(self.case.rows)

    def test_read_only_assignment_cannot_be_promoted_by_queue_data(self):
        self.split()
        self.ws.jobs[1]["chatMode"]="development"
        self.assertTrue(roadmap.hold(self.ws,self.ws.jobs[1]))
        with self.assertRaises(ValueError):
            roadmap.validate(self.ws.settings,self.ws.jobs)

    def test_additional_instructions_and_worker_access_are_in_plan(self):
        self.job["instructions"] = "Keep keyboard support."
        with self.assertRaises(ValueError):
            self.split()
        self.expected = queue_policy.selection_token(self.job, self.ws.settings)
        self.roles[1]["readOnly"] = False
        self.split()
        for job in self.ws.jobs:
            self.assertIn("Keep keyboard support.", job["prompt"])
        self.assertIn("Keyboard (read only)", self.ws.jobs[0]["prompt"])
        self.assertIn("Scale (can edit)", self.ws.jobs[0]["prompt"])

    def test_closed_team_can_be_reused_as_an_ordinary_proposal(self):
        self.split()
        item = next(iter(self.case.rows.values()))
        roadmap.close_batch(self.ws, self.key, item)
        proposal = self.case.rows[item["id"]]
        self.assertEqual(proposal["status"], "Proposed")
        self.assertFalse(proposal.get("split"))
        self.assertFalse(proposal.get("readers"))
        self.assertFalse(self.ws.jobs)
        roadmap.validate(self.ws.settings,self.ws.jobs)

    def staged_checklist(self):
        steps = [dict(step=f"Finished {n}",status="completed") for n in range(14)]
        steps += [dict(step=step,status="pending") for step in ("Review the installer", "Test on hardware", "Publish")]
        self.ws.settings["checklists"][self.key] = deepcopy(steps)
        self.job.pop("limitTokens",None)
        self.job.update(state="Staged", auto=True, thread="conversation", runs=14, lastTurn="prior",
                        continuous=self.key, approved=steps, codexTokens=240, turnHistory=[{"tokens":240}])
        self.expected = queue_policy.selection_token(self.job,self.ws.settings)
        return deepcopy(self.job)

    def test_checklist_team_preserves_progress_and_holds_original_until_review(self):
        original = self.staged_checklist()
        ws = self.ws
        ids = self.split(automatic=True)
        self.assertNotIn(original["id"],ids)
        parent = next(j for j in ws.jobs if j["id"]==original["id"])
        item = self.case.rows[parent["reviewTeam"]]
        self.assertEqual(parent,dict(original,reviewTeam=item["id"]))
        self.assertEqual(recovery.read_queue(ws.file.read_bytes())["jobs"],ws.jobs)
        for j in roadmap.members(item,ws.jobs):
            self.assertIn("15 of 17",j["prompt"])
            self.assertIn("Review the installer",j["prompt"])
            self.assertNotIn("Test on hardware",j["prompt"])
            self.assertEqual(j["thread"],"")
            self.assertFalse(j.get("continuous"))
        self.assertIn("team",ws.route(parent).reason)
        self.assertIn("team",queue_policy.selection_hold(parent,"Local"))
        for op in ("run","remove","auto","duplicate"):
            with self.assertRaisesRegex(ValueError,"team"):
                ws.change(dict(op=op,id=parent["id"]))
        ws.schedule("Local")
        lead=ws.active
        self.case.complete(lead,answer="Check installer")
        item=self.case.rows[item["id"]]
        roadmap.confirm_step(ws,self.key,item,lead.job["id"],1,"Reviewed",["Read scripts","Read tests"])
        ws.schedule("Local")
        self.assertEqual(len(ws.runs),2)
        for run in tuple(ws.runs):
            self.case.complete(run)
        ws.schedule("Local")
        self.case.complete(ws.active)
        ws.schedule("Local")
        self.assertFalse(ws.runs)
        item=self.case.rows[item["id"]]
        roadmap.transition(ws,self.key,item,"Implemented","I reviewed the combined report")
        self.assertEqual(next(j for j in ws.jobs if j["id"]==original["id"]),original)
        self.assertEqual(ws.settings["checklists"][self.key],original["approved"])
        ws.schedule("Local")
        self.assertFalse(ws.runs)
        roadmap.validate(ws.settings,ws.jobs)

    def test_cancelling_assistance_restores_original_and_failed_save_is_atomic(self):
        original=self.staged_checklist()
        with patch.object(self.ws,"save",side_effect=OSError("No space")):
            with self.assertRaises(OSError):
                self.split()
        self.assertEqual(self.ws.jobs,[original])
        self.split()
        item=next(iter(self.case.rows.values()))
        with self.assertRaises(ValueError):
            self.split()
        broken=deepcopy(self.ws.jobs)
        next(j for j in broken if j["id"]==original["id"]).pop("reviewTeam")
        with self.assertRaises(ValueError):
            roadmap.validate(self.ws.settings,broken)
        roadmap.close_batch(self.ws,self.key,item)
        self.assertEqual(self.ws.jobs,[original])
        roadmap.validate(self.ws.settings,self.ws.jobs)

    def test_changing_the_checklist_invalidates_review_and_stops_dispatch(self):
        self.staged_checklist()
        self.ws.settings["checklists"][self.key][14]["step"]="Replacement"
        with self.assertRaisesRegex(ValueError,"checklist"):
            self.split()
        self.job["approved"]=deepcopy(self.ws.settings["checklists"][self.key])
        with self.assertRaisesRegex(ValueError,"changed"):
            self.split()
        self.expected=queue_policy.selection_token(self.job,self.ws.settings)
        ids=self.split(automatic=True)
        self.ws.settings["checklists"][self.key][14]["step"]="Revised"
        lead=next(j for j in self.ws.jobs if j["id"]==ids[0])
        self.assertIn("checklist",roadmap.hold(self.ws,lead))
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)

    def test_paused_partial_work_can_get_assistance_but_active_or_locked_work_cannot(self):
        self.job.pop("limitTokens",None)
        self.job.update(state="Paused",runs=1,thread="conversation",lastTurn="prior")
        for flag in (dict(state="Running"),dict(state="Queued",auto=True),dict(ownerHold=True),
                     dict(sharedChat={"id":"shared"}),dict(limitTokens=2000),dict(dependsOn=["unverified"])):
            self.assertTrue(roadmap.split_hold(self.ws,dict(self.job,**flag)))
        self.expected=queue_policy.selection_token(self.job,self.ws.settings)
        original=deepcopy(self.job)
        self.split()
        item=next(iter(self.case.rows.values()))
        self.assertIn("remaining work",item["details"])
        roadmap.close_batch(self.ws,self.key,item)
        self.assertEqual(self.ws.jobs,[original])


@unittest.skipUnless(os.getenv("CC_TEST_QT")=="1","Requires private Qt")
class TeamDialog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_project_setup.ProjectWidgets.setUpClass()

    def test_split_no_limit_is_visible_opt_in_and_remembers_amount(self):
        from queue_agents import SplitTask
        x=test_project_setup.ProjectWidgets()
        self.addCleanup(x.doCleanups)
        x.setUp()
        x.ws.change(dict(op="add",folder=x.folder,queueProject=x.dashboard.selection["key"],
                         auto=False,pc=False,title="Review",prompt="Inspect settings."))
        x.home.go(1)
        x.home.refresh()
        job=x.home.queue.selected
        capped=SplitTask(x.home,dict(job,limitTokens=10000))
        self.addCleanup(capped.close)
        self.assertFalse(capped.no_limit.isEnabled())
        box=SplitTask(x.home,job)
        self.addCleanup(box.close)
        box.show()
        x.pump()
        self.assertTrue(box.no_limit.visibleRegion().contains(box.no_limit.rect().center()))
        self.assertFalse(box.no_limit.isChecked() or box.save_btn.isEnabled())
        box.tokens.setValue(25000)
        box.no_limit.click()
        self.assertFalse(box.tokens.isEnabled())
        self.assertIn("reserve", box.summary.text().lower())
        box.no_limit.click()
        self.assertTrue(box.tokens.isEnabled())
        self.assertEqual(box.tokens.value(),25000)
        box.no_limit.click()
        box.save_btn.click()
        self.assertTrue(all(j["limitTokens"]==0 for j in x.ws.jobs))
        self.assertEqual(len(x.ws.jobs),4,box.error.text())
        self.assertFalse(x.ws.active)

    def test_split_through_dialog(self):
        from queue_agents import SplitTask
        x = test_project_setup.ProjectWidgets()
        self.addCleanup(x.doCleanups)
        x.setUp()
        project=x.dashboard.selection
        x.ws.change(dict(op="add",folder=x.folder,queueProject=project["key"],auto=False,
                         pc=False,title="Review build",prompt="Test navigation and layout."))
        x.home.go(1)
        x.home.refresh()
        box=SplitTask(x.home,x.home.queue.selected)
        self.addCleanup(box.close)
        box.show()
        x.pump()
        self.assertFalse(box.save_btn.isEnabled())
        box.tokens.setValue(10000)
        box.number.setValue(3)
        x.pump()
        self.assertTrue(box.save_btn.isEnabled(),box.error.text())
        self.assertTrue(box.save_btn.visibleRegion().contains(box.save_btn.rect().center()))
        box.save_btn.click()
        x.pump()
        self.assertEqual(len(x.ws.jobs),5,box.error.text())
        self.assertFalse(x.ws.settings["enabled"])
        self.assertFalse(x.ws.active)

    def test_queue_and_checked_row_open_next_checklist_step_directly(self):
        from PySide6.QtCore import QTimer
        from queue_agents import SplitTask
        from queue_selection import StartReview
        x = test_project_setup.ProjectWidgets()
        self.addCleanup(x.doCleanups)
        x.setUp()
        project=x.dashboard.selection
        key=project["key"]
        x.ws.change(dict(op="add",folder=x.folder,queueProject=key,auto=False,
                         pc=False,title="Continuous work",prompt="Check the current item."))
        steps=[dict(step="Previous step",status="completed"),dict(step="Current step",status="pending")]
        x.ws.settings["checklists"][key]=steps
        x.ws.jobs[0].update(continuous=key,approved=deepcopy(steps),state="Staged",auto=True,runs=1)
        x.home.go(1)
        x.home.refresh()
        q=x.home.queue
        q.select_job(x.ws.jobs[0]["id"])
        x.pump()
        seen=[]
        def cancel_team():
            box=x.home.active_dialog
            if isinstance(box,SplitTask):
                seen.append(box.job["id"])
                box.reject()
        for select in (False,True):
            q.table.set_selecting(select)
            if select:q.table.mark_all()
            x.pump()
            self.assertTrue(q.split_agents.isEnabled())
            self.assertTrue(q.split_agents.visibleRegion().contains(q.split_agents.rect().center()))
            QTimer.singleShot(0,cancel_team)
            q.split_agents.click()
            self.assertEqual(seen.pop(),x.ws.jobs[0]["id"])
        chooser=StartReview(x.home,q.jobs,"Project",False)
        self.addCleanup(chooser.close)
        chooser.show()
        x.pump()
        self.assertFalse(chooser.split_btn.isEnabled())
        chooser.mark_all(True)
        x.pump()
        self.assertTrue(chooser.split_btn.isEnabled())
        self.assertTrue(chooser.split_btn.visibleRegion().contains(chooser.split_btn.rect().center()))
        QTimer.singleShot(0,cancel_team)
        chooser.split_btn.click()
        self.assertEqual(seen.pop(),x.ws.jobs[0]["id"])
        chooser.close()
        q.table.set_selecting(False)
        box=SplitTask(x.home,q.selected)
        self.addCleanup(box.close)
        box.show()
        x.pump()
        self.assertIn("token",box.error.text())
        self.assertIn("2 of 2",box.brief.toPlainText())
        self.assertIn("Current step",box.brief.toPlainText())
        box.tokens.setValue(150000)
        self.assertTrue(box.save_btn.isEnabled(),box.error.text())
        self.assertFalse(box.auto.isEnabled())
        box.save_btn.click()
        x.home.refresh()
        x.pump()
        self.assertEqual(len(x.ws.jobs),5,box.error.text())
        original=x.ws.jobs[-1]
        q.select_job(original["id"])
        x.pump()
        self.assertEqual(q.split_agents.text(),"Review team…")
        from roadmap_ui import Board
        reviewed=[]
        def inspect(board):
            reviewed.append((board.item["id"],board.details.toPlainText()))
            return 0
        with patch.object(Board,"exec",inspect):
            q.split_agents.click()
        self.assertEqual(reviewed[0][0],original["reviewTeam"])
        self.assertIn("Original task on hold",reviewed[0][1])
        self.assertFalse(q.run.isEnabled())
        self.assertFalse(q.remove.isEnabled())
        self.assertIn("team",q.reason.full_text)
        self.assertFalse(x.ws.active)

    def test_split_from_task_picker_does_not_start_or_share_the_others(self):
        from queue_agents import SplitTask
        from queue_selection import StartReview
        from PySide6.QtCore import Qt
        x=test_project_setup.ProjectWidgets()
        self.addCleanup(x.doCleanups)
        x.setUp()
        key=x.dashboard.selection["key"]
        for title in ("Review", "Preserve"):
            x.ws.change(dict(op="add",folder=x.folder,queueProject=key,auto=False,pc=False,
                             title=title,prompt="Review small display."))
        other=deepcopy(x.ws.jobs[-1])
        x.home.refresh()
        q=x.home.queue
        x.home.go(1)
        q.table.set_grouped(True)
        x.pump()
        q.table.selectRow(next(iter(q.table.records.headings)))
        x.pump()
        self.assertTrue(q.split_agents.isEnabled())
        choices=[]
        def inspect(box):
            choices.append(len(box.jobs))
            return 0
        with patch.object(StartReview,"exec",inspect):
            q.split_agents.click()
        self.assertEqual(choices,[2])
        chooser=StartReview(x.home,q.jobs,"Project")
        self.addCleanup(chooser.close)
        self.assertFalse(chooser.split_btn.isEnabled())
        chooser.mark_all(False)
        row=next(i for i,j in enumerate(q.jobs) if j["title"]=="Review")
        chooser.items.item(row).setCheckState(Qt.CheckState.Checked)
        def create(dialog):
            dialog.tokens.setValue(10000)
            dialog.save_btn.click()
            return dialog.result()
        with patch.object(SplitTask,"exec",create):
            chooser.split_btn.click()
            x.pump()
        self.assertEqual(len(x.ws.jobs),5)
        self.assertEqual(x.ws.jobs[-1],other)
        self.assertEqual(q.selected["boardStage"],"lead")
        self.assertFalse(x.ws.active)
