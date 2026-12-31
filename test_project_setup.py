"""Project and payment workflows. Only disposable folders, profiles and simulated replies."""

import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from accounts import Identity
import codex_bridge
from project_setup import ProjectPlan, create_project, destination, review_state, steps_from_text
import test_native as native
import workspace as w


def fake_project(method, data):
    assert method == "project/create" and data["idempotencyKey"]
    return dict(project=dict(name=data["name"], roots=data["roots"], id="native-project"))


class SetupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.owner = Identity("test", "demo@example.invalid", "plus", "Test")
        self.folder = str(self.root / "Garden")
        for p in (
            patch.object(w, "STATE", self.root / "local"),
            patch.object(w, "daemon"),
            patch.dict(w.PROFILES, {"local": self.root / "profile"}, clear=True),
            patch.dict(os.environ, {"CUSTOM_CODEX_API_KEY": "", "OPENAI_ADMIN_KEY": ""}),
            patch("project_setup.matches", return_value=True),
        ):
            p.start()
            self.addCleanup(p.stop)
        client = patch("project_setup.Codex")
        self.client = client.start().return_value
        self.client.projects.return_value = []
        self.client.call.side_effect = fake_project
        self.addCleanup(client.stop)
        self.ws = w.Workspace(self.owner, "local")
        self.addCleanup(self.ws.shutdown)
        self.ws.settings.update(enabled=False, reserve=17)
        self.ws.save()
        self.expected = review_state(self.ws, "local", self.folder)

    def plan(self, **values):
        return ProjectPlan("local", "Garden", self.folder, True, **values)

    def test_new_folder_chat_only_creates_no_task_or_paid_access(self):
        key, job = create_project(self.ws, self.plan(draft="local draft"), self.expected)
        self.client.initialize.assert_called_once_with(inventory=True)
        self.client.call.assert_called_once()
        self.assertEqual(key, "local/project/native-project")
        self.assertTrue(Path(self.folder).is_dir())
        self.assertFalse(job or self.ws.jobs or self.ws.active or self.ws.settings["enabled"])
        self.assertEqual(
            self.ws.settings["projects"]["local"][self.folder], dict(priority="Normal", fallback="never")
        )
        self.assertNotIn("local draft", self.ws.file.read_text())

    def test_existing_folder_preserves_files_and_queues_manual_once(self):
        path = Path(self.folder)
        path.mkdir()
        marker = path / "My original"
        marker.write_text("Keep")
        plan = ProjectPlan("local", "Plan", self.folder, False, "High", "empty", queue="manual", prompt="Test")
        key, ident = create_project(self.ws, plan, self.expected)
        self.assertEqual(marker.read_text(), "Keep")
        self.assertEqual(len(self.ws.jobs), 1)
        job = self.ws.jobs[0]
        self.assertEqual((job["id"], job["projectId"], job["folder"]), (ident, "native-project", self.folder))
        self.assertFalse(job["pc"] or job["auto"] or job["once"] or job["runs"] or job["thread"])
        self.assertEqual(self.ws.settings["reserve"], 17)
        with self.assertRaisesRegex(ValueError, "already belongs"):
            create_project(self.ws, plan, review_state(self.ws, "local", self.folder))
        self.assertEqual(len(self.ws.jobs), 1)
        self.assertEqual(self.client.call.call_count, 1)

    def test_checklist_and_policy_saved_with_queue_in_one_write(self):
        plan = self.plan(
            checklist="- [x] First\nSecond\nThird",
            queue="continuous",
            fallback="reserve",
            priority="High",
            prompt="Verify",
        )
        with patch.object(self.ws, "save", wraps=self.ws.save) as persist:
            key, ident = create_project(self.ws, plan, self.expected)
        persist.assert_called_once()
        reopened = w.Workspace(self.owner, "local")
        self.addCleanup(reopened.shutdown)
        j = reopened.jobs[0]
        self.assertEqual(j["id"], ident)
        self.assertTrue(j["auto"])
        self.assertFalse(j["runs"] or reopened.settings["enabled"])
        self.assertEqual(j["approved"], reopened.settings["checklists"][key])
        self.assertEqual(j["approved"][0]["status"], "completed")
        self.assertEqual(j["continuous"], key)
        self.assertEqual(
            reopened.settings["projects"]["local"][self.folder], dict(priority="High", fallback="reserve")
        )

    def test_queue_auto_respects_off_and_manual_flags(self):
        _, ident = create_project(self.ws, self.plan(queue="auto", prompt="Test"), self.expected)
        self.assertEqual(ident, self.ws.jobs[0]["id"])
        self.assertTrue(self.ws.jobs[0]["auto"])
        self.ws.schedule("local")
        self.assertIsNone(self.ws.active)
        self.assertFalse(self.ws.settings["enabled"])

    def test_invalid_draft_task_checklist_policy_and_paths_do_no_work(self):
        for bad in ("", ".", "..", "../trick", "a/b", "CON", "a\\b", "NUL.txt"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                destination(bad, str(self.root), True)
        for plan in (
            self.plan(draft="x" * 30001),
            self.plan(queue="auto"),
            self.plan(fallback="yes"),
            self.plan(queue="continuous", checklist="[x] Done", prompt="Hi"),
            self.plan(priority="Highest"),
            self.plan(queue="auto", prompt="Test", model="unavailable"),
        ):
            with self.assertRaises(ValueError):
                create_project(self.ws, plan, self.expected)
        for text in ("a\n" * 201, "x" * 501, "[ ]   "):
            with self.assertRaises(ValueError):
                steps_from_text(text)
        self.assertFalse(Path(self.folder).exists() or self.ws.jobs or self.ws.settings["projects"])
        self.client.call.assert_not_called()

    def test_stale_billing_profile_or_project_is_rejected_before_mkdir(self):
        with patch("project_setup.matches", return_value=False), self.assertRaises(ValueError):
            create_project(self.ws, self.plan(), self.expected)
        self.client.projects.return_value = [dict(name="Existing", roots=[dict(path=self.folder)])]
        with self.assertRaises(ValueError):
            create_project(self.ws, self.plan(), self.expected)
        self.client.projects.return_value = []
        self.ws.settings["enabled"] = True
        with self.assertRaisesRegex(ValueError, "settings changed"):
            create_project(self.ws, self.plan(queue="auto", prompt="Test"), self.expected)
        self.client.call.assert_not_called()
        self.assertFalse(Path(self.folder).exists() or self.ws.jobs)

    def test_uncertain_create_or_failed_commit_cannot_leave_a_runnable_job(self):
        data = self.ws.file.read_bytes()
        with (
            patch.object(self.ws, "save", side_effect=OSError("full")),
            self.assertRaisesRegex(ValueError, "Refresh"),
        ):
            create_project(self.ws, self.plan(queue="auto", prompt="Task", fallback="api_only"), self.expected)
        self.assertTrue(Path(self.folder).is_dir())
        self.assertFalse(self.ws.jobs or self.ws.settings["projects"] or self.ws.catalog["local"]["projects"])
        self.assertEqual(data, self.ws.file.read_bytes())
        self.client.call.side_effect = codex_bridge.RpcError("unconfirmed")
        with self.assertRaisesRegex(ValueError, "may have created"):
            create_project(self.ws, ProjectPlan("local", "Garden", self.folder, False), self.expected)
        self.assertFalse(self.ws.jobs or self.ws.settings["projects"])


@unittest.skipUnless(os.environ.get("CC_TEST_QT") == "1", "Requires disposable Qt display")
class ProjectWidgets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        native.NativeTests.setUpClass()

    def setUp(self):
        x = native.NativeTests()
        self.addCleanup(x.doCleanups)
        x.setUp()
        self.ws, self.home, self.pump, self.win = x.ws, x.home, x.pump, x.win
        self.root, self.profile, self.folder = x.path, x.profile, str(x.folder)
        self.page, self.dashboard = self.home.chat, self.home.dashboard
        self.ws.settings["enabled"] = False
        self.win.resize(980, 620)
        self.home.refresh()
        self.pump()

    def wait(self, ready, timeout=4):
        end = time.monotonic() + timeout
        while not ready() and time.monotonic() < end:
            self.pump()
            time.sleep(0.01)
        self.assertTrue(ready())
        self.pump()

    def add_folder(self):
        path = Path(self.folder) / "Garden"
        path.mkdir()
        self.home.change(
            "project", folder=str(path), profile=self.profile, track=True, priority="Low", fallback="never"
        )
        return str(path)

    def test_added_folder_draft_send_badge_dashboard_and_reopen(self):
        from chat_context import save_notes

        path = self.add_folder()
        self.home.go(3)
        page = self.page
        page.prompt.setPlainText("Draft")
        page.project.select("folder/" + path)
        self.assertEqual(page.project.currentText(), "Garden")
        self.assertEqual(self.ws.chat.folder, path)
        self.assertEqual(page.prompt.toPlainText(), "Draft")
        self.assertIn("Garden", page.project_tag.text())
        page.project_tag.click()
        self.assertEqual(self.dashboard.selection["roots"], [path])
        self.dashboard.new_chat.click()
        save_notes(self.ws, self.profile, "folder/" + path, "", "Green")
        self.home.refresh()
        page.send.click()
        job = self.ws.active.job
        self.assertEqual(job["folder"], path)
        self.assertFalse(job["projectId"])
        self.assertIn("Green", job["memory"]["project"]["value"])
        self.ws.active = None
        self.ws.chat.reset()
        t = dict(self.ws.threads[0], id="new", title="My garden", cwd=path, project=None)
        self.ws.threads.append(t)
        self.ws.catalog[self.profile]["threads"] = self.ws.threads
        self.ws.catalog_revision += 1
        self.home.refresh()
        self.home.open_chat(thread="new")
        self.assertEqual(self.ws.chat.project, "folder/" + path)
        self.assertEqual(self.page.project.currentText(), "Garden")
        self.assertFalse(self.ws.jobs)

    def test_assign_saved_chat_to_tracked_project_then_unlink(self):
        path = self.add_folder()
        self.home.open_chat(thread="thread")
        self.page.project.select("folder/" + path)
        self.assertEqual(self.ws.chat.folder, self.folder)
        self.assertEqual(self.page.project.currentText(), "Garden")
        self.assertEqual(self.ws.settings["threadProjects"][self.profile]["thread"], "folder/" + path)
        self.page.new.click()
        self.assertEqual(self.ws.chat.folder, path)
        self.home.open_chat(thread="thread")
        self.page.project.select("")
        self.assertFalse(any(p["threads"] for p in self.dashboard.projects))
        self.assertFalse(self.ws.chat.project)
        self.page.new.click()
        self.assertFalse(self.ws.chat.project or self.ws.chat.folder)

    def test_conflicting_folder_drafts_never_merge_and_restore_their_own_files(self):
        from attachments import Attachment

        self.home.open_chat(folder=self.folder, project="a")
        self.page.prompt.setPlainText("My project draft")
        self.page.add_files([Attachment("garden.txt", "Original attachment")])
        self.home.open_chat(folder="", project="")
        self.page.prompt.setPlainText("Another draft")
        self.page.project.select("a")
        self.assertFalse(self.page.project.currentData() or self.page.files)
        self.assertEqual(self.page.prompt.toPlainText(), "Another draft")
        self.assertIn("already has a draft", self.home.toast)
        self.page.prompt.clear()
        self.page.project.select("a")
        self.assertEqual(self.page.prompt.toPlainText(), "My project draft")
        self.assertEqual([a.name for a in self.page.files], ["garden.txt"])

    def test_no_cross_contamination_on_shared_root_or_rootless_and_focus(self):
        self.ws.catalog[self.profile]["projects"] += [
            dict(id="z", name="Shared", roots=[dict(path=self.folder)])
        ]
        self.ws.catalog_revision += 1
        self.home.refresh()
        page = self.page
        self.home.open_chat(folder=self.folder, project="a")
        page.prompt.setPlainText("One")
        page.focus.click()
        self.home.open_project(self.profile + "/project/z")
        self.dashboard.new_chat.click()
        self.assertFalse(page.focus.isChecked() or page.prompt.toPlainText())
        self.assertEqual(page.project.currentData(), "z")
        page.prompt.setPlainText("Two")
        self.home.open_project(self.profile + "/project/a")
        self.dashboard.new_chat.click()
        self.assertEqual(page.prompt.toPlainText(), "One")
        self.home.open_project(self.profile + "/project/b")
        self.dashboard.new_chat.click()
        self.assertFalse(self.ws.chat.folder or page.prompt.toPlainText())
        self.assertEqual(page.project.currentData(), "b")

    def test_other_verified_profile_requires_confirmation_and_keeps_draft(self):
        p = "Second profile"
        with patch.dict(w.PROFILES, {p: self.root / "other"}):
            self.ws.catalog[p] = dict(
                threads=[dict(self.ws.threads[0], profile=p, id="second", project="q")],
                projects=[dict(id="q", name="Other", roots=[dict(path=self.folder)])],
            )
            self.ws.catalog_revision += 1
            self.home.refresh()
            self.home.go(3)
            page = self.page
            page.prompt.setPlainText("Ready")
            self.assertEqual(page.chats.count(), 2)
            key = "other/" + p + "/project/q"
            self.assertGreater(page.project.findData(key), 0)
            with patch("home.message", return_value=False):
                page.project.select(key)
            self.assertEqual(self.ws.settings["profile"], self.profile)
            self.assertEqual(page.prompt.toPlainText(), "Ready")
            self.assertEqual(page.project.currentData(), "")
            with patch("home.message", return_value=True):
                page.project.select(key)
            self.assertEqual(self.ws.settings["profile"], p)
            self.assertEqual(self.ws.chat.project, "q")
            self.assertEqual(self.ws.chat.folder, self.folder)
            self.assertEqual(page.prompt.toPlainText(), "Ready")
            self.assertFalse(self.ws.jobs or self.ws.active or self.ws.settings["enabled"])
            with patch("home.message", return_value=True):
                page.open_other_chat("other/" + self.profile + "/thread")
            self.assertEqual(self.ws.chat.profile, self.profile)
            self.assertEqual(self.ws.chat.thread, "thread")

    def wizard(self):
        from project_wizard import ProjectWizard

        box = ProjectWizard(self.home)
        box.show()
        self.addCleanup(box.reject)
        box.name.setText("Garden")
        box.directory.setText(str(self.root))
        self.pump()
        self.assertEqual(box.pages.currentIndex(), 0)
        return box

    def test_wizard_cancel_and_back_make_no_changes(self):
        box = self.wizard()
        prior = self.ws.file.read_bytes()
        box.save_btn.click()
        box.draft.setPlainText("Local only")
        box.save_btn.click()
        box.queue.select("manual")
        box.save_btn.click()
        self.assertTrue(box.error.isVisible())
        box.prompt.setPlainText("Queue draft")
        box.save_btn.click()
        self.assertEqual(box.pages.currentIndex(), 3)
        self.assertIn("Queue draft", box.review.toPlainText())
        box.back.click()
        self.assertEqual(box.prompt.toPlainText(), "Queue draft")
        box.cancel_btn.click()
        self.assertEqual(prior, self.ws.file.read_bytes())
        self.assertFalse((self.root / "Garden").exists() or self.ws.jobs)

    def test_wizard_creates_project_chat_and_manual_queue_in_one_action(self):
        box = self.wizard()
        box.save_btn.click()
        box.draft.setPlainText("Local draft")
        box.steps.setPlainText("One\nTwo")
        box.save_btn.click()
        box.priority.select("High")
        box.queue.select("manual")
        box.prompt.setPlainText("Queue draft")
        box.save_btn.click()
        with patch("project_setup.matches", return_value=True), patch("project_setup.Codex") as factory:
            factory.return_value.projects.return_value = []
            factory.return_value.call.side_effect = fake_project
            box.save_btn.click()
            box.save_btn.click()
            self.wait(lambda: not box.working)
            factory.return_value.call.assert_called_once()
        self.assertTrue(box.result(), box.error.text())
        self.assertEqual(self.page.prompt.toPlainText(), "Local draft")
        self.assertEqual(self.home.pages.currentIndex(), 3)
        self.assertEqual(self.page.project.currentText(), "Garden")
        self.assertEqual(self.ws.chat.folder, str(self.root / "Garden"))
        self.assertEqual(self.page.project.currentData(), "native-project")
        self.assertEqual(len(self.ws.jobs), 1)
        self.assertEqual(self.ws.jobs[0]["prompt"], "Queue draft")
        self.assertFalse(self.ws.jobs[0]["auto"] or self.ws.active or self.ws.settings["enabled"])

    def test_declining_paid_setup_creates_nothing(self):
        box = self.wizard()
        box.save_btn.click()
        box.steps.setPlainText("One")
        box.save_btn.click()
        box.fallback.select("api_only")
        box.queue.select("continuous")
        box.save_btn.click()
        self.assertIn("Paid API only", box.review.toPlainText())
        self.assertIn("charge", box.warning.text())
        with patch("project_wizard.confirm_api", return_value=False), patch("project_setup.Codex") as factory:
            box.save_btn.click()
            factory.assert_not_called()
        self.assertFalse((self.root / "Garden").exists() or self.ws.jobs or self.ws.settings["projects"])

    def paid_clients(self):
        self.ws.configure_api("paid-example", 0, project_key="sk-local-test")
        self.home.refresh()
        self.home.open_chat(folder="")
        self.page.payment.select("api_only")
        paid, included = Mock(), Mock()
        included.account_type.return_value = "chatgpt"
        paid.start.return_value = "sample-thread"
        paid.call.return_value = dict(turn=dict(id="one"))
        paid.events.get.return_value = dict(
            method="turn/completed",
            params=dict(threadId="sample-thread", turn=dict(id="one", status="completed")),
        )
        for p in (
            patch("workspace.matches", return_value=True),
            patch("workspace.Codex", side_effect=lambda *a, **k: paid if k.get("paid_model") else included),
        ):
            p.start()
            self.addCleanup(p.stop)
        return paid

    def paid_turn(self, answer=True, remember=False):
        from home import Approve

        self.page.prompt.setPlainText("Question")
        self.page.send.click()
        run = self.ws.active
        worker = threading.Thread(target=run.execute, daemon=True)
        worker.start()
        try:
            if answer is not None:
                end = time.monotonic() + 3
                while not self.ws.approvals and worker.is_alive() and time.monotonic() < end:
                    time.sleep(0.01)
                self.assertTrue(self.ws.approvals)
                request = next(iter(self.ws.approvals.values()))["public"]
                box = Approve(self.home, request)
                self.assertTrue(box.cancel_btn.isDefault())
                self.assertIsNotNone(box.remember)
                self.assertFalse(box.remember.isChecked())
                box.remember.setChecked(remember)
                (box.save_btn if answer else box.cancel_btn).click()
                box.deleteLater()
            worker.join(3)
            self.assertFalse(worker.is_alive())
        finally:
            if worker.is_alive():
                run.cancel()
                worker.join(3)
        self.home.refresh()
        self.pump()

    def test_paid_only_opt_in_reuses_success_then_revokes(self):
        paid = self.paid_clients()
        self.paid_turn(False, True)
        self.assertFalse(self.ws.chat.can_reuse_payment() or paid.call.called)
        self.paid_turn(True, True)
        self.assertTrue(self.ws.chat.can_reuse_payment() and self.page.revoke.isVisible())
        self.assertIn("Send", self.page.send.text())
        self.paid_turn(None)
        self.assertEqual(paid.call.call_count, 2)
        self.page.revoke.click()
        self.assertFalse(self.ws.chat.can_reuse_payment())
        self.paid_turn(True, True)
        self.page.payment.select("codex")
        self.assertFalse(self.ws.chat.can_reuse_payment())
        self.assertNotIn("paidApproved", self.ws.file.read_text())
        self.assertNotIn("remember", self.ws.file.read_text())

    def test_failed_turn_no_reuse_and_not_available_for_one_off_media_or_desktop(self):
        from home import Approve

        paid = self.paid_clients()
        paid.authenticate_paid.side_effect = ValueError("Declined")
        self.paid_turn(True, True)
        self.assertFalse(self.ws.chat.can_reuse_payment() or paid.call.called)
        for payment in (True, False):
            box = Approve(
                self.home, dict(job="One", id="once", title="Confirm", payment=payment, detail="Request")
            )
            self.assertIsNone(box.remember)
            box.reject()

    def test_paid_session_clears_on_budget_key_rule_new_chat_and_stop(self):
        self.paid_clients()
        for op in ("budget", "key", "rule", "new", "stop"):
            with self.subTest(op=op):
                self.paid_turn(True, True)
                self.assertTrue(self.ws.chat.can_reuse_payment())
                if op == "budget":
                    self.ws.change(dict(op="budget", budget=10))
                    self.ws.change(dict(op="budget", budget=0))
                elif op == "key":
                    self.ws.configure_api("new-model", 0, project_key="sk-other")
                elif op == "rule":
                    self.ws.set_project(self.profile, self.ws.scratch(), "Normal", "reserve")
                elif op == "new":
                    self.page.new.click()
                    self.page.payment.select("api_only")
                else:
                    self.ws.change(dict(op="stop"))
                self.assertFalse(self.ws.chat.can_reuse_payment())
                self.home.refresh()
