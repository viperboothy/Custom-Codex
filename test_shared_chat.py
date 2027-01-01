"""Only an explicitly reviewed group of compatible new tasks can share one conversation."""
from copy import deepcopy
from http.server import ThreadingHTTPServer
import json
import os
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import codex_bridge
import local_sync
import local_undo
import queue_policy
import recovery
import shared_chat
import test_queue_blocks
import test_queue_policy
import test_transport
import workspace


class Group(unittest.TestCase):
    def setUp(self):
        self.case = fixture = test_queue_policy.ScheduleTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.change(maxRunning=4)
        self.ws = fixture.ws
        self.folder = str(fixture.root / "project")
        self.key = "test/folder/" + self.folder
        self.ws.settings["addedProjects"]["test"] = [self.folder]
        self.a, self.b, self.c = [fixture.add(name, folder="project", auto=False, queueProject=self.key)
                                  for name in ("First", "Next", "Last")]

    def request(self, *jobs, start=True):
        return dict(self.case.batch(*(jobs or self.ws.jobs), start=start), shareChat=True)

    def test_conversation_is_opt_in_and_checked_again_when_saving(self):
        self.ws.change(self.case.batch(self.a, self.b))
        self.assertFalse(any(j.get("sharedChat") for j in self.ws.jobs))
        self.assertFalse(self.c["once"])
        with self.assertRaises(ValueError):
            self.ws.change(self.request(self.c))

    def test_rejected_selections_do_not_create_partial_requests(self):
        for change in (dict(thread="active"), dict(lastTurn="previous"), dict(sent=True), dict(runs=1),
                       dict(boardTask="goal"), dict(continuous=self.key, approved=[]), dict(pc=True), dict(payment="api_only"),
                       dict(selectedModel="other"), dict(folder=str(self.case.root)), dict(queueProject=""),
                       dict(queueProject="second/folder/elsewhere"), dict(dependsOn=[self.c["id"]])):
            with self.subTest(change=change):
                before = deepcopy(self.b)
                self.b.update(change)
                prior = deepcopy((self.ws.jobs, self.ws.events))
                try:
                    with self.assertRaises(ValueError):
                        self.ws.change(self.request())
                    self.assertEqual((self.ws.jobs,self.ws.events), prior)
                finally:
                    self.b.clear()
                    self.b.update(before)
        self.ws.set_project("test", self.folder, "Normal", "reserve")
        with self.assertRaises(ValueError):
            self.ws.change(self.request())
        self.assertFalse(any(j["once"] for j in self.ws.jobs))

    def test_shared_review_is_atomic_staged_durable_and_explicitly_ordered(self):
        self.b["taskPriority"]="High"
        prior = deepcopy((self.ws.jobs,self.ws.events))
        with patch.object(self.ws,"save",side_effect=OSError("full")), self.assertRaises(OSError):
            self.ws.change(self.request())
        self.assertEqual((self.ws.jobs,self.ws.events),prior)
        self.ws.change(self.request(self.a,self.b,start=False))
        self.assertEqual([j["state"] for j in self.ws.jobs],["Staged","Staged","Queued"])
        self.assertEqual(self.case.tick(),[])
        self.case.ws = self.ws = workspace.Workspace()
        self.ws.limits = test_queue_policy.limits()
        first,second,third = self.ws.jobs
        self.assertEqual(first["sharedChat"]["batch"],second["sharedChat"]["batch"])
        self.assertNotIn("sharedChat",third)
        self.assertEqual(self.case.tick(),[])
        self.ws.change(self.case.batch(first,second))
        self.assertEqual(self.case.tick(),["First"])
        self.assertIn("First",self.case.view(second)["waitReason"])
        self.case.finish(self.ws.active,"Review")
        self.assertFalse(self.case.tick())
        self.assertIn("First",self.case.view(second)["waitReason"])
        self.assertFalse(second["runs"])
        self.assertEqual(recovery.read_queue(self.case.file.read_bytes())["jobs"],self.ws.jobs)

    def test_guard_rechecks_project_and_codex_only_policy_and_supports_leaving(self):
        self.ws.change(self.request())
        self.ws.settings["hiddenProjects"].append(self.key)
        self.assertEqual(self.case.tick(),[])
        self.assertIn("project", self.case.view(self.a)["waitReason"].lower())
        self.ws.settings["hiddenProjects"].clear()
        self.ws.set_project("test", self.folder, "Normal", "api_only")
        self.ws._project_key = "fixture"
        self.assertEqual(self.case.tick(),[])
        self.assertIn("Codex only",self.case.view(self.b)["waitReason"])
        with self.assertRaises(ValueError):
            self.ws.change(dict(op="leave_shared",id=self.b["id"],expected={}))
        self.ws.change(dict(op="leave_shared",id=self.b["id"],expected=self.b["sharedChat"]))
        for item in (self.b,self.c):
            self.assertEqual(item["state"],"Paused")
            self.assertFalse(item["thread"] or item["once"] or item.get("sharedChat"))
        self.assertTrue(self.a["once"])
        self.assertFalse(self.ws.runs)

    def test_shared_conversation_avoids_unreviewed_continuations(self):
        self.ws.change(self.request())
        first = self.a
        self.assertIn("sharedChat",first)
        self.assertEqual(self.case.tick(),["First"])
        self.case.finish(self.ws.active)
        self.assertFalse(self.case.tick(),"a missing first thread must never result in starting another one")
        self.assertIn("chat",self.case.view(self.b)["waitReason"].lower())
        self.assertFalse(self.b["runs"] or self.c["runs"])

    def test_undo_after_leaving_the_chat_never_writes_a_broken_queue(self):
        self.ws.change(self.request(start=False))
        undo = local_undo.Undo(SimpleNamespace(home=Mock(), ws=self.ws))
        undo.queue("remove", self.c["id"])
        self.ws.change(dict(op="leave_shared", id=self.b["id"], expected=self.b["sharedChat"]))
        with self.assertRaisesRegex(ValueError, "changed"):
            undo.apply()
        self.assertEqual(recovery.read_queue(self.case.file.read_bytes())["jobs"], [self.a, self.b])
        self.assertEqual(self.ws.jobs, [self.a, self.b])

    def test_failed_check_holds_only_the_immediate_successor_until_resolved(self):
        self.ws.change(self.request())
        shared_chat.bind(self.ws, self.a, "same")
        self.a.update(sent=True, state="Review", lastTurn="first", once=False, testCommand="pytest",
                      testFailed=True, testResult="Failed")
        self.assertFalse(self.case.tick())
        next_job = self.case.view(self.b)
        self.assertEqual(next_job["taskStatus"], "Blocked")
        self.assertIn("First", next_job["taskDetail"])
        self.assertIn("test failed", next_job["taskDetail"])
        self.assertEqual(self.case.view(self.c)["taskStatus"], "Waiting")
        self.a.pop("testResult")
        self.assertEqual(self.case.view(self.a)["taskStatus"], "Awaiting testing")
        self.assertEqual(self.case.view(self.b)["taskStatus"], "Waiting")
        self.a.update(state="Done", testFailed=False, testResult="Passed")
        self.assertEqual(self.case.tick(), ["Next"])

    def test_startup_rediscovery_checks_pending_shared_work_immediately(self):
        self.ws.change(self.request())
        self.ws.wake.clear()
        self.ws.refresh = False
        def fetch(profile, owner, cache, include_archived, closing, publish, attach):
            publish(dict(self.ws.catalog[profile], warning="", loading=False))
            self.ws.closing = True
        with patch("inventory.fetch", side_effect=fetch):
            self.ws.discover()
        self.assertTrue(self.ws.refresh and self.ws.wake.is_set())
        self.assertFalse(self.ws.runs)

    def test_shared_order_ignores_queue_reordering_but_rejects_cyclic_prerequisites(self):
        self.ws.change(self.request(start=False))
        self.ws.change(dict(op="up", id=self.b["id"]))
        self.assertEqual(self.ws.jobs[0]["id"], self.b["id"])
        with self.assertRaisesRegex(ValueError, "depend"):
            self.ws.change(dict(op="configure", id=self.a["id"], dependsOn=[self.c["id"]]))
        self.ws.change(self.case.batch(self.b, self.c, self.a))
        self.assertEqual(self.case.tick(), ["First"])

    def test_recovery_rejects_corrupted_shared_scope_and_turn_links(self):
        self.ws.change(self.request())
        shared_chat.bind(self.ws, self.a, "same")
        saved = self.case.file.read_bytes()
        for change in (dict(thread="another"), dict(profile="other"), dict(folder="elsewhere"),
                       dict(sharedChat=dict(self.b["sharedChat"], after=self.c["id"])),
                       dict(sharedChat=dict(self.b["sharedChat"], position=1)),
                       dict(sharedChat=dict(self.c["sharedChat"], batch="other"))):
            with self.subTest(change=change), self.assertRaises(recovery.DamagedQueue):
                bad = json.loads(saved)
                bad["jobs"][1].update(change)
                recovery.read_queue(json.dumps(bad).encode())

    def test_binding_failure_leaves_no_phantom_conversation_or_assignment(self):
        self.ws.change(self.request())
        before = deepcopy((self.ws.jobs, self.ws.settings))
        with patch.object(self.ws, "save", side_effect=OSError("full")), self.assertRaises(OSError):
            shared_chat.bind(self.ws, self.a, "temporary")
        self.assertEqual((self.ws.jobs, self.ws.settings), before)
        self.ws.catalog["test"]["threads"] = [dict(id="old")]
        with self.assertRaises(ValueError):
            shared_chat.bind(self.ws, self.a, "old")
        self.assertEqual((self.ws.jobs, self.ws.settings), before)

    def test_linking_a_tracked_folder_preserves_one_paused_conversation(self):
        self.ws.change(self.request(start=False))
        shared_chat.bind(self.ws, self.a, "same")
        self.a.update(state="Paused", sent=True, lastTurn="first")
        self.ws.catalog["test"]["threads"] = [dict(id="same", title="First", cwd=self.folder, updated=1,
                                                   project="folder/"+self.folder, nativeProject="", active=False)]
        def commit(ws, profile, name, folder, request_id, check, accept, threads):
            check()
            return accept(dict(id="saved", name="Project", roots=[dict(path=folder)]))
        with patch.object(local_sync, "create_named", commit):
            key = local_sync.link_folder(self.ws, self.ws.queue_target("test", self.key))
        first, second, _ = self.ws.jobs
        self.assertEqual(key, "test/project/saved")
        self.assertTrue(all(j["sharedChat"]["project"] == key for j in self.ws.jobs))
        self.assertEqual(shared_chat.hold(self.ws, first), "")
        first.update(state="Done")
        self.assertEqual(shared_chat.start_params(self.ws, second)["lastTurn"], "first")
        with self.assertRaisesRegex(ValueError, "shared chat"):
            self.ws.set_thread_project("test", "same", "")
        self.assertEqual(recovery.read_queue(self.case.file.read_bytes())["jobs"][1], second)

    def test_task_edits_preserve_chat_scope_before_and_during_a_run(self):
        self.ws.change(self.request())
        for state in ("Queued", "Running"):
            self.a["state"] = state
            before = deepcopy(self.a)
            with self.assertRaisesRegex(ValueError, "shared chat"):
                self.ws.change(dict(op="configure", id=self.a["id"], pc=True))
            self.assertEqual(self.a, before)
        self.a["state"] = "Queued"
        self.ws.change(dict(op="configure", id=self.a["id"], instructions="Check the colour contrast."))
        self.assertTrue(self.a["instructions"])

    def test_restore_keeps_newer_shared_history_and_usage_without_restarting(self):
        self.a.update(limitTokens=300, limitPercent=8)
        self.ws.change(self.request())
        path = recovery.save_point(self.case.file, "Before first turn")
        shared_chat.bind(self.ws, self.a, "same")
        self.a.update(state="Done", sent=True, lastTurn="first", runs=1, codexTokens=240, limitTokens=280,
                      codexDrops={"week": 3}, limitPercent=6, once=False)
        self.b.update(state="Paused", sent=True, lastTurn="second", runs=1, codexTokens=80, once=False)
        self.ws.save()
        recovery.recover(self.case.file, path)
        recovered = recovery.read_queue(self.case.file.read_bytes())
        first, second, third = recovered["jobs"]
        self.assertFalse(recovered["settings"]["enabled"])
        self.assertEqual(recovered["settings"]["threadProjects"]["test"]["same"], "folder/"+self.folder)
        self.assertEqual((first["state"], first["lastTurn"], first["codexTokens"]), ("Done", "first", 240))
        self.assertEqual((first["limitTokens"], first["limitPercent"], first["codexDrops"]), (280, 6, {"week":3}))
        self.assertEqual((second["state"], second["lastTurn"], second["codexTokens"]), ("Review", "second", 80))
        self.assertFalse(third["sent"])
        for item in recovered["jobs"]:
            self.assertEqual(item["thread"], "same")
            self.assertFalse(item["auto"] or item["once"] or item["pc"])

    def test_resumed_chat_rechecks_the_last_turn_after_acquiring_the_writer(self):
        self.ws.change(self.request())
        shared_chat.bind(self.ws, self.a, "same")
        self.a.update(state="Done", sent=True, lastTurn="first")
        task = shared_chat.start_params(self.ws, self.b)
        client = codex_bridge.Codex.__new__(codex_bridge.Codex)
        thread = dict(id="same", status=dict(type="idle"), cwd=self.folder)
        for changed in ("another", "busy", "different"):
            turns = iter([("first","completed"), ("another" if changed == "another" else "first",
                                                 "inProgress" if changed == "busy" else "completed")])
            def call(method, params, *args):
                if method == "thread/read":
                    return dict(thread=thread)
                if method == "thread/turns/list":
                    ident, status = next(turns)
                    return dict(data=[dict(id=ident, status=status)])
                self.assertEqual(method, "thread/resume")
                return dict(modelProvider="openai", thread=dict(thread, id="other" if changed=="different" else "same"))
            client.call = call
            with self.subTest(changed=changed), self.assertRaises(codex_bridge.RpcError):
                client.start(task, False)

    @unittest.skipUnless(os.getenv("CC_TEST_CLIENT") == "1", "Needs isolated local App Server fixture")
    def test_real_app_server_reuses_exactly_one_new_thread_and_preserves_other_tasks(self):
        profile=self.case.root/"fixture"
        profile.mkdir()
        with ThreadingHTTPServer(("127.0.0.1",0), test_transport.ResponsesFixture) as server:
            (profile/"config.toml").write_text(f'model="gpt-5.4"\nopenai_base_url="http://127.0.0.1:{server.server_port}/v1"\n')
            (profile/"auth.json").write_text('{"OPENAI_API_KEY":"sk-local-test"}')
            server.requests, server.sources, server.models = [], [], []
            threading.Thread(target=server.serve_forever,daemon=True).start()
            try:
                with (patch.dict(codex_bridge.PROFILES,{"test":profile},clear=True),
                      patch.object(workspace.Codex,"account_type",return_value="chatgpt")):
                    self.ws.change(self.request(self.a,self.c))
                    self.assertIn("sharedChat",self.a)
                    self.assertEqual(self.case.tick(),["First"])
                    self.ws.active.execute()
                    self.assertEqual(self.a["state"],"Done",self.a.get("outcome"))
                    self.assertTrue(self.a["thread"])
                    self.assertEqual(self.a["thread"],self.c["thread"])
                    self.assertFalse(self.b["thread"])
                    self.case.ws = self.ws = workspace.Workspace()
                    self.ws.limits = test_queue_policy.limits()
                    self.ws.checked = time.time()
                    self.a, self.b, self.c = self.ws.jobs
                    self.ws.chat.thread, self.ws.chat.profile = self.a["thread"], "test"
                    self.assertTrue(self.ws.chat.held())
                    self.assertEqual(self.case.tick(),["Last"])
                    self.ws.active.execute()
                    self.assertEqual(self.c["state"],"Done",self.c.get("outcome"))
                    self.assertEqual(self.a["thread"],self.c["thread"])
                    self.assertNotEqual(self.a["lastTurn"],self.c["lastTurn"])
                    self.assertEqual(server.sources,["codex","codex"])
                    self.assertIn("Work on First",json.dumps(server.requests[1]["input"]))
                    self.assertIn("Work on Last",json.dumps(server.requests[1]["input"]))
                    self.assertNotIn("Work on Next",json.dumps(server.requests))
                    self.assertFalse(self.case.tick())
                    self.assertFalse(self.ws.chat.held())
                    self.assertEqual([j["runs"] for j in self.ws.jobs],[1,0,1])
            finally:
                server.shutdown()


