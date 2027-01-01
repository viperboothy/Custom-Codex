"""Queue scheduling, isolation, accounting and native controls. No paid or personal accounts."""
from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import project_spend
import queue_policy as policy
import recovery
import task_limits
import task_stats
import test_queue_projects
import workspace as w


def limits(left=80):
    return dict(allowed=left > 0, exhausted=not left, windows=[dict(left=left, minutes=300)])


def token_info(n, total=None):
    return dict(last=dict(totalTokens=n, inputTokens=n, cachedInputTokens=0, outputTokens=0),
                total=dict(totalTokens=total if total is not None else n))


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.file = self.root / 'queue.json'
        for option in (patch.object(w, "FILE", self.file), patch.dict(w.PROFILES, {"test": self.root}, clear=True),
                       patch.dict(os.environ, {"OPENAI_ADMIN_KEY": "", "CUSTOM_CODEX_API_KEY": ""}),
                       patch.object(w, "daemon", return_value=None)):
            option.start()
            self.addCleanup(option.stop)
        self.ws = w.Workspace()
        self.ws.settings["notify"] = False
        self.ws.limits = limits()
        self.ws.checked = time.time()

    def change(self, **options):
        self.ws.change(dict(op="queue_policy", **options))

    def add(self, name, folder=None, priority="Normal", auto=True, paid=False, **options):
        path = self.root / (folder or name)
        path.mkdir(parents=True, exist_ok=True)
        self.ws.change(dict(op="add", folder=str(path), title=name, prompt="Work on " + name, pc=False,
                            auto=auto, **options))
        job = self.ws.jobs[-1]
        job["taskPriority"] = priority
        if paid:
            self.ws._project_key = "fixture"
            self.ws.set_project("test", str(path), "Normal", "api_only")
        return job

    def tick(self):
        with self.ws.lock:
            self.ws.schedule("test")
        return [run.job["title"] for run in self.ws.runs]

    def view(self, job):
        return next(j for j in self.ws.view()["jobs"] if j["id"] == job["id"])

    def finish(self, runner, state="Done"):
        with self.ws.lock:
            task_stats.stop(runner.job, state, "Finished")
            runner.job["state"] = state
            self.ws.end_run(runner)

    def batch(self, *jobs, start=True):
        return dict(op="start_selected" if start else "queue_selected",
                    selection=[policy.selection_token(j, self.ws.settings) for j in jobs])

    def test_selected_manual_queue_is_durable_and_start_respects_priority_and_slots(self):
        low = self.add("Manual", priority="Low", auto=False)
        high = self.add("Paused", priority="High")
        high.update(state="Paused")
        other = self.add("Unselected", auto=False)
        self.ws.change(dict(op="drain"))
        self.ws.change(self.batch(low, high, start=False))
        self.assertFalse(self.ws.settings["enabled"])
        self.assertNotEqual(other["state"], "Staged")
        with self.assertRaisesRegex(ValueError, "Enable the queue"):
            self.ws.change(self.batch(low, high))
        self.ws = w.Workspace()
        self.ws.limits = limits()
        self.ws.checked = time.time()
        low, high, other = self.ws.jobs
        self.assertEqual([j["auto"] for j in self.ws.jobs], [False, True, False])
        self.ws.change(dict(op="enable"))
        self.assertEqual(self.tick(), [])
        self.assertFalse(self.ws.view()["upNext"])
        for job in low, high:
            self.assertEqual(job["state"], "Staged")
            self.assertIn("manual start", self.view(job)["waitReason"])
            self.assertFalse(job["once"])
        self.ws.change(self.batch(low, high))
        self.assertTrue(all(j["once"] and j["state"] == "Queued" for j in (low, high)))
        self.assertEqual(self.tick(), ["Paused"])
        self.finish(self.ws.active)
        self.assertEqual(self.tick(), ["Manual"])
        self.finish(self.ws.active)
        self.assertEqual(self.tick(), [])
        self.assertEqual([j["runs"] for j in self.ws.jobs], [1, 1, 0])

    def test_multi_start_reuses_dependencies_folder_exclusion_and_daily_limits(self):
        self.change(maxRunning=4, dailyTokens=20)
        parent = self.add("First", folder="shared", auto=False)
        follow = self.add("After", priority="High", auto=False)
        follow["dependsOn"] = [parent["id"]]
        sibling = self.add("Same folder", folder="shared", auto=False)
        independent = self.add("Other folder", auto=False)
        self.ws.change(self.batch(*self.ws.jobs))
        policy.ledger(self.ws.settings)["codexTokens"] = 21
        self.assertEqual(self.tick(), [])
        policy.ledger(self.ws.settings)["codexTokens"] = 0
        self.assertEqual(self.tick(), ["First", "Other folder"])
        self.assertIn("Waiting for First", self.view(follow)["waitReason"])
        self.assertIn("Folder in use", self.view(sibling)["waitReason"])
        self.finish(next(r for r in self.ws.runs if r.job is parent))
        self.assertEqual(set(self.tick()), {"Same folder", "Other folder", "After"})
        self.assertFalse(any(j["auto"] for j in self.ws.jobs))

    def test_selection_rejects_ineligible_and_stale_tasks_without_partial_changes(self):
        first, last = self.add("First", auto=False), self.add("Last", auto=False)
        clean = deepcopy(last)
        for update in (dict(state="Running"), dict(state="Done"), dict(state="Review"),
                       dict(ownerHold=True, state="Paused"), dict(boardClosed=True), dict(boardPending="Review"),
                       dict(manualTurn="abc"), dict(waitForRelease=True), dict(webFailed=True),
                       dict(limitComplete=True), dict(limitTokens=8, codexTokens=8),
                       dict(nextSettings={"auto": True}), dict(profile="other"), dict(once=True), dict(auto=True)):
            last.update(update)
            before = deepcopy((self.ws.jobs, self.ws.events))
            for start in (False, True):
                with self.subTest(change=update, start=start), self.assertRaises(ValueError):
                    self.ws.change(self.batch(first, last, start=start))
                self.assertEqual(before, (self.ws.jobs, self.ws.events))
            last.clear()
            last.update(clean)
        saved = self.batch(first, last)
        self.ws.set_project("test", last["folder"], "Normal", "api_only")
        for invalid in [saved, self.batch(), self.batch(first, first), self.batch(first, dict(last, id="gone"))]:
            with self.assertRaises(ValueError):
                self.ws.change(invalid)
        before = self.batch(first, last)
        last["editVersion"] = 1
        with self.assertRaises(ValueError):
            self.ws.change(before)
        self.assertFalse(first["once"] or last["once"])

    def test_selected_requests_use_one_commit_and_rollback_jobs_and_activity(self):
        first, last = self.add("First", auto=False), self.add("Last", auto=False)
        before = deepcopy((self.ws.jobs, self.ws.events, self.file.read_bytes()))
        with patch.object(self.ws, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.ws.change(self.batch(first, last))
        self.assertEqual((self.ws.jobs, self.ws.events, self.file.read_bytes()), before)
        self.assertIs(self.ws.jobs[0], first)
        with patch.object(self.ws, "save", wraps=self.ws.save) as save:
            self.ws.change(self.batch(first, last, start=False))
            save.assert_called_once()
        self.assertEqual([e["job"] for e in self.ws.events[-2:]], [first["id"], last["id"]])
        self.ws.change(dict(op="run", id=first["id"]))
        self.assertEqual(self.tick(), ["First"])
        self.assertEqual(last["state"], "Staged")
        self.ws.change(dict(op="pause", id=last["id"]))
        self.assertEqual(last["state"], "Paused")

    def test_selected_requests_cannot_save_beyond_queue_recovery_limit(self):
        jobs = [self.add(str(n), auto=False) for n in range(4)]
        self.ws.change(self.batch(*jobs, start=False))
        raw = self.file.read_bytes()
        with patch.object(recovery, "MAX_BYTES", len(raw) + 1):
            with self.assertRaisesRegex((ValueError, OSError), "queue"):
                self.ws.change(self.batch(*jobs))
            self.assertEqual(self.file.read_bytes(), raw)
            self.assertTrue(all(j["state"] == "Staged" for j in self.ws.jobs))
            recovery.read_queue(self.file.read_bytes())

    def test_recovered_manual_selection_requires_individual_review(self):
        jobs = [self.add(name, auto=False) for name in ("Inspect", "Verify")]
        self.ws.change(self.batch(*jobs, start=False))
        point = recovery.save_point(self.file, "Queued for later")
        self.ws.change(self.batch(*jobs))
        recovery.recover(self.file, point)
        self.ws = w.Workspace()
        self.ws.change(dict(op="enable"))
        with self.assertRaises(ValueError):
            self.ws.change(self.batch(*self.ws.jobs))
        self.assertEqual(self.tick(), [])
        self.assertTrue(all(j["state"] == "Review" and not j["once"] for j in self.ws.jobs))

    def test_large_selected_queue_coalesces_readiness_writes_and_preserves_activity(self):
        jobs = [self.add(str(n), auto=False) for n in range(24)]
        self.ws.change(self.batch(*jobs))
        with patch.object(self.ws, "save", wraps=self.ws.save) as save:
            self.assertEqual(self.tick(), ["0"])
            self.assertLessEqual(save.call_count, 3)
        state = recovery.read_queue(self.file.read_bytes())
        self.assertEqual(len([e for e in state["events"] if e["kind"] == "Ready"]), len(jobs))
        self.assertEqual(state["jobs"][0]["state"], "Running")
        self.assertTrue(all(j["state"] == "Ready" and j["once"] for j in state["jobs"][1:]))

    def test_unwritable_start_never_leaves_a_phantom_running_task(self):
        first = self.add("First", auto=False)
        self.ws.change(self.batch(first))
        saved = self.file.read_bytes()
        with patch.object(recovery, "MAX_BYTES", len(saved)):
            with self.assertRaisesRegex(OSError, "queue"):
                self.tick()
        self.assertEqual(self.file.read_bytes(), saved)
        self.assertFalse(self.ws.runs)
        self.assertEqual(first["runs"], 0)
        self.assertTrue(first["once"])
        self.assertNotEqual(first["state"], "Running")
        self.assertFalse(any(e["kind"] == "Starting" for e in self.ws.events))
        self.assertEqual(self.tick(), ["First"])

    def test_upgrade_defaults_and_validation_are_atomic(self):
        old = json.loads(self.file.read_bytes())
        for key in policy.DEFAULTS:
            old["settings"].pop(key)
        self.file.write_text(json.dumps(old))
        self.ws = w.Workspace()
        self.assertEqual(policy.DEFAULTS, policy.options(self.ws.settings))
        before = self.file.read_bytes()
        for kwargs in [dict(maxRunning=k) for k in (0, -1, 9, 1.1, True, "1")] + [
                dict(quiet=True, quietEnd=0, quietStart=0), dict(quiet=1), dict(quietEnd=1440),
                dict(dailyTokens=-1), dict(dailyPercent=101), dict(dailyUSD=float("nan")),
                dict(dailyUSD=4.111), dict(dailyTokens=True), dict(expected={})]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.change(**kwargs)
            self.assertEqual(self.file.read_bytes(), before)
        with patch.object(self.ws, "save", side_effect=OSError("offline")), self.assertRaises(OSError):
            self.change(maxRunning=3)
        self.assertEqual(self.ws.settings["maxRunning"], 1)
        self.change(maxRunning=3, dailyTokens=9, dailyUSD=3.50, dailyPercent=2, quiet=True)
        again = w.Workspace()
        self.assertEqual(policy.options(again.settings), policy.options(self.ws.settings))

    def test_single_slot_priority_rechecks_and_fifo(self):
        self.add("first", priority="Low")
        self.assertEqual(self.tick(), ["first"])
        self.add("normal")
        high = self.add("high", priority="High", folder="first")
        self.add("other", priority="High")
        self.assertEqual(self.tick(), ["first"])
        self.assertEqual(self.ws.view()["upNext"], high["id"])
        self.assertIn("Folder in use", self.view(high)["waitReason"])
        self.finish(self.ws.active)
        self.assertEqual(self.tick(), ["high"])
        self.finish(self.ws.active)
        self.assertEqual(self.tick(), ["other"])
        self.finish(self.ws.active)
        self.assertEqual(self.tick(), ["normal"])

    def test_enable_auto_while_full_obeys_manual_order(self):
        self.add("one")
        self.tick()
        other = self.add("two", auto=False)
        self.add("three")
        self.ws.change(dict(op="auto", id=other["id"]))
        self.assertEqual(self.ws.view()["upNext"], other["id"])
        self.assertIn("slot", self.view(other)["waitReason"])
        self.ws.change(dict(op="down", id=other["id"]))
        self.finish(self.ws.active)
        self.assertEqual(self.tick(), ["three"])
        self.finish(self.ws.active)
        self.assertEqual(self.tick(), ["two"])

    def test_blocked_high_priority_does_not_consume_slots_or_run_once(self):
        self.change(maxRunning=2)
        manual = self.add("manual", auto=False, priority="High")
        parent = self.add("parent", priority="High")
        child = self.add("sub", folder="parent/sub", auto=False, priority="High")
        self.ws.change(dict(op="run", id=child["id"]))
        self.add("waiting", priority="High")["dependsOn"] = [parent["id"]]
        self.add("sibling", folder="parent2", priority="Low")
        self.assertEqual(self.tick(), ["parent", "sibling"])
        self.assertTrue(child["once"])
        self.assertTrue(self.view(manual)["needsMe"])
        self.assertIn("Folder", self.view(child)["waitReason"])
        self.finish(self.ws.active)
        self.assertEqual(self.tick(), ["sibling", "sub"])
        self.assertFalse(child["once"])
        self.assertEqual(manual["runs"], 0)

    def test_slot_reduction_and_pause_after_current_do_not_cancel(self):
        self.change(maxRunning=3)
        for name in "abcde":
            self.add(name)
        self.assertEqual(self.tick(), list("abc"))
        self.change(maxRunning=1)
        self.assertEqual(self.tick(), list("abc"))
        self.assertFalse(any(r.cancelled for r in self.ws.runs))
        self.finish(self.ws.active)
        self.assertEqual(self.tick(), list("bc"))
        self.ws.change(dict(op="drain"))
        self.assertFalse(self.ws.settings["enabled"])
        self.ws.settings["reserve"] = 30
        self.ws.limits = limits(18)
        self.tick()
        for r in self.ws.runs:
            self.assertIn("reserve", r.hold)
            self.assertFalse(r.cancelled)
            self.finish(r)
        self.assertEqual(self.tick(), [])
        self.assertFalse(w.Workspace().settings["enabled"])
        self.ws.limits = limits(55)
        self.ws.change(dict(op="enable"))
        self.assertEqual(self.tick(), ["d"])

    def test_desktop_checklist_threads_and_percent_task_conflicts(self):
        self.change(maxRunning=8)
        first = self.add("one", limitPercent=4)
        self.assertEqual(self.tick(), ["one"])
        second = self.add("two")
        self.assertIn("percentage", self.view(second)["waitReason"])
        first.pop("limitPercent")
        first.update(pc=True)
        second.update(pc=True)
        self.ws.access["input"] = True
        self.assertIn("Desktop", self.view(second)["waitReason"])
        second["pc"] = False
        first["thread"] = second["thread"] = "same"
        self.assertIn("Chat", self.view(second)["waitReason"])
        first["thread"] = "different"
        first["continuous"] = second["continuous"] = "plan"
        self.assertIn("Checklist", self.view(second)["waitReason"])
        second.pop("continuous")
        self.assertEqual(self.tick(), ["one", "two"])
        self.assertTrue(policy.overlaps(first["folder"], first["folder"] + os.sep + "child"))
        self.assertFalse(policy.overlaps(first["folder"], first["folder"] + "2"))

    def test_owner_lock_is_distinct_from_manual_run_and_survives_restart(self):
        job = self.add("physical", auto=False)
        ident = job["id"]
        self.ws.change(dict(op="pause", id=ident))
        self.ws.change(dict(op="owner_hold", id=ident, value=True))
        self.ws = w.Workspace()
        self.ws.limits = limits()
        self.ws.change(dict(op="enable"))
        self.assertEqual(self.tick(), [])
        self.assertTrue(self.ws.view()["jobs"][0]["needsMe"])
        for op in ("auto", "run", "fix", "configure", "duplicate"):
            with self.subTest(op=op), self.assertRaisesRegex(ValueError, "manual review"):
                self.ws.change(dict(op=op, id=ident))
        self.ws.change(dict(op="owner_hold", id=ident, value=False))
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.ws.jobs[0]["state"], "Paused")
        self.ws.change(dict(op="run", id=ident))
        self.assertEqual(self.tick(), ["physical"])

    def test_restore_keeps_current_limits_totals_and_manual_protection(self):
        job = self.add("held")
        point = recovery.snapshot(self.ws, "Before locks")
        self.ws.change(dict(op="pause", id=job["id"]))
        self.ws.change(dict(op="owner_hold", id=job["id"], value=True))
        self.change(maxRunning=2, dailyUSD=2.00, dailyTokens=30, quiet=True)
        policy.ledger(self.ws.settings).update(spentMicros=2_000_000, codexTokens=30)
        self.ws.save()
        second = recovery.snapshot(self.ws, "After locks")
        for copy in (point, second):
            with self.subTest(copy=copy):
                self.assertEqual(recovery.recover(self.file,copy),1)
                data = recovery.read_queue(self.file.read_bytes())
                restored = data["jobs"][0]
                self.assertEqual(restored["state"],"Paused")
                self.assertTrue(restored["ownerHold"])
                self.assertFalse(restored["once"] or restored["auto"])
                for source in ("api","codex"):
                    self.assertIn("Daily",policy.daily_hold(data["settings"],source))
                self.assertTrue(data["settings"]["quiet"])
                self.assertEqual(data["settings"]["maxRunning"],2)
                self.assertFalse(data["settings"]["enabled"])

    def test_concurrent_backup_rotation_has_no_incomplete_archives(self):
        from concurrent.futures import ThreadPoolExecutor
        for name in "abc":
            self.add(name)
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(recovery.snapshot,self.ws,f"Before run {n}") for n in range(10)]
            for future in futures:
                future.result()
        copies = list(recovery.points(self.file))
        self.assertEqual(len(copies),3)
        for path,meta in copies:
            self.assertEqual(meta["tasks"],3)
            self.assertEqual(len(recovery.load_point(self.file,path)[1]["jobs"]),3)

    def test_late_approval_and_streams_isolated_from_other_workers(self):
        self.change(maxRunning=2)
        a, b = self.add("a"), self.add("b")
        self.tick()
        first, second = self.ws.runs
        answers = {}
        def ask(run):
            try:
                answers[run.job["id"]] = run.approve("Allow?", run.job["title"])
            except ValueError:
                answers[run.job["id"]] = False
        threads = []
        try:
            for item in self.ws.runs:
                t = threading.Thread(target=ask, args=(item,), daemon=True)
                t.start()
                threads.append(t)
            deadline = time.monotonic() + 5
            while len(self.ws.approvals) != 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            requests = self.ws.view()["approvals"]
            self.assertEqual({r["jobId"] for r in requests}, {a["id"],b["id"]})
            json.loads(self.ws.snapshot())
            self.ws.change(dict(op="pause", id=a["id"]))
            self.assertTrue(first.cancelled)
            self.assertFalse(second.cancelled)
            remaining, = self.ws.view()["approvals"]
            self.assertEqual(remaining["jobId"], b["id"])
            self.ws.change(dict(op="answer", id=remaining["id"], allow=True))
        finally:
            for t in threads:
                t.join(3)
            for run in self.ws.runs:
                run.revoke_controls()
        self.assertEqual(answers, {a["id"]: False, b["id"]: True})
        self.assertFalse(self.ws.approvals)

    def test_each_active_thread_has_its_own_output(self):
        self.change(maxRunning=2)
        a, b = self.add("a"), self.add("b")
        self.tick()
        for run, thread in zip(self.ws.runs, ("alpha", "beta")):
            run.job["thread"] = thread
            run.turn, run.live = "turn-" + thread, "reply-" + thread
            run.chat_rows = [("You", "hello-" + thread)]
        state = self.ws.view()
        self.assertEqual(state["streams"], {a["id"]: "reply-alpha", b["id"]: "reply-beta"})
        self.assertEqual([t["id"] for t in state["catalog"]["test"]["threads"]], ["alpha", "beta"])
        self.ws.chat.reset(b["folder"], "beta", "second")
        self.assertEqual(self.ws.chat.view()["live"], "reply-beta")
        self.ws.chat.finish_queue(self.ws.runs[1])
        self.finish(self.ws.runs[1])
        self.assertEqual(self.ws.chat.messages[-1][-1], "reply-beta")
        self.assertNotIn("alpha", str(self.ws.chat.view()))
        self.assertEqual(self.ws.live, "reply-alpha")

    def test_quiet_hours_local_cross_midnight_and_same_day(self):
        def at(h, m):
            return datetime(2026, 11, 23, h, m).timestamp()
        for start, end, times in ((22,7,[(21,59,False),(22,0,True),(0,0,True),(6,59,True),(7,0,False)]),
                                  (8,16,[(7,59,False),(8,0,True),(15,59,True),(16,0,False),(23,5,False)])):
            options = policy.options({}, dict(quiet=True, quietStart=start*60, quietEnd=end*60))
            for h,m,held in times:
                with self.subTest(start=start,h=h,m=m):
                    self.assertEqual(bool(policy.quiet(options,at(h,m))), held)
        self.change(quiet=True)
        job = self.add("overnight", auto=False)
        self.ws.change(dict(op="run", id=job["id"]))
        with patch.object(time,"time",return_value=at(1,10)):
            self.ws.next_poll = time.time() + 180
            self.assertEqual(self.tick(), [])
            self.assertLessEqual(self.ws.next_poll, time.time() + 60)
            self.assertTrue(job["once"])
            self.assertIn("07:00", self.view(job)["waitReason"])
        with patch.object(time,"time",return_value=at(7,0)):
            self.assertEqual(self.tick(), ["overnight"])
        with patch.object(time,"time",return_value=at(22,0)):
            self.tick()
            self.assertFalse(self.ws.active.cancelled or self.ws.active.hold)

    def test_shared_tokens_do_not_double_count_or_fall_through_to_paid(self):
        self.change(maxRunning=3, dailyTokens=100)
        a, b = self.add("A"), self.add("B")
        self.add("paid", paid=True)
        self.tick()
        r1, r2, paid = self.ws.runs
        r1.use_tokens(token_info(40, 1040))
        r1.use_tokens(token_info(40, 1040))
        r2.use_tokens(token_info(30, 30))
        self.assertEqual(policy.usage(self.ws.settings)["codexTokens"], 70)
        self.assertFalse(r1.hold or r2.hold)
        r1.use_tokens(token_info(12, 1070))
        self.assertEqual(policy.usage(self.ws.settings)["codexTokens"], 100)
        self.assertIn("Daily Codex",r1.hold)
        self.assertIn("Daily Codex",r2.hold)
        self.assertFalse(paid.hold)
        self.ws.set_project("test",a["folder"],"Normal","reserve")
        self.assertEqual(self.ws.route(a).source, "")
        self.assertEqual(self.ws.route(b).source, "")
        self.assertEqual(self.ws.route(paid.job).source, "api")
        self.assertIn("Daily Codex", policy.daily_hold(json.loads(self.file.read_bytes())["settings"],"codex"))
        self.assertFalse(policy.daily_hold(self.ws.settings,"codex", now=time.time()+90000))

    def test_percentage_shared_meter_counts_each_account_drop_once(self):
        self.change(maxRunning=2,dailyPercent=4)
        for letter in "ab":
            self.add(letter)
        self.tick()
        for run in self.ws.runs:
            policy.begin(run)
            run.submitting = True
        a,b = self.ws.runs
        for value in (79, 78, 79, 77):
            a.sample_allowance(limits(value))
            b.sample_allowance(limits(value))
        self.assertEqual(task_limits.points(policy.usage(self.ws.settings)), 3)
        self.assertFalse(a.hold or b.hold)
        b.sample_allowance(limits(76))
        self.assertTrue(a.hold and b.hold)
        self.assertEqual(task_limits.points(policy.usage(self.ws.settings)), 4)
        self.assertFalse(a.task_stop or b.task_stop)

    def test_shared_api_cap_prices_repeated_events_and_serializes_paid_turns(self):
        self.change(maxRunning=3, dailyUSD=.03)
        a, b = self.add("paid1", paid=True), self.add("paid2", paid=True)
        self.add("included")
        self.assertEqual(self.tick(), ["paid1", "included"])
        self.assertIn("shared API", self.view(b)["waitReason"])
        paid, free = self.ws.runs
        policy.begin(paid)
        paid.starting_payment()
        paid.meter.update(token_info(20000))
        self.add("another")
        paid.meter.update(token_info(20000))
        self.assertEqual(policy.usage(self.ws.settings)["spentMicros"], 15000)
        paid.meter.update(token_info(20000,40000))
        self.assertIn("Daily API",paid.hold)
        self.assertFalse(free.hold)
        paid.meter.finish(True)
        policy.finish(paid)
        self.finish(paid)
        self.assertEqual(self.tick(), ["included", "another"])
        self.assertEqual(project_spend.summary(self.ws.settings,a)["today"],.03)
        self.assertEqual(project_spend.summary(self.ws.settings,a)["incomplete"],0)
        self.assertIn("Daily API",self.ws.route(b).reason)
        self.assertEqual(w.Workspace().settings["queueUsage"], self.ws.settings["queueUsage"])

    def test_interrupted_paid_request_cannot_clear_shared_budget_hold(self):
        self.change(dailyUSD=.20)
        self.add("one", paid=True)
        self.assertEqual(self.tick(), ["one"])
        paid = self.ws.runs[0]
        policy.begin(paid)
        paid.starting_payment()
        paid.meter.update(token_info(20000))
        paid.meter.finish(False)
        policy.finish(paid)
        self.finish(paid, "Review")
        self.add("two", paid=True)
        self.add("included")
        self.assertEqual(self.tick(), ["included"])
        self.assertIn("incomplete", policy.daily_hold(self.ws.settings, "api"))
        self.assertEqual(policy.usage(self.ws.settings)["spentMicros"], 15000)

    def test_worker_launch_failure_does_not_take_a_slot_or_start_twice(self):
        a = self.add("first")
        self.add("second")
        with patch.object(w, "daemon", side_effect=[RuntimeError("no thread"), None]):
            self.assertEqual(self.tick(), ["second"])
        self.assertEqual((a["state"], a["runs"]), ("Review", 0))
        self.assertTrue(any(e["job"] == a["id"] and "worker" in e["text"] for e in self.ws.events))

    def test_daily_blocks_unpriced_and_does_not_count_direct_chat(self):
        self.change(dailyUSD=.02)
        a = self.add("work",paid=True)
        self.ws.settings["apiModel"] = "unpriced-model"
        self.assertIn("prices", self.ws.route(a).reason)
        self.assertEqual(self.tick(), [])
        direct = dict(a, direct=True, payment="api_only")
        meter = project_spend.Meter(self.ws,direct,"gpt-5.4-mini")
        meter.begin()
        meter.update(token_info(40000))
        meter.finish(True)
        self.assertEqual(policy.usage(self.ws.settings), {})
        self.assertEqual(project_spend.summary(self.ws.settings,direct)["today"],.03)

    def test_unknown_readings_and_unclean_restart_hold_only_affected_source(self):
        self.change(dailyTokens=40,dailyUSD=.20)
        self.add("one")
        self.tick()
        policy.begin(self.ws.active)
        self.ws.save()
        second = w.Workspace()
        self.assertIn("incomplete",policy.daily_hold(second.settings, "codex"))
        self.assertFalse(policy.daily_hold(second.settings, "api"))
        self.assertEqual(second.jobs[0]["state"], "Review")
        policy.ledger(second.settings).update(open={"paid": "api"})
        policy.recover(second.settings)
        self.assertIn("incomplete",policy.daily_hold(second.settings, "api"))
        self.assertFalse(policy.daily_hold(second.settings, "api", now=time.time()+90000))
        changed = json.loads(self.file.read_bytes())
        changed["settings"]["queueUsage"] = {policy.day(): dict(spentMicros=-5)}
        with self.assertRaises(recovery.DamagedQueue):
            recovery.read_queue(json.dumps(changed).encode())

    def test_stop_shutdown_and_account_change_cancel_every_task(self):
        self.change(maxRunning=4)
        for letter in "abcd":
            self.add(letter)
        self.tick()
        self.assertEqual(len(self.ws.runs),4)
        for op in ("stop","lost","shutdown"):
            for run in self.ws.runs:
                run.cancelled=False
            if op == "stop":
                self.ws.change(dict(op="stop"))
            elif op == "lost":
                self.ws.lose_account("test")
            else:
                self.ws.shutdown()
            self.assertTrue(all(r.cancelled for r in self.ws.runs))

    def test_revoking_one_folder_and_pausing_second_target_correct_worker(self):
        self.change(maxRunning=4)
        a, b, c = self.add("a"), self.add("b",paid=True), self.add("c",paid=True)
        self.tick()
        one,two,three = self.ws.runs
        self.ws.change(dict(op="pause_after", id=b["id"]))
        self.assertTrue(two.job["pauseAfter"])
        self.ws.set_project("test", c["folder"], "Normal", "never")
        self.assertTrue(three.cancelled)
        self.assertFalse(two.cancelled or one.cancelled)
        self.ws.change(dict(op="pause", id=b["id"]))
        self.assertTrue(two.cancelled)
        self.assertFalse(one.cancelled)
        self.assertEqual(one.job, a)


