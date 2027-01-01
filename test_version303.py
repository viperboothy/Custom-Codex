"""Native, disposable acceptance tests of the new update and project workflows."""
import json
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import patch, Mock
import test_github_updates as gh
import test_chat_tools as tools
import software_updates as software
import project_review as review
import project_builds as builds
import github_updates
import recovery


@unittest.skipUnless(os.getenv("CC_TEST_QT")=="1","Use an isolated desktop")
class Desktop(gh.Signed, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tools.ChatTools.setUpClass()

    def setUp(self):
        obj=self.case=tools.ChatTools()
        self.addCleanup(obj.doCleanups)
        obj.setUp()
        self.win,self.home,self.ws,self.root=obj.win,obj.home,obj.ws,Path(obj.folder)
        self.win.timer.stop()
        self.home.go(0)
        self.dash=self.home.dashboard
        self.ws.threads[0].update(turn="completed",project="a")
        self.ws.catalog_revision+=1
        self.home.refresh()
        self.path=self.root/"ROADMAP_PROGRESS.md"
        self.path.write_text("- [x] Make a sample\n- [ ] Add keyboard help\n- [ ] Test on physical hardware\n"
                             "- [ ] Owner approval for publishing\n- [ ] Correct the button label\n")
        self.signed_setup(obj.path)
        for mocked in (patch("updates_ui.updater",return_value=self.client),
                       patch.object(builds,"STATE",obj.path/"local-state")):
            mocked.start()
            self.addCleanup(mocked.stop)

    def load(self):
        from review_ui import Completion
        self.dash.reviews.signature=None
        self.home.refresh()
        self.case.wait(lambda:self.dash.reviews.results.get(str(self.root))==review.inspect_folder(self.root))
        self.home.refresh()
        self.case.pump()
        self.project=next(p for p in self.dash.projects if str(self.root) in p["folders"])
        box=self.case.box(Completion,str(self.root),self.project)
        self.case.wait(lambda:not box.working)
        return box

    def test_review_opens_only_selected_work_for_explicit_queue_submission(self):
        from PySide6.QtCore import Qt
        box=self.load()
        self.assertEqual(self.project["progress"],(1,5,"Project file"))
        self.assertEqual(self.project["status"],review.PARTIAL)
        self.assertIn("20%",box.summary.text())
        self.assertEqual(box.items.count(),4)
        self.assertFalse(box.continue_btn.isEnabled())
        self.assertFalse(box.items.item(1).flags() & Qt.ItemFlag.ItemIsUserCheckable)
        self.assertFalse(box.items.item(2).flags() & Qt.ItemFlag.ItemIsUserCheckable)
        box.items.item(0).setCheckState(Qt.CheckState.Checked)
        box.items.item(3).setCheckState(Qt.CheckState.Checked)
        self.assertTrue(box.continue_btn.isEnabled())
        with patch("review_ui.message",return_value=False):
            box.continue_btn.click()
        self.assertFalse(self.ws.jobs or self.project["manual"])
        with patch("review_ui.message",return_value=True):
            box.continue_btn.click()
        self.assertFalse(box.isVisible() or self.ws.jobs)
        composer=self.home.queue.composer
        self.assertTrue(composer.auto.isChecked() and composer.continuous.isChecked())
        self.assertFalse(composer.pc.isChecked() or composer.api_only.isChecked())
        self.assertEqual(composer.folder_path,str(self.root))
        with patch("tasks_ui.ReviewChecklist.exec",return_value=False):
            composer.send.click()
        self.assertFalse(self.ws.jobs)
        with patch("tasks_ui.ReviewChecklist.exec",return_value=True):
            composer.send.click()
        job,=self.ws.jobs
        self.assertEqual(job["continuous"],self.project["key"])
        self.assertEqual([x["step"] for x in job["approved"]],["Add keyboard help","Correct the button label"])
        self.assertFalse(self.ws.settings["enabled"])
        self.assertEqual(self.path.read_text().count("[ ]"),4)

    def test_blocked_project_stays_closed_and_queue_run_finished(self):
        from PySide6.QtCore import Qt
        from review_ui import Completion
        self.path.rename(self.root/"ROADMAP_2_PROGRESS.md")
        self.path=self.root/"ROADMAP_2_PROGRESS.md"
        self.path.write_text("Release remains blocked.\n- [x] Done\n- [ ] Change label")
        self.ws.change(dict(op="add",thread="thread",folder=str(self.root),auto=False,pc=False,
                            title="Preview",prompt="Make a preview"))
        self.ws.jobs[0].update(state="Done",runs=1)
        self.ws.catalog_revision+=1
        box=self.load()
        self.assertFalse(box.continue_btn.isEnabled())
        self.assertEqual(self.project["status"],"Blocked")
        self.assertIn("1/2",box.summary.text())
        self.assertIn("Blocked",box.summary.text())
        box.close()
        self.home.go(1)
        self.home.refresh()
        queue = self.home.queue
        row = queue.table.records.rows[0]
        self.assertEqual(row["completionStatus"],"Turn finished")
        self.assertEqual(self.ws.jobs[0]["state"],"Done")
        self.assertNotIn("completionStatus",self.ws.jobs[0])
        self.assertFalse(row["needsMe"])
        self.assertEqual(queue.filter_by["needs"].text(),"Needs me  0")
        self.assertFalse(queue.run.isEnabled())
        index = queue.table.records.index(queue.table.records.positions[row["id"]], 1)
        for text in (row["completionDetail"], index.data(Qt.ItemDataRole.ToolTipRole), queue.reason.toolTip()):
            self.assertNotIn("1/2", text)
            self.assertNotIn(self.path.name, text)
            self.assertNotIn("Blocked", text)
        check = self.case.box(Completion,str(self.root),self.project,row)
        self.case.wait(lambda:not check.working)
        self.assertIn("Task · Turn finished", check.summary.text())
        self.assertIn("Project · Blocked", check.summary.text())
        self.assertFalse(check.continue_btn.isEnabled())

    def test_owner_can_complete_a_finished_reply_without_clearing_release_gates(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QMenu
        from dashboard import browser_text
        import task_stats, task_control
        self.path.write_text("Release remains blocked.\n- [x] Ready\n- [ ] Physical trial")
        for title in ("First", "Second"):
            self.ws.change(dict(op="add", folder=str(self.root), title=title, auto=False, pc=False, prompt=title))
            self.ws.jobs[-1].update(state="Done", runs=1)
        job, other = self.ws.jobs
        other.update(plan=[dict(step="Check layout", status="completed")])
        self.ws.catalog_revision += 1
        self.load().close()
        key = self.project["key"]
        self.home.go(1)
        queue = self.home.queue
        def action(title):
            self.home.refresh()
            queue.select_job(job["id"])
            with patch.object(QMenu,"popup"):
                queue.actions_menu()
            return next(a for a in queue.findChildren(QMenu)[-1].actions() if a.text() == title)
        request = dict(op="confirm_task", id=job["id"], value=True, expected=task_control.revision(job))
        with patch.object(self.ws,"save",side_effect=OSError("Full")), self.assertRaises(OSError):
            self.ws.change(request)
        self.assertNotIn("ownerCompletion", job)
        with patch("tasks_ui.message",return_value=False):
            action("Mark task complete…").trigger()
        self.assertNotIn("ownerCompletion", job)
        with patch("tasks_ui.message",return_value=True):
            action("Mark task complete…").trigger()
        with self.assertRaises(ValueError):
            self.ws.change(request)
        saved = recovery.read_queue(self.ws.file.read_bytes())
        self.assertEqual(task_stats.task_status(saved["jobs"][0]), ("Completed","Marked complete by you"))
        self.assertNotIn("ownerCompletion", other)
        self.home.go(0)
        self.home.refresh()
        self.dash.open_project(key)
        self.assertIn("All 2 tasks complete", self.dash.queue_summary.text())
        self.assertIn("All 2 tasks complete", browser_text(self.dash.selection))
        self.assertIn("2/2 tasks complete", self.dash.table.currentIndex().siblingAtColumn(0).data())
        self.assertIn("Blocked",self.dash.meta.text())
        self.assertEqual(self.dash.selection["progress"],(1,2,"Project file"))
        column = self.dash.table.currentIndex().siblingAtColumn(1)
        self.assertIn("Tasks · 100%", column.data())
        self.assertIn("Checks · Blocked", column.data(Qt.ItemDataRole.AccessibleTextRole))
        self.assertIn("File checks · 1/2", column.data(Qt.ItemDataRole.ToolTipRole))
        self.assertIn("100%", self.dash.progress.text())
        self.assertIn("2/2", self.dash.progress.text())
        self.assertEqual((self.dash.meter.value(), self.dash.meter.maximum()), (2, 2))
        self.assertIn("Queue tasks", self.dash.meter.accessibleDescription())
        self.assertIn("File checks · 1/2", self.dash.checklist_note.text())
        self.assertIn("File checks · 1/2", browser_text(self.dash.selection))
        self.home.go(1)
        with patch("tasks_ui.message",return_value=True):
            action("Undo task completion…").trigger()
        self.home.go(0)
        self.home.refresh()
        self.dash.open_project(key)
        self.assertTrue(self.dash.queue_summary.isHidden())
        self.assertIn("Tasks · 50%", self.dash.table.currentIndex().siblingAtColumn(1).data())
        self.assertEqual((self.dash.meter.value(), self.dash.meter.maximum()), (1, 2))
        self.assertEqual(task_stats.task_status(job)[0], "Turn finished")
        self.assertEqual(job["runs"], 1)
        self.assertFalse(self.ws.active)

    def test_project_progress_keeps_task_counts_separate_from_file_checks(self):
        from project_table import project_cells, project_progress
        from dashboard import browser_text
        self.path.write_text("Release remains blocked.\n" +
                              "".join(f"- [{'x' if i < 46 else ' '}] Check {i}\n" for i in range(72)))
        box = self.load()
        self.assertIn("File checks", box.summary.text())
        self.assertIn("64%", box.summary.text())
        box.close()
        row = self.project
        self.assertEqual(project_progress(row), (46,72,"Project file"))
        jobs = row["jobs"] = [dict(id=str(i), title=f"Item {i}", state="Done", runs=1,
                                  ownerCompletion=[str(i),1]) for i in range(31)]
        self.assertEqual(project_progress(row), (31,31,"Queue tasks"))
        self.assertIn("Tasks · 100%", project_cells(row)[1][0])
        self.assertIn("File checks · 46/72 · 26 open", browser_text(row))
        self.assertEqual(row["progress"], (46,72,"Project file"))
        jobs[-1]["taskStatus"] = "Blocked"
        self.assertEqual(project_progress(row), (30,31,"Queue tasks"))
        jobs[-1].pop("taskStatus")
        jobs[-1]["runs"] += 1
        self.assertEqual(project_progress(row), (30,31,"Queue tasks"))
        jobs.extend(jobs[:1] * 200)
        self.assertNotIn("100%",project_cells(row)[1][0])
        row["progress"] = (1,3,"My checklist")
        self.assertEqual(project_progress(row), (1,3,"My checklist"))

    def test_one_folder_has_distinct_task_statuses_and_a_separate_project_blocker(self):
        from PySide6.QtCore import Qt
        from dashboard import browser_text
        from monitor_ui import Monitor
        self.path.write_text("Release remains blocked by firmware review.\n- [x] Done\n- [ ] Final review")
        fields = {
            "Test": dict(state="Review",testCommand="pytest",testResult="Failed",testFailed=True),
            "Browser": dict(state="Review",webCheck="auto",webReport="Needs review",webFailed=True),
            "Unverified": dict(state="Review",testCommand="pytest",testFailed=True),
            "Task plan": dict(state="Done",plan=[dict(step="Implement",status="completed")]),
            "Prompt": dict(state="Done",outcome="Blocked on release"),
            "Paused": dict(state="Paused",ownerHold=True),
        }
        for name, values in fields.items():
            self.ws.change(dict(op="add",folder=str(self.root),auto=False,pc=False,title=name,prompt=name))
            self.ws.jobs[-1].update(runs=1, **values)
        self.ws.catalog_revision += 1
        self.load().close()
        self.dash.open_project(self.project["key"])
        self.assertIn("Blocked", self.dash.meta.text())
        self.assertIn("firmware review",browser_text(self.project))
        records = self.dash.table.records
        status = records.index(self.dash.table.currentIndex().row(),1)
        self.assertIn("Blocked",status.data())
        self.assertIn("firmware review",status.data(Qt.ItemDataRole.ToolTipRole))
        self.home.go(1)
        queue = self.home.queue
        queue.filter_by["all"].click()
        by_name = {j["title"]: j for j in queue.jobs}
        self.assertEqual({name: j["completionStatus"] for name,j in by_name.items()},
                         {"Test":"Blocked","Browser":"Blocked","Unverified":"Awaiting testing",
                          "Task plan":"Completed","Prompt":"Turn finished","Paused":"Paused"})
        self.assertEqual(queue.filter_by["needs"].text(),"Needs me  4")
        for name,why in (("Test","test failed"),("Browser","browser check failed"),
                        ("Unverified","test")):
            job = by_name[name]
            queue.select_job(job["id"])
            records = queue.table.records
            index = records.index(records.positions[job["id"]], 1)
            for text in (index.data(), index.data(Qt.ItemDataRole.ToolTipRole), queue.reason.toolTip()):
                self.assertIn(why,text.lower())
                self.assertIn(job["completionStatus"],text)
                self.assertNotIn("firmware",text)
            box = self.case.box(Monitor,job["id"],1)
            self.assertIn(why,box.detail.toPlainText().lower())
            self.assertIn(job["completionStatus"],box.detail.toPlainText())
            box.close()

    def test_can_only_leave_an_unsent_shared_chat_after_confirmation(self):
        from PySide6.QtWidgets import QMenu
        import shared_chat, task_stats
        project = next(p for p in self.dash.projects if str(self.root) in p["folders"])
        for title in ("Initial", "Pending"):
            self.ws.change(dict(op="add",folder=str(self.root),auto=False,pc=False,queueProject=project["key"],
                                title=title,prompt="Check"))
        previous, job = self.ws.jobs
        shared_chat.link(self.ws,self.ws.jobs)
        shared_chat.bind(self.ws,previous,"batch-chat")
        previous.update(state="Done",sent=True,lastTurn="previous")
        job.update(state="Paused",sent=False)
        self.home.go(1)
        queue = self.home.queue

        def show():
            self.home.refresh()
            queue.select_job(job["id"])
            with patch.object(QMenu,"popup"):
                queue.actions_menu()
            menu = queue.findChildren(QMenu)[-1]
            return next((a for a in menu.actions() if a.text().startswith("Leave shared chat")),None)

        leave = show()
        self.assertIsNotNone(leave)
        self.assertIn("Shared chat", queue.reason.toolTip())
        self.assertIn("Shared chat", task_stats.report(job))
        with patch.object(self.home,"change") as change:
            with patch("tasks_ui.message",return_value=False):
                leave.trigger()
                change.assert_not_called()
            with patch("tasks_ui.message",return_value=True):
                leave.trigger()
                change.assert_called_once_with("leave_shared", id=job["id"],expected=job["sharedChat"])
        for update in (dict(sent=True),dict(lastTurn="turn"),dict(state="Running"),dict(state="Done"),
                       dict(ownerHold=True)):
            job.update(sent=False,lastTurn="",state="Paused",ownerHold=False)
            job.update(update)
            self.assertIsNone(show())
        job.update(sent=False,lastTurn="",state="Paused",ownerHold=False)
        with patch("tasks_ui.message",return_value=True):
            show().trigger()
        self.assertNotIn("sharedChat",job)
        self.assertFalse(job["thread"])
        self.assertEqual(job["state"],"Paused")
        self.assertEqual(previous["thread"],"batch-chat")
        self.assertIsNone(show())

    def test_paused_queue_allows_opt_in_shared_review_before_or_after_staging(self):
        from PySide6.QtCore import QTimer
        project = next(p for p in self.dash.projects if str(self.root) in p["folders"])
        for title in ("Initial", "Pending"):
            self.ws.change(dict(op="add",folder=str(self.root),auto=False,pc=False,queueProject=project["key"],
                                title=title,prompt="Check"))
        self.home.go(1)
        self.home.refresh()
        queue = self.home.queue
        self.assertFalse(self.ws.settings["enabled"])
        queue.select_tasks.click()
        self.assertFalse(queue.start_selected.isEnabled())
        queue.select_all.click()
        self.assertTrue(queue.start_selected.isEnabled())
        self.assertIn("Review",queue.start_selected.text())
        self.assertIn("shared chat",queue.start_selected.toolTip())
        seen = []

        def review_selection(accept):
            box = self.home.active_dialog
            try:
                seen.append((box.share.isEnabled(),box.share.isChecked(),box.save_btn.isEnabled()))
                box.share.click()
                if accept:
                    box.queue_btn.click()
            finally:
                if box.isVisible():
                    box.reject()

        QTimer.singleShot(0,lambda:review_selection(False))
        queue.start_selected.click()
        self.assertEqual(seen,[(True,False,False)])
        self.assertFalse(any(j.get("sharedChat") or j["state"]=="Staged" for j in self.ws.jobs))
        queue.queue_selected.click()
        self.assertTrue(all(j["state"]=="Staged" and not j.get("sharedChat") for j in self.ws.jobs))
        self.assertFalse(queue.queue_selected.isEnabled())
        self.assertTrue(queue.start_selected.isEnabled())
        QTimer.singleShot(0,lambda:review_selection(True))
        queue.start_selected.click()
        self.assertEqual(seen,[(True,False,False)]*2)
        first, second = self.ws.jobs
        self.assertEqual(first["sharedChat"]["batch"],second["sharedChat"]["batch"])
        self.assertTrue(all(j["state"]=="Staged" and not j["once"] for j in self.ws.jobs))
        self.assertFalse(self.ws.settings["enabled"] or self.ws.active)
        self.assertFalse(queue.select_tasks.isChecked())
        self.home.change("enable")
        queue.select_tasks.click()
        queue.select_all.click()
        self.assertIn("Start", queue.start_selected.text())

    def test_project_hold_remains_visible_beside_each_active_or_waiting_state(self):
        from PySide6.QtCore import Qt
        self.path.write_text("Release remains blocked by missing device.\n- [x] Build\n- [ ] Test")
        self.ws.change(dict(op="add",folder=str(self.root),auto=True,pc=False,title="Task",prompt="Check"))
        job = self.ws.jobs[0]
        self.load().close()
        for state in ("Queued","Paused","Running"):
            with self.subTest(state):
                job.update(state=state)
                self.home.refresh()
                self.dash.filter_by.select("attention")
                self.dash.open_project(self.project["key"])
                r = self.dash.table.records
                row = self.dash.table.currentIndex().row()
                self.assertIn("Blocked",r.index(row,1).data())
                self.assertIn("missing device",r.index(row,1).data(Qt.ItemDataRole.ToolTipRole))
                self.assertIn("missing device",self.dash.checklist_note.text())
                self.assertIn(state,self.dash.meta.text())
                self.assertEqual(r.in_progress(row),state=="Running")
                self.assertEqual(self.home.queue.jobs[0]["completionStatus"],state)
                self.assertEqual(job["state"],state)

    def test_project_blocker_does_not_overlap_chat_controls_at_compact_sizes(self):
        self.path.write_text("Release remains blocked by pending USB hardware verification.\n"
                             "- [x] Build application\n- [ ] Run testing on device")
        for title in ("Build", "Verify"):
            self.ws.change(dict(op="add",folder=str(self.root),auto=False,pc=False,title=title,prompt="Check"))
        self.ws.jobs[0].update(state="Review")
        self.load().close()
        d = self.dash
        d.open_project(self.project["key"])
        self.win.resize(1024,636)
        self.case.pump()
        self.assertTrue(d.checklist_note.isVisible())
        self.assertIn("USB hardware verification", d.checklist_note.text())
        self.assertLess(d.work.geometry().bottom(),d.chat_title.geometry().top())
        self.assertNotIn(self.project["checklistDetail"],[d.work.item(i).toolTip() for i in range(d.work.count())])

    def test_project_chat_shows_its_task_issue_without_scanning_untracked_queue_folders(self):
        self.ws.change(dict(op="add",thread="thread",folder=str(self.root),auto=True,pc=False,
                            title="Check",prompt="Check"))
        task = self.ws.jobs[0]
        task.update(state="Review",testCommand="pytest",testFailed=True,testResult="Failed")
        untracked = self.root.parent/"Untracked"
        untracked.mkdir()
        self.ws.change(dict(op="add",folder=str(untracked),auto=False,pc=False,title="Other",prompt="Other"))
        with patch.object(self.dash.reviews,"refresh") as inspect:
            self.home.refresh()
            paths = inspect.call_args.args[0]
        self.dash.open_project(self.case.profile+"/project/a")
        self.assertIn("Required test failed",self.dash.chat_info.text())
        self.assertIn("Blocked",self.dash.chat_info.text())
        self.assertIn(str(self.root),paths)
        self.assertNotIn(str(untracked),paths)

    def test_failed_prerequisite_is_visible_across_queue_and_monitor_until_it_restarts(self):
        from PySide6.QtCore import Qt
        from monitor_ui import Monitor
        for title in ("Build", "Verify"):
            self.ws.change(dict(op="add",folder=str(self.root),auto=True,pc=False,title=title,prompt="Check"))
        first, second = self.ws.jobs
        first.update(state="Failed")
        second.update(state="Waiting", dependsOn=[first["id"]])
        self.home.go(1)
        self.home.refresh()
        queue = self.home.queue
        queue.select_job(second["id"])
        self.assertEqual(queue.selected["completionStatus"],"Blocked")
        self.assertTrue(queue.selected["needsMe"])
        self.assertIn("Build",queue.reason.toolTip())
        model = queue.table.records
        index = model.index(model.positions[second["id"]],1)
        queue.table.set_selecting(True)
        self.assertIn("Build", index.data(Qt.ItemDataRole.ToolTipRole))
        queue.table.set_selecting(False)
        monitor = self.case.box(Monitor, second["id"])
        self.assertIn("Blocked", monitor.summary[0].text())
        self.assertIn("Build",next(reason for job,title,reason in monitor.flags if job==second["id"]))
        monitor.tabs.setCurrentIndex(1)
        self.assertIn("Build", monitor.detail.toPlainText())
        first.update(state="Running")
        self.home.refresh()
        queue.select_job(second["id"])
        self.assertEqual(queue.selected["completionStatus"],"Waiting")
        self.assertFalse(queue.selected["needsMe"])
        self.assertEqual(second["state"],"Waiting")

    def test_new_disk_and_saved_list_changes_do_not_overwrite(self):
        from PySide6.QtCore import Qt
        box=self.load()
        box.items.item(0).setCheckState(Qt.CheckState.Checked)
        self.path.write_text("- [ ] Other")
        box.continue_btn.click()
        self.assertIn("changed",box.error.text())
        self.assertFalse(self.ws.jobs)
        key=self.project["key"]
        saved=[dict(step="Preserve this item",status="pending")]
        self.ws.settings["checklists"][key]=saved
        with self.assertRaisesRegex(ValueError,"changed"):
            self.ws.change(dict(op="checklist",profile=self.project["profile"],key=key,items=[],expectedItems=[]))
        self.assertEqual(self.ws.settings["checklists"][key],saved)

    def test_test_runner_requires_review_and_displays_failure(self):
        box=self.load()
        box.command.setText("python3 -m unittest")
        with patch.object(review,"test_args",return_value=["python3"]),patch.object(
                review,"run_tests",return_value=(False,"Test command failed")) as run:
            with patch("review_ui.message",return_value=False):
                box.run.click()
            run.assert_not_called()
            with patch("review_ui.message",return_value=True):
                box.run.click()
            self.case.wait(lambda:not box.working)
            run.assert_called_once()
        self.assertIn("Tests need review",box.summary.text())
        self.assertIn("Test command failed",box.output.toPlainText())

    def test_local_build_controls_use_copy_and_rollback(self):
        from builds_ui import Builds
        src=self.root/"source"
        src.mkdir()
        entry=src/"demo.py"
        entry.write_text("print(1)")
        (self.root/builds.MANIFEST).write_text(json.dumps(dict(name="Sample",format=1,kind="python-demo",
                source="source",entry=entry.name,files=[entry.name])))
        box=self.case.box(Builds,str(self.root))
        with patch("builds_ui.message",return_value=False):
            box.prepare_btn.click()
            self.assertFalse(box.install.isEnabled())
        with patch("builds_ui.message",return_value=True):
            def click(b):
                b.click()
                self.case.wait(lambda:not box.working)
                self.assertFalse(box.error.isVisible(),box.error.text())
            click(box.prepare_btn)
            self.assertTrue(box.preview.isEnabled() and box.install.isEnabled())
            click(box.install)
            first=box.state["current"]
            entry.write_text("print(2)")
            click(box.prepare_btn)
            self.assertEqual(box.install.text(),"Update copy…")
            click(box.install)
            self.assertNotEqual(first,box.state["current"])
            click(box.undo)
            self.assertEqual(first,box.state["current"])
            with patch("builds_ui.start") as start:
                click(box.run)
                start.assert_called_once_with(builds.storage(self.root),first)
        self.assertEqual(entry.read_text(),"print(2)")

    def software(self):
        from software_ui import SoftwareUpdates
        m=Mock(name="manager")
        m.name,m.path=software.BREW,Path("/sample")
        p=software.Package(software.BREW,"formula","demo","Example","1","2")
        m.scan.return_value=software.Report((p,))
        with patch("software_ui.Manager",return_value=m):
            box=self.case.box(SoftwareUpdates)
        self.assertEqual(m.scan.call_count,0)
        box.check_btn.click()
        self.case.wait(lambda:not box.working)
        self.assertEqual(box.apps.count(),1)
        self.assertFalse(box.update_btn.isEnabled())
        box.search.setText("Other")
        self.assertFalse(box.apps.count())
        box.search.clear()
        box.apps.setCurrentRow(0)
        self.assertTrue(box.update_btn.isEnabled())
        return m,p,box

    def test_software_install_waits_for_approval_and_idle_then_releases_on_success(self):
        m,p,box=self.software()
        with patch("software_ui.message",return_value=False):
            box.update_btn.click()
        m.upgrade.assert_not_called()
        gate=threading.Event()
        self.addCleanup(gate.set)
        def apply(item):
            gate.wait(4)
            return software.Report(())
        m.upgrade.side_effect=apply
        with patch("software_ui.message",return_value=True):
            self.ws.active=Mock()
            try:
                box.update_btn.click()
                m.upgrade.assert_not_called()
            finally:
                self.ws.active=None
            box.update_btn.click()
        self.assertTrue(self.ws.maintenance and box.working)
        box.reject()
        self.assertTrue(box.isVisible())
        gate.set()
        self.case.wait(lambda:not box.working)
        self.assertFalse(self.ws.maintenance)
        self.assertFalse(box.apps.count())
        m.upgrade.assert_called_once_with(p)

    def test_software_install_failure_clears_choice_and_unlocks_queue(self):
        m,p,box=self.software()
        m.upgrade.side_effect=ValueError("Package unavailable")
        with patch("software_ui.message",return_value=True):
            box.update_btn.click()
        self.case.wait(lambda:not box.working)
        self.assertIn("Package unavailable",box.error.text())
        self.assertFalse(self.ws.maintenance or box.update_btn.isEnabled())

    def test_update_badge_quick_restart_and_queue_snapshot(self):
        from updates_ui import UpdateDialog
        d=self.case.box(UpdateDialog)
        self.assertEqual(d.repository.text(),github_updates.DEFAULT_REPO)
        self.assertFalse(d.auto.isChecked() or d.quick.isVisible())
        offer=github_updates.Result("3.0.3",self.zip,"Notes")
        d.result_found(d.options(),offer)
        self.home.refresh()
        self.assertEqual(self.home.update_btn.text(),"Update available")
        self.assertTrue(d.quick.isVisible())
        with patch("updates_ui.message",return_value=False):
            d.quick.click()
        self.assertFalse(self.client.ready.exists())
        self.ws.active=Mock()
        try:
            d.quick.click()
            self.assertFalse(d.working or self.client.ready.exists())
        finally:
            self.ws.active=None
        with patch("updates_ui.message",return_value=True),patch.object(self.win,"exit_application") as quit_now:
            d.quick.click()
            self.case.wait(lambda:not d.working)
            self.case.pump()
            self.assertTrue(self.win.restart)
            quit_now.assert_called_once()
        self.assertTrue(self.client.ready.exists() and recovery.marker(self.ws.file).exists())
        self.assertEqual(self.client.staged(),"3.0.3")
        self.assertFalse(self.ws.settings["enabled"])
        self.home.refresh()
        self.assertEqual(self.home.update_btn.text(),"Restart to update")
        self.ws.maintenance=False
        self.win.restart=False

    def test_saved_update_folder_stays_selected(self):
        from updates_ui import UpdateDialog
        self.client.configure(str(self.root),False)
        box=self.case.box(UpdateDialog)
        self.assertTrue(box.folder.isVisible())
        self.assertEqual(box.folder.text(),str(self.root))
        self.assertFalse(box.auto.isChecked())


if __name__=="__main__":
    unittest.main()
