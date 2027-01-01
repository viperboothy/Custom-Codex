"""Project-level evidence must not silently turn repository text into work."""
import os
from pathlib import Path
import tempfile
import unittest

import project_review as review


class CompletionEvidence(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder=Path(tmp.name).resolve()
        self.file=self.folder/"ROADMAP_2_PROGRESS.md"

    def read(self,text):
        self.file.write_text(text,encoding="utf8")
        return review.inspect_folder(str(self.folder))

    def test_status_is_distinct_from_finished_model_turn(self):
        rec=self.read("Release remains blocked.\n- [x] Implement view\n- [ ] Physical trial\n- [ ] Owner approval")
        job={"state":"Done"}
        self.assertEqual(rec.status,"Blocked")
        self.assertEqual(len(rec.pending),2)
        self.assertEqual(review.turn_outcome(job,rec),"Blocked")
        self.assertEqual(job,{"state":"Done"})
        self.assertEqual(review.turn_outcome({"state":"Running"},rec),"")
        self.assertEqual(review.turn_outcome(job),"Turn finished")
        self.assertEqual(review.turn_outcome({"state":"Done","testCommand":"test"}),review.TESTING)
        self.assertEqual(review.turn_outcome({"state":"Done","testFailed":True}),review.BLOCKED)
        self.assertEqual(review.turn_outcome({"state":"Done","plan":[{"status":"pending"}]}),review.PARTIAL)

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
