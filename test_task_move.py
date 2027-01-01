"""Move queue ownership without moving a conversation or granting access."""
from copy import deepcopy
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

import accounts
import recovery
import routing
import task_control
import test_queue_projects
import workspace


class TaskMoves(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        profiles = {"ChatGPT": root/"first", "Codex CLI": root/"second"}
        for ctx in (patch.object(workspace, "STATE", root/"state"),
                    patch.dict(workspace.PROFILES, profiles, clear=True),
                    patch.object(workspace, "daemon"), patch.object(workspace, "ApiUsage")):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.ws = ws = workspace.Workspace(accounts.Identity("test", "", "", ""), "ChatGPT")
        self.addCleanup(ws.shutdown)
        self.folder = str(root)
        self.key = "Codex CLI/folder/" + self.folder
        ws.settings["addedProjects"]["Codex CLI"] = [self.folder]
        ws.settings["addedProjects"]["ChatGPT"] = [self.folder]
        for p in profiles:
            ws.catalog[p] = dict(projects=[], threads=[], loading=False)
        ws.settings["notify"] = False
        ws.change(dict(op="add", folder=self.folder, title="Local preview", prompt="Review this build",
                       auto=True, pc=True, thread=""))
        self.job = ws.jobs[0]
        self.job.update(once=True, projectId="source-project", queueProject="ChatGPT/folder/"+self.folder,
                        limitTokens=15000, codexTokens=42, approvalPolicy={"mode":"reviewed"}, unattended=True)
        ws.save()

    def move(self, target="Codex CLI", **kwargs):
        j = self.job
        request = dict(op="move_profile", id=j["id"], profile=j["profile"], target=target,
                       expected=task_control.revision(j), folder=j["folder"], thread=j["thread"],
                       previous=j.get("queueProject"), queueProject=target + "/folder/" + self.folder)
        self.ws.change({**request, **kwargs})

    def test_both_directions_are_manual_no_implicit_payment_or_profile_switch(self):
        ws, j = self.ws, self.job
        settings = deepcopy(ws.settings)
        ident = j["id"]
        self.move()
        self.assertEqual((j["profile"],j["queueProject"],j["state"]), ("Codex CLI",self.key,"Paused"))
        self.assertEqual(ws.settings, settings)
        self.assertFalse(j["auto"] or j["once"] or j["pc"] or j["unattended"])
        self.assertEqual(j["approvalPolicy"]["mode"], "ask")
        self.assertNotIn("projectId",j)
        self.assertEqual((j["codexTokens"], j["limitTokens"]), (42, 15000))
        self.assertEqual(ws.route(j).reason, "Other profile")
        self.move("ChatGPT", queueProject="")
        self.assertEqual((j["id"],j["profile"],j["state"],j["folder"]), (ident,"ChatGPT","Paused",self.folder))
        self.assertEqual([j], recovery.read_queue(ws.file.read_bytes())["jobs"])
        self.assertEqual(j["prompt"],"Review this build")
        self.assertFalse(ws.active)

    def test_conversation_link_survives_without_becoming_destination_context(self):
        self.job.update(thread="source-chat", lastTurn="saved", runs=2, sent=True,
                        manualTurn="saved", updated=200, lastSource="api")
        self.ws.settings["threadProjects"]["ChatGPT"] = {"source-chat":"source-project"}
        settings = deepcopy(self.ws.settings)
        self.move()
        j = self.job
        self.assertEqual(j["pastChats"],[{"profile":"ChatGPT","thread":"source-chat"}])
        self.assertFalse(j["thread"] or j["sent"])
        for key in ("lastTurn","manualTurn","lastSource"):
            self.assertNotIn(key,j)
        self.assertEqual(self.ws.settings,settings)
        self.move("ChatGPT")
        self.assertEqual(len(j["pastChats"]),1)

    def test_no_charge_in_destination_with_paid_fallback_or_paid_only(self):
        for pay in ("empty","reserve","api_only"):
            self.ws.set_project("Codex CLI",self.folder,"Normal",pay)
            self.job.update(payment="api_only")
            self.move()
            settings = dict(self.ws.settings,profile="Codex CLI")
            report = dict(allowed=False,exhausted=True,windows=[dict(left=0)])
            self.assertFalse(routing.choose(self.job,settings,report,True,{},True).source)
            self.assertFalse(routing.api_only(self.job, settings))
            self.move("ChatGPT")

    def test_move_does_not_reopen_completed_work(self):
        self.job.update(state="Done",runs=1,sent=True,thread="old",outcome="Verified")
        self.move()
        self.assertEqual((self.job["state"],self.job["outcome"]),("Done","Verified"))
        self.assertFalse(self.job["auto"] or self.job["once"])

    def test_no_crossing_live_or_protected_work(self):
        initial=deepcopy(self.job)
        for change in (dict(state="Running"),dict(ownerHold=True),dict(continuous="check"),
                       dict(nextSettings={"auto":True}),dict(boardTask="managed"),dict(sharedChat={"id":"batch"}),
                       dict(dependsOn=["task"]),dict(limitComplete=True),dict(fixPending=True)):
            with self.subTest(change=change):
                self.job.clear()
                self.job.update(initial,**change)
                before=deepcopy(self.job)
                with self.assertRaises(ValueError):
                    self.move()
                self.assertEqual(self.job,before)
        self.job.clear()
        self.job.update(initial)
        self.ws.jobs.append(dict(initial,id="next",dependsOn=[self.job["id"]]))
        with self.assertRaisesRegex(ValueError,"prerequisite"):
            self.move()

    def test_project_profile_or_request_drift_cancels_move(self):
        original=deepcopy(self.job)
        for change in (dict(target="ChatGPT"), dict(target="missing"), dict(expected=[5,3,"Paused"]),
                       dict(queueProject="ChatGPT/folder/"+self.folder), dict(thread="new"),dict(folder="/"),
                       dict(previous="changed"),dict(profile="Codex CLI")):
            with self.assertRaises(ValueError):
                self.move(**change)
        self.ws.settings["hiddenProjects"].append(self.key)
        with self.assertRaises(ValueError):
            self.move()
        self.ws.settings["hiddenProjects"].clear()
        self.ws.owner=None
        with self.assertRaises(ValueError):
            self.move()
        self.assertEqual(original,self.job)

    def test_write_error_preserves_task_and_history(self):
        before = deepcopy((self.ws.events,self.ws.jobs,self.ws.settings))
        with patch.object(self.ws,"save",side_effect=OSError("No space")):
            with self.assertRaises(OSError):
                self.move()
        self.assertEqual(before,(self.ws.events,self.ws.jobs,self.ws.settings))


@unittest.skipUnless(os.environ.get("CC_TEST_QT")=="1", "Requires an isolated Qt display")
class MoveWidgets(test_queue_projects.DesktopCase):
    def test_select_destination_and_move_from_queue(self):
        from tasks_ui import MoveTask
        job = self.existing()
        dialog=MoveTask(self.home,self.q.selected)
        self.addCleanup(dialog.close)
        dialog.show()
        self.case.pump()
        self.assertEqual(dialog.profile.currentData(),self.other)
        self.assertGreaterEqual(dialog.project.findData(self.remote),0)
        dialog.project.setCurrentIndex(dialog.project.findData(self.remote))
        self.assertTrue(dialog.save_btn.isEnabled())
        self.assertTrue(dialog.save_btn.visibleRegion().contains(dialog.save_btn.rect().center()))
        dialog.save_btn.click()
        self.refresh()
        self.assertEqual(job["profile"],self.other)
        self.assertEqual(job["queueProject"],self.remote)
        self.assertEqual(job["pastChats"][0]["thread"],"thread")
        self.assertEqual(job["state"],"Paused")
        self.assertFalse(self.ws.active)
