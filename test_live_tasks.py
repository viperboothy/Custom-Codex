"""Read-only live updates, one-way queue assignment and profile-isolated regressions."""
from copy import deepcopy
import json
import time
import unittest
from unittest.mock import Mock, patch

import inventory
import local_sync
import test_queue_projects
import workspace as w


def turn(key, text, status="completed"):
    return dict(id=key, status=status, items=[
        dict(type="userMessage", content=[dict(type="text",text="Question "+key)]),
        dict(type="agentMessage", text=text)])


class Upgrade(unittest.TestCase):
    def test_migrate_unambiguous_links_only_and_never_overwrite_later_edits(self):
        settings = dict(threadProjects={"A":{"manual":"my-choice","none":""}},
                        codexUnlinks={"A":{"deleted":True}})
        jobs = [dict(profile="A", thread=tid, queueProject="B/project/p") for tid in
                ("manual","none","deleted","migrate","conflict","")]
        jobs.extend([dict(profile="A",thread="conflict",queueProject="A/project/c"),
                     dict(profile="B",thread="migrate",queueProject="B/project/x"),
                     dict(profile="A",thread="own",queueProject="A/folder//test")])
        inventory.migrate_queue_chats(settings,jobs)
        self.assertEqual(settings["linkedChatProjects"], {"A":{"migrate":"B/project/p"}})
        self.assertEqual(settings["threadProjects"], {"A":{"manual":"my-choice","none":"","own":"folder//test"},
                                                      "B":{"migrate":"x"}})
        settings["linkedChatProjects"].clear()
        inventory.migrate_queue_chats(settings,jobs)
        self.assertFalse(settings["linkedChatProjects"])


