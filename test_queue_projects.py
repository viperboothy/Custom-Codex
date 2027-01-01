"""Local task assignment and live chat regression tests. Only use disposable profiles."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
import json
import os
import unittest

import inventory
import recovery
import test_project_setup as fixture
import workspace as w


@unittest.skipUnless(os.environ.get("CC_TEST_QT") == "1", "Requires an isolated Qt display")
class DesktopCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.ProjectWidgets.setUpClass()

    def setUp(self):
        self.case = x = fixture.ProjectWidgets()
        self.addCleanup(x.doCleanups)
        x.setUp()
        self.ws, self.home, self.profile = x.ws, x.home, x.profile
        self.q, self.page, self.dashboard = self.home.queue, x.page, x.dashboard
        self.form = self.q.composer
        self.root = x.root / "Harbour Suite"
        self.child = self.root / "Desktop"
        self.child.mkdir(parents=True)
        self.other = "Second profile"
        profiles = patch.dict(w.PROFILES, {self.other: x.root / "second-profile"})
        profiles.start()
        self.addCleanup(profiles.stop)
        self.key = self.profile + "/project/a"
        self.remote = self.other + "/folder/" + str(self.root)
        self.ws.catalog[self.other] = dict(threads=[], projects=[], loading=False)
        self.ws.settings["addedProjects"][self.other] = [str(self.root)]
        self.refresh()

    def refresh(self):
        self.ws.catalog_revision += 1
        self.home.refresh()
        self.case.pump()

    def existing(self, state="Paused"):
        t = self.ws.threads[0]
        t["cwd"] = str(self.child)
        self.ws.catalog[self.profile]["projects"] = []
        self.refresh()
        self.ws.change(dict(op="add", thread="thread", folder=str(self.child), auto=False, pc=False,
                            title="Desktop candidate", prompt="Build a release"))
        self.job = self.ws.jobs[0]
        self.job.update(state=state, runs=2, source="codex", lastTurn="active", sent=True)
        self.ws.set_project(self.profile, str(self.child), "High", "empty")
        self.ws.save()
        self.home.go(1)
        self.refresh()
        self.assertFalse(self.q.selected.get("linkedProject"))
        self.assertTrue(self.q.assign.isVisible())
        return self.job

    def move(self, value, **kwargs):
        j = self.job
        data = dict(op="queue_project", id=j["id"], profile=j["profile"], folder=j["folder"],
                    queueProject=value, expected=j.get("queueProject"))
        self.ws.change(dict(data, **kwargs))
        self.home.refresh()


class AssignmentTests(DesktopCase):
    def test_assign_running_task_across_profiles_in_native_dialog(self):
        from PySide6.QtCore import QTimer
        from tasks_ui import AssignProject
        job = self.existing("Running")
        self.ws.active = w.Run(self.ws, job)
        try:
            before = deepcopy(job)
            settings = deepcopy(self.ws.settings)
            prior = self.ws.active
            results = []
            def choose():
                d = self.home.active_dialog
                if not isinstance(d, AssignProject):
                    d.reject()
                    return
                d.project.select(self.remote)
                results.append((d.project.currentData(), d.detail.text()))
                d.save_btn.click()
                if d.isVisible():
                    results.append(d.error.text())
                    d.reject()
            QTimer.singleShot(0, choose)
            self.q.assign.click()
            self.assertEqual(len(results), 1, results)
            self.assertEqual(results[0][0], self.remote)
            self.assertIn(self.profile, results[0][1])
            self.assertIs(self.ws.active, prior)
            self.assertIs(self.ws.active.job, job)
            self.assertEqual(job, dict(before, queueProject=self.remote))
            settings["linkedChatProjects"] = {self.profile: {"thread": self.remote}}
            self.assertEqual(self.ws.settings, settings)
            self.assertEqual(self.q.selected["linkedProject"], self.remote)
            self.assertTrue(self.q.open_project.isVisible())
            self.assertTrue(self.q.open_chat.isVisible())
            self.q.open_project.click()
            p = self.dashboard.selection
            self.assertEqual(p["key"], self.remote)
            self.assertEqual(p["folders"], [str(self.root)])
            self.assertTrue(p["inProgress"])
            self.assertEqual([j["id"] for j in p["jobs"]], [job["id"]])
            self.assertNotIn(str(self.child), p["rules"])
            self.dashboard.queue_tasks.click()
            self.assertEqual(self.home.pages.currentIndex(), 1)
            self.assertEqual(self.q.selected["id"], job["id"])
            self.assertEqual(self.q.selected["rule"], dict(priority="High", fallback="empty"))
            with patch.object(self.home, "dialog") as dlg:
                self.q.rule.click()
            self.assertEqual(dlg.call_args.args[1]["profile"], self.profile)
            self.assertEqual(dlg.call_args.args[2], str(self.child))
        finally:
            self.ws.active = None

    def test_link_survives_reopen_and_temporarily_missing_profile(self):
        job = self.existing()
        self.move(self.remote)
        saved = json.loads(self.ws.file.read_bytes())
        self.assertIn("queueProject", recovery.identity(saved)["tasks"][0])
        self.assertEqual(saved["jobs"][0]["queueProject"], self.remote)
        with patch.object(w, "daemon", return_value=None):
            second = w.Workspace(owner=self.ws.owner, profile=self.profile)
        try:
            self.assertEqual(second.jobs[0], job)
            self.assertFalse(any(r["jobs"] for r in inventory.project_rows(second.view())))
            second.catalog = self.ws.catalog
            rows = inventory.project_rows(second.view())
            self.assertEqual([p["key"] for p in rows if p["jobs"]], [self.remote])
            self.assertEqual(second.jobs[0]["state"], "Paused")
            self.assertFalse(second.active or second.jobs[0]["once"] or second.jobs[0]["auto"])
        finally:
            second.shutdown()

    def test_create_project_from_task_folder_and_unlink_then_restore_auto(self):
        from tasks_ui import AssignProject, TRACK
        job = self.existing()
        d = AssignProject(self.home, self.q.selected)
        d.project.select(TRACK)
        d.apply()
        d.reject()
        self.refresh()
        key = self.profile + "/folder/" + str(self.child)
        self.assertEqual(self.q.selected["linkedProject"], key)
        self.assertEqual(self.ws.settings["addedProjects"][self.profile], [str(self.child)])
        self.assertEqual(self.q.selected["rule"]["fallback"], "empty")
        self.move("")
        self.assertFalse(self.q.selected.get("linkedProject"))
        self.assertFalse(any(p["jobs"] for p in self.dashboard.projects))
        self.assertEqual(job["thread"], "thread")
        self.move(None)
        self.assertNotIn("queueProject", job)
        self.assertEqual(self.q.selected["linkedProject"], key)
        self.assertEqual(self.ws.settings["threadProjects"][self.profile]["thread"], "folder/" + str(self.child))

    def test_cancel_removed_hidden_stale_and_foreign_targets_cannot_change_job(self):
        from tasks_ui import AssignProject
        job = self.existing()
        initial = deepcopy(job)
        d = AssignProject(self.home, self.q.selected)
        d.project.select(self.remote)
        d.reject()
        self.assertEqual(job, initial)
        with self.assertRaises(ValueError):
            self.move("A made-up profile/project/missing")
        with self.assertRaises(ValueError):
            self.move(self.remote, expected="stale")
        with self.assertRaises(ValueError):
            self.move(self.remote, folder=str(self.root))
        with patch.object(self.ws, "owner", None), self.assertRaises(ValueError):
            self.move(self.remote)
        self.ws.settings["hiddenProjects"] = [self.remote]
        with self.assertRaises(ValueError):
            self.move(self.remote)
        self.ws.settings["hiddenProjects"] = []
        self.ws.catalog.pop(self.other)
        with self.assertRaises(ValueError):
            self.move(self.remote)
        self.assertEqual(job, initial)
        self.assertFalse(self.ws.active)

    def test_write_failure_does_not_leave_a_false_assignment(self):
        self.existing("Running")
        old = self.ws.file.read_bytes()
        snapshot = deepcopy(self.ws.settings)
        with patch.object(self.ws, "save", side_effect=OSError("test only")):
            with self.assertRaises(OSError):
                self.move(self.remote)
            with self.assertRaises(OSError):
                self.move(self.profile + "/folder/" + str(self.child), track=True)
        self.assertNotIn("queueProject", self.job)
        self.assertEqual(snapshot, self.ws.settings)
        self.assertEqual(old, self.ws.file.read_bytes())

    def test_new_queue_task_selects_named_shared_root_and_preserves_explicit_target(self):
        self.ws.catalog[self.profile]["projects"].append(dict(id="c", name="Another", roots=[dict(path=self.case.folder)]))
        self.home.go(1)
        self.refresh()
        form = self.form
        key = self.profile + "/project/c"
        form.project.select(key)
        self.assertEqual(form.folder_path, self.case.folder)
        form.prompt.setPlainText("Keep this draft intact")
        form.auto.setChecked(False)
        self.refresh()
        self.assertEqual(form.project.currentData(), key)
        self.assertEqual(form.prompt.toPlainText(), "Keep this draft intact")
        form.send.click()
        j, = self.ws.jobs
        self.assertEqual(j["projectId"], "c")
        self.assertEqual(j["queueProject"], key)
        self.assertEqual(self.q.selected["linkedProject"], key)
        self.assertNotEqual(form.project.currentData(), key)
        self.assertFalse(self.ws.active or j["auto"] or j["once"])

    def test_queue_with_existing_chat_keeps_original_folder_and_never_sends_foreign_id(self):
        self.home.go(1)
        f = self.form
        f.thread.select("thread")
        f.prompt.setPlainText("Review the queue")
        f.auto.setChecked(False)
        f.project.select(self.remote)
        self.assertFalse(f.folder.isEnabled())
        self.assertEqual(f.folder_path, self.case.folder)
        self.refresh()
        f.send.click()
        job, = self.ws.jobs
        self.assertEqual(job["profile"], self.profile)
        self.assertEqual(job["thread"], "thread")
        self.assertEqual(job["folder"], self.case.folder)
        self.assertEqual(job["queueProject"], self.remote)
        self.assertNotIn("projectId", job)
        self.assertFalse(any(self.ws.settings["threadProjects"].values()))
        self.assertEqual(self.q.selected["linkedProject"], self.remote)
        self.home.open_project(self.remote)
        self.assertEqual(self.dashboard.job_id, job["id"])
        self.dashboard.resume.click()
        self.assertEqual(self.q.selected["id"], job["id"])

    def test_duplicate_inherits_assignment_without_start_or_permissions(self):
        self.existing()
        self.move(self.remote)
        self.ws.change(dict(op="duplicate", id=self.job["id"]))
        other = self.ws.jobs[-1]
        self.assertEqual(other["queueProject"], self.remote)
        self.assertFalse(other["thread"] or other["auto"] or other["once"] or other["pc"])
        self.assertEqual(other["folder"], self.job["folder"])

    def test_hidden_assigned_project_recovers_without_reassigning_chat(self):
        self.existing()
        self.move(self.remote)
        self.home.change("visibility", key=self.remote, profile=self.other, hide=True)
        self.assertFalse(self.q.selected.get("linkedProject"))
        self.assertIn("unavailable", self.q.selected["linked"].lower())
        self.home.change("visibility", key=self.remote, profile=self.other, hide=False)
        self.assertEqual(self.q.selected["linkedProject"], self.remote)
        self.assertEqual(self.q.selected["linkedChat"], "thread")


    def test_compact_task_fields_stay_accessible_across_resizes_and_paid_options(self):
        f = self.form
        self.home.go(1)
        self.q.enabled.click()
        self.case.pump()
        f.thread.select("thread")
        f.project.select(self.remote)
        f.title.setText("Review the saved chat")
        f.prompt.setPlainText("Keep these instructions")
        f.fallback.select("reserve")
        f.api_only.setChecked(True)
        for width, height in [(980, 620), (1280, 725), (1400, 800), (1272, 920), (980, 620)]:
            self.case.win.resize(width, height)
            self.q.editor.resize(min(width - 64, 650), height - 64)
            self.case.pump()
            self.assertGreaterEqual(f.prompt.height(), 65)
            self.assertEqual(f.project.currentData(), self.remote)
            self.assertEqual(f.thread.currentData(), "thread")
            self.assertEqual(f.folder_path, self.case.folder)
            self.assertEqual(f.prompt.toPlainText(), "Keep these instructions")
            self.assertEqual(f.title.text(), "Review the saved chat")
            self.assertTrue(f.api_only.isChecked())
            for control in (f.title, f.thread, f.project, f.prompt, f.fill_prompt, f.send):
                self.assertTrue(control.visibleRegion().contains(control.rect().center()))

    def test_deleting_dashboard_project_blocks_open_link_then_keeps_completed_task(self):
        from deletion import Target, check, _commit
        job = self.existing("Paused")
        self.move(self.remote)
        self.ws.change(dict(op="settings", profile=self.other, mode="ask", apps=[],
                            screen=False, input=False, notify=False))
        self.refresh()
        p = next(p for p in self.dashboard.projects if p["key"] == self.remote)
        target = Target.project(p)
        with self.assertRaises(ValueError):
            check(self.ws, target)
        job["state"] = "Done"
        finished = check(self.ws, target)
        self.assertEqual(finished, {job["id"]})
        _commit(self.ws, target, (), finished)
        self.assertEqual(self.ws.jobs[0], dict(job, queueProject=""))
        self.assertTrue(self.child.is_dir())

    def test_linking_local_folder_to_codex_keeps_task_profile_and_dashboard_target(self):
        from local_sync import link_folder
        self.existing()
        self.move(self.remote)
        self.ws.change(dict(op="settings", profile=self.other, mode="ask", apps=[],
                            screen=False, input=False, notify=False))
        self.refresh()
        p = next(p for p in self.dashboard.projects if p["key"] == self.remote)
        def fake_create(ws, profile, name, path, request, check, commit, threads):
            check()
            return commit(dict(id="new", name=name, roots=[dict(path=path)]))
        with patch("local_sync.create_named", fake_create):
            new = link_folder(self.ws, p)
        self.refresh()
        self.assertEqual(self.ws.jobs[0]["queueProject"], new)
        self.assertEqual(self.ws.jobs[0]["profile"], self.profile)
        self.assertNotIn("projectId", self.ws.jobs[0])
        self.assertEqual(self.q.selected["linkedProject"], new)


class LiveChatTests(DesktopCase):
    def setUp(self):
        super().setUp()
        self.home.go(3)
        self.t = self.ws.threads[0]
        self.idle = dict(self.t, id="idle", title="Read while work continues", updated=self.t["updated"]+10)
        self.ws.threads.append(self.idle)
        if len(self.ws.catalog[self.profile]["threads"]) == 1:
            self.ws.catalog[self.profile]["threads"].append(self.idle)
        self.ws.chat.reset(self.case.folder, "idle", self.idle["title"])
        self.refresh()

    def rows(self):
        return [self.page.chats.item(i) for i in range(self.page.chats.count())]

    def test_real_highlight_and_count_clear_without_changing_selected_chat(self):
        from chat_ui import IN_PROGRESS, USER
        from PySide6.QtCore import Qt
        from appearance import apply, paint
        from PySide6.QtWidgets import QApplication
        self.ws.change(dict(op="add", folder=self.case.folder, thread="thread", pc=False,
                            auto=False, title="Try", prompt="Try"))
        job = self.ws.jobs[0]
        job.update(state="Running", source="codex")
        p = self.page
        p.prompt.setPlainText("Keep this draft")
        self.refresh()
        self.assertEqual(p.chats.currentItem().data(USER), "idle")
        self.assertTrue(p.active_count.isVisible())
        self.assertTrue(p.current_activity.isHidden())
        self.assertEqual(p.active_count.text(), "● 1")
        self.assertEqual(self.rows()[0].data(USER), "thread")
        self.assertIn("In progress", self.rows()[0].data(Qt.ItemDataRole.AccessibleTextRole))
        self.assertTrue(self.rows()[0].data(IN_PROGRESS))
        self.assertFalse(self.rows()[1].data(IN_PROGRESS))
        for theme in ("light", "dark"):
            apply(QApplication.instance(), theme)
            self.case.pump()
            rect = p.chats.visualItemRect(self.rows()[0])
            pic = p.chats.viewport().grab().toImage()
            self.assertEqual(pic.pixelColor(1, rect.center().y()).name(), paint("#9fc9ff").name())
        p.active_count.click()
        self.assertEqual(p.filter.currentData(), "running")
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.ws.chat.thread, "idle")
        p.search.setText("unknown term")
        self.assertFalse(self.rows())
        p.search.clear()
        self.assertEqual(len(self.rows()), 1)
        job["state"] = "Paused"
        self.home.refresh()
        self.assertFalse(self.rows())
        p.active_count.click()
        self.assertTrue(p.active_count.isHidden())
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(p.prompt.toPlainText(), "Keep this draft")
        self.assertEqual(p.chats.currentItem().data(USER), "idle")

    def test_same_thread_id_different_profile_only_highlights_the_live_one(self):
        from chat_ui import IN_PROGRESS, USER
        remote = dict(self.t, profile=self.other, active=True, title="Other running")
        self.ws.catalog[self.other]["threads"] = [remote]
        self.refresh()
        active = [row for row in self.rows() if row.data(IN_PROGRESS)]
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0].data(USER), "other/" + self.other + "/thread")
        self.assertIn("Other running", active[0].text())
        self.idle.update(active=True)
        self.home.refresh()
        self.assertTrue(self.page.current_activity.isVisible())
        self.assertEqual(self.page.active_count.text(), "● 2")
        self.page.filter.select("running")
        self.assertEqual(len(self.rows()), 2)
        remote.update(active=False)
        self.idle.update(active=False, goal={"objective":"Future", "status":"active"})
        self.home.refresh()
        self.assertFalse(self.rows())
        self.assertFalse(self.page.current_activity.isVisible())

    def test_active_reply_before_first_thread_becomes_one_saved_row(self):
        from chat_ui import USER, IN_PROGRESS
        from PySide6.QtCore import Qt
        self.ws.chat.reset(self.case.folder, title="New question")
        chat = self.ws.chat
        chat.busy = True
        try:
            self.home.refresh()
            p = self.page
            self.assertTrue(p.current_activity.isVisible())
            self.assertEqual(p.active_count.text(), "● 1")
            p.filter.select("running")
            pending, = self.rows()
            self.assertTrue(pending.data(IN_PROGRESS))
            self.assertFalse(pending.flags() & Qt.ItemFlag.ItemIsSelectable)
            self.assertIn("Sending", pending.text())
            chat.thread = "new"
            self.home.refresh()
            row, = self.rows()
            self.assertEqual(row.data(USER), "new")
            self.assertNotIn("Sending", row.text())
            self.ws.threads.append(dict(self.t, id="new", title="Saved question", active=True))
            self.refresh()
            self.assertEqual(len(self.rows()), 1)
        finally:
            chat.busy = False
        self.ws.threads[-1].update(active=False)
        self.refresh()
        self.assertFalse(self.rows())
        self.assertFalse(self.page.current_activity.isVisible())

    def test_queue_before_thread_scan_and_waiting_goal(self):
        from chat_ui import IN_PROGRESS
        self.ws.change(dict(op="add", folder=self.case.folder, auto=False, pc=False,
                            title="Early run", prompt="Test"))
        job = self.ws.jobs[0]
        job.update(state="Running", source="codex")
        self.home.refresh()
        self.page.filter.select("running")
        row, = self.rows()
        self.assertIn("Early run", row.text())
        self.assertTrue(row.data(IN_PROGRESS))
        job["thread"] = "thread"
        self.home.refresh()
        row, = self.rows()
        self.assertIn(self.t["title"], row.text())
        for status in ("Review", "Queued", "Ready", "Paused", "Failed", "Waiting", "Done"):
            job["state"] = status
            self.home.refresh()
            self.assertFalse(self.rows(), status)
        self.t.update(active=True)
        self.home.refresh()
        self.assertEqual(len(self.rows()), 1)
        self.t.update(active=False)
        self.home.refresh()
        self.assertFalse(self.rows())
