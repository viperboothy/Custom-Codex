"""Disposable local coverage for recovery, browser policies, cost estimates and native controls."""

import json
import os
import tempfile
import time
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import project_history as history
import project_spend as spend
import run_checks
import test_project_setup as setup
import test_workspace as queue
import web_preview as web
import workspace as w


def sample_report(steps=None, broken=False):
    sizes = [
        dict(
            name=n,
            width=width,
            height=height,
            links=2,
            files=1,
            errors=["Missing page section"] if broken else [],
            warnings=[],
        )
        for n, width, height in web.SIZES
    ]
    return dict(
        entry="index.html",
        tests=len(steps or []),
        sizes=sizes,
        stepsKey=history.steps_key(steps or []),
        time=time.time(),
        label="Manual",
    )


class Checkpoints(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / "Project"
        self.folder.mkdir()
        self.store = self.root / "History"
        self.index = self.folder / "index.html"
        self.index.write_text("First\n")
        self.other = self.folder / "other.js"
        self.other.write_text("code")

    def test_selected_changes_and_recovery_checkpoint(self):
        point = history.snapshot(self.folder, self.store, "Before")
        self.index.write_text("Second\n")
        self.other.unlink()
        new = self.folder / "extra.py"
        new.write_text("original")
        diff = history.compare(self.folder, self.store, point)
        self.assertEqual(
            diff.changes(), {"extra.py": "Added", "index.html": "Changed", "other.js": "Deleted"}
        )
        self.assertIn("+Second", diff.diff("index.html"))
        with self.assertRaises(ValueError):
            history.restore(self.folder, self.store, diff, [])
        back = history.restore(self.folder, self.store, diff, ["index.html", "other.js"])
        self.assertEqual(self.index.read_text(), "First\n")
        self.assertEqual(self.other.read_text(), "code")
        self.assertEqual(new.read_text(), "original")
        self.assertIn("Before restore", history.describe(back))
        now = history.compare(self.folder, self.store, point)
        self.assertEqual(now.changes(), {"extra.py": "Added"})
        history.restore(self.folder, self.store, now, ["extra.py"])
        self.assertFalse(new.exists())
        reverse = history.compare(self.folder, self.store, back)
        history.restore(self.folder, self.store, reverse, list(reverse.changes()))
        self.assertEqual(new.read_text(), "original")
        self.assertEqual(self.index.read_text(), "Second\n")
        self.assertFalse(self.other.exists())

    def test_stale_review_and_replacement_link_refuse_restore(self):
        point = history.snapshot(self.folder, self.store, "Before")
        self.index.write_text("changed")
        view = history.compare(self.folder, self.store, point)
        self.index.write_text("newer")
        with self.assertRaisesRegex(ValueError, "changed"):
            history.restore(self.folder, self.store, view, ["index.html"])
        self.assertEqual(self.index.read_text(), "newer")
        self.index.unlink()
        try:
            self.index.symlink_to(self.other)
        except OSError:
            self.skipTest("Links unavailable on this computer")
        with self.assertRaises(ValueError):
            history.restore(self.folder, self.store, view, ["index.html"])
        self.assertEqual(self.other.read_text(), "code")

    def test_partial_write_rolls_back(self):
        before = history.snapshot(self.folder, self.store, "Before")
        self.index.write_text("web")
        self.other.write_text("script")
        view = history.compare(self.folder, self.store, before)
        original = history.write_file

        def fail(root, rel, value, expected):
            if rel == "other.js":
                raise OSError("Simulated save problem")
            original(root, rel, value, expected)

        with patch.object(history, "write_file", fail), self.assertRaises(OSError):
            history.restore(self.folder, self.store, view, ["index.html", "other.js"])
        self.assertEqual(self.index.read_text(), "web")
        self.assertEqual(self.other.read_text(), "script")
        self.assertEqual(history.summary(history.checkpoints(self.store)[0])["label"], "Before restore")

    def test_sensitive_files_exclusions_bounds_and_cancellation(self):
        for name in (
            ".env",
            "auth.json",
            "notes.token.txt",
            "credentials.json",
            "build/one.js",
            "dist/index.html",
            ".git/example.js",
            "node_modules/example.js",
            "tokens.yml",
            "private/data.js",
            "binary.exe",
        ):
            path = self.folder / name
            path.parent.mkdir(exist_ok=True)
            path.write_text("excluded")
        (self.folder / "note.txt").write_text("password = 'not-a-real-key'")
        (self.folder / "data.txt").write_text("sk-" + "x" * 40)
        files, skipped = history.scan(self.folder, self.store)
        self.assertGreater(skipped, 3)
        self.assertEqual(set(files), {"index.html", "other.js"})
        for name in ("../other.js", "C:/foo.js", "/foo/a.js", "folder/../../other.js", "AUX.txt"):
            self.assertFalse(history.tracked(name))
        with self.assertRaisesRegex(ValueError, "stopped"):
            history.snapshot(self.folder, self.store, "Cancelled", lambda: True)
        with patch.object(history, "MAX_FILES", 1), self.assertRaises(ValueError):
            history.snapshot(self.folder, self.store, "Too many")
        self.assertFalse(history.checkpoints(self.store))
        with patch.object(history, "HISTORY", 2):
            for name in ("first", "second", "last"):
                history.snapshot(self.folder, self.store, name)
            self.assertEqual(
                [history.summary(p)["label"] for p in history.checkpoints(self.store)], ["last", "second"]
            )

    def test_modified_archive_refused(self):
        point = history.snapshot(self.folder, self.store, "My copy")
        index = history.summary(point)
        with zipfile.ZipFile(point, "w") as z:
            z.writestr("index.json", json.dumps(index))
            z.writestr("0", "unexpected")
            z.writestr("1", "unexpected")
        with self.assertRaises(ValueError):
            history.compare(self.folder, self.store, point)
        self.assertEqual(self.index.read_text(), "First\n")

    def test_clear_history_preserves_test_and_other_profiles(self):
        owner = SimpleNamespace(file=self.root / "profileA.json")
        store = history.storage(owner, "local", self.folder)
        other = history.storage(owner, "work", self.folder)
        self.assertNotEqual(store, other)
        self.assertNotEqual(
            store, history.storage(SimpleNamespace(file=self.root / "profileB.json"), "local", self.folder)
        )
        steps = [dict(action="click", selector="#menu")]
        history.put_steps(store, steps)
        history.snapshot(self.folder, store, "Mine")
        history.snapshot(self.folder, other, "Theirs")
        with patch("web_preview.verify", return_value=sample_report(steps)):
            history.verify_page(store, self.folder, "auto")
        self.assertEqual(len(history.captures(store)), 1)
        history.clear_history(store)
        self.assertFalse(history.captures(store) or history.checkpoints(store))
        self.assertEqual(history.saved_steps(store), web.test_steps(steps))
        self.assertEqual(len(history.checkpoints(other)), 1)
        self.assertTrue(self.index.exists())


class ProjectPolicies(unittest.TestCase):
    def setUp(self):
        self.case = x = queue.QueueTests()
        self.addCleanup(x.doCleanups)
        x.setUp()
        self.ws = x.ws
        self.profile = "ChatGPT"
        self.job = x.ws.jobs[0]
        self.folder = x.folder
        self.ws.settings.update(apiModel="gpt-5.4-mini", enabled=True)
        self.model = self.ws.settings["apiModel"]
        self.ws._project_key = "sk-fixture"
        x.rules("reserve")

    def budget(self, daily=0.01, month=2, rates=(1, 0.25, 3)):
        spend.configure(self.ws, self.profile, self.folder, self.model, daily, month, rates)

    def usage(self, inputs=6000, cached=2000, outputs=2000, total=8000):
        return dict(
            last=dict(inputTokens=inputs, cachedInputTokens=cached, outputTokens=outputs),
            total=dict(totalTokens=total),
        )

    def test_cap_blocks_paid_auto_and_direct_but_included_can_resume(self):
        ws = self.ws
        self.budget()
        ws.settings["reserve"] = 30
        ws.limits = dict(allowed=True, exhausted=False, windows=[dict(left=30)])
        self.assertEqual(ws.route(self.job).source, "api")
        meter = spend.Meter(ws, self.job, self.model)
        meter.begin()
        self.assertIn("Unpriced", ws.route(self.job).reason)
        meter.update(self.usage())
        meter.update(self.usage())
        meter.finish(True)
        result = spend.summary(ws.settings, self.job)
        self.assertAlmostEqual(result["today"], 0.0105)
        self.assertEqual(result["turns"], 1)
        self.assertEqual(result["incomplete"], 0)
        for job in (self.job, dict(self.job, direct=True, payment="api"), dict(self.job, payment="api_only")):
            self.assertEqual(ws.route(job).source, "")
            self.assertIn("daily", ws.route(job).reason)
        self.assertNotEqual(spend.key(self.job), spend.key(dict(self.job, folder=self.folder + "/another")))
        self.assertEqual(spend.hold(ws.settings, dict(self.job, profile="elsewhere")), "")
        self.assertEqual(spend.hold(ws.settings, dict(self.job, folder=self.folder + "/subfolder")), "")
        self.assertIn("daily", spend.hold(json.loads(ws.file.read_text())["settings"], self.job))
        ws.limits["windows"][0]["left"] = 31
        self.assertEqual(ws.route(self.job).source, "codex")
        self.case.rules("api_only")
        self.assertIn("daily", ws.route(self.job).reason)
        self.case.rules("never")
        self.assertEqual(ws.route(self.job).source, "codex")

    def test_calendar_reset_and_multiple_updates(self):
        self.budget(0.01, 0.02)

        def utc(m, d):
            return datetime(2026, m, d, tzinfo=timezone.utc).timestamp()

        settings = self.ws.settings
        with patch.object(spend, "date", return_value="2026-05-15"):
            meter = spend.Meter(self.ws, self.job, self.model)
            meter.begin()
            for total in (8000, 16000):
                meter.update(self.usage(total=total))
            meter.finish(True)
        self.assertIn("daily", spend.hold(settings, self.job, utc(5, 15)))
        self.assertIn("monthly", spend.hold(settings, self.job, utc(5, 16)))
        self.assertFalse(spend.hold(settings, self.job, utc(6, 1)))
        self.assertAlmostEqual(spend.summary(settings, self.job, utc(5, 16))["month"], 0.021)
        self.assertEqual(spend.summary(settings, self.job, utc(5, 16))["today"], 0)

    def test_missing_incomplete_or_invalid_prices_require_review(self):
        self.budget()
        ws = self.ws
        for info, done in ((None, True), (self.usage(cached=99999), True), (self.usage(), False)):
            meter = spend.Meter(ws, self.job, self.model)
            meter.begin()
            if info:
                meter.update(info)
            meter.finish(done)
        self.assertEqual(spend.summary(ws.settings, self.job)["incomplete"], 3)
        self.assertIn("Unpriced", spend.hold(ws.settings, self.job))
        spend.reconcile(ws, self.profile, self.folder, spend.date(), 0.02)
        view = spend.summary(ws.settings, self.job)
        self.assertEqual(view["today"], 0.02)
        self.assertFalse(view["incomplete"])
        with self.assertRaises(ValueError):
            spend.reconcile(ws, self.profile, self.folder, spend.date(), 0)
        self.budget(0, 0)
        self.assertFalse(spend.hold(ws.settings, self.job))

    def test_cap_blocks_unpriced_modalities_and_unknown_model(self):
        ws = self.ws
        self.budget()
        for attrs in (dict(media=True), dict(chatMode="research")):
            self.assertIn("unpriced", spend.hold(ws.settings, dict(self.job, **attrs)))
        ws.chat.select(self.folder)
        with self.assertRaisesRegex(ValueError, "unpriced"):
            ws.send_message(ws.chat.ident, "Question", mode="research", payment="api_only")
        self.assertFalse(ws.active)
        ws.settings["apiModel"] = "model-without-a-rate"
        self.assertIn("prices", spend.hold(ws.settings, self.job))
        with self.assertRaises(ValueError):
            self.budget()
        spend.configure(ws, self.profile, self.folder, ws.settings["apiModel"], 1, 3, [0.3, 0, 0.5])
        self.assertFalse(spend.hold(ws.settings, self.job))
        self.assertEqual(spend.pricing({}, "gpt-5.4-mini-2026-03-17"), (0.75, 0.075, 4.5))

    def test_budget_saves_reset_consent_and_failed_write_keeps_previous_limits(self):
        ws = self.ws
        ws.chat.paid_approval = "remembered"
        self.budget()
        self.assertIsNone(ws.chat.paid_approval)
        for values in (
            (-1, 1, [1, 0, 2]),
            (1, 1, []),
            (1, 1, [0, 0, 0]),
            (1, 1, [1, 2, 1]),
            (float("nan"), 2, []),
        ):
            with self.assertRaises(ValueError):
                self.budget(*values)
        with patch.object(ws, "save", side_effect=OSError("Simulated disk full")), self.assertRaises(OSError):
            self.budget(0, 0)
        self.assertEqual(spend.summary(ws.settings, self.job)["daily"], 0.01)
        self.case.schedule(True)
        with self.assertRaisesRegex(ValueError, "finish"):
            self.budget()

    def test_browser_disabled_by_default_and_older_install_can_keep_working(self):
        self.assertFalse(self.job["webCheck"] or self.job["checkpoint"])
        with patch.object(run_checks, "engine_available", return_value=False):
            self.assertFalse(self.case.add()["webCheck"])
            self.assertTrue(self.case.add(checkpoint=True)["checkpoint"])
            with self.assertRaisesRegex(ValueError, "full Custom Codex"):
                self.case.add(webCheck="auto")
        with self.assertRaises(ValueError):
            self.case.add(webCheck="http://localhost:2345")
        with self.assertRaises(ValueError):
            self.case.add(checkpoint="yes")

    def test_web_check_is_separate_from_desktop_and_unavailable_cannot_pass(self):
        self.job.update(webCheck="auto")
        self.case.schedule(True)
        run = self.ws.active
        self.assertEqual(run.tools("connection"), ("connection", "browser"))
        with self.assertRaisesRegex(ValueError, "Desktop tools are off"):
            run.desktop_action("approved_apps", {})
        with self.assertRaisesRegex(ValueError, "approved page"):
            run.desktop_action("verify_website", {"page": "other.html"})
        with patch.object(run_checks, "verify_page", return_value=sample_report()) as verify:
            for _ in range(6):
                result = run.desktop_action("verify_website", {})
                self.assertIn("Local checks passed", result["text"])
            self.assertFalse(verify.call_args.kwargs["keep"])
            with self.assertRaisesRegex(ValueError, "limit"):
                run.desktop_action("verify_website", {})
        self.assertFalse(run.site.verified)
        with patch.object(run_checks, "verify_page", side_effect=ValueError("page unavailable")):
            state, _ = run.site.finish("Done", "OK")
        self.assertEqual(state, "Review")
        self.assertTrue(self.job["webFailed"])
        self.assertIn("unavailable", self.job["webReport"])

    def test_checklist_guard_and_changed_test_during_work(self):
        job = self.case.checklist_job()
        job.update(webCheck="auto")
        self.case.schedule(True)
        run = self.ws.active
        run.checklist_prompt()
        run.reply = "Finished\n" + run.marker
        self.assertEqual(run.advance_checklist()[0], "Review")
        history.put_steps(run.site.store, [dict(action="click", selector="#new")])
        with patch.object(run_checks, "verify_page", return_value=sample_report()):
            self.assertEqual(run.site.finish("Done", "OK")[0], "Review")
        self.assertIn("changed", job["webReport"])
        self.assertEqual(run.advance_checklist()[0], "Review")
        self.assertEqual(job["approved"][1]["status"], "pending")

    def test_failed_web_task_paid_repair_requires_consent_and_is_bounded(self):
        ws = self.ws
        self.case.rules("api_only")
        job = self.job
        job.update(state="Review", webCheck="auto", webFailed=True, webReport="Missing section")
        action = dict(op="fix", id=job["id"], report=job["webReport"])
        for index in (0, 1, 2, 3):
            ws.change(action)
            self.case.schedule(True)
            run = ws.active
            self.assertEqual(run.source, "api")
            with (
                patch.object(run, "approve", return_value=index > 0) as approve,
                patch.object(w, "Codex") as factory,
                patch.object(run.site, "prepare"),
                patch.object(run, "finish_turn", return_value=("Review", "Failed check")),
            ):
                client = factory.return_value
                client.start.return_value = "chat"
                client.call.return_value = dict(turn=dict(id="fake"))
                run.execute()
                approve.assert_called_once()
                self.assertTrue(approve.call_args.kwargs["payment"])
                if index:
                    client.call.assert_called_once()
                    self.assertEqual(client.call.call_args.args[0], "turn/start")
                else:
                    client.call.assert_not_called()
                    client.start.assert_not_called()
                    self.assertFalse(spend.account(ws.settings, job))
            self.assertIsNone(ws.active)
            self.assertEqual(job["state"], "Review")
            self.assertTrue(job["webFailed"])
            self.assertEqual(job.get("fixes", 0), index)
        with self.assertRaisesRegex(ValueError, "Three"):
            ws.change(action)

    def test_unrelated_task_settings_do_not_reset_verification(self):
        ws = self.ws
        action = dict(op="task_model", id=self.job["id"], model="", effort="")
        with patch.object(run_checks, "engine_available", return_value=True):
            ws.change(dict(action, webCheck="pages/index.html", checkpoint=True))
            self.job.update(webFailed=True, webReport="error", state="Review", fixes=2)
            ws.change(action)
            self.assertTrue(self.job["webFailed"])
            self.assertTrue(self.job["checkpoint"])
            self.assertEqual(self.job["fixes"], 2)
            ws.change(dict(action, webCheck=""))
            self.assertNotIn("webFailed", self.job)
            self.assertFalse(self.job["webCheck"])
        self.assertFalse(json.loads(ws.file.read_text())["jobs"][0]["webCheck"])


@unittest.skipUnless(os.getenv("CC_TEST_QT") == "1", "Requires private Qt display")
class ToolWidgets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        setup.ProjectWidgets.setUpClass()

    def setUp(self):
        self.case = x = setup.ProjectWidgets()
        self.addCleanup(x.doCleanups)
        x.setUp()
        self.home = x.home
        self.ws = x.ws
        self.profile = x.profile
        self.folder = x.add_folder()
        self.index = Path(self.folder) / "index.html"
        self.index.write_text("<!doctype html><h1>Garden</h1>")
        self.store = history.storage(self.ws, self.profile, self.folder)
        self.home.refresh()
        x.pump()

    def health(self):
        from project_health import Health

        view = Health(self.home, self.profile, self.folder)
        view.show()
        self.addCleanup(view.reject)
        self.case.pump()
        return view

    def test_theme_changes_preserve_queue_and_draft_and_follow_os(self):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QPalette
        from PySide6.QtWidgets import QApplication

        import appearance
        from settings_ui import Preferences

        x = self.case
        app = QApplication.instance()
        self.addCleanup(appearance.apply, app, "dark")
        self.home.open_chat(folder=self.folder)
        x.page.prompt.setPlainText("Keep this draft #edf2f6")
        path = x.root / "theme.json"
        old = self.ws.file.read_bytes()
        with patch.object(appearance, "FILE", path):
            box = Preferences(self.home)
            box.show()
            box.theme.select("light")
            box.save_btn.click()
            x.pump()
            self.assertTrue(appearance.light())
            self.assertEqual(appearance.preference(), "light")
            self.assertEqual(app.palette().color(QPalette.ColorRole.Window).name(), "#edf2f6")
            appearance.apply(app, "dark")
            self.assertFalse(appearance.light())
            appearance.initialise(app)
            self.assertTrue(appearance.light())
            code = '<p style="color:#f7faff">#f7faff and #101720</p>'
            self.assertIn("color:#102638", appearance.markup(code))
            self.assertIn(">#f7faff and #101720", appearance.markup(code))
            menu = appearance.menu(self.home)
            menu.actions()[2].trigger()
            x.pump()
            self.assertEqual(appearance.preference(), "system")
            self.assertEqual(appearance.light(), app.styleHints().colorScheme() == Qt.ColorScheme.Light)
            menu.actions()[0].trigger()
            self.assertFalse(appearance.light())
            self.assertEqual(appearance.preference(), "dark")
            path.write_text("invalid")
            self.assertEqual(appearance.preference(), "dark")
            with self.assertRaises(ValueError):
                appearance.set_mode("unknown")
            with (
                patch.object(appearance, "atomic_json", side_effect=OSError()),
                self.assertRaises(ValueError),
            ):
                appearance.set_mode("light")
            self.assertFalse(appearance.light())
            self.assertEqual(x.page.prompt.toPlainText(), "Keep this draft #edf2f6")
            self.assertEqual(self.ws.file.read_bytes(), old)

    def test_history_release_checklist_selective_restore_and_export(self):
        view = self.health()
        x = self.case
        self.assertFalse(view.compare_web.isEnabled())
        view.select_tab(1)
        view.create.click()
        x.wait(lambda: not view.working)
        initial = self.index.read_bytes()
        self.index.write_text("changed")
        added = Path(self.folder) / "extra.js"
        added.write_text("added")
        view.compare.click()
        x.wait(lambda: not view.working)
        self.assertEqual(view.files.count(), 2)
        view.choose_changes()
        with patch("project_health.message", return_value=False):
            view.undo.click()
        self.assertEqual(self.index.read_text(), "changed")
        with patch("project_health.message", return_value=True):
            view.undo.click()
            x.wait(lambda: not view.working)
        self.assertEqual(self.index.read_bytes(), initial)
        self.assertTrue(added.exists())
        view.select_tab(0)
        self.assertEqual(view.metrics[2].text(), "2")
        out = x.root / "export.txt"
        with patch("project_health.QFileDialog.getSaveFileName", return_value=(str(out), "")):
            view.export.click()
        self.assertIn("RELEASE CHECKLIST", out.read_text())
        self.assertNotIn(str(x.root), out.read_text())
        with patch("project_health.message", return_value=False):
            view.clear.click()
        self.assertEqual(len(history.checkpoints(self.store)), 2)
        with patch("project_health.message", return_value=True):
            view.clear.click()
        self.assertFalse(history.checkpoints(self.store))
        self.assertEqual(self.index.read_bytes(), initial)

    def test_saved_test_editor_reorder_and_invalidate_equal_length_change(self):
        from web_reports import Interactions

        view = self.health()
        editor = Interactions(view, self.store)
        editor.show()
        self.addCleanup(editor.reject)
        editor.selector.setText("h1")
        editor.add(False)
        editor.action.select("click")
        editor.selector.setText("#menu")
        editor.add(False)
        editor.up.click()
        editor.apply()
        steps = history.saved_steps(self.store)
        self.assertEqual([s["action"] for s in steps], ["click", "visible"])
        editor.reject()
        with patch("web_preview.verify", return_value=sample_report(steps)):
            history.verify_page(self.store, self.folder, "auto")
        view.observe()
        self.assertIn("[x]  Interaction test passed", view.report.toPlainText())
        self.assertTrue(view.compare_web.isEnabled())
        steps[1]["selector"] = "p"
        history.put_steps(self.store, steps)
        view.refresh()
        self.assertIn("Saved test changed", view.report.toPlainText())
        self.assertEqual(view.status.text(), "Check again")
        self.assertNotIn("[x]  Interaction test passed", view.report.toPlainText())

    def test_budget_cannot_raise_without_confirmation(self):
        view = self.health()
        view.select_tab(2)
        view.daily.setValue(0.50)
        view.monthly.setValue(4.00)
        view.save_budget.click()
        self.assertIn("saved", view.budget_note.text())
        self.assertEqual(spend.summary(self.ws.settings, view.job)["daily"], 0.5)
        view.daily.setValue(5)
        with patch("project_health.message", return_value=False) as allow:
            view.save_budget.click()
            allow.assert_called_once()
        self.assertEqual(spend.summary(self.ws.settings, view.job)["daily"], 0.5)
        with patch("project_health.message", return_value=True):
            view.save_budget.click()
        self.assertEqual(spend.summary(self.ws.settings, view.job)["daily"], 5)
        self.assertEqual(self.ws.settings["projects"][self.profile][self.folder]["fallback"], "never")

    def test_open_only_local_choices_and_cancel_server_launch(self):
        from check_controls import PageChoice

        view = self.health()
        choice = PageChoice(view, self.folder)
        choice.mode.select("server")
        choice.port.setValue(47371)
        with self.assertRaises(ValueError):
            choice.apply()
        choice.port.setValue(5173)
        choice.apply()
        self.assertEqual(choice.choice, "http://127.0.0.1:5173")
        choice.mode.select("file")
        choice.name.setText("index.html")
        choice.apply()
        self.assertEqual(choice.choice, "index.html")
        choice.reject()
        view.select_tab(3)
        with (
            patch("dev_server.command", return_value=["node", "vite.js"]),
            patch("dev_server.Server") as server,
            patch("project_health.message", return_value=False) as message,
        ):
            view.framework.select("Vite")
            view.launch.click()
            message.assert_called_once()
            server.assert_not_called()
        self.assertFalse(self.ws.previews)

    def test_project_wizard_and_queue_options_reach_dispatch(self):
        self.case.root = self.case.root / "New project"
        self.case.root.mkdir()
        box = self.case.wizard()
        box.save_btn.click()
        box.save_btn.click()
        box.queue.select("manual")
        box.prompt.setPlainText("Make a simple site")
        box.checks.verify.setChecked(True)
        box.checks.backup.setChecked(True)
        with (
            patch.object(run_checks, "engine_available", return_value=True),
            patch("project_setup.matches", return_value=True),
            patch("project_setup.Codex") as client,
        ):
            box.save_btn.click()
            self.assertIn("three sizes", box.review.toPlainText())
            self.assertIn("checkpoints", box.review.toPlainText())
            client.return_value.projects.return_value = []
            client.return_value.call.side_effect = setup.fake_project
            box.save_btn.click()
            self.case.wait(lambda: not box.working)
        self.assertTrue(box.result(), box.error.text())
        job = self.ws.jobs[0]
        self.assertTrue(job["checkpoint"])
        self.assertEqual(job["webCheck"], "auto")
        self.assertFalse(job["pc"] or job["auto"] or self.ws.active)

    def test_small_form_and_chat_single_use_flags(self):
        from PySide6.QtWidgets import QMenu

        from check_controls import chat_menu

        self.home.go(1)
        self.home.queue.enabled.click()
        self.case.pump()
        form = self.home.queue.composer
        form.ensure_folder(self.folder)
        form.checks.verify.setChecked(True)
        form.checks.backup.setChecked(True)
        form.checks.choice = "index.html"
        form.prompt.setPlainText("Check the site")
        self.assertGreaterEqual(form.prompt.height(), 65)
        self.assertTrue(form.send.visibleRegion().contains(form.send.rect().center()))
        with patch.object(run_checks, "engine_available", return_value=True):
            form.send.click()
        job = self.ws.jobs[-1]
        self.assertTrue(job["checkpoint"])
        self.assertEqual(job["webCheck"], "index.html")
        self.assertFalse(form.checks.verify.isChecked() or form.checks.backup.isChecked())
        self.home.open_chat(folder=self.folder)
        chat = self.home.chat
        chat_menu(chat)
        self.case.pump()
        menu = next(m for m in chat.findChildren(QMenu) if m.isVisible())
        for action in menu.actions():
            if action.text() in ("Verify website on next send", "Checkpoint before next send"):
                action.trigger()
        menu.close()
        self.assertEqual(chat.mode.currentData(), "development")
        self.assertEqual(chat.checks.value(), dict(webCheck="auto", checkpoint=True))
        chat.prompt.setPlainText("Work on it")
        with patch.object(run_checks, "engine_available", return_value=True):
            chat.send.click()
        self.assertTrue(self.ws.active.job["checkpoint"])
        self.assertEqual(self.ws.active.job["webCheck"], "auto")
        self.assertEqual(chat.checks.value(), dict(webCheck="", checkpoint=False))
        self.assertFalse(self.ws.active.job["pc"])
        self.ws.active = None
        self.ws.chat.reset()

    @unittest.skipUnless(os.environ.get("CC_TEST_BROWSER") == "1", "Requires bundled Qt WebEngine")
    def test_real_interactive_helper_closes_on_stop_all(self):
        from check_controls import BrowserSession

        session = BrowserSession(self.home, self.profile, self.folder, "auto")
        self.addCleanup(session.close)
        end = time.monotonic() + 2.3
        self.case.wait(lambda: time.monotonic() > end or session.proc.poll() is not None, timeout=6)
        self.assertIsNone(session.proc.poll())
        self.assertIn(session, self.ws.previews)
        self.ws.change(dict(op="stop"))
        self.assertFalse(self.ws.previews)
        self.case.wait(lambda: session.proc.poll() is not None, timeout=8)
        self.assertEqual(session.proc.returncode, 0)
        self.assertFalse(self.ws.active or self.ws.settings["enabled"])


@unittest.skipUnless(os.getenv("CC_TEST_BROWSER") == "1", "Requires bundled Qt WebEngine")
class BridgeTests(unittest.TestCase):
    def test_private_bridge_browser_invocation_returns_diagnostics_for_fixed_project_only(self):
        import subprocess

        import codex_bridge
        import locations

        case = queue.QueueTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        job = case.ws.jobs[0]
        job.update(webCheck="auto")
        Path(case.folder, "index.html").write_text("<!doctype html><title>Test</title><h1>Local content</h1>")
        case.schedule(True)
        run = case.ws.active
        requests = [
            dict(id=1, method="tools/list"),
            dict(id=2, method="tools/call", params=dict(name="verify_website", arguments={})),
            dict(id=3, method="tools/call", params=dict(name="screenshot", arguments={})),
        ]
        with patch.object(w, "daemon", codex_bridge.daemon), run.desktop_server() as address:
            output = subprocess.run(
                locations.python_command() + [str(locations.ROOT / "desktop.py"), "mcp", address, "browser"],
                input="".join(json.dumps(item) + "\n" for item in requests),
                timeout=60,
                capture_output=True,
                text=True,
                check=True,
            )
        results = [json.loads(line)["result"] for line in output.stdout.splitlines()]
        self.assertEqual([x["name"] for x in results[0]["tools"]], ["verify_website"])
        self.assertIn("Local checks passed", results[1]["content"][0]["text"])
        self.assertNotIn("Local content", output.stdout)
        self.assertTrue(results[2]["isError"])
        self.assertFalse(run.site.verified)
        self.assertFalse(history.captures(run.site.store))
        run.cancel()
        case.ws.active = None


if __name__ == "__main__":
    unittest.main()