class ProjectLinks(test_queue_projects.DesktopCase):
    def test_matching_id_is_scoped_to_chat_origin_and_opens_without_switching(self):
        job = self.existing("Running")
        self.ws.active = w.Run(self.ws,job)
        try:
            self.ws.catalog[self.other]["threads"] = [
                dict(self.ws.threads[0], profile=self.other, title="Different chat", cwd=str(self.root))]
            self.move(self.remote)
            self.home.open_project(self.remote)
            d = self.dashboard
            self.assertEqual(d.chat.count(),2)
            d.chat.select("thread")
            self.assertEqual(d.selected_thread()["title"],"Different chat")
            self.assertIsNone(d.job_id)
            self.assertFalse(d.delete_chat.isVisible())
            d.chat.select("other/"+self.profile+"/thread")
            self.assertEqual(d.selected_thread()["profile"],self.profile)
            self.assertEqual(d.job_id,job["id"])
            self.assertTrue(d.resume.isVisible())
            with patch.object(self.home,"switch_profile") as switch:
                d.direct.click()
                switch.assert_not_called()
            self.assertEqual(self.ws.chat.profile,self.profile)
            self.assertEqual(self.ws.chat.thread,"thread")
            self.assertFalse(self.ws.chat.project)
            self.assertEqual(self.page.project.currentData(),"other/"+self.remote)
            self.assertIn(self.root.name,self.page.project_tag.text())
            self.assertNotIn("projectId",local_sync.pending_edits(self.ws,self.profile,"thread"))
            self.page.project_tag.click()
            self.assertEqual(d.selection["key"], self.remote)
            self.assertIs(self.ws.active.job,job)
        finally:
            self.ws.active=None

    def test_reassign_cross_and_native_in_open_conversation_keeps_draft_history_and_billing(self):
        self.existing()
        self.home.open_chat(thread="thread")
        c = self.ws.chat
        c.loading = False
        c.messages = [("You","Hello"),("Codex","Hi")]
        c.paid_approval = (c.thread,c.payment_policy("api_only"))
        self.page.prompt.setPlainText("Keep my draft")
        self.refresh()
        original = c.ident
        self.move(self.remote)
        self.assertEqual(self.page.project.currentData(),"other/"+self.remote)
        self.assertFalse(c.can_reuse_payment())
        self.ws.catalog[self.profile]["projects"]=[dict(id="native",name="Normal",roots=[])]
        self.refresh()
        self.move(self.profile+"/project/native")
        self.assertEqual(self.page.project.currentData(),"native")
        self.assertEqual(self.ws.settings["threadProjects"][self.profile]["thread"],"native")
        self.assertNotIn("thread",self.ws.settings["linkedChatProjects"].get(self.profile,{}))
        self.assertEqual(c.project,"native")
        self.assertEqual((c.folder,c.ident,c.messages[-1]),(str(self.child),original,("Codex","Hi")))
        self.assertEqual(self.page.prompt.toPlainText(),"Keep my draft")
        self.assertEqual(self.q.selected["rule"]["fallback"],"empty")
        self.move(self.remote)
        self.page.project.select("")
        self.refresh()
        self.assertEqual(self.ws.settings["threadProjects"][self.profile]["thread"],"")
        self.assertEqual(self.job["queueProject"],self.remote)
        self.assertFalse(self.ws.settings["linkedChatProjects"][self.profile])
        self.move(self.remote)
        self.assertEqual(self.page.project.currentData(),"other/"+self.remote)
        self.page.new_chat()
        self.assertFalse(c.project or c.thread)

    def test_late_queue_thread_once_only_and_no_foreign_id_sent(self):
        self.ws.change(dict(op="add",folder=str(self.child),title="Fresh",prompt="Build",auto=False,pc=False,
                            queueProject=self.remote))
        job, = self.ws.jobs
        self.assertFalse(self.ws.settings["linkedChatProjects"])
        job.update(state="Running",runs=1,source="codex")
        run = self.ws.active = w.Run(self.ws,job)
        with (patch.object(w,"Codex") as factory, patch.object(w,"matches",return_value=True),
                patch("recovery.snapshot")):
            client = factory.return_value
            client.account_type.return_value = "chatgpt"
            client.run_model = "fixture"
            client.start.return_value = "new-thread"
            client.call.return_value = dict(turn=dict(id="new-turn"))
            client.events.get.return_value = dict(method="turn/completed",
                params=dict(threadId="new-thread",turn=dict(status="completed",id="new-turn")))
            run.execute()
        self.assertEqual(job["state"],"Done",job["outcome"])
        self.assertNotIn("projectId",job)
        self.assertEqual(json.loads(self.ws.file.read_bytes())["settings"]["linkedChatProjects"],
                         {self.profile:{"new-thread":self.remote}})

    def test_missing_target_restores_exact_membership_without_other_account_fallback(self):
        self.existing()
        self.move(self.remote)
        view = self.ws.view()
        for connected in (False,True):
            view["connectedProfiles"] = connected
            groups=[p for p in inventory.project_rows(view) if p["threads"]]
            self.assertEqual(len(groups),1)
            self.assertEqual(groups[0]["profile"], self.other if connected else self.profile)
        p = groups[0]
        self.assertFalse(local_sync.linkable(p))
        self.assertEqual(p["folders"],[str(self.root)])
        self.assertEqual(p["threads"][0]["profile"],self.profile)