class QueueControls(test_queue_projects.DesktopCase):
    def test_long_temp_directory_still_opens_a_single_desktop_instance(self):
        import application
        with patch.object(application, "STATE", self.child), patch.object(application, "QDir") as dirs:
            dirs.tempPath.return_value = "/work/" + "nested/" * 18
            first, other = application.Instance(), application.Instance()
            try:
                self.assertTrue(first.acquire(False))
                self.assertFalse(other.acquire(False))
                self.assertEqual(first.name, other.name)
                if os.name != "nt":
                    self.assertTrue(first.name.startswith("/tmp/"))
            finally:
                other.close()
                first.close()
            self.assertFalse((self.child / "instance.lock").exists())

    def test_new_task_is_a_dialog_draft_reopens_and_cancel_does_not_enqueue(self):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QKeyEvent
        self.home.go(1)
        self.assertFalse(self.form.isVisible())
        self.q.enabled.click()
        self.case.pump()
        self.assertTrue(self.q.editor.isVisible())
        self.form.ensure_folder(self.case.folder)
        self.form.prompt.setPlainText("In progress draft")
        self.form.title.setText("Example task")
        self.form.auto.setChecked(False)
        self.form.cancel.click()
        self.case.pump()
        self.assertFalse(self.ws.jobs or self.form.isVisible())
        self.q.enabled.click()
        self.case.pump()
        self.assertEqual(self.form.prompt.toPlainText(), "In progress draft")
        self.assertEqual(self.form.folder_path, self.case.folder)
        from PySide6.QtCore import QEvent, QCoreApplication
        QCoreApplication.sendEvent(self.form.prompt, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                                                              Qt.KeyboardModifier.ControlModifier))
        self.case.pump()
        self.assertFalse(self.q.editor.isVisible())
        self.assertEqual(len(self.ws.jobs), 1)
        self.assertFalse(self.ws.jobs[0]["auto"])
        self.assertFalse(self.form.prompt.toPlainText())
        self.q.filter_by["needs"].click()
        self.assertEqual(self.q.selected["id"], self.ws.jobs[0]["id"])

    def test_chat_opens_prefilled_task_then_existing_queue_entry(self):
        self.home.go(3)
        self.refresh()
        item = next(t for t in self.page.rows if t["id"] == "thread")
        self.page.queue_chat(item)
        self.case.pump()
        self.assertTrue(self.q.editor.isVisible())
        self.assertEqual(self.form.thread.currentData(), item["id"])
        self.assertEqual(self.form.folder_path, item["cwd"])
        self.form.send.click()
        self.case.pump()
        self.assertFalse(self.q.editor.isVisible())
        self.home.go(3)
        self.page.queue_chat(item)
        self.assertEqual(self.home.pages.currentIndex(), 1)
        self.assertEqual(self.q.selected["thread"], "thread")
        self.assertFalse(self.q.editor.isVisible())
        self.assertEqual(len(self.ws.jobs), 1)

    def test_schedule_updates_live_and_invalid_times_do_not_save(self):
        from PySide6.QtCore import QTime
        from queue_settings import Schedule
        self.home.go(1)
        self.q.parallel.select(3)
        self.assertEqual(self.ws.settings["maxRunning"], 3)
        view = Schedule(self.home)
        view.show()
        self.addCleanup(view.reject)
        view.quiet.setChecked(True)
        view.start.setTime(QTime(22,30))
        view.end.setTime(QTime(22,30))
        view.cost.setValue(7.50)
        view.tokens.setValue(3000)
        view.percent.setValue(7)
        view.save_btn.click()
        self.case.pump()
        self.assertTrue(view.error.isVisible())
        self.assertFalse(self.ws.settings["quiet"])
        view.end.setTime(QTime(8,15))
        view.save_btn.click()
        self.case.pump()
        self.assertFalse(view.isVisible())
        self.assertEqual(policy.options(self.ws.settings),dict(maxRunning=3,quiet=True,quietStart=1350,
                         quietEnd=495,dailyTokens=3000,dailyPercent=7,dailyUSD=7.5))

    def test_settings_and_account_are_distinct(self):
        from PySide6.QtWidgets import QMenu, QPushButton
        from settings_ui import Preferences
        from ui_parts import Combo
        before = deepcopy(self.ws.settings)
        box = Preferences(self.home)
        self.addCleanup(box.reject)
        self.assertEqual([c.accessibleName() for c in box.findChildren(Combo)], ["Theme"])
        self.assertFalse([b.text() for b in box.findChildren(QPushButton)
                          if "programs" in b.text().lower() or "updates" in b.text().lower()])
        self.home.account_menu()
        self.case.pump()
        menu = next(m for m in self.home.findChildren(QMenu) if m.isVisible())
        actions = [a.text() for a in menu.actions() if not a.isSeparator()]
        menu.hide()
        self.assertEqual(len(actions), len(set(actions)))
        self.assertFalse(any("Appearance" in item for item in actions))
        self.assertEqual(sum("Profile  ·" in item for item in actions), 1)
        self.assertEqual(self.ws.settings, before)

    def test_priority_cell_reorders_tasks_and_returns_to_folder_default(self):
        from PySide6.QtWidgets import QMenu
        self.home.go(1)
        for key in ("A", "B"):
            self.home.change("add", folder=str(self.child), title=key, prompt="Check " + key, pc=False, auto=True)
        a, b = self.ws.jobs
        self.refresh()
        def priority(value):
            self.q.select_job(b["id"])
            table = self.q.table
            table.hit(table.records.index(table.currentIndex().row(), 3))
            self.case.pump()
            menu = next(m for m in self.q.findChildren(QMenu) if m.isVisible())
            self.assertEqual([item.data() for item in menu.actions()], ["", "High", "Normal", "Low"])
            next(item for item in menu.actions() if item.data() == value).trigger()
            menu.hide()
            self.refresh()
            return [j["id"] for j in self.q.table.records.rows]
        self.assertEqual(priority("High"), [b["id"], a["id"]])
        self.assertEqual(self.q.selected["folderPriority"], "Normal")
        self.assertEqual(priority(""), [a["id"], b["id"]])

    def test_all_views_and_streams_hold_their_selection(self):
        self.home.go(1)
        self.home.change("enable")
        self.q.parallel.select(2)
        for folder,key in ((self.case.folder,"A"),(str(self.child),"B"), (str(self.root),"C")):
            self.home.change("add",folder=folder,title=key,prompt="Check "+key,pc=False,auto=True)
        a,b,c = self.ws.jobs
        with self.ws.lock:
            self.ws.schedule(self.profile)
        self.assertEqual(len(self.ws.runs), 2)
        self.ws.runs[0].live, self.ws.runs[1].live = "output A", "output B"
        self.refresh()
        self.q.select_job(a["id"])
        self.q.jump.click()
        self.assertEqual(self.q.selected["id"],b["id"])
        self.assertIn("output B",self.q.output.toPlainText())
        self.assertNotIn("output A",self.q.output.toPlainText())
        self.home.go(2)
        self.home.activity.which.select(b["id"])
        self.assertNotIn("output A",self.home.activity.output.toPlainText())
        self.assertIn("output B",self.home.activity.output.toPlainText())
        self.home.go(1)
        self.q.drain.click()
        self.assertFalse(self.ws.settings["enabled"])
        self.assertFalse(any(run.cancelled for run in self.ws.runs))
        self.assertEqual(self.home.stop.text(), "Stop all")
        self.home.change("pause",id=c["id"])
        self.q.filter_by["needs"].click()
        self.assertEqual(self.q.selected["id"],c["id"])
        self.home.change("owner_hold", id=c["id"], value=True)
        self.assertFalse(self.q.run.isEnabled() or self.q.auto.isEnabled())
        self.q.filter_by["work"].click()
        self.assertEqual(len(self.q.table.records.rows), 2)
        self.q.filter_by["all"].click()
        self.assertEqual(len(self.q.table.records.rows), 3)
