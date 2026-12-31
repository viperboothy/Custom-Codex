"""Synthetic profiles and a temporary filesystem. Never open the user's account."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

import accounts
from codex_bridge import RpcError
from deletion import Target, delete
from inventory import indexed_rows
import workspace as w


class Removal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = str(self.root / "work")
        Path(self.folder).mkdir()
        self.file = Path(self.folder) / "keep.txt"
        self.file.write_text("sample")
        self.factory = Mock()
        self.client = self.factory.return_value
        for p in (patch.object(w, "STATE", self.root / "state"), patch.object(w, "daemon"),
                  patch.dict(w.PROFILES, {"fixture":self.root}, clear=True),
                  patch.dict(os.environ, {"CUSTOM_CODEX_API_KEY":"", "OPENAI_ADMIN_KEY":""}),
                  patch("deletion.Codex", self.factory)):
            p.start()
            self.addCleanup(p.stop)
        sign_in = {"account":dict(type="chatgpt",email="fixture@example.invalid")}
        self.client.account.return_value = sign_in
        self.ws = ws = w.Workspace(accounts.identity(sign_in), "fixture")
        ws.settings.update(enabled=False, notify=False)
        self.project = dict(id="p", name="Example", updatedAt=103, roots=[dict(path=self.folder)])
        self.item = dict(id="x", title="Example chat", updated=104, cwd=self.folder, archived=False,
                         profile="fixture", lastTurn="last", active=False, project="p")
        self.cat = dict(projects=[self.project], threads=[self.item])
        ws.catalog["fixture"] = self.cat
        ws.threads = [self.item]
        self.target = Target.chat(self.item)
        self.info = dict(id="x",status={"type":"notLoaded"}, preview="Example chat", cwd=self.folder, updatedAt=104)
        self.turn = dict(id="last", status="completed")
        self.pending = []
        self.children = []
        self.calls = []
        self.client.pages.side_effect = self.pages
        self.client.call.side_effect = self.call

    def pages(self, method, **opts):
        self.assertEqual(method, "thread/list")
        self.assertTrue(opts["currentAccountOnly"])
        if "ancestorThreadId" in opts:
            self.assertEqual(opts["ancestorThreadId"], "x")
            return [] if opts["archived"] else self.children
        self.assertEqual(opts["includedThreadIds"], ["x"])
        self.assertEqual(opts["archived"], self.target.archived)
        return [self.info]

    def call(self, method, params):
        if method == "thread/read":
            return dict(thread=self.info)
        if method == "thread/turns/list":
            return dict(data=[self.turn])
        if method == "thread/queue/list":
            return dict(data=self.pending)
        if method == "project/read":
            return dict(project=self.project)
        self.calls.append((method, params))
        return {}

    def project_target(self):
        row = next(indexed_rows("fixture", self.cat, self.ws.settings, self.ws.jobs))
        return Target.project(row)

    def add_task(self):
        self.ws.change(dict(op="add", folder=self.folder, title="Manual", prompt="Wait",
                            thread="x", pc=False, auto=False))
        return self.ws.jobs[-1]

    def test_protected_queue_states_and_active_work(self):
        job = self.add_task()
        for state in ("Queued","Ready","Running","Waiting","Paused","Review"):
            job.update(state=state)
            for target in (self.target, self.project_target()):
                with self.assertRaisesRegex(ValueError, "Queue"):
                    delete(self.ws, target)
        self.ws.jobs.clear()
        self.item["active"] = True
        with self.assertRaisesRegex(ValueError, "still working"):
            delete(self.ws, self.target)
        self.assertFalse(self.factory.called)
        self.assertFalse(self.ws.settings["enabled"])

    def test_chat_deleted_and_local_view_reset(self):
        ws = self.ws
        ws.settings["threadProjects"] = {"fixture": {"x":"p", "other":"p"}, "another": {"x":"p"}}
        ws.chat.reset(self.folder, "x", "Example chat")
        ws.chat.messages.append(("You","sample"))
        job = self.add_task()
        job["state"] = "Done"
        ws.jobs.append(dict(job, id="other", profile="other"))
        ws.events.append(dict(job="other"))
        ws.catalog["elsewhere"] = self.cat
        delete(ws, self.target)
        self.assertEqual(self.calls, [("thread/delete", {"threadId":"x"})])
        self.assertEqual(ws.threads, [])
        self.assertEqual(ws.settings["threadProjects"], {"fixture":{"other":"p"}, "another":{"x":"p"}})
        self.assertFalse(ws.chat.messages or ws.chat.thread)
        self.assertEqual([j["id"] for j in ws.jobs], ["other"])
        self.assertEqual(ws.events, [dict(job="other")])
        self.assertEqual(ws.catalog["elsewhere"]["threads"], [self.item])
        self.assertEqual(ws.catalog["fixture"]["projects"], [self.project])
        self.assertEqual(self.file.read_text(), "sample")
        self.assertEqual(ws.catalog_epoch, 1)

    def test_archived_chat(self):
        self.item["archived"] = True
        self.target = Target.chat(self.item)
        delete(self.ws, self.target)
        self.assertEqual(self.calls, [("thread/delete", {"threadId":"x"})])

    def test_child_with_pending_task_prevents_cascade(self):
        self.add_task()["thread"] = "child"
        self.children = [dict(id="child")]
        with self.assertRaisesRegex(ValueError,"Queue"):
            delete(self.ws, self.target)
        self.assertFalse(self.calls)

    def test_changed_account_and_profile(self):
        self.client.account.side_effect = [self.client.account.return_value, {"account":None}]
        with self.assertRaisesRegex(ValueError, "account changed"):
            delete(self.ws, self.target)
        self.ws.settings["profile"] = "different"
        with self.assertRaisesRegex(ValueError, "matching"):
            delete(self.ws, self.target)
        self.assertFalse(self.calls)

    def test_stale_hidden_work_and_changed_latest_turn(self):
        for prop, val in (("cwd",str(self.root)), ("updatedAt",105), ("name","changed")):
            with patch.dict(self.info, {prop: val}), self.assertRaisesRegex(ValueError, "selection changed"):
                delete(self.ws, self.target)
        self.turn["id"] = "new"
        with self.assertRaisesRegex(ValueError, "selection changed"):
            delete(self.ws, self.target)
        self.turn.update(id="last", status="interrupted", startedAt=1, completedAt=None)
        with self.assertRaisesRegex(ValueError, "still working"):
            delete(self.ws, self.target)
        self.turn["completedAt"] = 3
        self.pending.append({"id":"pending"})
        with self.assertRaisesRegex(ValueError, "pending"):
            delete(self.ws, self.target)
        self.assertFalse(self.calls)

    def test_failure_keeps_history_and_does_not_retry(self):
        self.add_task()["state"] = "Failed"
        old = deepcopy((self.ws.jobs,self.ws.events,self.ws.settings))
        def call(method, params):
            if method.endswith("/delete"):
                self.calls.append(method)
                raise RpcError("private failure detail")
            return self.call(method, params)
        self.client.call.side_effect = call
        with self.assertRaisesRegex(ValueError, "did not confirm"):
            delete(self.ws, self.target)
        self.assertEqual(self.calls, ["thread/delete"])
        self.assertEqual((self.ws.jobs,self.ws.events,self.ws.settings), old)
        self.assertEqual(self.ws.threads, [self.item])
        self.assertIsNone(self.ws.deleting)

    def test_project_keeps_chats_files_and_other_profiles(self):
        ws = self.ws
        ws.change(dict(op="project", folder=self.folder, track=True, priority="High", fallback="never"))
        target = self.project_target()
        ws.settings["checklists"][target.key] = [dict(step="a", status="pending")]
        ws.settings["hiddenProjects"] = [target.key]
        ws.settings["threadProjects"] = {"fixture":{"x":"p"}, "other":{"x":"p"}}
        ws.chat.reset(self.folder, "x", "Example chat", "p")
        ws.settings["projects"]["other"] = {self.folder:{"priority":"High","fallback":"never"}}
        delete(ws, target)
        self.assertEqual(self.calls, [("project/delete", {"projectId":"p"})])
        self.assertEqual(ws.catalog["fixture"]["projects"], [])
        self.assertEqual(ws.threads, [dict(self.item, project=None)])
        self.assertEqual(self.file.read_text(), "sample")
        s = json.loads(ws.file.read_text())["settings"]
        self.assertFalse(ws.chat.project)
        self.assertEqual(s["threadProjects"], {"fixture":{"x":""}, "other":{"x":"p"}})
        self.assertFalse(s["hiddenProjects"] or s["checklists"] or s["addedProjects"]["fixture"])
        self.assertEqual(s["projects"]["fixture"], {})
        self.assertIn(self.folder,s["projects"]["other"])

    def test_shared_roots_kept(self):
        self.cat["projects"].append(dict(self.project, id="q"))
        self.ws.change(dict(op="project", folder=self.folder, track=True, priority="High", fallback="never"))
        delete(self.ws, self.project_target())
        self.assertIn(self.folder, self.ws.settings["projects"]["fixture"])
        self.assertEqual(self.ws.catalog["fixture"]["projects"][0]["id"],"q")

    def test_added_folder_untracks_without_remote_delete(self):
        self.cat["projects"].clear()
        self.ws.change(dict(op="project", folder=self.folder, track=True, priority="High", fallback="never"))
        target = self.project_target()
        with patch.object(self.ws, "save", side_effect=OSError), self.assertRaisesRegex(ValueError,"storage"):
            delete(self.ws, target)
        self.assertIn(self.folder, self.ws.settings["addedProjects"]["fixture"])
        delete(self.ws, target)
        self.assertFalse(self.calls)
        self.assertNotIn(self.folder, self.ws.settings["addedProjects"]["fixture"])
        self.assertEqual(self.file.read_text(), "sample")
        self.assertTrue(self.ws.threads)