class FastChat(test_queue_projects.DesktopCase):
    def setUp(self):
        super().setUp()
        self.home.open_chat(thread="thread")
        self.c = self.ws.chat
        self.c.loading = False
        self.c.last = "old"
        self.c.messages = [("You · Paid API","Earlier conversation")]
        self.c.cursor = "older"
        self.page.prompt.setPlainText("Draft that must survive")
        self.refresh()

    def tearDown(self):
        self.ws.active = None

    def running(self):
        self.ws.change(dict(op="add", folder=self.case.folder, thread="thread", title="Queue",
                            prompt="Question now", auto=False, pc=False))
        j, = self.ws.jobs
        j.update(state="Running",runs=1,source="codex")
        run = self.ws.active = w.Run(self.ws,j)
        run.turn="now"
        run.chat_rows=[("You","Question now")]
        return run

    def test_fast_paint_preserves_selection_draft_and_never_shows_another_chat(self):
        run = self.running()
        self.refresh()
        self.assertTrue(self.page.reply_timer.isActive())
        self.assertLessEqual(self.page.reply_timer.interval(),150)
        self.page.log.find("Earlier conversation")
        self.ws.live = "New partial reply"
        self.case.wait(lambda:"New partial reply" in self.page.log.toPlainText(),timeout=1.5)
        self.assertEqual(self.page.log.textCursor().selectedText(),"Earlier conversation")
        self.assertEqual(self.page.prompt.toPlainText(),"Draft that must survive")
        self.assertTrue(self.c.view()["following"])
        self.assertFalse(self.c.busy)
        for field in ("thread","folder","profile"):
            old = run.job[field]
            run.job[field] = "another"
            self.assertFalse(self.c.view()["live"])
            self.assertNotIn(("You","Question now"),self.c.view()["messages"])
            run.job[field] = old
        self.home.go(1)
        self.assertFalse(self.page.reply_timer.isActive())

    def test_stream_redraws_only_the_reply_and_keeps_scrollback(self):
        import chat_ui
        self.running()
        self.c.messages.extend(("Codex", f"Older paragraph number {i}") for i in range(120))
        self.ws.live = "Previous partial"
        self.refresh()
        scroll = self.page.log.verticalScrollBar()
        scroll.setValue(100)
        self.assertGreater(scroll.maximum(),400)
        with patch("chat_ui.render", wraps=chat_ui.render) as rendered:
            for n in range(12):
                self.ws.live = f"New text number {n}\\n**Test**"
                self.page.follow_reply()
                self.assertEqual(scroll.value(),100)
            self.assertEqual(rendered.call_count,12)
        text = self.page.log.toPlainText()
        self.assertEqual(text.count("Older paragraph number"),120)
        self.assertNotIn("Previous partial",text)
        self.assertEqual(text.count("New text number"),1)
        self.assertIn("New text number 11",text)

    def test_queue_mid_turn_and_final_read_have_one_prompt_and_no_lost_final(self):
        run = self.running()
        self.c._merge(dict(updatedAt=5),dict(data=[turn("now","Partial","inProgress"),
                      turn("old","Old answer")],nextCursor="older"))
        self.ws.live = "Current"
        self.assertEqual(self.c.view()["messages"].count(("You","Question now")),1)
        self.assertNotIn(("Codex","Partial"),self.c.view()["messages"])
        run.chat_rows.append(("Codex","Final"))
        self.ws.live = ""
        self.c.finish_queue(run)
        self.ws.active = None
        self.assertEqual(self.c.messages.count(("Codex","Final")),1)
        self.assertEqual(self.c.messages.count(("You","Question now")),1)
        self.assertEqual(self.c.messages[0],("You","Question old"))
        self.assertFalse(self.c.external_active)
        self.assertEqual(self.c.last,"now")
        self.assertEqual(self.c.cursor,"older")

    def test_saved_external_turn_grows_in_place_and_preserves_older_cursor(self):
        c = self.c
        c.ready = True
        c.paid_approval=(c.thread,c.payment_policy("api_only"))
        with patch("conversation.Codex") as factory, patch("conversation.matches",return_value=True):
            client = factory.return_value
            pages = iter([turn("new","Reading","inProgress"),turn("new","Reply","completed")])
            def call(method,params,**kwargs):
                if method == "thread/read":
                    return dict(thread=dict(id=c.thread,cwd=c.folder,updatedAt=7))
                self.assertEqual(method,"thread/turns/list")
                self.assertEqual(params["limit"],2)
                return dict(data=[next(pages),turn("old","Prior")])
            client.call.side_effect = call
            stop = Mock()
            stop.is_set.return_value=False
            def advance(delay):
                if c.external_active:
                    self.assertEqual(delay,1)
                    self.assertEqual(c.messages[-1],("Codex","Reading"))
                else:
                    stop.is_set.return_value=True
            stop.wait.side_effect = advance
            c.follower = stop
            c.visible_until=time.monotonic()+4
            c._follow(stop,c.profile,c.folder,c.thread)
        self.assertFalse(c.external_active or c.can_reuse_payment())
        self.assertEqual(c.messages,[("You · Paid API","Earlier conversation"),("You","Question new"),("Codex","Reply")])
        self.assertEqual(c.cursor,"older")
        self.refresh()
        self.assertEqual(self.page.prompt.toPlainText(),"Draft that must survive")
        self.assertIn("Reply",self.page.log.toPlainText())

    def test_no_reader_when_hidden_opted_out_or_active_and_stale_read_is_dropped(self):
        c = self.c
        c.ready = True
        self.ws.settings.setdefault("chatLibrary", {})[self.profile] = dict(liveLocal=False)
        with patch("conversation.daemon") as spawn:
            c.pulse()
            spawn.assert_not_called()
            self.ws.settings["chatLibrary"][self.profile]["liveLocal"]=True
            c.pulse()
            c.pulse()
            spawn.assert_called_once()
            old = c.follower
            self.home.go(1)
            self.assertTrue(old.is_set())
            self.running()
            c.pulse()
            spawn.assert_called_once()
        self.ws.active = None
        c.pulse()
        stop = c.follower
        def call(method, *args, **kwargs):
            if method == "thread/read":
                return dict(thread=dict(cwd=c.folder))
            c.reset()
            return dict(data=[turn("other","Must stay out")])
        with patch("conversation.Codex") as factory, patch("conversation.matches",return_value=True):
            factory.return_value.call.side_effect=call
            c._follow(stop,c.profile,c.folder,c.thread)
        self.assertFalse(c.messages or c.thread)

    def test_stream_filters_old_turns_duplicates_and_other_threads(self):
        run = self.running()
        run.client = Mock()
        def response(key="one",tid="thread",turn="now"):
            return dict(method="item/completed",params=dict(threadId=tid,turnId=turn,
                   item=dict(id=key,type="agentMessage",text=key)))
        run.client.events.get.side_effect=[
            response("wrong",turn="before"), response("unrelated",tid="different"),
            response(),response(),response("two"),
            dict(method="turn/completed",params=dict(threadId="thread",turn=dict(id="now",status="completed")))]
        self.assertEqual(run.watch()[0],"Done")
        self.assertEqual(run.chat_rows,[("You","Question now"),("Codex","one"),("Codex","two")])


