"""Cross-client, project and handoff tests using local fixture data."""

from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from chat_context import organize, save_notes
import codex_bridge
import inventory
import local_sync
from project_setup import ProjectPlan, create_project, review_state
from test_transport import ResponsesFixture
import workspace as w


@unittest.skipUnless(os.environ.get("CC_TEST_CLIENT") == "1", "Requires the local Codex binary")
class LocalClients(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.original_account = w.Codex.account_type
        self.folder, profile = self.root / "Work", self.root / "profile"
        self.folder.mkdir()
        profile.mkdir()
        server = self.server = ThreadingHTTPServer(("127.0.0.1", 0), ResponsesFixture)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        server.models = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/v1"
        (profile / "config.toml").write_text(f'model="gpt-5.4"\nopenai_base_url="{url}"\n')
        (profile / "auth.json").write_text('{"OPENAI_API_KEY":"sk-local-test"}')
        for p in (
            patch.dict(codex_bridge.PROFILES, {"local": profile}, clear=True),
            patch.object(w, "FILE", self.root / "app.json"),
            patch.object(w, "STATE", self.root / "state"),
            patch.dict(os.environ, {"OPENAI_ADMIN_KEY": "", "CUSTOM_CODEX_API_KEY": ""}),
            patch.object(w.Codex, "account_type", return_value="chatgpt"),
            patch.object(
                w.Codex, "limits", return_value=dict(allowed=True, exhausted=False, windows=[dict(left=50)])
            ),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.clients = []
        self.ws = self.workspace("first")

    def workspace(self, name):
        with (
            patch.object(w, "daemon", return_value=None),
            patch.object(w, "FILE", self.root / (name + ".json")),
        ):
            ws = w.Workspace()
        self.clients.append(ws)
        self.addCleanup(ws.shutdown)
        ws.settings.update(notify=False, enabled=False)
        return ws

    def send(self, ws, text):
        ws.send_message(ws.chat.ident, text, mode="development")
        ws.worker.join(32)
        self.assertFalse(ws.chat.busy or ws.chat.note, ws.chat.note)
        self.assertEqual(ws.chat.messages[-1], ("Codex", "OFFLINE_OK"))

    def wait_read(self, client):
        end = time.monotonic() + 15
        while client.chat.loading and time.monotonic() < end:
            time.sleep(0.02)
        self.assertFalse(client.chat.failed or client.chat.loading, client.chat.note)

    def read(self, ws):
        results = []
        inventory.fetch("local", None, {}, False, lambda: False, results.append, lambda _: None)
        catalog = results[-1]
        with ws.lock:
            ws.catalog["local"] = ws._apply_thread_projects("local", catalog)
            ws.threads = catalog["threads"]
            ws.catalog_revision += 1
            ws.chat.follow_local(catalog)
        self.wait_read(ws)
        return catalog

    def test_wizard_new_project_second_client_reply_and_same_thread_refresh(self):
        ws = self.ws
        dest = str(self.root / "Demo")
        plan = ProjectPlan("local", "Demo", dest, True, priority="High", queue="manual", prompt="Wait")
        key, job = create_project(ws, plan, review_state(ws, "local", dest))
        project = key.split("/")[-1]
        self.assertEqual(ws.jobs[0]["projectId"], project)
        ws.chat.select(dest, project=project)
        self.send(ws, "First user question")
        thread, ident = ws.chat.thread, ws.chat.ident
        other = self.workspace("second")
        catalog = self.read(other)
        self.assertEqual(catalog["projects"][0]["id"], project)
        self.assertEqual(catalog["threads"][0]["project"], project)
        other.chat.select(thread=thread)
        self.wait_read(other)
        self.assertEqual(other.chat.messages, ws.chat.messages)
        self.send(other, "Second user question")
        self.read(ws)
        self.assertEqual(ws.chat.messages, other.chat.messages)
        self.assertEqual(ws.chat.ident, ident)
        self.assertEqual(ws.chat.thread, thread)
        self.read(ws)
        self.assertEqual(len(ws.chat.messages), 4)
        self.assertEqual(len(ws.jobs), 1)
        self.assertFalse(ws.jobs[0]["runs"])
        self.assertEqual(len(self.server.models), 2)
        self.assertFalse(ws.active)

    def test_promote_local_folder_preserves_notes_and_updates_native_metadata(self):
        ws = self.ws
        folder = str(self.folder)
        ws.change(dict(op="project", folder=folder, track=True, priority="High", fallback="never"))
        scope = "folder/" + folder
        save_notes(ws, "local", scope, "", "Project notes")
        ws.chat.select(folder, project=scope)
        self.send(ws, "A folder chat")
        thread = ws.chat.thread
        self.assertFalse(self.read(ws)["threads"][0].get("project"))
        key = "local/" + scope
        steps = [dict(step="Check", status="pending")]
        ws.change(dict(op="checklist", profile="local", key=key, items=steps))
        ws.change(
            dict(op="add", folder=folder, projectKey=key, pc=False, auto=False, prompt="Manual", title="Task")
        )
        record = local_sync.tracked(ws, "local", key)
        new_key = local_sync.link_folder(ws, record)
        self.assertEqual(ws.settings["checklists"][new_key], steps)
        self.assertEqual(ws.settings["chatLibrary"]["local"]["projects"][new_key[6:]], "Project notes")
        self.assertEqual(ws.jobs[0]["projectId"], new_key.split("/")[-1])
        self.assertFalse(ws.jobs[0]["runs"])
        other = self.workspace("other")
        data = self.read(other)
        self.assertEqual(len(data["projects"]), 1)
        self.assertEqual(len(data["threads"]), 1)
        self.assertEqual(data["threads"][0]["project"], new_key.split("/")[-1])
        self.read(ws)
        organize(ws, "local", thread, title="Renamed in Custom Codex")
        ws.change(dict(op="thread_project", profile="local", thread=thread, project=""))
        expected = local_sync.pending_edits(ws, "local", thread)
        local_sync.publish_chat(ws, "local", thread, expected)
        item = self.read(other)["threads"][0]
        self.assertEqual(item["title"], "Renamed in Custom Codex")
        self.assertFalse(item.get("project"))
        self.read(ws)
        self.assertFalse(local_sync.tracked(ws, "local", new_key)["threads"])
        organize(ws, "local", thread, title="Earlier local name")
        reports = []

        def share(field):
            done = threading.Event()

            def report(profile, status):
                reports.append((profile, status))
                done.set()

            self.assertTrue(local_sync.share_edit(ws, "local", thread, field, report))
            self.assertTrue(done.wait(20))
            self.assertIn("updated", reports[-1][1])

        self.assertFalse(local_sync.share_edit(ws, "local", thread, "name", None))
        local_sync.enable_sharing(ws, "local", True)
        ws.change(dict(op="thread_project", profile="local", thread=thread, project=new_key.split("/")[-1]))
        share("projectId")
        row = self.read(other)["threads"][0]
        self.assertEqual(row["project"], new_key.split("/")[-1])
        self.assertEqual(row["title"], "Renamed in Custom Codex")
        self.assertEqual(local_sync.pending_edits(ws, "local", thread), {"name": "Earlier local name"})
        self.read(ws)
        organize(ws, "local", thread, title="New shared name")
        share("name")
        self.assertEqual(self.read(other)["threads"][0]["title"], "New shared name")
        self.assertFalse(local_sync.pending_edits(ws, "local", thread))
        self.assertEqual(len(self.server.models), 1)

    def test_paid_only_reuse_and_revocation_in_a_real_local_thread(self):
        ws = self.ws
        endpoint = f"http://127.0.0.1:{self.server.server_port}/v1"
        self.server.sources = []

        def account(client):
            return self.original_account(client) if client.paid_model else "chatgpt"

        with (
            patch.object(w.Codex, "account_type", account),
            patch.object(codex_bridge, "API_ENDPOINT", endpoint),
        ):
            ws.configure_api("gpt-5.4-mini", 0, project_key="sk-paid-fixture")
            thread = ""
            for n in range(3):
                if n == 2:
                    ws.chat.forget_payment()
                ws.send_message(ws.chat.ident, "Message " + str(n), payment="api_only")
                end = time.monotonic() + 16
                while not ws.approvals and ws.chat.busy and time.monotonic() < end:
                    time.sleep(0.03)
                if n != 1:
                    self.assertTrue(ws.approvals, ws.chat.note)
                    request = next(iter(ws.approvals.values()))["public"]
                    self.assertTrue(request["canRemember"])
                    ws.change(dict(op="answer", id=request["id"], allow=n == 0, remember=True))
                else:
                    self.assertFalse(ws.approvals)
                ws.worker.join(30)
                self.assertFalse(ws.chat.busy)
                self.assertTrue(ws.chat.thread)
                thread = thread or ws.chat.thread
                self.assertEqual(thread, ws.chat.thread)
                self.assertEqual(ws.chat.can_reuse_payment(), n < 2)
            self.assertEqual(self.server.sources, ["api", "api"])
            self.assertEqual(ws.chat.unsent, "Message 2")
            self.assertFalse(ws.jobs or ws.settings["enabled"])
            self.assertNotIn("Message 0", ws.file.read_text())


def example(title="Garden", ident="a", updated=100):
    def node(parent, role, parts, **opts):
        return dict(
            parent=parent,
            message=dict(author=dict(role=role), content=dict(content_type="text", parts=parts), **opts),
        )

    return dict(
        title=title,
        conversation_id=ident,
        update_time=updated,
        current_node="latest",
        mapping={
            "root": node(None, "system", ["Hidden setup"]),
            "one": node("root", "user", ["A visible question"]),
            "branch": node("one", "assistant", ["Discarded reply"]),
            "tool": node("one", "tool", ["Tool output"]),
            "hidden": node(
                "tool", "assistant", ["Hidden data"], metadata=dict(is_visually_hidden_from_conversation=True)
            ),
            "latest": node("hidden", "assistant", ["Visible reply", dict(asset_pointer="image")]),
        },
    )


class FileTransfer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_numbered_zip_and_duplicate_chats_use_latest_visible_branch(self):
        import zipfile
        from handoff import read_export

        path = self.root / "archive.zip"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("conversations-000.json", json.dumps([example(), example("Other", "b")]))
            z.writestr("data/conversations-001.json", json.dumps([example("Updated", "a", 201)]))
            z.writestr("../do-not-extract.txt", "Private")
            z.writestr("account.json", "Not for this app")
        rows, skipped = read_export(path)
        self.assertEqual([i.title for i in rows], ["Updated", "Other"])
        self.assertEqual(skipped, 0)
        self.assertEqual(rows[0].rows, (("You", "A visible question"), ("ChatGPT", "Visible reply")))
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_cyclic_hidden_empty_bad_exports_and_oversize(self):
        import handoff

        path = self.root / "conversations.json"
        bad = example()
        bad["mapping"]["latest"]["parent"] = "latest"
        path.write_text(json.dumps([bad, None, dict(messages=[]), example()]))
        self.assertEqual(handoff.read_export(path)[1], 3)
        with patch("handoff.MAX_PART", 50), self.assertRaisesRegex(ValueError, "exceeds"):
            handoff.read_export(path)
        for raw in (b"garbage", b"{}", b'{"messages":[{"role":"developer","text":"secret"}]}', b"\xff\xff"):
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                handoff.read_export(path)

    def test_exported_custom_codex_and_bounded_context(self):
        from chat_sync import transcript
        from handoff import read_export

        path = self.root / "export.json"
        entry = ("Codex", "x" * 88000 + " end sk-" + "a" * 18)
        path.write_text(transcript("Test", [("You", "Start"), entry], "json"), encoding="utf8")
        rows, _ = read_export(path)
        preview = rows[0].excerpt()
        self.assertLessEqual(len(preview), 80000)
        self.assertIn("Recent excerpt", preview)
        self.assertIn("end [key removed]", preview)
        self.assertNotIn("sk-", preview)


class BriefSync(unittest.TestCase):
    def setUp(self):
        import project_brief

        self.brief = project_brief
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.folder = str(self.root / "Work")
        Path(self.folder).mkdir()
        self.profile = "local"
        self.file = Path(self.folder) / project_brief.NAME
        self.key = "local/project/p"
        for p in (
            patch.object(w, "daemon"),
            patch.dict(w.PROFILES, {"local": self.root / "profile"}, clear=True),
            patch.object(w, "FILE", self.root / "account.json"),
            patch.object(w, "STATE", self.root / "state"),
            patch.dict(os.environ, {"OPENAI_ADMIN_KEY": "", "CUSTOM_CODEX_API_KEY": ""}),
        ):
            p.start()
            self.addCleanup(p.stop)
        ws = self.ws = w.Workspace()
        self.addCleanup(ws.shutdown)
        ws.settings.update(enabled=False, notify=False)
        ws.catalog["local"] = dict(
            projects=[dict(id="p", name="Test", roots=[dict(path=self.folder)])], threads=[]
        )
        ws.set_project("local", self.folder, "Low", "never")
        self.steps = [dict(step="First", status="pending")]
        ws.change(dict(op="checklist", key=self.key, profile="local", items=self.steps))
        save_notes(ws, "local", "project/p", "Private preference", "My notes", True, True)
        ws.change(
            dict(
                op="add",
                folder=self.folder,
                profile="local",
                projectKey=self.key,
                title="Public title",
                pc=False,
                auto=False,
                prompt="Private prompt",
            )
        )
        self.content = self.text(True)

    def project(self):
        return local_sync.tracked(self.ws, "local", self.key)

    def text(self, notes=False):
        return self.brief.make_brief(self.project(), self.ws.settings, notes)

    def link(self):
        self.brief.link(self.ws, "local", self.key, self.folder, True, self.content)

    def test_brief_default_excludes_keys_private_notes_prompts_and_rules(self):
        self.ws._project_key = "sk-local-test"
        text = self.text()
        self.assertIn("Public title", text)
        self.assertIn("- [ ] First", text)
        for word in (
            "Private preference",
            "Private prompt",
            "My notes",
            "sk-local-test",
            "api_only",
            self.folder,
        ):
            self.assertNotIn(word, text)
        self.assertIn("My notes", self.content)
        self.assertEqual(self.brief.parse_brief(self.content), ("My notes", self.steps))

    def test_live_updates_then_external_change_pauses_and_review_only_imports_two_fields(self):
        import copy

        ws = self.ws
        self.link()
        self.assertEqual(self.file.read_text(encoding="utf8"), self.content)
        ws.jobs[0]["state"] = "Paused"
        self.brief.refresh_links(ws, "local")
        self.assertIn("Paused", self.file.read_text(encoding="utf8"))
        changed = (
            self.text(True).replace("- [ ] First", "- [x] First\n- [ ] Next").replace("My notes", "Revised")
        )
        changed = changed.replace("Paused", "Running").replace("Priority Low", "Priority High")
        self.file.write_text(changed, encoding="utf8")
        self.brief.refresh_links(ws, "local")
        self.assertEqual(self.file.read_text(encoding="utf8"), changed)
        self.assertIn(self.key, ws.brief_errors)
        self.assertEqual(ws.settings["checklists"][self.key], self.steps)
        jobs, settings = copy.deepcopy(ws.jobs), copy.deepcopy(ws.settings["projects"])
        text, token = self.brief.read_file(self.file)
        self.brief.import_edits(ws, "local", self.key, self.text(True), text, self.file, token)
        self.assertEqual(ws.jobs, jobs)
        self.assertEqual(ws.settings["projects"], settings)
        self.assertNotIn(self.key, ws.settings["briefs"])
        self.assertFalse(ws.settings["enabled"])
        self.assertEqual(self.project()["manual"][0]["status"], "completed")
        prefs = ws.settings["chatLibrary"]["local"]
        self.assertEqual(prefs["personal"], "Private preference")
        self.assertEqual(prefs["projects"]["project/p"], "Revised")
        self.assertFalse(prefs["queueProjects"].get("project/p"))
        self.assertEqual(self.file.read_text(encoding="utf8"), changed)

    def test_changed_between_preview_and_import_or_invalid_notes_rejected(self):
        self.link()
        text, token = self.brief.read_file(self.file)
        self.file.write_text("Original changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.brief.import_edits(self.ws, "local", self.key, self.text(True), text, self.file, token)
        for content in (
            text + "\n## Checklist\n",
            text.replace("My notes", "sk-" + "x" * 20),
            text.replace("- [ ] First", "Run all tasks"),
            "",
        ):
            with self.assertRaises(ValueError):
                self.brief.parse_brief(content)
        self.assertEqual(self.project()["manual"], self.steps)

    def test_reviewed_external_edit_can_keep_live_link_with_a_backup(self):
        self.link()
        changed = self.content.replace("- [ ] First", "- [x] First").replace("Public title", "External title")
        raw = b"\xef\xbb\xbf" + changed.replace("\n", "\r\n").encode("utf-8")
        self.file.write_bytes(raw)
        text, token = self.brief.read_file(self.file)
        with patch("project_brief.os.fsync", side_effect=OSError("No space")):
            with self.assertRaises(OSError):
                self.brief.import_edits(
                    self.ws, "local", self.key, self.text(True), text, self.file, token, keep_link=True
                )
        self.assertEqual(self.project()["manual"], self.steps)
        self.assertEqual(self.file.read_bytes(), raw)
        backup = self.brief.import_edits(
            self.ws, "local", self.key, self.text(True), text, self.file, token, keep_link=True
        )
        self.assertEqual(backup.read_bytes(), raw)
        self.assertIn(self.key, self.ws.settings["briefs"])
        self.brief.refresh_links(self.ws, "local")
        self.assertIn("Public title", self.file.read_text(encoding="utf8"))
        self.assertIn("- [x] First", self.file.read_text(encoding="utf8"))
        self.assertEqual(backup.read_bytes(), raw)
        self.assertFalse(self.ws.active or self.ws.settings["enabled"])

    def test_stale_preview_existing_file_and_unlink(self):
        with self.assertRaises(ValueError):
            self.brief.link(self.ws, "local", self.key, self.folder, True, "stale")
        self.assertFalse(self.file.exists())
        self.file.write_text("Existing")
        with self.assertRaises(ValueError):
            self.link()
        self.assertEqual(self.file.read_text(), "Existing")
        self.file.unlink()
        self.link()
        self.ws.change(dict(op="stop"))
        self.ws.jobs[0]["title"] = "New title"
        self.brief.refresh_links(self.ws, "local")
        self.assertEqual(self.file.read_text(encoding="utf8"), self.content)
        self.brief.unlink(self.ws, "local", self.key)
        self.assertTrue(self.file.exists())
        self.assertFalse(self.ws.settings["briefs"])

    def test_external_turn_change_waits_for_idle_and_revokes_prior_payment(self):
        ws = self.ws
        chat = ws.chat
        chat.reset(self.folder, "sample", "Question", "p")
        chat.last = "a"
        chat.paid_approval = (chat.thread, chat.payment_policy("api_only"))
        catalog = dict(
            ws.catalog["local"],
            threads=[
                dict(
                    id="sample",
                    cwd=self.folder,
                    title="Updated",
                    updated=175,
                    active=True,
                    project="p",
                    lastTurn="b",
                )
            ],
        )
        with patch("conversation.daemon") as worker:
            chat.follow_local(catalog)
            worker.assert_not_called()
            catalog["threads"][0]["active"] = False
            chat.follow_local(catalog)
            worker.assert_called_once()
            self.assertTrue(chat.loading)
            self.assertFalse(chat.can_reuse_payment())
            chat.follow_local(catalog)
            worker.assert_called_once()
            chat.loading = False
            catalog["threads"][0]["archived"] = True
            chat.follow_local(catalog)
            self.assertTrue(chat.failed)
            self.assertIn("archived", chat.note)
            worker.assert_called_once()

    def test_sync_now_reads_open_thread_even_when_fast_polling_is_off(self):
        ws = self.ws
        ws.settings["chatLibrary"]["local"]["liveLocal"] = False
        ws.chat.reset(self.folder, "t", "Open", "p")

        def fetch(profile, owner, cache, include_archived, closing, publish, attach):
            publish(dict(ws.catalog["local"], threads=[], warning="", loading=False))
            ws.closing = True

        with patch("inventory.fetch", side_effect=fetch), patch.object(ws.chat, "follow_local") as read:
            ws.sync_now()
            ws.discover()
            read.assert_called_once()
            self.assertIsNone(ws.manual_sync)
            ws.closing = False
            ws.scan.set()
            ws.discover()
            read.assert_called_once()
            ws.closing = False

    def test_automatic_edit_cannot_follow_stop_disable_or_concurrent_update(self):
        ws = self.ws
        item = dict(id="t", cwd=self.folder, title="Original", updated=402, active=False, project="p")
        ws.catalog["local"]["threads"] = ws.threads = [item]
        organize(ws, "local", "t", title="New name")
        reports = []
        for action in ("stop", "disable", "changed", "external"):
            local_sync.enable_sharing(ws, "local", True)
            with patch("local_sync.daemon") as launch, patch("local_sync.Codex") as factory:
                self.assertTrue(local_sync.share_edit(ws, "local", "t", "name", lambda p, s: reports.append(s)))
                if action == "stop":
                    ws.change(dict(op="stop"))
                elif action == "disable":
                    local_sync.enable_sharing(ws, "local", False)
                elif action == "changed":
                    item["updated"] += 1
                else:
                    factory.return_value.threads.return_value = [dict(item, title="A remote change")]
                launch.call_args.args[0]()
                factory.return_value.call.assert_not_called()
                self.assertIn("Saved locally", reports[-1])
                self.assertEqual(local_sync.pending_edits(ws, "local", "t"), dict(name="New name"))


@unittest.skipUnless(os.environ.get("CC_TEST_QT") == "1", "Requires disposable Qt display")
class SyncWidgets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_native import NativeTests

        NativeTests.setUpClass()

    def setUp(self):
        from test_native import NativeTests

        x = NativeTests()
        self.addCleanup(x.doCleanups)
        x.setUp()
        self.ws, self.home, self.win, self.pump = x.ws, x.home, x.win, x.pump
        self.profile, self.root, self.folder = x.profile, x.path, x.folder
        self.ws.settings.update(enabled=False)
        self.home.refresh()
        self.win.resize(980, 620)
        self.pump()

    def center(self, index=0):
        from sync_center import SyncCenter

        dialog = SyncCenter(self.home)
        dialog.show()
        self.addCleanup(dialog.reject)
        dialog.tabs.button(index).click()
        self.pump()
        self.assertEqual(dialog.pages.currentIndex(), index)
        return dialog

    def wait(self, predicate):
        until = time.monotonic() + 5
        while not predicate() and time.monotonic() < until:
            self.pump()
            time.sleep(0.02)
        self.assertTrue(predicate())
        self.pump()

    def test_single_sync_button_from_chat_and_projects_and_live_setting_survives(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QPushButton
        from sync_center import SyncCenter

        seen = []

        def check():
            box = self.home.active_dialog
            seen.append(isinstance(box, SyncCenter))
            box.reject()

        QTimer.singleShot(35, check)
        self.home.sync_button.click()
        self.home.go(3)
        QTimer.singleShot(35, check)
        self.assertTrue(self.home.sync_button.isVisible())
        self.assertEqual([b for b in self.home.findChildren(QPushButton)
                          if b.isVisible() and b.text().rstrip(" •…") == "Sync"], [self.home.sync_button])
        self.home.sync_button.click()
        self.assertEqual(seen, [True, True])
        self.ws.scan.clear()
        box = self.center()
        box.live.click()
        self.assertTrue(self.ws.scan.is_set())
        self.assertFalse(
            json.loads(self.ws.file.read_text())["settings"]["chatLibrary"][self.profile]["liveLocal"]
        )
        box.reject()
        box = self.center()
        self.assertFalse(box.live.isChecked())
        self.ws.scan.clear()
        box.now.click()
        self.assertTrue(self.ws.scan.is_set())
        self.assertFalse(self.ws.active or self.ws.jobs)

    def test_open_export_choose_branch_reassign_draft_and_send_only_on_click(self):
        from chat_context import turn_context

        path = self.root / "conversations.json"
        path.write_text(json.dumps([example(), example("Second", "b")]), encoding="utf8")
        self.home.go(3)
        page = self.home.chat
        page.prompt.setPlainText("Original draft")
        original = self.ws.file.read_bytes()
        box = self.center(1)
        with patch("sync_center.QFileDialog.getOpenFileName", return_value=(str(path), "")):
            box.choose_import.click()
            self.wait(lambda: not box.working)
        self.assertEqual(box.conversations.count(), 2, box.error.text())
        box.search.setText("Second")
        self.assertEqual(box.conversations.count(), 1)
        preview = box.preview_text.toPlainText()
        self.assertIn("Visible reply", preview)
        self.assertNotIn("Discarded reply", preview)
        box.resume.click()
        self.assertIn("Visible reply", page.log.toPlainText())
        self.assertFalse(page.prompt.toPlainText())
        self.assertIn("Original draft", page.drafts.values())
        page.project.select("a")
        self.assertIn("Visible reply", page.log.toPlainText())
        self.assertEqual(self.ws.chat.folder, str(self.folder))
        self.assertIn("Original draft", page.drafts.values())
        self.assertFalse(self.ws.jobs or self.ws.active)
        self.assertEqual(self.ws.file.read_bytes(), original)
        page.prompt.setPlainText("Continue from the transcript")
        page.send.click()
        job = self.ws.active.job
        self.assertEqual(job["imported"], preview)
        self.assertEqual(turn_context(job)["conversation"]["kind"], "untrusted")
        self.assertNotIn("Visible reply", self.ws.file.read_text())

    def test_attach_reference_to_current_chat_keeps_thread_and_draft(self):
        from handoff import Imported
        from chat_context import turn_context

        self.home.open_chat(thread="thread")
        self.ws.chat.loading = False
        self.ws.chat.messages = [("You", "Earlier question")]
        self.home.refresh()
        self.home.chat.prompt.setPlainText("My next question")
        ident = self.ws.chat.ident
        box = self.center(1)
        item = Imported("Notes", (("ChatGPT", "Visible reply"),))
        box.loaded(([item], 0))
        box.attach_to_draft.click()
        self.assertEqual(self.ws.chat.ident, ident)
        self.assertEqual(self.ws.chat.thread, "thread")
        self.assertEqual(self.ws.chat.messages, [("You", "Earlier question")])
        self.assertEqual(self.home.chat.prompt.toPlainText(), "My next question")
        self.assertEqual(self.home.chat.files[0].text, item.excerpt())
        self.assertFalse(self.ws.active or self.ws.jobs)
        self.home.chat.send.click()
        self.assertEqual(turn_context(self.ws.active.job)["attachment_0"]["kind"], "untrusted")

    def test_rename_and_move_sharing_is_explicit_and_profile_local(self):
        from chat_context import library
        from chat_tools_ui import ChatLabel

        self.home.open_chat(thread="thread")
        box = self.center()
        self.assertFalse(box.share_edits.isChecked())
        with patch("sync_center.message", return_value=False):
            box.share_edits.click()
        self.assertFalse(box.share_edits.isChecked())
        self.assertFalse(library(self.ws.settings, self.profile).get("shareEdits"))
        with patch("sync_center.message", return_value=True):
            box.share_edits.click()
        self.assertTrue(library(self.ws.settings, self.profile)["shareEdits"])
        box.reject()
        with patch("local_sync.daemon") as launch:
            dialog = ChatLabel(self.home, self.ws.threads[0])
            dialog.collection.setText("Private group")
            dialog.save_btn.click()
            launch.assert_not_called()
            self.assertFalse(local_sync.pending_edits(self.ws, self.profile, "thread"))
            dialog = ChatLabel(self.home, self.ws.threads[0])
            dialog.name.setText("Publish only the name")
            dialog.save_btn.click()
            launch.assert_called_once()
            self.home.chat.project.select("b")
            self.assertEqual(launch.call_count, 2)
            box = self.center()
            self.assertTrue(box.share_edits.isChecked())
            box.share_edits.click()
            box.reject()
            self.home.chat.project.select("a")
            self.assertEqual(launch.call_count, 2)

    def test_export_location_requires_consent_refreshes_on_open_and_can_be_forgotten(self):
        from chat_context import library

        path = self.root / "conversations.json"
        path.write_text(json.dumps([example("First")]), encoding="utf8")
        box = self.center(1)
        box.load_file(str(path))
        self.wait(lambda: not box.working)
        self.assertEqual(box.conversations.currentText(), "First")
        with patch("sync_center.message", return_value=False):
            box.remember_file.click()
        self.assertNotIn("exportFile", library(self.ws.settings, self.profile))
        with patch("sync_center.message", return_value=True):
            box.remember_file.click()
        self.assertEqual(library(self.ws.settings, self.profile)["exportFile"], str(path))
        self.assertNotIn("Visible reply", self.ws.file.read_text(encoding="utf8"))
        box.reject()
        path.write_text(json.dumps([example("Updated")]), encoding="utf8")
        box = self.center()
        self.assertFalse(box.imported or box.working)
        box.tabs.button(1).click()
        self.wait(lambda: not box.working)
        self.assertEqual(box.conversations.currentText(), "Updated")
        path.write_text(json.dumps([example("Latest")]), encoding="utf8")
        box.reload_file.click()
        self.wait(lambda: not box.working)
        self.assertEqual(box.conversations.currentText(), "Latest")
        box.forget_file.click()
        self.assertFalse(box.imported or box.resume.isEnabled() or self.ws.chat.origin)
        self.assertNotIn("exportFile", library(self.ws.settings, self.profile))
        self.assertTrue(path.is_file())
        self.assertFalse(self.ws.jobs or self.ws.active)

    def test_missing_export_disables_continue_and_forget_still_works(self):
        from chat_context import edit_library, library

        path = self.root / "missing.json"
        edit_library(self.ws, self.profile, lambda d: d.update(exportFile=str(path)))
        box = self.center(1)
        self.wait(lambda: not box.working)
        self.assertFalse(box.resume.isEnabled() or box.imported)
        self.assertTrue(box.forget_file.isVisible())
        self.assertIn("file moved", box.error.text())
        box.forget_file.click()
        self.assertFalse(box.error.isVisible())
        self.assertNotIn("exportFile", library(self.ws.settings, self.profile))

    def test_import_and_attachments_follow_a_confirmed_profile_switch_only(self):
        from handoff import Imported
        from attachments import Attachment

        second = "Second profile"
        with patch.dict(w.PROFILES, {second: self.root / "second"}):
            self.home.go(3)
            page = self.home.chat
            page.prompt.setPlainText("Private general draft")
            page.add_files([Attachment("private.txt", "Private")])
            item = Imported("Imported", (("ChatGPT", "Visible text"),))
            page.continue_copy(item)
            self.assertFalse(page.files or page.prompt.toPlainText())
            box = self.center()
            self.ws.catalog[second] = dict(threads=[], projects=[dict(id="c", name="Other", roots=[])])
            self.ws.catalog_revision += 1
            self.home.refresh()
            box.sync_status()
            self.assertGreaterEqual(box.profiles.findData(second), 0)
            box.reject()
            page.prompt.setPlainText("Follow up")
            page.add_files([Attachment("import.txt", "Reviewed")])
            key = "other/" + second + "/project/c"
            with patch("home.message", return_value=False):
                page.project.select(key)
            self.assertEqual(self.ws.chat.profile, self.profile)
            self.assertEqual(self.ws.chat.origin, item)
            with patch("home.message", return_value=True) as confirm:
                page.project.select(key)
            self.assertIn("imported conversation", confirm.call_args.args[2])
            self.assertEqual(self.ws.chat.profile, second)
            self.assertEqual(self.ws.chat.project, "c")
            self.assertEqual(self.ws.chat.origin, item)
            self.assertEqual(page.prompt.toPlainText(), "Follow up")
            self.assertEqual([f.name for f in page.files], ["import.txt"])
            self.assertFalse(self.ws.chat.thread or self.ws.active or self.ws.jobs)
            self.home.switch_profile(self.profile)
            self.assertEqual(page.prompt.toPlainText(), "Private general draft")
            self.assertEqual([f.name for f in page.files], ["private.txt"])
            self.assertFalse(self.ws.chat.origin)

    def test_changing_brief_project_clears_private_export_selections(self):
        self.home.open_chat(folder=str(self.folder), project="a")
        self.ws.chat.messages = [("You", "Only project A")]
        save_notes(self.ws, self.profile, "project/a", "", "A note about A")
        save_notes(self.ws, self.profile, "project/b", "", "Secret notes in B")
        self.home.refresh()
        box = self.center(2)
        box.include_notes.click()
        box.include_chat.click()
        self.assertIn("A note about A", box.brief.toPlainText())
        self.assertIn("Only project A", box.brief.toPlainText())
        box.project.select(self.profile + "/project/b")
        self.assertFalse(box.include_notes.isChecked() or box.include_chat.isChecked())
        self.assertNotIn("Secret notes in B", box.brief.toPlainText())
        self.assertNotIn("Only project A", box.brief.toPlainText())

    def test_project_brief_save_link_conflict_and_apply(self):
        import project_brief as brief
        from sync_center import ReviewEdits

        key = self.profile + "/project/a"
        self.home.change(
            "checklist", profile=self.profile, key=key, items=[dict(step="Open", status="pending")]
        )
        box = self.center(2)
        copy = self.root / "Share.md"
        with patch("sync_center.QFileDialog.getSaveFileName", return_value=(str(copy), "")):
            box.save_copy.click()
        self.assertEqual(copy.read_text(encoding="utf8"), box.brief.toPlainText())
        with patch("sync_center.message", return_value=False):
            box.live_brief.click()
        path = self.folder / brief.NAME
        self.assertFalse(path.exists())
        with patch("sync_center.message", return_value=True):
            box.live_brief.click()
        self.assertTrue(path.exists(), box.error.text())
        self.assertIn("Unlink", box.live_brief.text())
        path.write_text(copy.read_text(encoding="utf8").replace("- [ ] Open", "- [x] Open"), encoding="utf8")
        brief.refresh_links(self.ws, self.profile)
        self.assertIn(key, self.ws.brief_errors)
        edit = ReviewEdits(box, box.projects[key], path)
        edit.show()
        self.pump()
        self.assertTrue(edit.cancel_btn.isDefault())
        edit.cancel_btn.click()
        self.assertEqual(self.ws.settings["checklists"][key][0]["status"], "pending")
        edit = ReviewEdits(box, box.projects[key], path)
        edit.save_btn.click()
        self.assertTrue(edit.result(), edit.error.text())
        self.assertEqual(self.ws.settings["checklists"][key][0]["status"], "completed")
        self.assertNotIn(key, self.ws.settings["briefs"])
        self.assertTrue(path.exists())
        self.assertFalse(self.ws.jobs or self.ws.active)

    def test_external_reply_updates_without_touching_draft_or_composer(self):
        self.home.open_chat(thread="thread")
        page = self.home.chat
        page.prompt.setPlainText("Keep draft")
        page.mode.select("research")
        page.payment.select("auto")
        chat = self.ws.chat
        chat.loading = False
        chat.last = "before"
        chat.messages = [("You · Paid API", "Older page"), ("You", "Hello")]
        chat.cursor = "older-page"
        chat.seen_pages = {"already-loaded"}
        self.ws.threads[0]["lastTurn"] = "after"
        with (
            patch("conversation.Codex") as factory,
            patch("conversation.matches", return_value=True),
            patch("conversation.daemon", side_effect=lambda fn, *args: fn(*args)),
        ):
            factory.return_value.call.side_effect = [
                dict(thread=dict(cwd=str(self.folder), updatedAt=15)),
                dict(
                    data=[
                        dict(id="after", items=[dict(type="agentMessage", text="New from Codex")]),
                        dict(
                            id="before",
                            items=[dict(type="userMessage", content=[dict(type="text", text="Hello")])],
                        ),
                    ]
                ),
            ]
            chat.follow_local(self.ws.catalog[self.profile])
        self.home.refresh()
        self.assertIn("New from Codex", page.log.toPlainText())
        self.assertEqual(page.prompt.toPlainText(), "Keep draft")
        self.assertEqual(page.mode.currentData(), "research")
        self.assertEqual(page.payment.currentData(), "auto")
        self.assertEqual(chat.messages.count(("You", "Hello")), 1)
        self.assertEqual(chat.messages[0], ("You · Paid API", "Older page"))
        self.assertEqual(chat.cursor, "older-page")
        self.assertEqual(chat.seen_pages, {"already-loaded"})
        factory.return_value.start.assert_not_called()

    def test_declined_link_does_not_create_project_and_success_updates_selection(self):
        path = self.root / "Another"
        path.mkdir()
        self.home.change("project", folder=str(path), priority="High", fallback="never", track=True)
        box = self.center()
        box.project.select(self.profile + "/folder/" + str(path))
        box.request_id = "once"
        self.assertTrue(box.promote.isVisible())
        with patch("project_setup.matches", return_value=True), patch("project_setup.Codex") as factory:
            client = factory.return_value
            client.projects.return_value = []
            client.call.return_value = dict(
                project=dict(name="Another", id="promoted", roots=[dict(path=str(path))])
            )
            with patch("sync_center.message", return_value=False):
                box.promote.click()
                factory.assert_not_called()
            with patch("sync_center.message", return_value=True):
                box.promote.click()
                self.wait(lambda: not box.working)
            client.call.assert_called_once()
        self.assertEqual(box.project.currentData(), self.profile + "/project/promoted", box.error.text())
        self.assertFalse(box.promote.isVisible())
        self.assertTrue(path.exists())
        self.assertFalse(self.ws.jobs or self.ws.active)
