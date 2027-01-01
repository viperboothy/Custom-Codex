"""Checks for the optional in-progress display. Use a private test desktop and empty home."""
import os
import unittest
from copy import deepcopy
from unittest.mock import patch

import test_project_setup as fixture


@unittest.skipUnless(os.environ.get("CC_TEST_QT") == "1", "Needs an isolated Qt test desktop")
class InProgressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.ProjectWidgets.setUpClass()

    def setUp(self):
        x = self.case = fixture.ProjectWidgets()
        self.addCleanup(x.doCleanups)
        x.setUp()
        self.ws, self.home, self.dashboard = x.ws, x.home, x.dashboard
        self.key = x.profile + "/project/a"
        for title, thread in [("Plan", "thread"), ("Later", "")]:
            self.ws.change(dict(op="add", folder=x.folder, title=title, prompt="Review", thread=thread,
                                pc=False, auto=False))
        self.job = self.ws.jobs[0]
        self.job.update(state="Running", source="codex", runs=1)
        self.home.refresh()
        x.pump()

    def test_selected_row_and_running_job_are_independent(self):
        from PySide6.QtCore import Qt
        q = self.home.queue
        self.home.go(1)
        q.select_job(self.ws.jobs[1]["id"])
        before = deepcopy(self.ws.jobs)
        self.assertNotEqual(q.selected["id"], self.job["id"])
        self.assertTrue(q.jump.isVisible())
        role = Qt.ItemDataRole.AccessibleTextRole
        records = q.table.records
        self.assertIn("1 running", records.index(0, 0).data(role))
        for grouped in (True, False, True):
            q.table.set_grouped(grouped)
            active = records.positions[self.job["id"]]
            idle = records.positions[self.ws.jobs[1]["id"]]
            self.assertIn("In progress", records.index(active, 0).data(role))
            self.assertNotIn("In progress", records.index(idle, 0).data(role))
            self.assertEqual(q.selected["id"], self.ws.jobs[1]["id"])
        q.jump.click()
        self.assertEqual(q.selected["id"], self.job["id"])
        # 3.0 accepts next-turn settings while still blocking removal.
        self.assertTrue(q.model.isEnabled())
        self.assertFalse(q.remove.isEnabled())
        self.assertEqual(self.ws.jobs, before)
        self.home.go(2)
        self.home.activity.jump.click()
        self.assertEqual(self.home.activity.which.currentData(), self.job["id"])

    def test_non_running_states_and_activity_filter(self):
        self.home.go(2)
        activity = self.home.activity
        activity.jump.click()
        for status in ("Ready", "Waiting", "Queued", "Paused", "Failed", "Review", "Done"):
            with self.subTest(status=status):
                self.job["state"] = status
                self.home.refresh()
                self.assertTrue(activity.jump.isHidden())
                self.assertTrue(self.home.queue.jump.isHidden())
                self.assertEqual(activity.which.currentData(), self.job["id"])
                self.assertNotIn("Running", activity.which.currentText())
                self.assertFalse(any(p["inProgress"] for p in self.dashboard.projects))

    def test_checklist_tracks_approved_snapshot_only(self):
        steps = [dict(step="First", status="completed"), dict(step="Second", status="pending"),
                 dict(step="Third", status="pending")]
        self.ws.settings["checklists"][self.key] = steps
        self.job.update(continuous=self.key, approved=deepcopy(steps), plan=[
            dict(step="Confirm changes", status="inProgress")])
        self.home.refresh()
        d = self.dashboard
        d.filter_by.select("running")
        self.assertEqual(len(d.table.records.rows), 1)
        self.assertEqual(d.selection["key"], self.key)
        self.assertNotIn("In progress", d.work.item(0).text())
        self.assertIn("In progress", d.work.item(1).text())
        self.assertEqual(d.work.item(1).toolTip(), "Second")
        self.assertNotIn("In progress", d.work.item(2).text())
        steps[1]["step"] = "Different step"
        self.home.refresh()
        self.assertNotIn("In progress", d.work.item(1).text())
        self.assertEqual(d.work.item(1).toolTip(), "Different step")

    def test_external_turn_does_not_promote_a_waiting_job(self):
        t = self.ws.threads[0]
        self.job["state"] = "Waiting"
        t.update(active=True, turn="inProgress")
        self.ws.catalog_revision += 1
        self.home.refresh()
        self.dashboard.filter_by.select("running")
        self.assertEqual(self.dashboard.table.records.rowCount(), 1)
        self.assertTrue(self.home.queue.jump.isHidden())
        self.assertEqual(self.job["state"], "Waiting")
        t.update(active=False, turn="completed", goal=dict(objective="Later", status="active"))
        self.ws.catalog_revision += 1
        self.home.refresh()
        self.assertEqual(self.dashboard.table.records.rowCount(), 0)

    def test_untracked_task_is_still_visible_in_queue(self):
        self.ws.catalog[self.case.profile]["projects"] = []
        self.ws.catalog_revision += 1
        self.home.refresh()
        self.home.go(1)
        q = self.home.queue
        q.jump.click()
        self.assertFalse(self.dashboard.projects)
        self.assertEqual(q.selected["id"], self.job["id"])
        self.assertFalse(q.open_project.isVisible())
        self.assertTrue(q.open_chat.isVisible())
        self.home.go(3)
        self.assertIn("In progress", self.home.chat.chats.item(0).text())
        self.job["state"] = "Paused"
        self.home.refresh()
        self.assertNotIn("In progress", self.home.chat.chats.item(0).text())

    def test_draft_turn_marks_only_its_own_project(self):
        self.job["state"] = "Paused"
        self.home.refresh()
        self.home.open_chat(folder=self.case.folder, project="a")
        page = self.home.chat
        page.prompt.setPlainText("Local test")
        page.send.click()
        try:
            self.assertTrue(self.ws.chat.busy)
            self.home.refresh()
            self.assertEqual([p["key"] for p in self.dashboard.projects if p["inProgress"]], [self.key])
            self.dashboard.open_project(self.key)
            self.assertIn("Chat in progress", self.dashboard.meta.text())
        finally:
            if self.ws.active:
                self.ws.stop_message()
                with patch("workspace.Codex") as client:
                    self.ws.active.execute()
                    client.assert_not_called()
        self.home.refresh()
        self.assertFalse(any(p["inProgress"] for p in self.dashboard.projects))


if __name__ == "__main__":
    unittest.main(argv=["progress_checks", "-v"])
