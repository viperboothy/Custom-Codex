"""Settings, local support exports, notifications and update history on a private desktop."""
import json
import os
import time
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile


@unittest.skipUnless(os.environ.get("CC_TEST_QT") == "1", "Requires a private test display")
class LocalCentre(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_chat_tools import ChatTools
        ChatTools.setUpClass()

    def setUp(self):
        from test_chat_tools import ChatTools
        from updates import Updates
        obj = self.case = ChatTools()
        self.addCleanup(obj.doCleanups)
        obj.setUp()
        self.home, self.ws, self.win = obj.home, obj.ws, obj.win
        self.win.timer.stop()
        self.root, self.profile, self.pump, self.box = obj.path, obj.profile, obj.pump, obj.box
        self.client = Updates(self.root / "updates", "3.0.6")
        for route in ("updates_ui.updater", "updates.updater"):
            mocked = patch(route, return_value=self.client)
            mocked.start()
            self.addCleanup(mocked.stop)

    def test_directory_search_and_update_navigation(self):
        from settings_ui import Preferences
        from updates_ui import UpdateDialog
        from software_ui import SoftwareUpdates
        from PySide6.QtWidgets import QPushButton
        p = self.box(Preferences)
        self.assertEqual(p.sections.count(), 16)
        for query, expected in (("quiet", "Queue"), ("timesTamps", "Chat"), ("application updates", "Updates"),
                                ("tools", "Desktop Tools"), ("memory", "Chat"), ("report bug", "Help & Support"),
                                ("cost report", "Usage & Billing"), ("keyboard", "Keyboard")):
            p.search.setText(query)
            self.pump()
            self.assertEqual(p.sections.currentItem().text(), expected)
        p.search.setText("nothing matches this")
        self.assertEqual(p.pages.currentIndex(), p.sections.count())
        p.search.setText("updates")
        self.assertTrue(p.update_status.isVisible())
        with patch.object(self.home, "dialog") as dialog:
            for title, destination in (("Application updates…", UpdateDialog), ("Installed programs…", SoftwareUpdates)):
                item = next(b for b in p.findChildren(QPushButton) if b.text() == title)
                item.click()
                dialog.assert_called_with(destination)
            self.home.open_updates()
            dialog.assert_called_with(Preferences, "Updates")

    def test_settings_appearance_keyboard_and_visibility(self):
        import appearance
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QApplication, QPushButton
        from locations import BUILD_LABEL
        from settings_ui import Preferences
        app = QApplication.instance()
        self.addCleanup(appearance.apply, app, "dark")
        for mode, width, height in (("dark", 980, 620), ("light", 1280, 800)):
            appearance.apply(app, mode)
            self.win.resize(width, height)
            self.pump()
            self.assertLessEqual(self.win.width(), width)
            self.assertLessEqual(self.win.height(), height)
            self.assertEqual(self.home.build.text(), BUILD_LABEL)
            self.assertTrue(self.home.build.isVisible())
            p = self.box(Preferences)
            p.resize(min(800, width - 60), min(675, height - 65))
            for key in p.pages_by_name:
                p.sections.setCurrentRow(p.pages_by_name[key])
                self.pump()
                self.assertTrue(p.save_btn.visibleRegion().contains(p.save_btn.rect().center()))
                self.assertEqual(p.sections.currentItem().text(), key)
                self.assertLessEqual(p.pages.currentWidget().widget().width(), p.pages.currentWidget().viewport().width())
            self.assertTrue(any(b.text() == "What’s new…" for b in p.findChildren(QPushButton)))
            p.reject()
            self.pump()
        self.win.activateWindow()
        self.home.chat.prompt.setFocus()
        self.pump()
        def press(key, modifiers=Qt.KeyboardModifier.NoModifier):
            for event in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                app.sendEvent(self.home.chat.prompt, QKeyEvent(event, key, modifiers))
                self.pump()
        with patch.object(self.home, "dialog") as dialog:
            press(Qt.Key.Key_F1)
            dialog.assert_called_with(Preferences, "Help & Support")
            press(Qt.Key.Key_Comma, Qt.KeyboardModifier.ControlModifier)
            dialog.assert_called_with(Preferences)
        press(Qt.Key.Key_F11)
        self.assertTrue(self.win.isFullScreen())
        press(Qt.Key.Key_F11)
        self.assertFalse(self.win.isFullScreen())

    def test_local_checks_exclude_ambient_credentials_and_share_names(self):
        import local_health
        from pathlib import Path
        self.assertRaises(ValueError, local_health.local_path, "https://example.invalid/file")
        self.assertRaises(ValueError, local_health.local_path, r"\\server\folder\file")
        self.assertRaises(ValueError, local_health.local_path, "//server/folder/file")
        binary = self.root / "codex"
        binary.touch(mode=0o700)
        with patch("locations.codex_executable", return_value=binary), \
             patch.dict(os.environ, dict(CODEX_HOME="private", OPENAI_API_KEY="private")), \
             patch("local_health.subprocess.run") as probe:
            probe.return_value = Mock(returncode=0, stdout=b"codex-cli 0.180.0\n")
            self.assertEqual(local_health.cli_version(), "0.180.0")
            self.assertEqual(probe.call_args.args[0], [str(binary.resolve()), "--version"])
            env = probe.call_args.kwargs["env"]
            self.assertNotIn("OPENAI_API_KEY", env)
            self.assertEqual(env["CODEX_HOME"], env["HOME"])
            self.assertNotEqual(env["HOME"], "private")
            self.assertFalse(Path(env["HOME"]).exists())
            probe.return_value = Mock(returncode=0, stdout=b"PRIVATE TEXT")
            self.assertEqual(local_health.cli_version(), "")

    def test_short_window_keeps_the_five_metric_actions_and_stop_visible(self):
        from settings_ui import Access, Billing, Credit, Reserve
        from ui_parts import ReadDialog
        # Repeat after Qt has recalculated the compact minimum size.
        for _ in range(3):
            self.win.resize(845, 525)
            self.pump()
        self.home.refresh()
        h = self.home
        self.assertLessEqual(self.win.height(), 525)
        self.assertLessEqual(self.win.width(), 845)
        with patch.object(h, "dialog") as show:
            for metric, dialog in ((h.codex, ReadDialog), (h.reserve, Reserve), (h.api, Billing),
                                   (h.credit, Credit), (h.pc, Access)):
                self.assertTrue(metric.shortcut.visibleRegion().contains(metric.shortcut.rect().center()))
                self.assertTrue(metric.shortcut.accessibleName())
                metric.shortcut.click()
                self.assertIs(show.call_args.args[0], dialog)
        self.assertTrue(h.stop.visibleRegion().contains(h.stop.rect().center()))
        self.assertTrue(h.chat.prompt.isVisible())

    def test_save_display_and_cancel_do_not_overwrite_queue(self):
        from settings_ui import Preferences
        before = self.ws.file.read_bytes()
        edit = self.box(Preferences)
        edit.timestamps.button(2).click()
        edit.compact.setChecked(True)
        edit.reject()
        self.assertEqual(before, self.ws.file.read_bytes())
        p = self.box(Preferences, "Chat")
        p.timestamps.button(2).click()
        p.compact.setChecked(True)
        p.timers.setChecked(False)
        p.drafts.setChecked(True)
        p.suggest.setChecked(False)
        p.duration.setValue(22)
        p.parallel.setValue(3)
        with patch.object(self.home.chat, "privacy_changed") as privacy:
            p.save_btn.click()
            self.assertFalse(p.isVisible(), p.error.text())
            privacy.assert_called_once_with()
        saved = json.loads(self.ws.file.read_bytes())["settings"]
        self.assertEqual(saved["maxRunning"], 3)
        self.assertEqual(saved["durationAlert"], 22)
        self.assertEqual(saved["chatTimestamps"], "exact")
        self.assertTrue(saved["compactMode"] and saved["persistDrafts"])
        self.assertFalse(saved["showTimers"] or saved["suggestMemory"] or saved["enabled"])
        self.assertFalse(self.home.codex.caption.isVisible())
        self.home.refresh()
        p = self.box(Preferences, "Appearance")
        self.assertTrue(p.compact.isChecked())
        p.compact.click()
        with patch.object(self.ws, "save", side_effect=OSError("Storage busy")):
            p.save_btn.click()
        self.assertTrue(p.error.isVisible())
        self.assertTrue(self.ws.settings["compactMode"])

    def test_models_scope_and_stale_model_rejected(self):
        from models import visible_models
        from settings_ui import ModelDefault
        models = visible_models([dict(model="example", supportedReasoningEfforts=[
            dict(reasoningEffort="high")], defaultReasoningEffort="high", serviceTiers=[dict(id="priority")])])
        self.ws.catalog[self.profile]["models"] = models
        self.home.refresh()
        p = self.box(ModelDefault)
        p.picker.model.select("example")
        p.picker.speed.select("priority")
        p.save_btn.click()
        self.assertFalse(p.isVisible(), p.error.text())
        profile = self.profile
        self.assertEqual(self.ws.settings["defaultChatModel"][profile],
                         {"model": "example", "effort": "high", "speed": "priority"})
        p = self.box(ModelDefault)
        self.ws.catalog[profile]["models"] = {}
        p.save_btn.click()
        self.assertIn("unavailable", p.error.text())
        p.picker.model.select("")
        p.save_btn.click()
        self.assertNotIn(profile, self.ws.settings["defaultChatModel"])

    def test_local_report_privacy_and_review(self):
        from support_ui import Report, ReviewReport
        from locations import VERSION
        self.ws.chat.messages.append(("You", "A private conversation."))
        p = self.box(Report)
        self.assertRaises(ValueError, p.markdown)
        p.title.setText("Reopening a conversation")
        p.category.select("Chat")
        p.description.setPlainText("The latest message is hidden. sk-personalkey123")
        p.expected.setPlainText("Show the end")
        p.actual.setPlainText("Start is shown")
        p.steps.setPlainText("Reopen a conversation")
        p.frequency.select("Every time")
        md = p.markdown()
        for key in (str(self.root), str(VERSION), self.ws.owner.email, "personalkey123", "private conversation"):
            self.assertNotIn(key, md)
        for key in ("Chat", "Every time", "Show the end", "Start is shown", "Reopen a conversation"):
            self.assertIn(key, md)
        p.system.click()
        self.assertIn(VERSION, p.markdown())
        self.assertNotIn(self.ws.owner.email, p.markdown())
        path = self.root / "Reviewed.md"
        rev = ReviewReport(p, md, None)
        rev.editor.setPlainText("Only this revised report")
        with patch("support_ui.QFileDialog.getSaveFileName", return_value=(str(path), "")):
            rev.save_btn.click()
        self.assertEqual(path.read_text().strip(), "Only this revised report")
        f = self.box(Report, True)
        f.title.setText("New shortcut")
        f.description.setPlainText("Please add a shortcut.")
        self.assertIn("Feature request", f.markdown())
        self.assertNotIn("Frequency", f.markdown())

    def test_reviewed_screenshot_contains_only_pixels_and_no_path(self):
        from PySide6.QtGui import QImage
        from support_ui import Report, ReviewReport
        p = self.box(Report)
        p.title.setText("Example")
        p.description.setPlainText("Sample")
        image = QImage(8, 8, QImage.Format.Format_RGB32)
        image.fill(0)
        image.setText("Metadata", "private account")
        source = self.root / "Private file.png"
        self.assertTrue(image.save(str(source)))
        with patch("support_ui.QFileDialog.getOpenFileName", return_value=(str(source), "")):
            p.choose()
        self.assertTrue(p.screenshot)
        self.assertFalse(QImage.fromData(p.screenshot).textKeys())
        path = self.root / "Reviewed.zip"
        rev = ReviewReport(p, p.markdown(), p.screenshot)
        with patch("support_ui.QFileDialog.getSaveFileName", return_value=(str(path), "")):
            rev.save_btn.click()
        with ZipFile(path) as f:
            self.assertEqual(f.namelist(), ["report.md", "screenshot.png"])
            self.assertNotIn(source.name, f.read("report.md").decode())
            self.assertNotIn(b"private account", f.read("screenshot.png"))
        p.remove_image.click()
        self.assertFalse(p.screenshot)

    def test_diagnostics_are_local_actionable_and_sanitised(self):
        from support_ui import Diagnostics, Report
        self.ws.catalog_errors[self.profile] = "Untrusted error with private content"
        self.ws.settings["projects"][self.profile] = {str(self.root / "missing folder"):
                                                       dict(priority="normal", fallback="never")}
        self.ws.monitor_thread = Mock()
        self.ws.monitor_thread.is_alive.return_value = True
        self.addCleanup(setattr, self.ws, "monitor_thread", None)
        self.home.refresh()
        with patch("local_health.cli_version", return_value="0.180.0"), patch(
                "github_updates._request", side_effect=AssertionError("Unexpected request")):
            p = self.box(Diagnostics)
            self.case.wait(lambda: not p.working)
        self.assertTrue(p.result, p.error.text())
        self.assertEqual(len(p.result["checks"]), 8)
        checks = {x["name"]: x["status"] for x in p.result["checks"]}
        self.assertEqual(checks["Synchronisation"], "Review")
        self.assertEqual(checks["Project folders"], "Review")
        self.assertEqual(checks["Local data"], "OK")
        self.assertEqual(checks["Queue scheduler"], "Paused")
        out = self.root / "checks.json"
        with patch("support_ui.QFileDialog.getSaveFileName", return_value=(str(out), "")):
            p.export.click()
        exported = out.read_text(encoding="utf8")
        self.assertEqual(json.loads(exported)["cli"], "0.180.0")
        for token in ("private content", "missing folder", '"profile"', self.ws.owner.email, str(self.root)):
            self.assertNotIn(token, exported)
        report = self.box(Report, False, p.result)
        report.title.setText("Example")
        report.description.setPlainText("Sample")
        self.assertTrue(report.checks.isChecked())
        self.assertIn("Local checks", report.markdown())
        self.assertNotIn("0.180.0", report.markdown())
        report.checks.click()
        self.assertNotIn("Local checks", report.markdown())

    def test_only_include_checks_attaches_the_diagnostics_preview(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QPushButton
        from support_ui import Diagnostics, Report
        report = self.box(Report)
        report.title.setText("Example")
        report.description.setPlainText("Sample")
        results = dict(cli="0.180.0", checks=[dict(name="Allowance", status="OK", detail="Local status")])
        actions = []

        def choose(label):
            dialog = QApplication.activeModalWidget()
            buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
            actions.append(set(buttons))
            if label == "window close":
                dialog.close()
            elif label in buttons:
                buttons[label].click()
            if dialog.isVisible():
                dialog.reject()

        with patch.object(Diagnostics, "run", lambda d: d.show_results(results)):
            for label in ("window close", "Cancel", "Include checks"):
                QTimer.singleShot(0, lambda target=label: choose(target))
                report.checks.click()
                self.assertIn("Cancel", actions[-1])
                self.assertNotIn("Close", actions[-1])
                accepted = label == "Include checks"
                self.assertEqual(report.checks.isChecked(), accepted)
                self.assertEqual(report.diagnostics, results if accepted else None)
                self.assertEqual("Local checks" in report.markdown(), accepted)
                self.assertNotIn("0.180.0", report.markdown())
        report.checks.click()
        self.assertNotIn("Local checks", report.markdown())

    def test_notifications_filter_follow_and_persist(self):
        from notifications_ui import NoticeLog, NotificationCentre
        s = self.ws.settings
        self.ws.change(dict(op="add", folder=self.case.folder, title="Check this", prompt="Task", pc=False, auto=False))
        self.ws.record(self.ws.jobs[0], "Done", "Review tests", True)
        self.ws.catalog_errors[self.profile] = "Private provider response"
        self.ws.limits.update(allowed=False, exhausted=True)
        self.ws.limits["windows"][0]["left"] = 0
        self.home.refresh()
        self.home.refresh()
        log = self.home.alerts
        rows = log.rows(s)
        self.assertEqual([e["target"] for e in rows].count("allowance"), 1)
        self.assertEqual([e["target"] for e in rows].count("sync"), 1)
        self.assertNotIn("Private provider", log.path.read_text())
        self.assertFalse(log.rows(dict(s, profile="another profile")))
        fresh = NoticeLog(self.ws.file)
        self.assertEqual(fresh.rows(s), rows)
        p = self.box(NotificationCentre)
        p.search.setText("Review tests")
        self.assertEqual(p.entries.count(), 1)
        self.assertTrue(p.open_btn.isEnabled())
        p.open_btn.click()
        self.assertEqual(self.home.pages.currentIndex(), 1)
        self.assertEqual(self.home.queue.selected["id"], self.ws.jobs[0]["id"])
        p = self.box(NotificationCentre)
        p.unread.click()
        p.read.click()
        self.assertFalse(p.entries.count())
        self.assertEqual(NoticeLog(self.ws.file).unread(s), 0)
        self.ws.limits.update(allowed=True, exhausted=False)
        self.ws.limits["windows"][0]["left"] = 50
        self.home.refresh()
        p.refresh()
        self.assertIn("Allowance available", p.details.toPlainText())

    def test_alerts_fire_once_per_duration_and_route_to_the_right_place(self):
        from notifications_ui import NotificationCentre
        from settings_ui import Billing
        s, log = self.home.state, self.home.alerts
        s["api"]["left"] = 0
        s["chat"].update(busy=True, startedAt=time.time() - 61, thread="thread")
        s["settings"]["durationAlert"] = 1
        s["approvals"] = [dict(jobId=s["chat"]["id"], id="pending", detail="Private token")]
        log.observe(self.home)
        log.observe(self.home)
        s["chat"].update(busy=False)
        log.observe(self.home)
        entries = log.rows(s["settings"])
        for kind in ("Duration alert", "Reply finished", "Spending limit reached", "Approval needed"):
            self.assertEqual(sum(e["kind"] == kind for e in entries), 1)
        self.assertNotIn("Private token", log.path.read_text())
        p = self.box(NotificationCentre)
        p.search.setText("spending")
        with patch.object(self.home, "dialog") as target:
            p.open_btn.click()
        target.assert_called_with(Billing)
        log.forget_thread(self.profile, "thread")
        self.assertNotIn("Reply finished", log.path.read_text())

    def test_project_budget_alert_and_bad_optional_notification_entries(self):
        from notifications_ui import NotificationCentre, project_budget
        s, log = self.home.state, self.home.alerts
        s["settings"]["notifications"] = [None, {}, {"profile": self.profile, "time": "unknown"}]
        s["jobs"] = [dict(id="only", profile=self.profile, folder=self.case.folder, state="Waiting",
                          waitReason="Project daily API limit reached")]
        log.observe(self.home)
        log.observe(self.home)
        rows = log.rows(s["settings"])
        self.assertEqual([e["job"] for e in rows if e["kind"] == "Check project spending"], ["only"])
        self.assertEqual(log.unread(s["settings"]), len(rows))
        p = self.box(NotificationCentre)
        p.search.setText("project spending")
        with patch.object(self.home, "dialog") as show:
            p.open_btn.click()
            show.assert_called_once_with(project_budget, self.profile, self.case.folder)

    def test_queue_approval_targets_only_the_live_request_and_timer_is_recorded_once(self):
        import threading
        from home import Approve
        from approval_ui import ApprovalCentre
        from notifications_ui import NotificationCentre
        ws = self.ws
        ws.change(dict(op="add", folder=self.case.folder, title="Check", prompt="Task", pc=False, auto=True))
        ws.settings.update(enabled=True, durationAlert=1, notify=True)
        ws.schedule(self.profile)
        run = ws.active
        run.turn = "now"
        run.job["startedAt"] = time.time() - 70
        replies = []
        worker = threading.Thread(target=lambda: replies.append(run.approve("Review command", "Private action")),
                                  daemon=True)
        worker.start()
        try:
            self.case.wait(lambda: bool(ws.approvals))
            with patch.object(self.home.host, "alert") as alert:
                self.home.refresh()
                self.home.refresh()
                alert.emit.assert_called_once_with("Duration alert", "Work has been running for at least 1 minute.")
            req = self.home.state["approvals"][0]
            self.assertEqual(ws.settings["notifications"][-1]["request"], req["id"])
            self.assertNotIn("Private action", self.home.alerts.path.read_text())
            p = self.box(NotificationCentre)
            p.search.setText("approval needed")
            with patch.object(self.home, "dialog") as show:
                p.open_btn.click()
                show.assert_called_once_with(Approve, req)
            self.assertFalse(replies)
            # Reviewing an action, then leaving the prompt, must never permit it.
            review = self.box(Approve, req)
            review.close()
            worker.join(2)
            self.assertEqual(replies, [False])
            self.home.refresh()
            p = self.box(NotificationCentre)
            p.search.setText("approval needed")
            with patch.object(self.home, "dialog") as show:
                p.open_btn.click()
                show.assert_called_once_with(ApprovalCentre, None, "history")
        finally:
            run.cancel()
            worker.join(2)
            run.execute()

    def check_question_links(self, run):
        from notifications_ui import NotificationCentre
        from test_turn_control import request
        from live_ui import Answer
        run.turn, run.client = "now", Mock()
        run.request(request(run))
        first = run.activity.pending["one"]
        self.home.refresh()
        # A later question can reuse a protocol id before the next desktop refresh.
        run.activity.resolve(run, "one")
        run.request(request(run))
        second = run.activity.pending["one"]
        self.home.refresh()
        self.assertNotEqual(first.notice, second.notice)
        for question in (first, second):
            p = self.box(NotificationCentre)
            p.search.setText("question")
            self.assertEqual(p.entries.count(), 2)
            for row in range(p.entries.count()):
                p.entries.setCurrentRow(row)
                if p.item().get("request") == question.notice:
                    break
            self.assertEqual(p.item().get("request"), question.notice)
            with patch.object(self.home, "dialog") as show:
                p.open_btn.click()
                if question is first:
                    show.assert_not_called()
                else:
                    show.assert_called_once_with(Answer, run, second)
        run.client.send.assert_not_called()
        self.assertNotIn("How should we handle", str(self.home.alerts.rows(self.ws.settings)))

    def test_question_opens_matching_chat_question_without_answering(self):
        self.case.fixture()
        ws = self.ws
        ws.send_message(ws.chat.ident, "Ask about the screen")
        run = ws.active
        try:
            self.check_question_links(run)
        finally:
            ws.stop_message()
            run.execute()

    def test_queue_question_alert_cannot_open_a_later_question(self):
        ws = self.ws
        ws.change(dict(op="add", folder=self.case.folder, title="Check", prompt="Task", pc=False, auto=True))
        ws.settings["enabled"] = True
        ws.schedule(self.profile)
        run = ws.active
        run.job["thread"] = "queue-thread"
        try:
            self.check_question_links(run)
            self.assertEqual(ws.settings["notifications"][-1]["request"], run.activity.pending["one"].notice)
        finally:
            run.cancel()
            run.execute()

    def test_leaving_a_program_check_preserves_results_but_never_permission(self):
        from threading import Event
        from PySide6.QtCore import QCoreApplication, QEvent, QTimer
        from PySide6.QtWidgets import QMessageBox
        from software_ui import SoftwareUpdates, program_history
        from software_updates import Package, Report, BREW
        package = Package(BREW, "formula", "demo", "Demo", "1", "2")
        manager = Mock(name="manager")
        manager.name, manager.path = BREW, self.root
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def check():
            started.set()
            release.wait(5)
            if manager.scan.call_count == 1:
                return Report((package,))
            raise ValueError("Private manager error")

        def leave_check():
            started.clear()
            release.clear()
            with patch("software_ui.Manager", return_value=manager):
                p = SoftwareUpdates(self.home)
            p.show()
            p.check_btn.click()
            self.assertTrue(started.wait(2))
            self.assertTrue(p.close())
            p.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

        manager.scan.side_effect = check
        leave_check()
        with patch("software_ui.Manager", side_effect=AssertionError("Started a second scan")):
            reopened = self.box(SoftwareUpdates)
        self.assertFalse(reopened.check_btn.isEnabled())
        self.assertFalse(reopened.update_btn.isEnabled())
        release.set()
        self.case.wait(lambda: not reopened.working)
        self.assertEqual(reopened.apps.count(), 1)
        self.assertEqual(len(program_history(self.ws.file)), 1)
        manager.scan.assert_called_once()
        reopened.apps.setCurrentRow(0)
        QTimer.singleShot(0, lambda: reopened.findChild(QMessageBox).close())
        reopened.update_btn.click()
        manager.upgrade.assert_not_called()
        self.assertFalse(self.ws.maintenance)

        def stale_confirmation(*_):
            reopened.reject()
            return True

        with patch("software_ui.message", side_effect=stale_confirmation) as confirm:
            reopened.update_btn.click()
            confirm.assert_called_once()
        manager.upgrade.assert_not_called()
        self.assertFalse(self.ws.maintenance)

        leave_check()
        release.set()
        self.case.wait(lambda: self.home.program_scan is None)
        rows = program_history(self.ws.file)
        self.assertEqual(len(rows), 2)
        self.assertIn("Check failed", rows[-1]["text"])
        self.assertNotIn("Private manager error", str(rows))
        self.assertEqual([i["kind"] for i in self.home.alerts.items if i["target"] == "programs"],
                         ["Program check", "Program check failed"])
        manager.upgrade.assert_not_called()

    def test_program_checks_history_notifications_and_side_conversation_guard(self):
        from software_ui import SoftwareUpdates, program_history
        from software_updates import Package, Report, BREW
        from settings_ui import Preferences
        from notifications_ui import NotificationCentre
        package = Package(BREW, "formula", "demo", "Demo", "1", "2")
        manager = Mock()
        manager.name, manager.path = BREW, self.root
        manager.scan.return_value = Report((package,), ("Raw manager warning",))
        manager.upgrade.return_value = Report(())
        with patch("software_ui.Manager", return_value=manager):
            p = self.box(SoftwareUpdates)
        self.assertFalse(program_history(self.ws.file))
        p.check_btn.click()
        self.case.wait(lambda: not p.working)
        self.assertIn("1 available", p.checked.text())
        self.assertIn("Check incomplete", p.checked.text())
        self.assertNotIn("Raw manager warning", str(program_history(self.ws.file)))
        p.apps.setCurrentRow(0)
        with patch("software_ui.message", return_value=True):
            with patch.object(self.ws, "side_request", Mock()):
                p.update_btn.click()
                manager.upgrade.assert_not_called()
            p.update_btn.click()
        self.case.wait(lambda: not p.working)
        manager.upgrade.assert_called_once_with(package)
        self.assertIn("Update completed", program_history(self.ws.file)[-1]["text"])
        self.assertIn("Demo", self.box(Preferences, "Updates").update_status.text())
        manager.scan.side_effect = ValueError("Manager fault with private content")
        p.check_btn.click()
        self.case.wait(lambda: not p.working)
        self.assertIn("Check failed", p.checked.text())
        self.assertNotIn("private content", str(program_history(self.ws.file)))
        self.assertNotIn("Demo", self.home.alerts.path.read_text())
        n = self.box(NotificationCentre)
        n.search.setText("program updated")
        with patch.object(self.home, "dialog") as show:
            n.open_btn.click()
            show.assert_called_once_with(SoftwareUpdates)

    def test_update_history_is_sanitised_and_the_badge_moves_to_settings(self):
        import github_updates as gh
        from settings_ui import Preferences
        from updates_ui import UpdateDialog, history, last_check_text
        d = self.box(UpdateDialog)
        with patch("github_updates.check", side_effect=ValueError("Private network message")):
            d.check_btn.click()
            self.case.wait(lambda: not d.working)
        self.assertIn("Check failed", last_check_text(self.client))
        self.assertNotIn("Private network", json.dumps(history(self.client)))
        with patch("github_updates.check", return_value=gh.Result("4.1.0", b"archive", "Release text")):
            d.check_btn.click()
            self.case.wait(lambda: not d.working)
        self.home.refresh()
        self.assertIn("4.1.0", d.last_check.text())
        self.assertIn("•", self.home.prefs.text())
        with patch.object(self.home, "dialog") as settings:
            self.home.prefs.click()
            settings.assert_called_once_with(Preferences, "Updates")
        self.assertEqual([row["event"] for row in history(self.client)], ["Check failed", "Update verified"])
        self.assertNotIn("Release text", (self.client.root / "history.json").read_text())
        self.assertTrue(any(e["target"] == "updates" for e in self.home.alerts.rows(self.ws.settings)))
        self.ws.side_request = Mock()
        self.addCleanup(setattr, self.ws, "side_request", None)
        d.check_btn.click()
        self.assertIn("side conversation", d.error.text())

    def test_release_notes_only_prompt_after_upgrade(self):
        from support_ui import WhatsNew, notes
        from updates_ui import history
        self.home.offer_news("999.0.0")
        self.assertIsNone(self.home.news)
        self.ws.recovery_notice = "Verified saved tasks after installing the update"
        self.win.resize(980, 620)
        self.home.offer_news("3.0.6")
        self.home.go(0)
        self.home.refresh()
        self.pump()
        self.assertTrue(self.home.news.isVisible())
        self.assertLessEqual(self.win.height(), 620)
        self.home.go(1)
        self.home.refresh()
        self.pump()
        self.assertTrue(self.home.news.isVisible())
        self.assertLessEqual(self.win.height(), 620)
        self.home.go(3)
        self.home.refresh()
        self.assertFalse(self.home.news.isVisible())
        self.home.dismiss_news()
        self.assertIsNone(self.home.news)
        self.assertEqual(history(self.client)[0]["event"], "Version opened")
        p = self.box(WhatsNew)
        self.assertIn("Jump to latest", p.overview.toPlainText())
        self.assertIn("Settings → Updates", notes()[1])

    def test_verified_upgrade_starts_in_queue_with_both_review_and_news_then_clears(self):
        import recovery
        from locations import VERSION
        self.ws.settings["appVersion"] = "3.0.6"
        self.ws.change(dict(op="add", folder=self.case.folder, title="Preserved", prompt="Task",
                            pc=False, auto=False))
        with patch("updates.unpack", return_value=(VERSION, {})):
            recovery.prepare(self.ws, Mock(), b"fixture")
        owner = self.ws.owner
        self.win.finish_session()
        self.win.resize(980, 620)
        self.win.connect_account(self.profile, owner, True)
        self.pump()
        home = self.win.hosted
        self.assertEqual(home.pages.currentIndex(), 1)
        self.assertTrue(home.news.isVisible())
        self.assertTrue(home.recovery_button.isVisible())
        self.assertFalse(home.ws.settings["enabled"])
        self.assertEqual(home.ws.jobs[0]["title"], "Preserved")
        self.assertLessEqual(self.win.height(), 620)
        home.dismiss_news()
        self.win.finish_session()
        self.win.connect_account(self.profile, owner, True)
        self.pump()
        self.assertIsNone(self.win.hosted.news)


if __name__ == "__main__":
    unittest.main()
