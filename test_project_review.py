"""Project-level evidence must not silently turn repository text into work."""
import os
from pathlib import Path
import tempfile
import unittest

import project_review as review
import task_stats


class CompletionEvidence(unittest.TestCase):
    def test_queue_evidence_requires_a_completed_task_instead_of_a_finished_turn(self):
        from inventory import summarize
        reply = dict(title="Draft", state="Done", id="first", runs=1)
        checked = dict(title="Review", state="Done", plan=[dict(step="Read draft", status="completed")])
        row = dict(jobs=[reply,checked], threads=[])
        summarize(row, [])
        self.assertEqual(row["progress"], (1,2,"Queue tasks"))
        self.assertEqual(row["remaining"], ["Draft"])
        task_stats.confirm_turn(reply, True)
        summarize(row, [])
        self.assertEqual(row["progress"], (2,2,"Queue tasks"))
        checked.update(testCommand="verify", testFailed=True)
        summarize(row, [])
        self.assertEqual(row["progress"], (1,2,"Queue tasks"))
        self.assertEqual(row["remaining"], ["Review"])

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder=Path(tmp.name).resolve()
        self.file=self.folder/"ROADMAP_2_PROGRESS.md"

    def read(self,text):
        self.file.write_text(text,encoding="utf8")
        return review.inspect_folder(str(self.folder))

    def test_confirmed_turn_is_specific_to_one_task_and_run(self):
        job = dict(id="a", runs=2, state="Done", prompt="Request")
        task_stats.confirm_turn(job, True)
        self.assertEqual(task_stats.task_status(job), ("Completed", "Marked complete by you"))
        for change in (dict(id="b"), dict(runs=3), dict(ownerCompletion=True)):
            self.assertEqual(task_stats.task_status(dict(job, **change))[0], "Turn finished")
        self.assertEqual(task_stats.task_status(dict(job, state="Running"))[0], "Running")
        self.assertEqual(task_stats.task_status(dict(job, testCommand="pytest"))[0], review.TESTING)
        self.assertEqual(task_stats.task_status(dict(job, plan=[dict(status="pending")]))[0], review.PARTIAL)
        task_stats.confirm_turn(job, False)
        self.assertNotIn("ownerCompletion", job)
        self.assertEqual(task_stats.task_status(job)[0], "Turn finished")

    def test_completion_cannot_replace_missing_evidence_or_approve_work(self):
        for change in (dict(state="Review"),dict(state="Staged"),dict(state="Failed"),dict(runs=0),
                       dict(testCommand="pytest"),dict(testResult="Failed"),dict(webCheck="auto"),
                       dict(plan=[dict(status="pending")]),dict(approved=[dict(status="completed")]),
                       dict(boardTask="x"),dict(ownerHold=True),dict(reviewTeam="hold")):
            with self.subTest(change=change):
                job = dict(dict(id="a", runs=1, state="Done"), **change)
                with self.assertRaises(ValueError):
                    task_stats.confirm_turn(job, True)
                self.assertNotIn("ownerCompletion", job)
        for value in (0, 1, "", "true", None, False):
            with self.assertRaises(ValueError):
                task_stats.confirm_turn(dict(id="a", runs=1, state="Done"), value)

    def test_status_is_distinct_from_finished_model_turn(self):
        rec=self.read("Release remains blocked.\n- [x] Implement view\n- [ ] Physical trial\n- [ ] Owner approval")
        job={"state":"Done"}
        self.assertEqual(rec.status,"Blocked")
        self.assertEqual(len(rec.pending),2)
        self.assertEqual(review.turn_outcome(job,rec),"Turn finished")
        self.assertEqual(job,{"state":"Done"})
        self.assertEqual(review.turn_outcome({"state":"Running"},rec),"")
        self.assertEqual(review.turn_outcome(job),"Turn finished")
        self.assertEqual(review.turn_outcome({"state":"Done","testCommand":"test"}),review.TESTING)
        self.assertEqual(review.turn_outcome({"state":"Done","testFailed":True,"testResult":"Failed"}),review.BLOCKED)
        self.assertEqual(review.turn_outcome({"state":"Done","plan":[{"status":"pending"}]}),review.PARTIAL)

    def test_same_task_ignores_every_folder_outcome_including_a_complete_checklist(self):
        for record in (self.read("- [x] Ready"), self.read("- [ ] Owner approval"),
                       self.read("- [ ] Physical test"), self.read("- [x] First\n- [ ] Next"),
                       review.Record("", issue="Unreadable")):
            with self.subTest(record=record.status):
                job = dict(state="Done", prompt="Blocked", outcome="All tests passed")
                self.assertEqual(review.turn_outcome(job, record), "Turn finished")
                job["plan"] = [dict(step="Blocked if offline", status="completed")]
                self.assertEqual(review.turn_outcome(job, record), review.DONE)
                job["approved"] = [dict(step="Blocked on hardware", status="pending")]
                self.assertEqual(review.turn_outcome(job, record), review.PARTIAL)

    def test_required_check_failure_is_distinct_from_a_missing_result(self):
        for state in ("Review", "Done"):
            for fields, status, why in (
                (dict(testCommand="pytest", testFailed=True, testResult="Failed"), "Blocked", "test failed"),
                (dict(testCommand="pytest", testFailed=True), "Awaiting testing", "test"),
                (dict(webCheck="auto", webFailed=True, webReport="Needs review"), "Blocked", "browser"),
                (dict(webCheck="auto", webFailed=True), "Awaiting testing", "browser"),
                (dict(webCheck="auto", webFailed=True, webReport="Browser check unavailable. Offline"),
                 "Awaiting testing", "browser"),
            ):
                with self.subTest(state=state, **fields):
                    job = dict(state=state, id="test", title="Build UI", runs=1, **fields)
                    label, detail = task_stats.task_status(job)
                    self.assertEqual(label, status)
                    self.assertIn(why, detail.casefold())
                    report = task_stats.report(job)
                    self.assertIn(label, report)
                    self.assertIn(detail, report)
                    self.assertNotIn("Review the completed work", report)
        for job in (dict(testCommand="pytest",testResult="Passed"),
                    dict(webCheck="auto",webFailed=False,webReport="A report")):
            self.assertEqual(task_stats.task_status(dict(state="Done", **job))[0], review.DONE)
        for job in (dict(webCheck="auto",webReport="Passed"),
                    dict(webCheck="auto",webReport="Passed",webFailed=None),
                    dict(testCommand="pytest",testResult="Unknown")):
            self.assertEqual(task_stats.task_status(dict(state="Done", **job))[0], review.TESTING)

    def test_stale_checks_cannot_relabel_retries_waits_owner_holds_or_limits(self):
        for fields in (dict(state="Running"), dict(state="Queued",testRepairPending=True),
                       dict(state="Waiting",waitReason="Waiting for allowance"),
                       dict(state="Paused", ownerHold=True), dict(state="Paused",limitReason="Token limit")):
            with self.subTest(fields):
                job = dict(testResult="Failed", testFailed=True, webFailed=True, **fields)
                self.assertEqual(task_stats.task_status(job)[0], fields["state"])

    def test_only_a_broken_prerequisite_is_a_blocker_for_a_waiting_job(self):
        job = dict(profile="p", state="Waiting", dependsOn=["first"], auto=True)
        for before in ("Running", "Waiting", "Queued", "Paused", "Done", "Failed", "Missing"):
            with self.subTest(before):
                jobs = {} if before == "Missing" else {"first":dict(profile="p",title="Build",state=before)}
                label, detail = task_stats.task_status(job, jobs)
                if before in ("Failed","Missing"):
                    self.assertEqual(label, "Blocked")
                    self.assertIn("Build" if jobs else "Missing prerequisite", detail)
                else:
                    self.assertEqual(label, "Waiting")
        self.assertNotEqual(task_stats.task_status(dict(job, dependsOn=[], waitReason="Missing prerequisite"))[0],
                            "Blocked")
        for hold in ("Waiting for allowance", "Task Codex token limit reached", "Auto off · choose Run once"):
            with self.subTest(hold=hold):
                self.assertEqual(task_stats.task_status(dict(job,waitReason=hold), {})[0],"Waiting")
        failed = dict(profile="p", title="Check", state="Review",testResult="Failed",testFailed=True)
        self.assertEqual(task_stats.task_status(job,{"first":failed})[0],"Blocked")
        failed.update(testResult="", testFailed=True)
        self.assertEqual(task_stats.task_status(job,{"first":failed})[0],"Waiting")

    def test_current_blocker_context_stays_in_projects_while_work_is_scheduled(self):
        rec = self.read("Release remains blocked by firmware review.\n- [x] Build\n- [ ] Verify")
        f = str(self.folder)
        for state in ("Done","Paused","Queued","Running"):
            with self.subTest(state):
                row = dict(manual=[], status=state, evidence=[], folders=[f], jobs=[dict(state=state)],
                           inProgress=state=="Running", remaining=[])
                review.summaries(row,{f:rec})
                self.assertEqual(row["checklistStatus"], "Blocked")
                self.assertIn("firmware review", row["checklistDetail"])
                self.assertIn(rec.name, row["checklistDetail"])
                self.assertIn("firmware review", row["next"])
                self.assertEqual(row["progress"], (1,2,"Project file"))
                self.assertEqual(row["inProgress"], state == "Running")

    def test_blocker_context_prioritises_the_gate_and_ignores_inline_control_text(self):
        rec = self.read("- [ ] Owner approval\n- [ ] Blocked by damaged hardware")
        f = str(self.folder)
        row = dict(manual=[], status="Queued", evidence=[], folders=[f], jobs=[dict(state="Queued")],
                   inProgress=False, remaining=[])
        review.summaries(row,{f:rec})
        self.assertIn("damaged hardware", row["next"])
        unsafe = self.read("Release remains blocked by \u202einvisible text.\n- [x] Finished")
        self.assertNotIn("invisible", unsafe.context)

    def test_categories_partial_testing_approval_and_completed(self):
        for text,status in (("Fix code",review.PARTIAL),("Manual acceptance",review.TESTING),
                            ("Owner approval",review.APPROVAL),("Blocked on decision",review.BLOCKED)):
            with self.subTest(text):
                rec=self.read("- [x] First\n- [ ] "+text)
                self.assertEqual(rec.status,status)
        self.assertEqual(self.read("- [X] Done").status,review.DONE)
        self.assertEqual(self.read("Status: Awaiting testing\n- [x] Done").status,review.TESTING)
        self.assertEqual(self.read("Awaiting approval\n- [x] Done").status,review.APPROVAL)

    def test_progress_record_before_other_lists_ignores_examples_and_old_logs(self):
        (self.folder/"README.md").write_text("- [ ] Example")
        (self.folder/"TODO.txt").write_text("- [ ] Other")
        rec=self.read("# Current\n~~~md\n- [x] Example\n~~~\n<!--\n- [x] comment\n-->\n"
                      "1. [ ] Do this\n  * [X] Finished\n+ [ ] Review a change\n\nRelease remains blocked.")
        self.assertEqual(rec.name,self.file.name)
        self.assertEqual([i.step for i in rec.pending],["Do this","Review a change"])
        self.assertEqual(rec.status,review.PARTIAL)
        self.assertEqual(rec.pending[0].line,8)
        self.file.unlink()
        self.assertEqual(review.inspect_folder(self.folder).name,"TODO.txt")

    def test_malformed_private_large_and_linked_data(self):
        self.assertTrue(self.read("a"*(review.MAX_TEXT+1)).issue)
        self.assertTrue(self.read("- [ ] password = sample_credentials").issue)
        self.assertTrue(self.read("- [ ] Bad\u202eheading").issue)
        self.assertTrue(self.read("- [ ] Plan\n"*(review.MAX_ITEMS+1)).issue)
        self.file.write_bytes(b"\xff")
        self.assertTrue(review.inspect_folder(self.folder).issue)
        self.file.unlink()
        self.assertEqual(review.inspect_folder(self.folder).status,"")
        if os.name!="nt":
            src=self.folder/"notes.log"
            src.write_text("- [ ] Private")
            self.file.symlink_to(src)
            self.assertFalse(review.inspect_folder(self.folder).items)

    def test_row_preserves_manual_items_and_active_state(self):
        rec=self.read("- [x] Step 1\n- [ ] Step 2")
        f=str(self.folder)
        jobs=[dict(state="Done")]
        row=dict(manual=[],status="Queue complete",evidence=[],folders=[f],jobs=jobs,remaining=[])
        review.summaries(row,{f:rec})
        self.assertEqual(row["status"],review.PARTIAL)
        self.assertEqual(row["remaining"],["Step 2"])
        self.assertEqual(row["progress"],(1,2,"Project file"))
        self.assertEqual(row["next"],"Step 2")
        manual=[dict(step="Manual item",status="pending")]
        row=dict(manual=manual,status="Running",evidence=[("My checklist",[("Manual item",False)])],
                 folders=[f],jobs=[dict(state="Running")],remaining=["Manual item"],progress=(0,1,"My checklist"))
        review.summaries(row,{f:rec})
        self.assertEqual(row["status"],"Running")
        self.assertEqual(row["progress"],(0,1,"My checklist"))
        self.assertEqual(row["remaining"],["Step 2","Manual item"])

    def test_tracked_evidence_available_without_file_and_never_counts_finished_requests_as_work(self):
        project=dict(evidence=[("Queue tasks",[("Ask a question",True)])],manual=[])
        self.assertFalse(review.tracked_record(project).items)
        project["evidence"].insert(0,("Latest reply",[("Open document",True),("Edit it",False)]))
        self.assertEqual(review.tracked_record(project).status,review.PARTIAL)
        project["manual"]=[dict(step="Manual acceptance",status="pending")]
        self.assertEqual(review.tracked_record(project).status,review.TESTING)

    def test_verification_parses_files_without_importing_or_running_anything(self):
        self.read("- [x] Tests")
        (self.folder/"test_one.py").write_text('raise SystemExit("must not run")')
        f=self.folder/"data.json"
        f.write_text("{")
        r=review.verify_files(self.folder)
        self.assertTrue(r.failed)
        self.assertIn("data.json",r.report)
        self.assertIn("1 possible test",r.report)
        f.write_text("{}")
        new=review.verify_files(self.folder)
        self.assertFalse(new.failed)
        self.assertNotEqual(new.snapshot,r.snapshot)
        self.assertIn("Tests have not run",new.report)

    def test_unreviewable_commands_do_not_start(self):
        for cmd in ("sh -c echo","cd ..","python -m unittest; echo","./python -m unittest",
                    "npm test | more","python3 -m unittest > output","", "python3 -m unittest\nwhoami"):
            with self.assertRaises(ValueError):
                review.test_args(cmd,self.folder)

    @unittest.skipUnless(os.getenv("CC_TEST_CLIENT")=="1" and os.name!="nt","Opt-in local runner tests")
    def test_real_local_passing_failing_empty_and_timed_out_test_command(self):
        command="python3 -m unittest discover"
        self.assertFalse(review.run_tests(self.folder,command)[0])
        file=self.folder/"test_example.py"
        file.write_text("import unittest\nclass T(unittest.TestCase):\n def test_ok(self): self.assertTrue(True)\n")
        result,text=review.run_tests(self.folder,command)
        self.assertTrue(result)
        self.assertIn("1 test",text)
        file.write_text("raise RuntimeError('private input')")
        result,text=review.run_tests(self.folder,command)
        self.assertFalse(result)
        self.assertNotIn("private input",text)
        file.write_text("import time\ntime.sleep(15)")
        with self.assertRaisesRegex(ValueError,"timed out"):
            review.run_tests(self.folder,command,.15)


if __name__=="__main__":
    unittest.main()
