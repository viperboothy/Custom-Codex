"""Regression checks for per-project work cycles, using only disposable queues."""
from copy import deepcopy
import json
import os
import unittest
from unittest.mock import patch

import inventory
import recovery
import task_archive as archive
import test_roadmap


class ProjectHistory(unittest.TestCase):
    def setUp(self):
        fixture = self.fixture = test_roadmap.ProjectBoard()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.ws, self.key, self.folder = fixture.ws, fixture.key, fixture.folders[0]
        self.ws.settings.update(maxRunning=2, enabled=False)

    def add(self, name="Finished work", **kwargs):
        self.ws.change(dict(op="add", folder=self.folder, queueProject=self.key, auto=False, pc=False,
                            title=name, prompt="Review this local task."))
        job = self.ws.jobs[-1]
        job.update(state="Done", runs=1, ownerCompletion=[job["id"], 1])
        job.update(kwargs)
        return job

    def data(self, *jobs, restore=False, key=None):
        return dict(op="restore_tasks" if restore else "archive_tasks", key=self.key if key is None else key,
                    selection=[archive.token(job) for job in jobs])

    def row(self):
        return next(r for r in inventory.project_rows(self.ws.view()) if r["key"] == self.key)

    def test_archive_restart_new_cycle_and_selective_restore(self):
        a, b = self.add("One"), self.add("Two")
        self.ws._add_event(a, "Codex", "Only the final reply for One")
        self.ws._add_event(a, "Review", "Review required")
        self.ws._add_event(b, "Codex", "Another reply")
        self.ws.save()
        state = deepcopy(self.ws.settings)
        events = list(self.ws.events)
        self.ws.change(self.data(a, b))
        self.assertEqual(self.ws.settings, state)
        self.assertEqual(self.ws.events, events)
        self.assertEqual(self.row()["jobs"], [])
        self.assertEqual(len(self.row()["archivedJobs"]), 2)
        self.assertEqual(archive.reply_for(a, ()), "Only the final reply for One")
        self.assertFalse(self.ws.runs)
        self.assertEqual(recovery.read_queue(self.ws.file.read_bytes())["jobs"], self.ws.jobs)
        self.fixture.reopen()
        self.ws = self.fixture.ws
        a, b = self.ws.jobs
        self.assertEqual(archive.reply_for(b, ()), "Another reply")
        c = self.add("Next cycle", state="Paused", dependsOn=[a["id"]])
        self.assertEqual([j["id"] for j in self.row()["jobs"]], [c["id"]])
        self.assertEqual(self.row()["progress"], (0, 1, "Queue tasks"))
        self.assertEqual(a["state"], "Done")
        self.assertEqual(c["dependsOn"], [a["id"]])
        self.ws.change(self.data(b, restore=True))
        self.assertEqual(archive.reply_for(b, ()), "Another reply")
        self.assertEqual(self.row()["progress"], (1, 2, "Queue tasks"))
        self.assertEqual(self.row()["archivedJobs"][0]["id"], a["id"])
        self.assertFalse(self.ws.settings["enabled"])
        self.assertEqual(c["state"], "Paused")
        self.assertFalse(self.ws.runs)

    def test_original_result_survives_event_retention_and_a_second_archive(self):
        a = self.add()
        self.ws._add_event(a, "Codex", "First release notes")
        self.ws.change(self.data(a))
        self.ws.events.clear()
        for restoring in (True, False, True):
            self.ws.change(self.data(a, restore=restoring))
            self.assertEqual(archive.reply_for(a, self.ws.events), "First release notes")
        self.assertEqual(archive.reply_for(dict(a, runs=2), ()), "")
        self.assertEqual(archive.reply_for(dict(a, id="clone"), ()), "")
        self.fixture.reopen()
        self.assertEqual(archive.reply_for(self.fixture.ws.jobs[0], ()), "First release notes")

    def test_only_completed_jobs_can_be_archived(self):
        complete = self.add()
        for overrides in (dict(state="Running"), dict(state="Review"), dict(state="Paused"),
                          dict(state="Staged"), dict(state="Waiting"), dict(state="Failed"),
                          dict(ownerCompletion=None), dict(testResult="Failed"), dict(webCheck=True),
                          dict(approved=[dict(step="pending", status="pending")])):
            with self.subTest(overrides=overrides):
                task = self.add(**overrides)
                with self.assertRaises(ValueError):
                    self.ws.change(self.data(complete, task))
                self.assertFalse(archive.is_archived(complete))
                self.assertFalse(archive.is_archived(task))

    def test_wrong_project_hidden_duplicate_stale_and_inactive_profile(self):
        first, second = self.add(), self.add()
        for data in (self.data(), self.data(first, first), self.data(first, key=""), self.data(first, restore=True),
                     self.data(first, key="Local/project/other")):
            with self.assertRaises(ValueError):
                self.ws.change(data)
        old = self.data(first, second)
        second["editVersion"] = 2
        with self.assertRaises(ValueError):
            self.ws.change(old)
        self.ws.settings["hiddenProjects"].append(self.key)
        with self.assertRaises(ValueError):
            self.ws.change(self.data(first))
        self.ws.settings["hiddenProjects"].clear()
        second["queueProject"] = ""
        with self.assertRaises(ValueError):
            self.ws.change(self.data(first, second))
        self.ws.settings["profile"] = "Other"
        with self.assertRaises(ValueError):
            self.ws.change(self.data(first))
        self.assertFalse(archive.is_archived(first))

    def test_inferred_project_and_restore_after_unlink(self):
        a = self.add()
        a.pop("queueProject")
        self.ws.change(self.data(a))
        self.assertTrue(archive.is_archived(a))
        a["queueProject"] = ""
        with self.assertRaises(ValueError):
            self.ws.change(self.data(a, restore=True))
        self.ws.change(self.data(a, restore=True, key=""))
        self.assertFalse(archive.is_archived(a))
        self.assertEqual(a["queueProject"], "")

    def test_write_failure_archives_nothing_and_preserves_queue(self):
        jobs = [self.add(), self.add()]
        self.ws.save()
        before = deepcopy(jobs)
        disk = self.ws.file.read_bytes()
        with patch.object(self.ws, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.ws.change(self.data(*jobs))
        self.assertEqual(jobs, before)
        self.assertEqual(self.ws.file.read_bytes(), disk)

    def test_move_skips_archived_neighbors(self):
        a, b, c = self.add("One"), self.add("Two"), self.add("Three")
        self.ws.change(self.data(b))
        self.ws.change(dict(op="down", id=a["id"]))
        self.assertEqual(self.ws.jobs, [c, b, a])
        self.assertTrue(archive.is_archived(b))

    def test_no_stale_commands_or_invalid_archive_records(self):
        job = self.add()
        command = self.data(job)
        self.ws.change(command)
        for op in ("auto", "remove", "run", "confirm_task", "move_profile"):
            with self.assertRaisesRegex(ValueError, "Restore"):
                self.ws.change(dict(op=op, id=job["id"]))
        on_disk = json.loads(self.ws.file.read_bytes())
        entry = on_disk["jobs"][0]
        for change in (dict(state="Review"), dict(runs=3), dict(taskArchive=True), dict(taskArchive={})):
            with self.assertRaises(recovery.DamagedQueue):
                recovery.read_queue(json.dumps(dict(on_disk, jobs=[dict(entry, **change)])))
        self.ws.change(self.data(job, restore=True))
        with self.assertRaises(ValueError):
            self.ws.change(command)

    def test_reply_never_falls_back_to_a_different_run_task_or_event(self):
        a, b = self.add(), self.add()
        self.ws._add_event(a, "Codex", "Old run")
        a["runs"] += 1
        self.ws._add_event(b, "Codex", "Wrong task")
        self.ws._add_event(a, "Review", "Status only")
        self.assertEqual(archive.reply_for(a, self.ws.events), "")
        self.ws._add_event(a, "Codex", "Current answer")
        self.assertEqual(archive.reply_for(a, self.ws.events), "Current answer")

    @unittest.skipUnless(os.environ.get("CC_TEST_QT"), "Qt checks")
    def test_archived_cycle_starts_at_zero_without_hiding_file_checks(self):
        from project_table import file_checks, project_cells, project_progress, progress_percent
        a, b = self.add(), self.add()
        self.ws.change(self.data(a, b))
        row = dict(self.row(), progress=(13, 20, "Project file"))
        self.assertEqual(project_progress(row), (0, 0, "Queue tasks"))
        self.assertEqual(project_cells(row)[1][0], "Tasks · 0%")
        self.assertIn("13/20", file_checks(row))
        self.assertEqual(progress_percent(0, 0), "0%")
        self.add("Start fresh", state="Queued")
        row = dict(self.row(), progress=(20, 20, "Project file"))
        self.assertEqual(project_progress(row), (0, 1, "Queue tasks"))
        self.ws.change(self.data(a, restore=True))
        self.assertEqual(project_progress(self.row()), (1, 2, "Queue tasks"))


@unittest.skipUnless(os.getenv("CC_TEST_QT") == "1", "Requires a disposable desktop")
class HistoryWidgets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import test_batch_defaults
        test_batch_defaults.BatchWidgets.setUpClass()

    def setUp(self):
        import test_batch_defaults
        x = self.x = test_batch_defaults.BatchWidgets()
        self.addCleanup(x.doCleanups)
        x.setUp()
        self.home, self.ws, self.key = x.home, x.ws, x.key
        self.a, self.b, self.c = self.ws.jobs
        for job in (self.a, self.b):
            job.update(state="Done", runs=1, ownerCompletion=[job["id"], 1])
            self.ws._add_event(job, "Codex", "Details for " + job["title"])
        self.home.go(0)
        self.home.refresh()

    def open(self, key=None):
        from archive_ui import TaskHistory
        return self.x.dialog(TaskHistory, self.key if key is None else key)

    def test_filter_selection_preview_cancel_restore_and_queue_counts(self):
        history = self.open()
        self.assertEqual(history.items.count(), 2)
        self.assertFalse(history.save_btn.isEnabled())
        history.search.setText("first")
        history.select_all.click()
        self.assertIn("50%", history.preview.text())
        self.assertIn("Details for First", history.details.toPlainText())
        history.search.clear()
        history.select_all.click()
        self.assertIn("0%", history.preview.text())
        history.cancel_btn.click()
        self.assertFalse(history.isVisible())
        self.assertFalse(any(map(archive.is_archived, self.ws.jobs)))
        history = self.open()
        history.select_all.click()
        history.save_btn.click()
        self.assertFalse(history.isVisible())
        self.home.refresh()
        self.assertEqual([j["id"] for j in self.home.queue.jobs], [self.c["id"]])
        self.assertFalse(self.home.queue.up.isEnabled())
        self.assertFalse(self.home.queue.down.isEnabled())
        self.assertEqual(len(self.home.dashboard.selection["archivedJobs"]), 2)
        self.assertIn("0%", self.home.dashboard.progress.text())
        self.assertIn("2", self.home.dashboard.history.text())
        history = self.open("")
        self.assertTrue(history.restoring())
        history.search.setText("second")
        history.select_all.click()
        history.save_btn.click()
        self.home.refresh()
        self.assertEqual(len(self.home.queue.jobs), 2)
        self.assertEqual(self.home.dashboard.meter.value(), 1)
        self.assertIn("50%", self.home.dashboard.progress.text())
        self.assertEqual(self.c["state"], "Done")
        self.assertFalse(self.ws.settings["enabled"])

    def test_all_archived_meter_is_empty_and_never_busy(self):
        self.c["ownerCompletion"] = [self.c["id"], 1]
        self.home.refresh()
        history = self.open()
        history.select_all.click()
        history.save_btn.click()
        self.home.refresh()
        self.assertEqual(self.home.queue.jobs, [])
        self.assertEqual(self.home.dashboard.meter.maximum(), 1)
        self.assertEqual(self.home.dashboard.meter.value(), 0)
        history = self.open()
        self.assertTrue(history.restoring())
        self.assertEqual(history.items.count(), 3)
        history.select_all.click()
        self.assertIn("100%", history.preview.text())
        history.save_btn.click()
        self.home.refresh()
        self.assertEqual(len(self.home.queue.jobs), 3)

    def test_filter_never_archives_hidden_selection_or_another_profile(self):
        self.b["profile"] = "Other"
        self.home.refresh()
        history = self.open("")
        self.assertEqual(history.items.count(), 0)
        history.close()
        history = self.open()
        self.assertEqual(history.items.count(), 1)
        history.select_all.click()
        history.search.setText("not found")
        self.assertFalse(history.save_btn.isEnabled())
