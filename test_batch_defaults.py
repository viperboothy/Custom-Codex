"""Project queue preferences apply only to the reviewed tasks, never to the live account."""
from copy import deepcopy
import os
import unittest
from unittest.mock import patch

import batch_defaults as defaults
import queue_policy
import recovery
import roadmap
import test_project_setup
import test_roadmap
import test_speed


def setup_models(ws):
    models = ws.catalog[ws.settings["profile"]]["models"] = test_speed.catalogue()
    model = next(iter(models))
    return dict(model=model, effort=next(iter(models[model]["efforts"]), ""), speed="priority", workers=3)


class Defaults(unittest.TestCase):
    def setUp(self):
        fixture = self.fixture = test_roadmap.ProjectBoard()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.ws, self.key, self.folder = fixture.ws, fixture.key, fixture.folders[0]
        self.pref = setup_models(self.ws)
        self.ws.settings.update(maxRunning=2, enabled=False)

    def add(self, **kwargs):
        data = dict(op="add", folder=self.folder, queueProject=self.key, auto=False, pc=False,
                    title="Review interface", prompt="Inspect the controls.")
        self.ws.change(dict(data, **kwargs))
        return self.ws.jobs[-1]

    def request(self, *jobs, values=None, **opts):
        settings = self.ws.settings
        return dict(dict(op="batch_defaults", key=self.key, values=values or self.pref, future=True,
                         previous=defaults.read(settings,self.key),
                         selection=[queue_policy.selection_token(j,settings,owner=self.key) for j in jobs]), **opts)

    def test_selected_and_future_teams_survive_restart_and_never_start_unreviewed(self):
        first, second, keep = self.add(auto=True), self.add(limitTokens=4000), self.add()
        original = deepcopy(keep)
        self.ws.change(self.request(first, second))
        self.assertEqual(keep, original)
        self.assertEqual(defaults.read(self.ws.settings,self.key), self.pref)
        self.assertEqual(second["limitTokens"], 4000)
        self.assertEqual(self.ws.settings["maxRunning"], 2)
        new = self.add(auto=True)
        inferred = self.add(queueProject=None)
        for item in (first, second, new, inferred):
            self.assertEqual((item["state"],item["teamWorkers"],item["speed"]),("Staged",3,"priority"))
            self.assertEqual(item["selectedModel"],self.pref["model"])
            self.assertFalse(item["once"])
        self.ws.settings["enabled"] = True
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)
        for op in (dict(op="run",id=first["id"]),
                   dict(op="start_selected",selection=[queue_policy.selection_token(first,self.ws.settings)])):
            with self.assertRaisesRegex(ValueError,"team"):
                self.ws.change(op)
        self.ws.save()
        disk = recovery.read_queue(self.ws.file.read_bytes())
        self.assertEqual(disk["jobs"],self.ws.jobs)
        self.fixture.reopen()
        self.assertEqual(defaults.read(self.fixture.ws.settings,self.key),self.pref)
        self.assertEqual(self.fixture.ws.jobs[0]["teamWorkers"],3)

    def test_single_task_override_and_reset_keep_other_preferences_and_starts(self):
        self.ws.change(self.request())
        first = self.add(auto=True)
        solo = self.add(model="",workers=1,auto=False)
        self.assertNotIn("teamWorkers",solo)
        self.assertFalse(solo.get("selectedModel"))
        self.ws.change(self.request(first,values=dict(self.pref,workers=1),future=False))
        self.assertEqual(first["state"],"Staged")
        self.assertNotIn("teamWorkers",first)
        self.assertTrue(first["auto"])
        self.assertEqual(self.add()["teamWorkers"],3)
        self.ws.change(self.request(values=defaults.empty()))
        self.assertNotIn(self.key,self.ws.settings.get("batchDefaults",{}))
        self.assertNotIn("teamWorkers",self.add())
        self.assertEqual(first["speed"],"priority")

    def test_wrong_or_hidden_project_unlinked_and_paid_only_are_isolated(self):
        self.ws.change(self.request())
        self.ws.catalog["Local"]["projects"].append(dict(id="other",name="Local project",roots=[]))
        for j in (self.add(queueProject=""),self.add(queueProject="Local/project/other")):
            self.assertFalse(j.get("teamWorkers") or j.get("selectedModel"))
            with self.assertRaises(ValueError):
                self.ws.change(self.request(j))
        self.ws.settings["hiddenProjects"].append(self.key)
        with self.assertRaises(ValueError):
            self.ws.change(self.request())
        self.assertNotIn("teamWorkers", self.add(queueProject=None))

    def test_stale_review_write_failure_and_duplicate_tokens_cannot_apply_part_of_a_batch(self):
        a,b=self.add(),self.add()
        for mutate in (dict(state="Running"),dict(state="Done"),dict(editVersion=4),dict(ownerHold=True),
                       dict(state="Staged",reviewTeam="id"),dict(speed="default"),dict(boardTask="other"),
                       dict(nextSettings={"auto":True}),dict(payment="api_only")):
            request = self.request(a,b)
            old = deepcopy(b)
            b.update(mutate)
            with self.assertRaises(ValueError):
                self.ws.change(request)
            b.clear()
            b.update(old)
            self.assertNotIn("teamWorkers",a)
        with self.assertRaises(ValueError):
            self.ws.change(self.request(a,a))
        previous = deepcopy((self.ws.jobs,self.ws.settings,self.ws.events))
        with patch.object(self.ws,"save",side_effect=OSError("disk full")),self.assertRaises(OSError):
            self.ws.change(self.request(a,b))
        self.assertEqual(previous,(self.ws.jobs,self.ws.settings,self.ws.events))
        stale = self.request(a)
        self.ws.change(self.request(values=dict(self.pref,workers=2)))
        with self.assertRaises(ValueError):
            self.ws.change(stale)

    def test_unavailable_choices_and_invalid_workers_fail_closed(self):
        for bad in (dict(speed="ultrafast"),dict(model="other"),dict(workers=9),dict(workers=False),
                    dict(workers=0),dict(workers="3"),dict(effort="made-up"),dict(pc=True)):
            with self.assertRaises(ValueError):
                self.ws.change(self.request(values=dict(self.pref,**bad)))
        self.ws.change(self.request())
        self.ws.catalog["Local"]["models"]={}
        with self.assertRaises(ValueError):
            self.add()
        self.assertFalse(self.ws.jobs)

    def test_prepared_team_uses_reviewed_speed_on_lead_workers_and_result(self):
        self.ws.change(self.request())
        job=self.add(limitTokens=1300)
        roles=[dict(role=f"Worker {n}", work=f"Check {n}", readOnly=True, folder=self.folder,
                    model=self.pref["model"]) for n in range(3)]
        ids=roadmap.split_task(self.ws,self.key,job["id"],queue_policy.selection_token(job,self.ws.settings),
                               roles,2,1250,False)
        self.assertEqual(len(ids),5)
        for j in self.ws.jobs:
            self.assertFalse(j.get("teamWorkers"))
            self.assertEqual(j["speed"],"priority")
            self.assertEqual(j["limitTokens"],250)
            self.assertFalse(j["auto"] or j["once"])
        self.assertEqual(self.ws.jobs[0]["boardGate"],"Delegation")
        self.assertEqual(recovery.read_queue(self.ws.file.read_bytes())["jobs"],self.ws.jobs)

    def test_roadmap_work_inherits_model_settings_without_nested_teams(self):
        self.ws.change(self.request())
        goal=self.fixture.goal()
        self.fixture.enqueue(goal,automatic=False,model=self.pref["model"])
        self.assertEqual(len(self.ws.jobs),2)
        self.assertTrue(all(j["speed"]=="priority" and j.get("boardTask")==goal
                            and not j.get("teamWorkers") for j in self.ws.jobs))

    def test_solo_release_keeps_manual_start_and_reset_does_not_authorise_work(self):
        import task_control
        self.ws.change(self.request())
        task=self.add(auto=True)
        self.ws.settings["enabled"]=True
        token=task_control.revision(task)
        self.ws.change(dict(op="single_agent",id=task["id"],expected=token))
        self.assertEqual(task["state"],"Staged")
        self.assertNotIn("teamWorkers",task)
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)
        with self.assertRaises(ValueError):
            self.ws.change(dict(op="single_agent",id=task["id"],expected=token))
        self.ws.change(dict(op="run",id=task["id"]))
        self.assertTrue(task["once"])

    def test_read_queue_rejects_invalid_review_holds_and_damaged_preferences(self):
        import json
        self.ws.change(self.request())
        self.add()
        valid=recovery.read_queue(self.ws.file.read_bytes())
        for field,value in (("teamWorkers",1),("teamWorkers",9),("once",True),("state","Queued")):
            bad=deepcopy(valid)
            bad["jobs"][0][field]=value
            with self.assertRaises(ValueError):
                recovery.read_queue(json.dumps(bad).encode())
        valid["settings"]["batchDefaults"][self.key]["workers"]=True
        with self.assertRaises(ValueError):
            recovery.read_queue(json.dumps(valid).encode())

    def test_recovery_keeps_team_review_held_until_an_individual_decision(self):
        import task_control
        self.ws.change(self.request())
        self.add(auto=True)
        path=recovery.save_point(self.ws.file,"Before review")
        recovery.recover(self.ws.file,path)
        restored=recovery.read_queue(self.ws.file.read_bytes())
        self.assertFalse(restored["settings"]["enabled"])
        job=restored["jobs"][0]
        self.assertEqual(job["teamWorkers"],3)
        self.assertTrue(job["recovered"])
        self.assertFalse(job["auto"] or job["once"])
        self.fixture.reopen()
        ws=self.fixture.ws
        with self.assertRaisesRegex(ValueError,"team"):
            ws.change(dict(op="run",id=job["id"]))
        with self.assertRaisesRegex(ValueError,"team"):
            ws.change(dict(op="auto",id=job["id"]))
        ws.change(dict(op="single_agent",id=job["id"],expected=task_control.revision(job)))
        self.assertNotIn("teamWorkers",ws.jobs[0])
        self.assertEqual(ws.jobs[0]["state"],"Review")

    def test_changed_speed_catalogue_requires_review_before_splitting(self):
        self.ws.change(self.request())
        job=self.add()
        self.ws.catalog["Local"]["models"][self.pref["model"]]["speeds"]={}
        roles=[dict(role=f"Role {n}",work=f"Review {n}",readOnly=True,folder=self.folder,
                    model=self.pref["model"]) for n in range(3)]
        with self.assertRaisesRegex(ValueError,"speed"):
            roadmap.split_task(self.ws,self.key,job["id"],queue_policy.selection_token(job,self.ws.settings),
                               roles,2,2000,False)
        self.assertEqual(self.ws.jobs,[job])
        self.assertFalse(self.fixture.rows)

    def test_checklists_and_tools_need_individual_team_review(self):
        self.ws.change(self.request())
        self.assertNotIn("teamWorkers",self.add(pc=True))
        with self.assertRaises(ValueError):
            self.add(pc=True,workers=3)
        self.assertEqual(len(self.ws.jobs),1)
        steps=[dict(step="Review offline",status="pending")]
        self.ws.settings["checklists"][self.key]=steps
        held=self.add(continuous=self.key,approved=steps,auto=True)
        self.assertNotIn("teamWorkers",held)
        self.assertEqual(held["approved"],steps)

    def test_worker_count_respects_the_existing_token_ceiling(self):
        limited = self.add(limitTokens=4)
        original = deepcopy(limited)
        with self.assertRaisesRegex(ValueError,"token"):
            self.ws.change(self.request(limited))
        self.assertEqual(limited,original)
        self.ws.change(self.request(limited, values=dict(self.pref,workers=2)))
        self.assertEqual(limited["teamWorkers"],2)
        self.assertEqual(limited["limitTokens"],4)

    def test_duplicate_keeps_the_original_project_and_manual_settings(self):
        source = self.add(queueProject="", model="", workers=1)
        self.ws.change(self.request())
        self.ws.change(dict(op="duplicate", id=source["id"]))
        copy = self.ws.jobs[-1]
        self.assertEqual(copy["queueProject"],"")
        self.assertFalse(copy.get("selectedModel") or copy.get("teamWorkers") or copy["auto"])


