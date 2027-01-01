"""Splitting a local task is one reviewed operation with no additional source dispatch."""
from copy import deepcopy
import os
import unittest
from unittest.mock import patch

import queue_policy
import recovery
import roadmap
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


@unittest.skipUnless(os.getenv("CC_TEST_QT")=="1","Requires private Qt")
class TeamDialog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_project_setup.ProjectWidgets.setUpClass()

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
