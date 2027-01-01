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
        self.path.write_text("Release remains blocked.\n- [x] Done\n- [ ] Change label")
        self.ws.change(dict(op="add",thread="thread",folder=str(self.root),auto=False,pc=False,
                            title="Preview",prompt="Make a preview"))
        self.ws.jobs[0].update(state="Done",runs=1)
        self.ws.catalog_revision+=1
        box=self.load()
        self.assertFalse(box.continue_btn.isEnabled())
        self.assertEqual(self.project["status"],"Blocked")
        self.home.go(1)
        self.home.refresh()
        self.assertEqual(self.home.queue.table.records.rows[0]["completionStatus"],"Blocked")
        self.assertEqual(self.ws.jobs[0]["state"],"Done")
        self.assertNotIn("completionStatus",self.ws.jobs[0])
        self.assertIn("1/2",self.home.queue.table.records.rows[0]["completionDetail"])
        self.assertFalse(self.home.queue.run.isEnabled())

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