import os
from http.server import ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
from contextlib import contextmanager
import codex_bridge
from test_transport import ResponsesFixture


@unittest.skipUnless(os.environ.get("CC_TEST_CLIENT")=="1","Requires the local Codex CLI")
class LocalTransport(unittest.TestCase):
    """Real app servers, a loopback provider, disposable profiles and no account secrets."""

    @contextmanager
    def fixture(self):
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1",0),ResponsesFixture) as server:
            root = Path(tmp)
            folder, profile = root/"work", root/"profile"
            folder.mkdir()
            profile.mkdir()
            endpoint = f"http://127.0.0.1:{server.server_port}/v1"
            (profile/"config.toml").write_text(f'model="gpt-5.4"\nopenai_base_url="{endpoint}"\n')
            (profile/"auth.json").write_text('{"OPENAI_API_KEY":"sk-local-test"}')
            server.models, server.sources = [], []
            server.started, server.finish = threading.Event(), threading.Event()
            server.streamed, server.release_stream = threading.Event(), threading.Event()
            threading.Thread(target=server.serve_forever,daemon=True).start()
            original = w.Codex.account_type
            def check(client):
                return original(client) if client.paid_model else "chatgpt"
            with (patch.dict(codex_bridge.PROFILES,{"local":profile},clear=True),
                  patch.object(codex_bridge,"API_ENDPOINT",endpoint), patch.object(w, "FILE",root/"state.json"),
                  patch.dict(os.environ, {"OPENAI_ADMIN_KEY":"","CUSTOM_CODEX_API_KEY":""}),
                  patch.object(w.Codex,"account_type",check)):
                with patch.object(w, "daemon",return_value=None):
                    ws = w.Workspace()
                ws.settings.update(notify=False, reserve=20)
                ws.limits = dict(allowed=True,exhausted=False,windows=[dict(left=30,minutes=300)])
                ws.checked = time.time()
                ws.configure_api("gpt-5.4-mini",0, project_key="sk-paid-fixture")
                ws.set_project("local", str(folder),"Normal","reserve")
                ws.settings.setdefault("addedProjects", {})["local"] = [str(folder)]
                try:
                    yield ws, server, str(folder)
                finally:
                    server.finish.set()
                    server.release_stream.set()
                    ws.shutdown()
                    server.shutdown()

    def start(self,ws,server,folder,**choices):
        ws.change(dict(op="add", folder=folder,title="Live test", prompt="Live question", pc=False,
                       queueProject="local/folder/"+folder,auto=True,payment="project",**choices))
        with ws.lock:
            ws.schedule("local")
        self.assertTrue(server.started.wait(30), ws.events[-1]["text"])
        return ws.jobs[0]

    def wait(self,ws,done,seconds=12):
        until=time.monotonic()+seconds
        while time.monotonic() < until:
            with ws.lock:
                if done():
                    return
                ws.chat.pulse()
            time.sleep(.05)
        self.fail(f"No expected live update. {ws.chat.note} {ws.chat.view()['messages'][-2:]}")

    def test_parallel_turns_and_automatic_handoff_use_separate_local_clients(self):
        """Hold the first server response, let a second finish and reuse its slot before the first ends."""
        import queue_policy
        with self.fixture() as (ws,server,folder):
            ws.change(dict(op="queue_policy",maxRunning=2,dailyTokens=1000))
            first = self.start(ws,server,folder)
            for name,priority in (("low","Low"),("high","High")):
                path=Path(folder).with_name(name)
                path.mkdir()
                ws.change(dict(op="add",folder=str(path),title=name,prompt="Question "+name,pc=False,
                               auto=True,priority=priority,fallback="never"))
            low, high = ws.jobs[1:]
            allowance = Mock()
            allowance.proc.poll.return_value = None
            allowance.limits.return_value = ws.limits
            def client(profile, *args, **kwargs):
                # Only allowance refresh is synthetic. Each worker uses its own real CLI.
                return codex_bridge.Codex(profile, *args, **kwargs) if args or kwargs else allowance
            try:
                with patch.object(w, "Codex", side_effect=client):
                    ws.monitor_thread = codex_bridge.daemon(ws.monitor)
                    self.assertTrue(server.streamed.wait(18), (ws.error, ws.events[-1]["text"]))
                    self.wait(ws, lambda: ws.view()["streams"].get(high["id"]) == "OFFLINE_OK")
                    self.assertEqual(first["state"], "Running")
                    self.assertEqual(low["runs"], 0)
                    self.assertEqual(ws.view()["upNext"],low["id"])
                    self.assertEqual(ws.view()["streams"][first["id"]],"")
                    server.release_stream.set()
                    self.wait(ws,lambda: low["state"] == "Done", 22)
                    self.assertEqual(high["state"], "Done")
                    self.assertEqual(first["state"], "Running")
                    self.assertEqual(len(ws.runs), 1)
                    self.assertEqual(ws.active.job["id"],first["id"])
                    self.assertEqual(len({j["thread"] for j in ws.jobs}),3)
                    server.finish.set()
                    self.wait(ws, lambda: not ws.runs, 25)
                    self.assertTrue(all(j["state"] == "Done" and j["runs"] == 1 for j in ws.jobs))
                    self.assertEqual(server.sources, ["codex"]*3)
                    self.assertEqual(queue_policy.usage(ws.settings)["codexTokens"],39)
                    self.assertFalse(queue_policy.usage(ws.settings).get("open"))
                    self.assertGreaterEqual(allowance.limits.call_count, 2)
            finally:
                server.finish.set()
                server.release_stream.set()
                ws.shutdown()

    def test_late_link_live_stream_token_limit_and_complete(self):
        with self.fixture() as (ws,server,folder):
            j = self.start(ws,server,folder,limitTokens=13)
            tid = j["thread"]
            self.assertTrue(tid)
            self.assertEqual(ws.settings["threadProjects"]["local"][tid],"folder/"+folder)
            self.assertEqual(ws.visible_threads()[0]["id"],tid)
            ws.chat.select(thread=tid)
            self.wait(ws,lambda: not ws.chat.loading)
            self.assertTrue(ws.chat.view()["following"])
            server.finish.set()
            self.assertTrue(server.streamed.wait(20))
            self.wait(ws,lambda: "OFFLINE_OK" in ws.chat.view()["live"])
            self.assertEqual(ws.chat.view()["messages"].count(("You","Live question")),1)
            server.release_stream.set()
            ws.worker.join(35)
            self.assertFalse(ws.active)
            self.assertEqual(j["state"],"Paused",ws.events[-1]["text"])
            self.assertEqual(j["codexTokens"],13)
            self.assertIn("token",j["limitReason"])
            self.assertEqual(ws.chat.messages.count(("Codex","OFFLINE_OK")),1)
            self.assertEqual(ws.chat.messages.count(("You","Live question")),1)
            self.assertFalse(ws.chat.view()["live"])
            ws.limits["windows"][0]["left"]=15
            ws.schedule("local")
            self.assertFalse(ws.active)
            self.assertEqual(server.sources,["codex"])

    @unittest.skipUnless(os.environ.get("CC_TEST_QT") == "1", "Requires an isolated Qt display")
    def test_queue_to_chat_live_stream_and_review_on_desktop(self):
        """The fast reply timer must work without a manual or main-window refresh."""
        import accounts
        from application import MainWindow, QApplication, style
        from home import Home
        from task_panel import TaskLimits

        app = QApplication.instance() or QApplication([])
        style(app)

        def wait_for(check, seconds=8):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                app.processEvents()
                if check():
                    return
                time.sleep(.01)
            self.fail("Timed out following the test conversation in the desktop window.")

        with self.fixture() as (ws, server, folder), patch("conversation.matches", return_value=True):
            job = self.start(ws, server, folder, limitTokens=13)
            ws.owner = accounts.Identity("preview", "demo@example.invalid", "plus", "")
            ws.catalog["local"]["loading"] = False
            win = MainWindow()
            win.timer.stop()
            win.resize(980, 620)
            try:
                home = Home(win, ws, False)
                win.ws, win.hosted = ws, home
                win.stack.addWidget(home)
                win.stack.setCurrentWidget(home)
                win.show()
                home.go(1)
                win.tick()
                queue, page = home.queue, home.chat
                queue.select_job(job["id"])
                wait_for(queue.open_chat.isVisible)
                queue.open_chat.click()
                wait_for(lambda: page.reply_timer.isActive() and not ws.chat.loading)
                page.prompt.setPlainText("Keep this draft")
                self.assertEqual(ws.chat.thread, job["thread"])
                self.assertEqual(ws.settings["threadProjects"]["local"][job["thread"]], "folder/" + folder)
                self.assertTrue(ws.chat.view()["following"])
                self.assertFalse(win.timer.isActive())
                server.finish.set()
                self.assertTrue(server.streamed.wait(20))
                wait_for(lambda: "OFFLINE_OK" in page.log.toPlainText(), 3)
                self.assertEqual(ws.live, "OFFLINE_OK")
                self.assertTrue(ws.active)
                server.release_stream.set()
                wait_for(lambda: not ws.active and not ws.chat.view()["live"], 35)
                win.tick()
                self.assertEqual(page.log.toPlainText().count("OFFLINE_OK"), 1)
                self.assertEqual(page.log.toPlainText().count("Live question"), 1)
                self.assertEqual(page.prompt.toPlainText(), "Keep this draft")
                self.assertEqual((job["state"], job["codexTokens"]), ("Paused", 13))
                self.assertIn("token", job["limitReason"])
                home.go(1)
                win.tick()
                app.processEvents()
                self.assertFalse(page.reply_timer.isActive())
                self.assertFalse(queue.run.isEnabled())
                self.assertIn("Review", queue.limits.text())
                dialog = TaskLimits(home, queue.selected)
                # The real CLI can report completion or an interruption when
                # the last usage event races the task stop. Respect its result.
                if job.get("limitComplete"):
                    self.assertEqual(dialog.save_btn.text(), "Accept completed task")
                    dialog.save_btn.click()
                    self.assertEqual(job["state"], "Done")
                else:
                    self.assertEqual(dialog.save_btn.text(), "Save limits")
                    self.assertTrue(dialog.tokens.isEnabled())
                    dialog.tokens.setValue(26)
                    with patch("task_panel.message", return_value=True):
                        dialog.save_btn.click()
                    self.assertEqual(job["limitTokens"], 26)
                    self.assertEqual(job["state"], "Paused")
                ws.schedule("local")
                self.assertFalse(ws.active)
                self.assertEqual(server.sources, ["codex"])
            finally:
                ws.chat.stop_following()
                win.hide()
                win.tray.hide()
                win.hosted = win.ws = None
                win.deleteLater()
                app.processEvents()

    def test_real_interrupt_at_personal_reserve_does_not_fall_back(self):
        with self.fixture() as (ws,server,folder):
            server.interrupted = True
            j = self.start(ws,server,folder,limitPercent=10)
            with ws.lock:
                ws.limits["windows"][0]["left"]=20
                ws.schedule("local")
            ws.worker.join(25)
            self.assertFalse(ws.active)
            self.assertEqual(j["state"],"Paused",ws.events[-1]["text"])
            self.assertEqual(j["codexDrops"],{"300":10})
            self.assertIn("percentage",j["limitReason"])
            ws.schedule("local")
            self.assertFalse(ws.active)
            self.assertEqual(server.sources,["codex"])

    def test_api_estimate_with_ephemeral_login_cannot_run_again(self):
        with self.fixture() as (ws,server,folder):
            ws.set_project("local",folder,"High","api_only")
            server.usage = dict(input_tokens=5000,output_tokens=5000,total_tokens=10000)
            server.finish.set()
            server.release_stream.set()
            j = self.start(ws,server,folder,limitUSD=.01)
            ws.worker.join(35)
            self.assertFalse(ws.active)
            self.assertEqual(j["state"],"Paused",ws.events[-1]["text"])
            self.assertIn("budget",j["limitReason"])
            self.assertEqual(j["spentMicros"],26250)
            self.assertNotIn("codexTokens",j)
            ws.schedule("local")
            self.assertFalse(ws.active)
            self.assertEqual(server.sources,["api"])
            self.assertNotIn("sk-paid-fixture",ws.file.read_text())

    def test_independent_writer_updates_an_open_conversation_without_manual_reload(self):
        with self.fixture() as (ws,server,folder):
            writer = w.Codex("local")
            try:
                writer.initialize(inventory=True)
                tid=writer.start(dict(thread="",folder=folder),False)
                def ask(text):
                    return writer.call("turn/start",dict(threadId=tid,input=[
                        dict(type="text",text=text,text_elements=[])]))["turn"]["id"]
                first=ask("Original question")
                self.assertTrue(server.started.wait(25))
                ws.threads=[dict(id=tid,cwd=folder,title="Live external",profile="local",active=False)]
                ws.chat.select(thread=tid)
                self.wait(ws,lambda: not ws.chat.loading)
                self.assertTrue(ws.chat.external_active,ws.chat.note)
                self.assertEqual(ws.chat.last,first)
                self.assertTrue(ws.chat.held())
                with ws.lock:
                    ws.chat.pulse()
                server.finish.set()
                server.release_stream.set()
                self.wait(ws,lambda: not ws.chat.external_active and ws.chat.messages[-1]==("Codex","OFFLINE_OK"))
                self.assertFalse(ws.chat.busy or ws.chat.failed)
                second=ask("Next question")
                self.wait(ws,lambda: ws.chat.last==second and ws.chat.messages.count(("Codex","OFFLINE_OK"))==2,25)
                self.assertEqual(ws.chat.messages.count(("You","Next question")),1)
                self.assertEqual(ws.chat.messages.count(("You","Original question")),1)
                self.assertEqual(server.sources,["codex","codex"])
                self.assertFalse(ws.jobs or ws.active)
            finally:
                writer.close()
