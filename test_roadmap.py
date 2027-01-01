"""Roadmap, goal and team regressions against a disposable account and real queue scheduler."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import deletion
import local_sync
import recovery
import roadmap as board
import roadmap_files as files
import task_control
import workspace


class ProjectBoard(unittest.TestCase):
    def setUp(self):
        store = tempfile.TemporaryDirectory()
        self.addCleanup(store.cleanup)
        self.root = Path(store.name).resolve()
        self.folders = [str(self.root / name) for name in ("first", "second", "third")]
        for folder in self.folders:
            Path(folder).mkdir()
        self.key = "Local/project/example"
        self.home = self.root / "profile"
        self.home.mkdir()
        for p in (patch.dict(os.environ, {"OPENAI_ADMIN_KEY":"", "CUSTOM_CODEX_API_KEY":""}),
                  patch.dict(workspace.PROFILES, {"Local":self.home}, clear=True),
                  patch.object(workspace, "FILE", self.root / "queue.json"), patch.object(workspace, "daemon")):
            p.start()
            self.addCleanup(p.stop)
        self.reopen()
        self.data = dict(title="Improve chat", kind="Goal", steps="Inspect\nTest", priority="High",
                         criteria="Pass chat tests", restrictions="Keep existing controls", thread="conversation",
                         details="Read the discussion\n\nCheck both themes", milestone="4.0")

    def reopen(self):
        self.ws = ws = workspace.Workspace()
        self.addCleanup(ws.shutdown)
        ws.settings.update(notify=False)
        ws.catalog = {"Local": dict(projects=[dict(id="example", name="Local project",
                                                    roots=[dict(path=p) for p in self.folders])],
                                    threads=[dict(id="conversation", project="example", title="Test", updated=1,
                                                  cwd=self.folders[0], active=False, archived=False)])}
        ws.limits = dict(allowed=True, exhausted=False, windows=[dict(left=50)])
        ws.checked = time.time()

    @property
    def rows(self):
        return board.board(self.ws.settings, self.key)

    def goal(self, **fields):
        ident = board.save_item(self.ws, self.key, dict(self.data, **fields))
        board.transition(self.ws, self.key, self.rows[ident], "Approved")
        return ident

    def enqueue(self, ident, **options):
        return board.make_batch(self.ws, self.key, self.rows[ident],
                                **dict(dict(folder=self.folders[0], automatic=True), **options))

    def team(self, same=False, parallel=2):
        self.ws.settings["maxRunning"] = 3
        ident = self.goal()
        self.enqueue(ident, team=True, budget=400, parallel=parallel,
                     roles=[dict(role="Designer", folder=self.folders[0]),
                            dict(role="Tester", folder=self.folders[0 if same else 1])])
        self.ws.schedule("Local")
        lead = self.ws.active
        self.assertEqual(len(self.ws.runs), 1)
        self.assertEqual(lead.job["chatMode"], "assistant")
        self.complete(lead, answer="Delegate both steps")
        self.assertEqual(lead.job["boardPending"], "Delegation")
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)
        board.confirm_step(self.ws, self.key, self.rows[ident], lead.job["id"], 1, "Approved",
                           ["Review layout", "Exercise chat"])
        self.ws.schedule("Local")
        return ident

    def complete(self, run, *, answer="Reviewed", marker=True, test=None, tokens=12):
        with patch.object(workspace, "Codex") as client:
            instance = client.return_value
            instance.account_type.return_value = "chatgpt"
            instance.run_model = "fixture"
            thread = run.job["id"]
            instance.start.return_value = thread
            instance.call.return_value = {"turn": {"id":"turn"}}
            def events():
                def event(name, **values):
                    return dict(method=name, params=dict(threadId=thread, turnId="turn", **values))
                if tokens is not None:
                    usage = dict(last=dict(totalTokens=tokens), total=dict(totalTokens=tokens))
                    yield event("thread/tokenUsage/updated", tokenUsage=usage)
                if test is not None:
                    yield event("item/completed", item=dict(type="commandExecution", exitCode=test,
                                command=run.job["testCommand"], cwd=run.job["folder"], status="completed"))
                text = answer + ("\n" + run.job["boardMarker"] if marker else "")
                yield event("item/completed", item=dict(type="agentMessage", text=text, phase="final_answer"))
                yield event("turn/completed", turn=dict(id="turn", status="completed"))
            instance.events.get.side_effect = events()
            run.execute()
            self.assertIsNotNone(instance.call.call_args, run.job.get("outcome"))
            return instance.call.call_args.args[1]["input"][0]["text"]

    def test_markdown_round_trip_omits_permissions_and_starts_as_proposals(self):
        a = self.goal()
        b = self.goal(title="A bug", dependencies=[a], kind="Bug", steps="[hardware] Press button")
        board.transition(self.ws, self.key, self.rows[a], "Implemented", "Ready")
        board.transition(self.ws, self.key, self.rows[a], "Verified", "Reviewed on hardware")
        board.transition(self.ws, self.key, self.rows[b], "Implemented", "Review requested")
        notes = files.release_notes("Project", self.rows)
        self.assertIn("Changes", notes)
        self.assertIn("Awaiting verification", notes)
        self.assertNotIn(self.data["restrictions"], notes)
        text = files.markdown("Project", self.rows)
        self.assertNotIn("conversation\n", text)
        self.assertNotIn(a, text)
        path = self.root / "board.md"
        files.write(path, text)
        first, second = board.import_items(self.ws, self.key, files.read(path))
        self.assertEqual(self.rows[first]["details"], self.data["details"])
        self.assertEqual(self.rows[second]["dependencies"], [first])
        self.assertEqual(self.rows[second]["steps"][0]["gate"], "Hardware")
        self.assertEqual(self.rows[second]["status"], "Proposed")
        self.assertFalse(self.rows[first]["thread"] or self.rows[first]["verification"])
        self.assertFalse(self.ws.jobs)
        self.reopen()
        self.assertEqual(len(self.rows), 4)

    def test_checklist_import_excludes_examples_and_extra_fields_and_has_no_side_effect(self):
        rows = files.parse("- [x] Finished\n```md\n- [ ] example\n```\n| N01 | Tests | test changes |")
        self.assertEqual([r["title"] for r in rows], ["Finished", "N01 · Tests"])
        rows[0].update(status="Verified", automatic=True, thread="conversation", work=["job"])
        created = board.import_items(self.ws, self.key, rows)
        self.assertEqual(self.rows[created[0]]["status"], "Proposed")
        self.assertNotIn("automatic", self.rows[created[0]])
        self.assertFalse(self.ws.jobs)
        with self.assertRaises(ValueError):
            board.import_items(self.ws, self.key, [dict(title="Loop", references=[0])])
        self.assertEqual(len(self.rows), 2)
        for text in ("", "- [ ] " + "A"*1000 + "\0", "- [x] sk-" + "x"*32):
            with self.assertRaises(ValueError):
                files.parse(text)
        with self.assertRaises(ValueError):
            files.write(self.root / "test.py", "not markdown")

    def test_heading_import_keeps_scope_and_excludes_nested_examples(self):
        text = ("## Next release\n**N01 · Improve replies** — Requested\n\n"
                "Preserve local settings.\n````md\n```\n- [ ] Ignore sample\n```\n````\n"
                "### Other plans\n| N02 | Fix chat | Keep drafts |")
        first, second = files.parse(text)
        self.assertEqual(first["milestone"], "Next release")
        self.assertIn("Preserve local settings.", first["details"])
        self.assertNotIn("Ignore sample", first["details"])
        self.assertEqual(second["title"], "N02 · Fix chat")
        with self.assertRaises(ValueError):
            files.parse("- [ ] Example\n" * (board.MAX_ITEMS + 1))

    def test_revision_approval_and_dependency_checks(self):
        a = self.goal()
        b = self.goal(dependencies=[a])
        with self.assertRaisesRegex(ValueError, "verification"):
            self.enqueue(b)
        previous = self.rows[a]
        with self.assertRaisesRegex(ValueError, "depend on itself"):
            board.save_item(self.ws, self.key, dict(self.data, dependencies=[b]), previous)
        board.save_item(self.ws, self.key, dict(self.data, details="new details"), previous)
        self.assertEqual(self.rows[a]["status"], "Proposed")
        with self.assertRaisesRegex(ValueError, "changed"):
            board.transition(self.ws, self.key, previous, "Approved")
        with self.assertRaisesRegex(ValueError, "Approve"):
            self.enqueue(a)
        with self.assertRaisesRegex(ValueError, "prerequisite"):
            board.remove(self.ws, self.key, self.rows[a])
        with self.assertRaisesRegex(ValueError, "active profile"):
            board.save_item(self.ws, "Foreign/project/example", self.data)

    def test_revising_completed_work_starts_new_progress_without_erasing_old_reports(self):
        ident = self.goal()
        old = self.enqueue(ident, budget=400)
        for _ in old:
            self.ws.schedule("Local")
            self.complete(self.ws.active, answer="Previous report")
        board.transition(self.ws, self.key, self.rows[ident], "Implemented", "Completed both tasks")
        board.save_item(self.ws, self.key, dict(self.data, steps="Review the revised plan"), self.rows[ident])
        self.reopen()
        item = self.rows[ident]
        self.assertEqual(item["status"], "Proposed")
        self.assertFalse(item["implementation"] or item["verification"])
        self.assertTrue(set(item).isdisjoint({"work", "parallel", "team", "budget"}))
        self.assertFalse(board.members(item, self.ws.jobs) or board.returned(item, self.ws.jobs))
        self.assertEqual([j["boardReply"] for j in self.ws.jobs], ["Previous report"] * 2)
        board.transition(self.ws, self.key, item, "Approved")
        new = self.enqueue(ident)
        self.assertEqual(len(new), 1)
        self.assertEqual([j["id"] for j in self.ws.jobs], old + new)
        self.assertFalse(board.returned(self.rows[ident], self.ws.jobs))

    def test_disappearing_project_holds_queue_until_restored_and_uses_one_index_per_snapshot(self):
        self.enqueue(self.goal())
        ws, catalog = self.ws, self.ws.catalog["Local"]
        with patch.object(board.inventory, "indexed_rows", wraps=board.inventory.indexed_rows) as index:
            for _ in range(3):
                self.assertEqual(ws.view()["jobs"][0]["route"], "codex")
            self.assertEqual(index.call_count, 1)
            ws.catalog["Local"] = dict(projects=[], threads=[], loading=True)
            ws.schedule("Local")
            self.assertFalse(ws.runs)
            self.assertIn("unavailable", ws.route(ws.jobs[0]).reason)
            self.assertEqual(index.call_count, 2)
            ws.catalog["Local"] = catalog
            ws.schedule("Local")
            self.assertEqual(len(ws.runs), 1)
            self.assertEqual(index.call_count, 3)
        # Check again immediately before submission, even after opening a CLI thread.
        ws.catalog["Local"] = dict(projects=[], threads=[])
        with self.assertRaisesRegex(ValueError, "unavailable"):
            board.prompt(ws, ws.active.job)

    def test_only_the_current_profiles_own_project_folders_can_resume(self):
        ws = self.ws
        alternate = self.folders[1]
        self.enqueue(self.goal(), folder=alternate)
        original = ws.catalog["Local"]
        ws.settings["profile"] = "Other"
        ws.catalog["Other"] = original
        self.assertFalse(ws.route(ws.jobs[0]).source)
        ws.settings["profile"] = "Local"
        self.assertEqual(ws.route(ws.jobs[0]).source, "codex")
        ws.change(dict(op="visibility", profile="Local", key=self.key, hide=True))
        self.assertFalse(ws.route(ws.jobs[0]).source)
        ws.change(dict(op="visibility", profile="Local", key=self.key, hide=False))
        # A named project's previous queue links do not reinstate a removed root.
        project = dict(original["projects"][0], roots=[dict(path=self.folders[0])])
        ws.catalog["Local"] = dict(original, projects=[project])
        ws.schedule("Local")
        self.assertFalse(ws.runs)
        self.assertIn("unavailable", ws.route(ws.jobs[0]).reason)
        # A chat in an alternate working folder is a valid project member too.
        ws.catalog["Local"] = dict(ws.catalog["Local"], threads=[dict(original["threads"][0], cwd=alternate)])
        ws.schedule("Local")
        self.assertEqual(ws.active.job["folder"], alternate)

    def test_atomic_batch_does_not_enable_queue_or_start_without_user_decision(self):
        a = self.goal()
        self.ws.settings["enabled"] = False
        before = deepcopy(self.ws.settings)
        with patch.object(self.ws, "save", side_effect=OSError("full")), self.assertRaises(OSError):
            self.enqueue(a)
        self.assertEqual(self.ws.settings, before)
        self.assertFalse(self.ws.jobs)
        self.enqueue(a, automatic=False)
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs or self.ws.settings["enabled"])
        self.ws.change({"op":"enable"})
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)
        with self.assertRaises(ValueError):
            self.enqueue(a)
        self.assertEqual(len(self.ws.jobs), 2)
        self.ws.change({"op":"run", "id":self.ws.jobs[0]["id"]})
        self.ws.schedule("Local")
        self.assertEqual(len(self.ws.runs), 1)

    def test_queue_multiple_approved_items_for_later_then_start_selected_steps(self):
        first = self.goal(steps="[hardware] Inspect\nTest")
        second = self.goal(title="Other", steps="Verify")
        third = self.goal(title="Leave alone")
        self.ws.settings["enabled"] = False
        selected = [self.rows[first], self.rows[second]]
        with self.assertRaisesRegex(ValueError, "Enable the queue"):
            board.queue_items(self.ws, self.key, selected, folder=self.folders[0], start=True)
        self.assertFalse(self.ws.jobs)
        with patch.object(self.ws, "save", wraps=self.ws.save) as save:
            ids = board.queue_items(self.ws, self.key, selected, folder=self.folders[0], budget=600)
            save.assert_called_once()
        self.assertEqual(len(ids), 3)
        self.assertEqual(self.rows[first]["work"], ids[:2])
        self.assertEqual(self.rows[second]["work"], ids[2:])
        self.assertEqual(self.rows[third]["status"], "Approved")
        self.reopen()
        self.assertFalse(self.ws.settings["enabled"])
        self.ws.change(dict(op="enable"))
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)
        a, b, c = self.ws.jobs
        self.assertEqual(b["dependsOn"], [a["id"]])
        self.assertEqual([j["limitTokens"] for j in self.ws.jobs], [300, 300, 600])
        self.assertTrue(all(j["state"] == "Staged" and not j["auto"] for j in self.ws.jobs))
        from queue_policy import selection_token
        self.ws.change(dict(op="start_selected", selection=[selection_token(j, self.ws.settings) for j in (a,b)]))
        self.ws.schedule("Local")
        self.complete(self.ws.active)
        self.ws.schedule("Local")
        self.assertEqual(a["boardPending"], "Hardware")
        self.assertFalse(self.ws.runs)
        self.assertFalse(c["once"])
        self.assertTrue(b["once"])
        board.confirm_step(self.ws, self.key, self.rows[first], a["id"], 1, "Checked")
        self.ws.schedule("Local")
        self.assertIs(self.ws.active.job, b)

    def test_multi_item_start_once_is_atomic_and_checks_every_revision_and_permission(self):
        first = self.goal()
        second = self.goal(title="Independent", steps="Verify")
        third = self.goal(title="Later", dependencies=[first])
        proposal = board.save_item(self.ws, self.key, dict(self.data, title="Unapproved"))
        a, b = self.rows[first], self.rows[second]
        def submit(items):
            return board.queue_items(self.ws, self.key, items, folder=self.folders[0], start=True)
        for items in ([], [a, a], [a, self.rows[third]], [a, self.rows[proposal]], [a, dict(b, revision=0)]):
            with self.assertRaises(ValueError):
                submit(items)
            self.assertFalse(self.ws.jobs)
        self.ws.set_project("Local", self.folders[0], "High", "reserve")
        with self.assertRaisesRegex(ValueError, "Codex-only"):
            submit([a, b])
        self.ws.set_project("Local", self.folders[0], "Normal", "never")
        with patch.object(self.ws, "save", side_effect=OSError("full")), self.assertRaises(OSError):
            submit([a, b])
        self.assertEqual(self.rows[first], a)
        self.assertEqual(self.rows[second], b)
        self.assertFalse(self.ws.jobs)
        submit([a, b])
        self.assertEqual(len(self.ws.jobs), 3)
        self.assertTrue(all(j["once"] and not j["auto"] and not j["pc"] and j["approvalPolicy"]["mode"] == "ask"
                            for j in self.ws.jobs))
        self.ws.settings["maxRunning"] = 3
        self.ws.schedule("Local")
        self.assertEqual(len(self.ws.runs), 1)
        self.assertIs(self.ws.active.job, self.ws.jobs[0])

    def test_bulk_queue_reuses_the_validated_project_for_all_steps(self):
        selected = []
        for n in range(8):
            ident = self.goal(title=f"Goal {n}")
            selected.append(self.rows[ident])
        with patch.object(board.inventory, "indexed_rows", wraps=board.inventory.indexed_rows) as index:
            ids = board.queue_items(self.ws, self.key, selected, folder=self.folders[0])
            self.assertLessEqual(index.call_count, 2)
        self.assertEqual(len(ids), 16)
        self.assertTrue(all(j["projectId"] == "example" and j["queueProject"] == self.key for j in self.ws.jobs))

    def test_goal_progress_restart_hardware_gate_and_verification(self):
        a = self.goal(steps="[hardware] Measure\nDocument")
        ids = self.enqueue(a, test="python3 -m unittest")
        self.ws.schedule("Local")
        text = self.complete(self.ws.active, answer="Measurement tool ready", test=0)
        self.assertIn("Keep existing controls", text)
        self.assertIn("Pass chat tests", text)
        self.assertEqual(self.ws.jobs[0]["boardPending"], "Hardware")
        self.reopen()
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)
        with self.assertRaisesRegex(ValueError, "Review"):
            self.ws.change(dict(op="run", id=ids[0]))
        with self.assertRaisesRegex(ValueError, "evidence"):
            board.confirm_step(self.ws, self.key, self.rows[a], ids[0], 1, "")
        board.confirm_step(self.ws, self.key, self.rows[a], ids[0], 1, "Test device OK")
        self.ws.schedule("Local")
        text = self.complete(self.ws.active, test=0)
        self.assertIn("Test device OK", text)
        self.assertIn("Measurement tool ready", text)
        self.assertTrue(board.returned(self.rows[a], self.ws.jobs))
        self.assertEqual(self.rows[a]["status"], "Queued")
        with self.assertRaisesRegex(ValueError, "implementation"):
            board.transition(self.ws, self.key, self.rows[a], "Verified", "Check")
        board.transition(self.ws, self.key, self.rows[a], "Implemented", "Reviewed both changes")
        board.transition(self.ws, self.key, self.rows[a], "Verified", "All checks passed")
        self.assertEqual(self.rows[a]["status"], "Verified")

    def test_missing_completion_or_failed_test_stops_following_steps(self):
        a = self.goal()
        ids = self.enqueue(a, test="python3 -m unittest")
        for marker, test in ((False, 0), (True, None), (True, 1)):
            self.ws.schedule("Local")
            self.complete(self.ws.active, marker=marker, test=test)
            self.assertEqual(self.ws.jobs[0]["state"], "Review")
            self.ws.schedule("Local")
            self.assertFalse(self.ws.runs)
            self.ws.change(dict(op="run", id=ids[0]))

    def test_long_evidence_preserves_user_review_and_closing_caveats_between_steps(self):
        a = self.goal(steps="[hardware] Measure\nDocument")
        ids = self.enqueue(a)
        self.ws.schedule("Local")
        report = "Inspection complete. " + "Measured. " * 300 + "One final check remains."
        review = "Checked. " * 160 + "Exclude the second device from the results."
        self.complete(self.ws.active, answer=report)
        board.confirm_step(self.ws, self.key, self.rows[a], ids[0], 1, review)
        self.reopen()
        self.ws.schedule("Local")
        prompt = self.complete(self.ws.active)
        self.assertIn("Inspection complete.", prompt)
        self.assertIn("Middle omitted", prompt)
        self.assertIn("One final check remains.", prompt)
        self.assertIn(review, prompt)
        self.assertEqual(self.ws.jobs[0]["boardReply"], report)

    def test_reserve_api_only_fallback_concurrency_and_task_settings_cannot_bypass(self):
        a = self.goal()
        ids = self.enqueue(a)
        self.ws.settings.update(reserve=60)
        self.ws._project_key = "fixture"
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)
        self.ws.set_project("Local", self.folders[0], "Normal", "reserve")
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)
        self.assertIn("Codex only", self.ws.route(self.ws.jobs[0]).reason)
        for op in ("remove", "task_model", "configure", "queue_project"):
            with self.subTest(op=op), self.assertRaisesRegex(ValueError, "roadmap"):
                self.ws.change(dict(op=op, id=ids[1], dependsOn=[]))
        board.close_batch(self.ws, self.key, self.rows[a])
        self.assertFalse(self.ws.jobs)
        self.assertEqual(self.rows[a]["status"], "Proposed")
        self.ws.set_project("Local", self.folders[0], "Normal", "never")
        board.transition(self.ws, self.key, self.rows[a], "Approved")
        self.enqueue(a)
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)
        self.ws.limits = dict(allowed=True, exhausted=False, windows=[dict(left=95)])
        self.ws.schedule("Local")
        self.assertEqual(len(self.ws.runs), 1)
        self.assertEqual(self.ws.active.source, "codex")

    def test_team_lead_review_concurrent_workers_and_local_result_combination(self):
        a = self.team()
        self.assertEqual(len(self.ws.runs), 2)
        self.reopen_check()
        one, two = self.ws.runs
        self.assertIn("Review layout", self.complete(one, answer="Designer notes"))
        self.ws.schedule("Local")
        self.assertIs(self.ws.active, two)
        self.assertIn("Exercise chat", self.complete(two, answer="Tester notes"))
        self.ws.schedule("Local")
        self.assertEqual(self.ws.active.job["chatMode"], "assistant")
        summary = self.complete(self.ws.active, answer="All combined")
        self.assertIn("Designer notes", summary)
        self.assertIn("Tester notes", summary)
        self.assertTrue(board.returned(self.rows[a], self.ws.jobs))
        self.assertEqual(self.ws.jobs[-1]["boardReply"], "All combined")

    def reopen_check(self):
        saved = recovery.read_queue(self.ws.file.read_bytes())
        self.assertEqual(saved["jobs"], self.ws.jobs)

    def test_team_serialises_shared_folders_and_respects_pause_and_recovery(self):
        a = self.team(same=True)
        self.assertEqual(len(self.ws.runs), 1)
        self.assertIn("Folder in use", self.ws.view()["jobs"][1]["waitReason"])
        self.ws.change(dict(op="pause", id=self.ws.active.job["id"]))
        self.ws.active.execute()
        self.assertEqual(self.ws.jobs[1]["state"], "Paused")
        self.reopen()
        self.assertEqual(self.ws.jobs[1]["state"], "Paused")
        board.close_batch(self.ws, self.key, self.rows[a])
        closed = self.ws.jobs[1]
        with self.assertRaisesRegex(ValueError, "closed"):
            self.ws.change(dict(op="run", id=closed["id"]))
        self.assertFalse(self.ws.route(closed).source)
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)

    def test_interrupted_turn_requires_review_before_restart_and_preserves_approved_scope(self):
        a = self.goal()
        ids = self.enqueue(a, budget=800)
        self.ws.schedule("Local")
        run = self.ws.active
        old_marker = board.prompt(self.ws, run.job)
        run.job.update(sent=True, codexTokens=60)
        self.ws.save()
        self.reopen()
        job = self.ws.jobs[0]
        self.assertTrue(job["recovered"] and job["missingTokens"])
        self.assertEqual(job["state"], "Paused")
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.ws.change(dict(op="run", id=ids[0]))
        self.ws.change(dict(op="task_limits", id=ids[0], expected=task_control.revision(job),
                            limitTokens=400, acceptUnknown=True))
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)
        self.ws.change(dict(op="run", id=ids[0]))
        self.ws.schedule("Local")
        new_marker = self.complete(self.ws.active)
        self.assertIn(self.rows[a]["criteria"], new_marker)
        self.assertIn(self.rows[a]["restrictions"], new_marker)
        self.assertNotIn(old_marker.split("STEP_DONE_")[1][:32], new_marker)
        self.assertEqual(job["codexTokens"], 72)
        self.ws.schedule("Local")
        self.assertEqual(self.ws.active.job["id"], ids[1])

    def test_approval_and_task_limit_need_separate_decisions_even_after_restart(self):
        a = self.goal(steps="[approval] Measure\nDocument")
        ids = self.enqueue(a, budget=500)
        self.ws.schedule("Local")
        self.complete(self.ws.active, tokens=None)
        self.reopen()
        job = self.ws.jobs[0]
        self.assertEqual(job["boardPending"], "Approval")
        self.assertTrue(job["limitComplete"] and job["missingTokens"])
        with self.assertRaisesRegex(ValueError, "Roadmap"):
            self.ws.change(dict(op="task_limits", id=ids[0], expected=task_control.revision(job),
                                limitTokens=250, acceptComplete=True))
        board.confirm_step(self.ws, self.key, self.rows[a], ids[0], 1, "Reviewed")
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)
        job = self.ws.jobs[0]
        self.assertEqual(job["state"], "Paused")
        self.ws.change(dict(op="task_limits", id=ids[0], expected=task_control.revision(job),
                            limitTokens=250, acceptComplete=True))
        self.assertEqual(board.usage(self.ws.jobs), 250)
        self.ws.schedule("Local")
        self.assertEqual(self.ws.active.job["id"], ids[1])

    def test_recovery_point_does_not_restore_spent_role_tokens_or_discard_a_reduced_limit(self):
        a = self.goal()
        ids = self.enqueue(a, budget=1000)
        saved = recovery.save_point(self.ws.file, "Before the first turn")
        job = self.ws.jobs[0]
        self.ws.change(dict(op="task_limits", id=ids[0], expected=task_control.revision(job),
                            limitTokens=250, limitPercent=4))
        self.ws.schedule("Local")
        self.ws.active.job.update(sent=True, codexTokens=177, codexDrops={"window":1})
        self.ws.save()
        self.assertEqual(recovery.recover(self.ws.file, saved), 2)
        self.reopen()
        self.assertFalse(self.ws.settings["enabled"])
        job = self.ws.jobs[0]
        self.assertTrue(job["missingTokens"] and job["missingAllowance"])
        self.assertEqual(job["limitTokens"], 250)
        self.assertEqual(job["limitPercent"], 4)
        self.assertEqual(job["codexDrops"], {"window":1})
        self.assertEqual(board.usage(self.ws.jobs), 177)
        self.assertEqual(job["state"], "Review")
        self.assertFalse(job["auto"] or job["once"])
        self.ws.change(dict(op="enable"))
        self.ws.schedule("Local")
        self.assertFalse(self.ws.runs)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.ws.change(dict(op="run", id=ids[0]))

    def test_missing_worker_usage_stops_siblings_before_a_new_turn(self):
        self.team()
        first, second = self.ws.runs
        self.complete(first, tokens=None)
        self.assertIn("Missing", second.hold)
        self.assertFalse(self.ws.route(self.ws.jobs[-1]).source)

    def test_team_usage_guard_does_not_increase_reduced_limits(self):
        a = self.team(parallel=1)
        self.assertEqual(len(self.ws.runs), 1)
        _, designer, tester, summary = self.ws.jobs
        self.assertIn("team slot", self.ws.route(tester).reason)
        with self.assertRaisesRegex(ValueError, "share"):
            self.ws.change(dict(op="task_limits", id=tester["id"], expected=task_control.revision(tester),
                                limitTokens=200))
        self.ws.change(dict(op="task_limits", id=tester["id"], expected=task_control.revision(tester),
                            limitTokens=75))
        self.complete(self.ws.active, tokens=160)
        self.assertTrue(designer["limitComplete"])
        self.assertEqual(designer["state"], "Paused")
        board.raise_budget(self.ws, self.key, self.rows[a], 800)
        self.assertEqual([j["limitTokens"] for j in self.ws.jobs], [100, 200, 75, 200])
        self.ws.schedule("Local")
        self.assertEqual(self.ws.active.job["id"], tester["id"])
        self.complete(self.ws.active, tokens=None)
        self.assertIn("Missing Codex usage", self.ws.route(self.ws.jobs[-1]).reason)
        self.assertFalse(board.returned(self.rows[a], self.ws.jobs))

    def test_combined_cap_includes_the_lead_and_invalidates_further_starts(self):
        self.team()
        first, second = self.ws.runs
        self.assertFalse(second.hold)
        first.use_tokens(dict(last=dict(totalTokens=389), total=dict(totalTokens=389)))
        self.assertIn("Combined", second.hold)
        self.assertIn("Combined", self.ws.route(self.ws.jobs[-1]).reason)

    def test_deletion_and_promotion_keep_correct_item_links(self):
        self.goal()
        board.forget_chats(self.ws.settings, "Other", ["conversation"])
        self.assertTrue(next(iter(self.rows.values()))["thread"])
        board.forget_chats(self.ws.settings, "Local", ["conversation"])
        self.assertFalse(next(iter(self.rows.values()))["thread"])
        target = deletion.Target.project(self.ws.queue_target("Local", self.key))
        deletion._forget_project(self.ws.settings, target)
        self.assertFalse(self.rows)
        self.ws.catalog["Local"] = {"projects": [], "threads":[]}
        self.ws.change(dict(op="project", folder=self.folders[0], track=True, priority="Normal", fallback="never"))
        self.key = "Local/folder/" + self.folders[0]
        a = self.goal(thread="")
        self.enqueue(a)
        def commit(ws, profile, name, folder, request_id, check, accept, threads):
            check()
            return accept(dict(id="saved", name="Project", roots=[dict(path=folder)]))
        row = self.ws.queue_target("Local", self.key)
        with patch.object(local_sync, "create_named", commit):
            key = local_sync.link_folder(self.ws, row)
        self.assertEqual(key, "Local/project/saved")
        self.assertIn(a, board.board(self.ws.settings, key))
        self.assertTrue(all(j["queueProject"] == key for j in self.ws.jobs))
        self.reopen_check()

    def test_damaged_goal_dependency_cannot_resume_from_disk(self):
        a = self.goal()
        self.enqueue(a)
        raw = json.loads(self.ws.file.read_bytes())
        raw["jobs"][1]["dependsOn"] = []
        with self.assertRaises(recovery.DamagedQueue):
            recovery.read_queue(json.dumps(raw).encode())
        raw = json.loads(self.ws.file.read_bytes())
        raw["jobs"][0]["boardGate"] = "Delegation"
        with self.assertRaises(recovery.DamagedQueue):
            recovery.read_queue(json.dumps(raw).encode())