@unittest.skipUnless(os.getenv("CC_TEST_QT") == "1", "Needs isolated Qt")
class Review(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_queue_blocks.Blocks.setUpClass()

    def test_share_choice_resets_when_membership_changes_and_stages_only_the_checked_tasks(self):
        from queue_selection import StartReview
        t=test_queue_blocks.Blocks()
        self.addCleanup(t.doCleanups)
        t.setUp()
        a,b,c=t.manual()
        box=StartReview(t.home,t.q.jobs)
        self.addCleanup(box.deleteLater)
        self.assertFalse(box.share.isChecked() or box.share.isEnabled())
        second=next(i for i,j in enumerate(box.jobs) if j["id"] == b["id"])
        from PySide6.QtCore import Qt
        box.items.item(second).setCheckState(Qt.CheckState.Unchecked)
        self.assertTrue(box.share.isEnabled())
        box.share.click()
        self.assertTrue(box.share.isChecked())
        box.mark_all(True)
        self.assertFalse(box.share.isChecked() or box.share.isEnabled())
        box.items.item(second).setCheckState(Qt.CheckState.Unchecked)
        box.share.click()
        box.queue_btn.click()
        self.assertEqual(a["sharedChat"]["batch"],c["sharedChat"]["batch"])
        self.assertFalse(b.get("sharedChat"))
        self.assertFalse(any(j["once"] for j in t.ws.jobs))

    def test_shared_review_explains_an_external_prerequisite_and_wrong_folder_before_start(self):
        from queue_selection import StartReview
        t = test_queue_blocks.Blocks()
        self.addCleanup(t.doCleanups)
        t.setUp()
        a, b, c = t.manual()
        c["dependsOn"] = [b["id"]]
        t.refresh()
        def dialog():
            result = StartReview(t.home, [j for j in t.q.jobs if j["id"] in (a["id"],c["id"])])
            self.addCleanup(result.deleteLater)
            return result
        waiting = dialog()
        self.assertFalse(waiting.share.isEnabled())
        self.assertIn("prerequisites", waiting.share_hint.text())
        b["state"] = "Done"
        t.refresh()
        self.assertTrue(dialog().share.isEnabled())
        a["folder"] = c["folder"] = str(t.case.root / "unrelated")
        t.refresh()
        wrong = dialog()
        self.assertFalse(wrong.share.isEnabled())
        self.assertIn("working folder", wrong.share_hint.text())
        self.assertFalse(any(j.get("sharedChat") for j in t.ws.jobs))

    def test_shared_task_rows_show_position_and_keep_incompatible_edits_disabled(self):
        from PySide6.QtCore import Qt
        from model_ui import TaskModel
        t = test_queue_blocks.Blocks()
        self.addCleanup(t.doCleanups)
        t.setUp()
        a, b, c = t.manual()
        shared_chat.link(t.ws, [a, c])
        t.refresh()
        t.q.select_job(c["id"])
        index = t.model.index(t.model.positions[c["id"]], 0)
        self.assertIn("Task 2", index.data(Qt.ItemDataRole.UserRole)[1])
        self.assertIn("Shared chat", index.data(Qt.ItemDataRole.AccessibleTextRole))
        self.assertFalse(t.q.assign.isEnabled())
        dlg = TaskModel(t.home, t.q.selected)
        self.addCleanup(dlg.deleteLater)
        controls = dlg.controls
        for item in (controls.pc, controls.continuous, controls.assign_project, dlg.payment,
                     dlg.picker, dlg.checks.verify):
            self.assertFalse(item.isEnabled())
        self.assertTrue(controls.test.isEnabled() and controls.instructions.isEnabled())
        controls.instructions.setPlainText("Use the same project.")
        dlg.apply()
        self.assertEqual(c["instructions"], "Use the same project.")
        t.q.select_job(a["id"])
        self.assertFalse(t.q.remove.isEnabled())
        t.q.select_job(b["id"])
        self.assertTrue(t.q.remove.isEnabled() and t.q.assign.isEnabled())