@unittest.skipUnless(os.getenv("CC_TEST_QT") == "1","Requires an isolated desktop")
class BatchWidgets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_project_setup.ProjectWidgets.setUpClass()

    def setUp(self):
        x = self.x = test_project_setup.ProjectWidgets()
        self.addCleanup(x.doCleanups)
        x.setUp()
        x.win.timer.stop()
        self.home, self.ws, self.key = x.home, x.ws, x.dashboard.selection["key"]
        self.pref = setup_models(self.ws)
        self.ws.catalog_revision += 1
        self.ws.settings.update(enabled=False)
        for name in ("First","Second","Finished"):
            self.ws.change(dict(op="add",folder=x.folder,queueProject=self.key,auto=False,pc=False,
                                title=name,prompt="Inspect controls."))
        self.ws.jobs[-1].update(state="Done",runs=1)
        self.home.go(1)
        self.home.refresh()
        self.queue = self.home.queue

    def dialog(self, cls, *args):
        box=cls(self.home,*args)
        self.addCleanup(box.close)
        box.show()
        self.x.pump()
        return box

    def save_batch(self):
        from batch_ui import BatchDefaults
        box=self.dialog(BatchDefaults,self.key)
        self.assertEqual(len(box.items.checked_rows()),2)
        box.model.model.select(self.pref["model"])
        box.model.speed.select("priority")
        box.workers.select(3)
        self.assertIn("3 workers",box.description.text())
        self.assertFalse(box.error.isVisible())
        self.assertTrue(box.save_btn.isEnabled())
        box.save_btn.click()
        self.assertTrue(box.result(),box.error.text())
        self.home.refresh()
        return box

    def test_batch_review_and_individual_override(self):
        from queue_selection import StartReview
        from queue_agents import SplitTask
        self.save_batch()
        self.assertNotIn("teamWorkers",self.ws.jobs[-1])
        targets = [j for j in self.queue.jobs if j.get("teamWorkers")]
        self.assertEqual(len(targets),2)
        choice=self.dialog(StartReview,targets)
        self.assertTrue(all(j["taskStatus"] == "Review team" for j in targets))
        self.assertIn("Review team", choice.items.item(0).text())
        self.assertIn("3 workers", choice.items.item(0).text())
        self.assertIn("Review teams",choice.split_btn.text())
        self.assertTrue(choice.split_btn.isEnabled())
        self.assertFalse(choice.save_btn.isEnabled() or choice.share.isEnabled())
        self.assertIn("3 workers",choice.details.toPlainText())
        with patch("queue_agents.open_team",side_effect=(True,False)) as review:
            choice.split_btn.click()
            self.assertEqual([args.args[1]["id"] for args in review.call_args_list],[j["id"] for j in targets])
        team=self.dialog(SplitTask,targets[0])
        self.assertEqual(team.number.value(),3)
        self.assertFalse(team.no_limit.isChecked() or any(w[-1].isChecked() for w in team.workers))
        self.assertFalse(self.ws.runs)

    def test_composer_inherits_preferences_and_explicit_single_task_override(self):
        self.save_batch()
        c=self.queue.composer
        project=next(p for p in self.home.dashboard.projects if p["key"]==self.key)
        c.prepare(project)
        self.assertEqual(c.workers.currentData(),3)
        self.assertEqual(c.picker.value()["speed"],"priority")
        c.prompt.setPlainText("Review contrast.")
        c.auto.setChecked(True)
        c.submit()
        job=self.ws.jobs[-1]
        self.assertEqual((job["teamWorkers"],job["state"],job["speed"]),(3,"Staged","priority"))
        c.prepare(project)
        c.workers.select(1)
        c.picker.speed.select("default")
        c.prompt.setPlainText("Solo task.")
        c.submit()
        self.assertEqual(self.ws.jobs[-1]["speed"],"default")
        self.assertNotIn("teamWorkers",self.ws.jobs[-1])
        self.assertEqual(defaults.read(self.ws.settings,self.key)["workers"],3)

    def test_solo_only_drafts_show_one_agent_and_remember_the_original_choice(self):
        self.save_batch()
        c = self.queue.composer
        c.prepare(next(p for p in self.home.dashboard.projects if p["key"] == self.key))
        c.workers.select(2)
        for option in (c.pc, c.continuous, c.checks.verify):
            option.setChecked(True)
            self.assertFalse(c.workers.isEnabled())
            self.assertEqual(c.workers.currentData(),1)
            option.setChecked(False)
            self.assertTrue(c.workers.isEnabled())
            self.assertEqual(c.workers.currentData(),2)
        c.limits.values.update(limitPercent=5)
        c.update_note()
        self.assertEqual(c.workers.currentData(),1)
        c.limits.clear()
        c.update_note()
        self.assertEqual(c.workers.currentData(),2)

    def test_filter_exclusions_cancel_and_project_reset(self):
        from batch_ui import BatchDefaults
        a,b,_=self.ws.jobs
        box=self.dialog(BatchDefaults,self.key,{a["id"]},{b["id"]})
        self.assertEqual([box.jobs[i]["id"] for i in box.items.checked_rows()],[a["id"]])
        self.assertIn("Outside filter",box.items.item(1).text())
        box.workers.select(4)
        box.reject()
        self.assertNotIn(self.key,self.ws.settings.get("batchDefaults",{}))
        self.save_batch()
        reset=self.dialog(BatchDefaults,self.key)
        reset.reset_btn.click()
        self.assertEqual(reset.items.checked_rows(),[])
        reset.save_btn.click()
        self.assertNotIn(self.key,self.ws.settings.get("batchDefaults",{}))
        self.assertEqual(a["teamWorkers"],3)

    def test_task_settings_and_block_summary_expose_worker_overrides(self):
        from PySide6.QtCore import Qt
        from model_ui import TaskModel
        self.save_batch()
        table=self.queue.table
        header=next(iter(table.records.headings))
        summary=table.model().index(header,0).data(Qt.ItemDataRole.AccessibleTextRole)
        self.assertIn("Fast",summary)
        self.assertIn("3 workers",summary)
        target=next(j for j in self.queue.jobs if j.get("teamWorkers"))
        box=self.dialog(TaskModel,target)
        self.assertEqual(box.controls.workers.currentData(),3)
        box.controls.workers.select(4)
        box.apply()
        self.assertEqual(self.ws.jobs[0]["teamWorkers"],4)
        self.assertEqual(self.ws.jobs[1]["teamWorkers"],3)
        self.assertEqual(defaults.read(self.ws.settings,self.key)["workers"],3)

    def test_roadmap_single_and_multi_reviews_use_project_settings(self):
        from roadmap_ui import Board
        from roadmap_work import QueueItems,QueueReview
        self.save_batch()
        project=next(p for p in self.home.dashboard.projects if p["key"]==self.key)
        ident=roadmap.save_item(self.ws,self.key,dict(title="Check the layout",kind="Goal",criteria="Checked",
                                                    steps="Keyboard\nTouch\nScaling"))
        roadmap.transition(self.ws,self.key,roadmap.board(self.ws.settings,self.key)[ident],"Approved")
        self.home.refresh()
        board=self.dialog(Board,project)
        item=board.records[ident]
        box=self.dialog(QueueReview,project,item)
        self.assertTrue(box.team.isChecked())
        self.assertFalse(box.save_btn.isEnabled() or box.no_limit.isChecked())
        self.assertEqual(box.model.currentData(),self.pref["model"])
        self.assertIn("Fast",box.model.currentText())
        self.assertTrue(all(m.currentData()==self.pref["model"] for _,_,m in box.workers))
        many=QueueItems(board,[item])
        self.addCleanup(many.close)
        many.mark(True)
        self.assertEqual(many.model.currentData(),self.pref["model"])
        self.assertTrue(many.review_teams.isEnabled())
        # Exercise the actual nested Qt dialog. Replacing a Qt exec method with
        # a MagicMock can crash PySide while it connects the dialog's signals.
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication
        shown = []
        def inspect_review():
            window = QApplication.activeModalWidget()
            if isinstance(window,QueueReview):
                shown.append((window.team.isChecked(),window.model.currentData()))
            if window:
                window.reject()
        QTimer.singleShot(0,inspect_review)
        many.review_teams.click()
        self.assertEqual(shown,[(True,self.pref["model"])])
        self.assertEqual(len(self.ws.jobs),3)
        box.tokens.setValue(600)
        self.ws.settings["batchDefaults"][self.key]["speed"]="default"
        with self.assertRaisesRegex(ValueError,"defaults"):
            box.apply()
        self.assertEqual(len(self.ws.jobs),3)
