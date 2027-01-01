"""Turn controls and UI against synthetic events and an isolated app-server fixture."""
import io
import json
import os
import queue
import threading
import unittest
from unittest.mock import Mock, patch

import chat_state
import live_control as live
import test_live_tasks
import test_workspace
import test_queue_projects
import workspace as w
from codex_bridge import Codex
from test_transport import ResponsesFixture


def question():
    return dict(id="screen", header="Layout", question="How should we handle a small screen?",
                options=[dict(label="Compact (Recommended)",description="Use compact controls."),
                         dict(label="Legacy", description="Keep existing controls.")])


def extra_reply(handler):
    """Respond with one synthetic tool call, one ordinary message, then a compaction."""
    index = len(handler.server.requests)
    if index == 1:
        return ResponsesFixture.original(handler)
    if handler.path != '/v1/responses' or handler.headers.get('Authorization') != 'Bearer sk-local-test':
        handler.send_error(403)
        return
    data = json.loads(handler.rfile.read(int(handler.headers['Content-Length'])))
    handler.server.requests.append(data)
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.end_headers()
    if index == 0:
        item = dict(type="function_call", name="request_user_input", namespace="message_user",
                    call_id="call_question", id="fc_01", arguments=json.dumps(dict(questions=[question()])))
    else:
        item = dict(type="compaction", id="cmp_test", encrypted_content="synthetic_compacted_item")
    result = dict(id="resp_test", object="response", status="completed", output=[item],
                  model=data["model"], usage=dict(input_tokens=12,output_tokens=1,total_tokens=13))
    for i, event in enumerate([
            dict(type="response.created",response=dict(result,status="in_progress",output=[])),
            dict(type="response.output_item.added",output_index=0,item=item),
            dict(type="response.output_item.done",output_index=0,item=item),
            dict(type="response.completed",response=result)]):
        event["sequence_number"] = i
        handler.wfile.write(("event: "+event["type"]+"\ndata: "+json.dumps(event)+"\n\n").encode())
    handler.wfile.flush()


@unittest.skipUnless(os.environ.get("CC_TEST_CLIENT") == "1", "Requires the local Codex CLI")
class Transport(unittest.TestCase):
    def test_steer_reaches_the_running_turn_without_restarting(self):
        fixture = test_live_tasks.LocalTransport()
        with fixture.fixture() as (ws, server, folder), patch.object(w.Codex, "limits", return_value=dict(
                windows=[dict(left=80,minutes=300)], allowed=True, exhausted=False)):
            server.requests = []
            chat = ws.chat
            chat.select(folder)
            ws.send_message(chat.ident, "An original instruction")
            self.assertTrue(server.started.wait(30), chat.note)
            run = ws.active
            self.assertTrue(run.turn)
            delivery = live.steer(ws, run, chat.ident, run.turn, "A live update")
            fixture.wait(ws, lambda: delivery.finished)
            self.assertTrue(delivery.accepted, delivery.state)
            self.assertIs(run, ws.active)
            self.assertIn(("You", "A live update"), chat.messages)
            server.release_stream.set()
            server.finish.set()
            run.worker.join(35)
            self.assertFalse(ws.active or chat.note, chat.note)
            self.assertEqual(chat.last, run.turn)
            self.assertTrue(any(t.get("name") == "request_user_input" for ns in server.requests[0]["tools"]
                                for t in ns.get("tools", [ns])),
                            [t.get("name") for t in server.requests[0]["tools"]])
            self.assertTrue(all(source == "codex" for source in server.sources))

    def test_after_reply_runs_once_with_included_allowance(self):
        fixture = test_live_tasks.LocalTransport()
        with fixture.fixture() as (ws, server, folder), patch.object(w.Codex, "limits", return_value=dict(
                windows=[dict(left=80,minutes=300)], allowed=True, exhausted=False)):
            server.requests = []
            ws.chat.select(folder)
            ws.send_message(ws.chat.ident, "First", mode="assistant")
            self.assertTrue(server.started.wait(30), ws.chat.note)
            first = ws.active
            live.defer(ws, first, ws.chat.ident, first.turn, "Second", "")
            server.release_stream.set()
            server.finish.set()
            first.worker.join(35)
            ws.worker.join(35)
            self.assertFalse(ws.active or ws.chat.note, ws.chat.note)
            self.assertEqual(server.sources, ["codex", "codex"])
            self.assertEqual([text for role,text in ws.chat.messages if role == "You"], ["First","Second"])
            self.assertEqual(ws.chat.thread, first.job["thread"])
            self.assertNotEqual(ws.chat.last, first.turn)

    def test_chat_steers_a_running_queue_task_without_new_writer_or_payment(self):
        fixture = test_live_tasks.LocalTransport()
        with fixture.fixture() as (ws, server, folder):
            server.requests = []
            job = fixture.start(ws, server, folder)
            run = ws.active
            ws.chat.select(thread=job["thread"])
            fixture.wait(ws, lambda: not ws.chat.loading)
            self.assertIs(live.current_run(ws), run)
            self.assertTrue(ws.chat.view()["following"])
            text = "Keep the narrow window layout"
            delivery = live.steer(ws, run, ws.chat.ident, run.turn, text)
            fixture.wait(ws, lambda: delivery.finished)
            self.assertTrue(delivery.accepted, delivery.state)
            self.assertIs(ws.active, run)
            self.assertEqual(ws.chat.view()["messages"].count(("You", text)), 1)
            server.release_stream.set()
            server.finish.set()
            run.worker.join(35)
            self.assertFalse(ws.active)
            self.assertEqual(job["state"], "Done", job.get("outcome"))
            self.assertEqual((job["runs"], run.turn, ws.chat.thread), (1, ws.chat.last, job["thread"]))
            self.assertEqual(ws.chat.messages.count(("You", text)), 1)
            self.assertTrue(all(source == "codex" for source in server.sources))
            self.assertTrue(any(text in json.dumps(r["input"]) for r in server.requests[1:]))
            timing = chat_state.load_timing(ws, job["profile"], job["thread"], run.turn)
            self.assertEqual(timing, (ws.chat.started_at, ws.chat.ended_at, ws.chat.wait_seconds))
            self.assertNotIn(text, chat_state.account_file(ws, "timing").read_text())

    def test_plan_question_round_trip_and_explicit_compaction(self):
        fixture = test_live_tasks.LocalTransport()
        with (patch.object(ResponsesFixture, "original", ResponsesFixture.do_POST, create=True),
              patch.object(ResponsesFixture, "do_POST", extra_reply),
              fixture.fixture() as (ws, server, folder), patch.object(w.Codex, "limits", return_value=dict(
                windows=[dict(left=80,minutes=300)], allowed=True, exhausted=False))):
            server.requests = []
            ws.chat.select(folder)
            server.finish.set()
            server.release_stream.set()
            ws.send_message(ws.chat.ident, "Clarify the task", mode="plan")
            run = ws.active
            fixture.wait(ws, lambda: run.activity.pending or not ws.active, 30)
            self.assertTrue(run.activity.pending, (ws.chat.note, run.activity))
            self.assertIn("Planning only", json.dumps(server.requests[0]))
            self.assertFalse(any(t.get("type") == "web_search" for t in server.requests[0]["tools"]))
            request = next(iter(run.activity.pending.values()))
            self.assertEqual(request.questions["screen"]["title"], "Layout")
            self.assertTrue(request.questions["screen"]["other"])
            live.answer(run, request, {"screen":"Legacy"})
            run.worker.join(30)
            self.assertFalse(ws.active or ws.chat.note, ws.chat.note)
            self.assertTrue(any(i.get("type")=="function_call_output" and "Legacy" in str(i)
                                for i in server.requests[1]["input"]))
            messages = ws.chat.messages.copy()
            live.compact(ws, ws.chat.ident, ws.chat.thread)
            ws.worker.join(40)
            self.assertFalse(ws.active)
            self.assertTrue(live.last_activity(ws).compacted, ws.chat.note)
            self.assertEqual(ws.chat.messages, messages)

def request(run, key="one", *, prompt=None, **params):
    fields = dict(threadId=run.job["thread"], turnId=run.turn, isBlocking=True,
                  questions=[prompt or question()])
    fields.update(params)
    return dict(method="item/tool/requestUserInput", id=key, params=fields)


def accepted(delivery, turn="now"):
    return dict(id=delivery.key, result=dict(turnId=turn))


class Controls(unittest.TestCase):
    def setUp(self):
        self.fixture = test_workspace.QueueTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.ws = ws = self.fixture.ws
        self.job = ws.jobs[0]
        self.job.update(thread="chat")
        self.fixture.schedule(True)
        self.run = ws.active
        self.run.client = Mock()
        self.run.turn = "now"
        self.chat = ws.chat
        self.chat.reset(self.fixture.folder, "chat")
        self.chat.ready = True
        self.target = ws, self.run, self.chat.ident, self.run.turn

    def test_matching_queue_steer_with_no_turn_start_and_one_ack(self):
        before = self.ws.file.read_bytes()
        delivery = live.steer(*self.target, "Amend task")
        delivery.writer.join(2)
        outgoing, = self.run.client.send.call_args.args
        self.assertEqual(outgoing["method"], "turn/steer")
        self.assertEqual(outgoing["params"]["expectedTurnId"], "now")
        self.assertEqual(outgoing["params"]["threadId"], "chat")
        self.assertNotIn("sandboxPolicy", outgoing["params"])
        self.assertNotIn("payment", outgoing["params"])
        self.assertFalse(delivery.accepted)
        self.assertFalse(self.run.chat_rows)
        with self.assertRaises(ValueError):
            live.steer(*self.target, "Race")
        self.run.activity.receive(self.run, dict(id="unexpected", result=dict(turnId="now")))
        self.assertFalse(delivery.finished)
        self.run.activity.receive(self.run, accepted(delivery))
        self.run.activity.receive(self.run, accepted(delivery))
        self.assertEqual(self.run.chat_rows, [("You","Amend task")])
        self.assertEqual(self.ws.file.read_bytes(), before)
        self.assertTrue(delivery.finished and delivery.accepted)
        self.run.client.call.assert_not_called()

    def test_blocked_pipe_never_ties_up_workspace_and_uncertain_send_cannot_repeat(self):
        entered, release = threading.Event(), threading.Event()
        def blocked_write(payload):
            entered.set()
            release.wait(5)
            raise BrokenPipeError
        self.run.client.send.side_effect = blocked_write
        self.addCleanup(release.set)
        delivery = live.steer(*self.target, "Possibly sent")
        self.assertTrue(entered.wait(1))
        self.assertTrue(delivery.writer.is_alive())
        self.assertTrue(self.ws.lock.acquire(timeout=1))
        self.ws.lock.release()
        release.set()
        delivery.writer.join(2)
        self.assertTrue(delivery.finished and self.run.activity.uncertain)
        self.assertFalse(delivery.accepted or live.can_steer(self.run) or live.can_defer(self.run))
        with self.assertRaises(ValueError):
            live.steer(*self.target, "Possibly sent")
        self.run.client.send.assert_called_once()

    def test_no_live_send_on_paid_without_confirmation_wrong_session_folder_turn_or_block(self):
        def reject():
            with self.assertRaises(ValueError):
                live.steer(*self.target, "Do not send")
        for field, value in (("ident","changed"),("thread","other"),("profile","other"),("folder","other"),
                             ("failed",True)):
            with self.subTest(field=field), patch.object(self.chat,field,value):
                reject()
        for field, value in (("turn","new"),("cancelled",True),("post",True),("hold","Reserve"),
                             ("source","api"),("client",None)):
            with self.subTest(field=field), patch.object(self.run,field,value):
                reject()
        with patch.dict(self.ws.limits, allowed=False):
            reject()
        self.run.client.send.assert_not_called()

    def test_request_dashboard_does_not_answer_automatically(self):
        run = self.run
        q = dict(question(), isOther=True)
        run.request(request(run, prompt=q))
        self.assertIn("waitingSince", self.job)
        self.assertFalse(self.ws.approvals)
        run.client.send.assert_not_called()
        obj = run.activity.pending["one"]
        live.answer(run, obj, {"screen": "Different screen"})
        self.assertNotIn("waitingSince", self.job)
        self.assertFalse(run.activity.pending)
        run.client.send.assert_called_once_with(dict(id="one", result=dict(
            answers=dict(screen=dict(answers=["Different screen"])))))
        with self.assertRaises(ValueError):
            live.answer(run, obj, {"screen":"Legacy"})
        self.assertNotIn("Different screen", self.ws.file.read_text())

    def test_live_queue_messages_keep_their_own_timestamps_after_completion(self):
        run, c = self.run, self.chat
        self.job["startedAt"] = 100
        with patch("live_control.time.time", return_value=102) as now:
            run.append_queue_message("You", "Initial request")
            delivery = live.steer(*self.target, "A correction")
            delivery.writer.join(2)
            now.return_value = 121
            run.activity.receive(run, accepted(delivery))
            now.return_value = 150
            run.append_queue_message("Codex", "All done")
            observed = c.view()
            self.assertEqual(observed["times"], [102, 121, 150])
            now.return_value = 152
            c.finish_queue(run)
            self.ws.end_run(run)
        self.assertEqual(c.view()["times"], observed["times"])
        self.assertEqual(c.view()["messages"], observed["messages"])
        self.assertEqual(c.ended_at, 152)

    def test_direct_chat_counts_overlapping_approval_and_question_only_once(self):
        ws, c = self.ws, self.chat
        self.job["state"] = "Done"
        ws.active = None
        with patch("live_control.time.time", return_value=100) as now:
            ws.send_message(c.ident, "Initial question")
            run = ws.active
            run.client, run.turn = Mock(), "active"
            now.return_value = 105
            run.request(request(run))
            now.return_value = 110
            def respond_later(timeout):
                now.return_value = 115
                live.answer(run, run.activity.pending["one"], {"screen":"Legacy"})
                self.assertTrue(c.view()["waiting"])
                self.assertEqual(c.view()["waitSeconds"], 10)
                now.return_value = 120
                return False
            with patch("workspace.threading.Event") as event:
                event.return_value.wait.side_effect = respond_later
                self.assertFalse(run.approve("Test", "Review a local action"))
            self.assertFalse(c.view()["waiting"])
            self.assertEqual(c.view()["waitSeconds"], 15)
            now.return_value = 125
            run.request(request(run, key="next", isBlocking=False))
            now.return_value = 130
            run.activity.close(run)
            ws.end_run(run)
            final = c.view()
            self.assertEqual(final["endedAt"] - final["startedAt"], 30)
            self.assertEqual(final["waitSeconds"], 15)
            self.assertFalse(final["waiting"])

    def test_local_timer_restores_only_for_matching_profile_thread_and_turn(self):
        ws, c = self.ws, self.chat
        self.job["state"] = "Done"
        ws.active = None
        with patch("live_control.time.time", return_value=1000) as now:
            ws.send_message(c.ident, "Never save this prompt")
            run = ws.active
            run.job.update(sent=True, approvalSeconds=11)
            run.turn = c.last = "latest-turn"
            now.return_value = 1030
            ws.end_run(run)
        saved = chat_state.account_file(ws, "timing").read_text()
        for secret in ["Never save this prompt", "latest-turn", self.fixture.folder, "ChatGPT", "chat"]:
            self.assertNotIn(secret, saved)
        self.assertIsNone(chat_state.load_timing(ws, "other", "chat", "latest-turn"))
        self.assertIsNone(chat_state.load_timing(ws, c.profile, "other", "latest-turn"))
        second = w.Workspace()
        other = second.chat
        other.reset(self.fixture.folder, "chat")
        old = dict(id="latest-turn", status="completed", startedAt=1005, completedAt=1025)
        other._merge({}, dict(data=[old]))
        self.assertEqual((other.started_at, other.ended_at, other.wait_seconds), (1000, 1030, 11))
        new = dict(id="elsewhere", status="completed", startedAt=1100, completedAt=1110)
        other._merge({}, dict(data=[new]), refresh=True)
        self.assertEqual((other.started_at, other.ended_at, other.wait_seconds), (1100, 1110, None))
        chat_state.forget_threads(second, other.profile, {"chat"})
        self.assertIsNone(chat_state.load_timing(second, other.profile, "chat", "latest-turn"))

    def test_timer_data_bounded_and_corrupt_or_unwritable_file_cannot_replay_a_turn(self):
        ws, job = self.ws, self.job
        profile = job["profile"]
        with patch("chat_state.TIMING_LIMIT", 2):
            for thread in ["first", "second", "third"]:
                chat_state.save_timing(ws, dict(job, thread=thread, startedAt=100), "id", 110, 2)
        self.assertIsNone(chat_state.load_timing(ws, profile, "first", "id"))
        self.assertEqual(chat_state.load_timing(ws, profile, "second", "id"), (100, 110, 2))
        path = chat_state.account_file(ws, "timing")
        records = json.loads(path.read_text())
        records[chat_state.key_id(profile, "third")]["wait"] = 200
        path.write_text(json.dumps(records))
        self.assertIsNone(chat_state.load_timing(ws, profile, "third", "id"))
        path.write_text("invalid")
        self.assertIsNone(chat_state.load_timing(ws, profile, "second", "id"))
        ws.active = None
        self.job["state"] = "Done"
        ws.send_message(self.chat.ident, "One message")
        run = ws.active
        run.job["sent"] = True
        run.turn = "turn"
        with patch("chat_state.atomic_json", side_effect=OSError):
            ws.end_run(run)
        self.assertFalse(ws.active or self.chat.busy)
        self.assertIn("timer", self.chat.note)

    def test_question_rejects_unsupported_secret_missing_or_revoked_answers(self):
        run = self.run
        for bad in [request(run, threadId="different"), request(run, turnId="another"),
                    request(run, prompt=dict(question(),isSecret=True)),
                    request(run, questions=[question(),question()]), request(run, questions=[])]:
            run.request(bad)
            self.assertIn("error",run.client.send.call_args.args[0])
            self.assertFalse(run.activity.pending)
        run.client.send.reset_mock()
        run.request(request(run,isBlocking=False))
        self.assertNotIn("waitingSince", self.job)
        obj = run.activity.pending["one"]
        for values in [{}, {"screen":"Not listed"}]:
            with self.assertRaises(ValueError):
                live.answer(run, obj, values)
        run.activity.resolve(run,"one")
        with self.assertRaises(ValueError):
            live.answer(run, obj, {"screen":"Legacy"})
        run.client.send.assert_not_called()

    def test_plan_question_resolution_usage_and_activity_filtered_to_turn(self):
        run = self.run
        def event(method, **params):
            return dict(method=method,params=dict({"threadId":"chat","turnId":"now"}, **params))
        item = dict(id="command",type="commandExecution",command="test --token sk-neverdisplaythis")
        run.client.events.get.side_effect = [
            request(run), event("serverRequest/resolved", requestId="one"),
            event("turn/plan/updated", plan=[dict(step="First",status="completed"),
                      dict(step="Next",status="inProgress"),dict(step="Bad",status="unknown")]),
            event("turn/plan/updated", threadId="elsewhere",plan=[]),
            event("thread/tokenUsage/updated",tokenUsage=dict(last=dict(totalTokens=82),
                  total=dict(totalTokens=300),modelContextWindow=100)),
            event("thread/tokenUsage/updated",turnId="wrong",tokenUsage={}),
            event("item/started", item=item),
            event("item/completed", item=dict(item,status="failed",durationMs=3100,exitCode=2)),
            event("item/completed", item=dict(id="file",type="fileChange",
                  changes=[dict(kind="update",path="file.py")])),
            event("turn/completed",turn=dict(id="now",status="completed"))]
        self.assertEqual(run.watch()[0],"Done")
        self.assertFalse(run.activity.pending)
        self.assertNotIn("waitingSince",self.job)
        self.assertEqual((len(run.activity.plan),run.activity.usage),(2,(82,100)))
        self.assertEqual(self.job["plan"], run.activity.plan)
        command, files = run.activity.timeline
        self.assertNotIn("neverdisplaythis", command["detail"])
        self.assertEqual((command["status"],command["code"],command["duration"]),("Failed","Exit 2",3.1))
        self.assertIn("file.py",files["detail"])
        run.activity.observe("thread/compacted",{})
        self.assertEqual(run.activity.usage,())
        self.assertTrue(run.activity.compacted)

    def test_activity_uses_observed_test_counts_and_discards_raw_output(self):
        data = self.run.activity
        data.action(dict(type="commandExecution", command="python3 -m unittest",
                         status="completed", exitCode=0, id="a",
                         aggregatedOutput="Private value\nRan 12 tests in 1.7 seconds"), True)
        data.action(dict(type="commandExecution", command="bash -lc './check'", status="failed",
                         exitCode=3, id="b", aggregatedOutput="internal detail 4 failed, 3 passed"),
                    True, "./check")
        data.action(dict(type="fileChange", id="c", changes=[dict(kind=dict(type="add"), path="new.py")]), True)
        first, second, files = data.timeline
        self.assertEqual(first["title"], "Test command")
        self.assertIn("Ran 12 tests", first["code"])
        self.assertEqual(first["status"], "completed")
        self.assertEqual(second["title"], "Project test")
        self.assertIn("Exit 3", second["code"])
        self.assertIn("4 failed", second["code"])
        self.assertIn("Added new.py", files["detail"])
        self.assertNotIn("Private value", str(data.timeline))
        self.assertNotIn("internal detail", str(data.timeline))

    def test_late_deliveries_preserve_draft_and_use_separate_reply_channel(self):
        delivery = live.steer(*self.target, "Retain this")
        delivery.writer.join(2)
        client = Codex.__new__(Codex)
        client.events = queue.Queue()
        client.incoming = queue.Queue()
        ack = dict(id="reserve-1", result={})
        payload = [accepted(delivery), ack, dict(method="thread/compacted",params={})]
        client.proc = Mock(stdout=io.StringIO("\n".join(map(json.dumps,payload))))
        client._read()
        self.assertEqual(client.incoming.get_nowait(),ack)
        self.assertIsNone(client.incoming.get_nowait())
        self.assertEqual(client.events.get_nowait(),dict(method="local/steerReply",params=accepted(delivery)))
        self.assertEqual(client.events.get_nowait(),payload[-1])
        self.run.activity.close(self.run)
        self.run.activity.receive(self.run,accepted(delivery))
        self.assertTrue(delivery.finished)
        self.assertFalse(delivery.accepted)
        self.assertFalse(self.run.chat_rows)

    def test_next_turn_uses_queue_rules_with_revision_checks(self):
        job = self.job
        live.defer(*self.target,"Later","")
        self.assertEqual(job["nextSettings"]["instructions"],"Later")
        self.assertNotIn("instructions", job)
        with self.assertRaises(ValueError):
            live.defer(*self.target,"Overwrite","")
        live.defer(*self.target,"Updated","Later")
        live.defer(*self.target,"","Updated")
        self.assertFalse(live.pending_text(self.run))
        self.fixture.rules("reserve")
        with self.assertRaises(ValueError):
            live.defer(*self.target,"Do not switch routes","")

    def test_manual_compaction_refuses_busy_held_and_paid_only_chats(self):
        ws, c = self.ws, self.chat
        with self.assertRaises(ValueError):
            live.compact(ws,c.ident,c.thread)
        ws.active = None
        with self.assertRaises(ValueError):
            live.compact(ws,c.ident,c.thread)
        self.job["state"] = "Done"
        self.fixture.rules("api_only")
        with self.assertRaises(ValueError):
            live.compact(ws,c.ident,c.thread)
        self.fixture.rules("never")
        live.compact(ws,c.ident,c.thread)
        self.assertTrue(ws.active.job["compact"])
        self.assertEqual(ws.active.job["chatMode"], "assistant")
        self.assertFalse(c.pending or c.can_reuse_payment())

    def test_stopped_followup_never_restarts(self):
        ws, c = self.ws, self.chat
        ws.active = None
        self.job["state"] = "Done"
        ws.send_message(c.ident, "First")
        run = ws.active
        run.client, run.turn = Mock(), "turn"
        live.defer(ws,run,c.ident,run.turn,"Safe draft","")
        run.cancelled = True
        c.last = run.turn
        run.activity.close(run)
        ws.end_run(run)
        live.finish_deferred(run, "Done")
        self.assertIsNone(ws.active)
        self.assertEqual(live.held_draft(ws).text, "Safe draft")
        self.assertNotIn("Safe draft", ws.file.read_text())

    def test_fresh_reserve_recheck_after_automatic_followup_dispatch(self):
        ws, c = self.ws, self.chat
        ws.active = None
        self.job["state"] = "Done"
        ws.settings["reserve"] = 20
        ws.send_message(c.ident, "Initial", mode="development")
        run = ws.active
        run.client, run.turn, c.last = Mock(), "turn", "turn"
        live.defer(ws, run, c.ident, run.turn, "Next", "")
        run.activity.close(run)
        ws.end_run(run)
        live.finish_deferred(run, "Done")
        followup = ws.active
        self.assertTrue(followup.job["afterReply"])
        self.assertTrue(c.view()["afterReply"])
        self.assertEqual(followup.job["payment"], "codex")
        new_limits = dict(allowed=True, exhausted=False, windows=[dict(left=20)])
        with patch.object(w, "Codex") as codex:
            client = codex.return_value
            client.account_type.return_value = "chatgpt"
            client.limits.return_value = new_limits
            followup.execute()
            client.start.assert_not_called()
            client.authenticate_paid.assert_not_called()
            client.call.assert_not_called()
        self.assertFalse(ws.active or c.busy)
        self.assertEqual(c.unsent, "Next")
        self.assertIn("reserve", c.note)
        self.assertTrue(c.view()["afterReply"])
        ws.send_message(c.ident, "Manual")
        self.assertFalse(c.view()["afterReply"])


class ChatControls(test_queue_projects.DesktopCase):
    def setUp(self):
        super().setUp()
        self.home.open_chat(thread="thread")
        self.c = self.ws.chat
        self.c.loading = False
        self.c.ready = True
        self.c.last = "now"
        self.ws.change(dict(op="add",folder=self.case.folder,thread="thread",title="Turn",
                            prompt="Question",auto=False,pc=False))
        job = self.ws.jobs[0]
        job.update(state="Running",runs=1,source="codex")
        self.run = self.ws.active = w.Run(self.ws, job)
        self.run.client, self.run.turn = Mock(), "now"
        self.tools = self.page.live_tools
        self.refresh()

    def tearDown(self):
        self.ws.active = None

    def test_busy_send_and_stop_with_live_ack_and_no_draft_loss(self):
        self.page.prompt.setPlainText("A correction")
        self.assertTrue(self.page.send.isVisible() and self.page.send.isEnabled())
        self.assertTrue(self.page.stop.isVisible())
        self.page.send.click()
        self.assertFalse(self.page.send.isEnabled())
        self.assertEqual(self.page.prompt.toPlainText(),"A correction")
        self.assertTrue(self.run.activity.sending)
        self.run.activity.sending.writer.join(2)
        self.page.prompt.setPlainText("A new draft")
        self.run.activity.receive(self.run,accepted(self.run.activity.sending))
        self.tools.check_delivery()
        self.case.pump()
        self.assertEqual(self.page.prompt.toPlainText(),"A new draft")
        self.assertIn("A correction", self.page.log.toPlainText())
        self.assertFalse(self.run.cancelled)
        self.page.stop.click()
        self.assertTrue(self.run.cancelled)

    def begin_pending_steer(self):
        self.ws.settings["persistDrafts"] = True
        self.page.prompt.setPlainText("Queued correction")
        self.page.flush_drafts()
        self.page.send.click()
        self.tools.timer.stop()
        delivery = self.run.activity.sending
        delivery.writer.join(2)
        self.assertEqual(chat_state.load_drafts(self.ws, self.profile)["thread"], delivery.text)
        return delivery

    def test_steering_ack_queued_during_slow_command_approval_is_processed_once(self):
        r, ws = self.run, self.ws
        r.client.events = events = queue.Queue()
        events.put(dict(id=902, method="item/commandExecution/requestApproval",
                        params=dict(threadId="thread", turnId="now", command="Example", itemId="one")))
        waiting = threading.Event()
        original = r.activity.question_wait
        def mark_wait(run):
            original(run)
            waiting.set()

        outcome = []
        watcher = threading.Thread(target=lambda: outcome.append(r.watch()), daemon=True)
        with patch.object(r.activity, "question_wait", side_effect=mark_wait):
            watcher.start()
            try:
                self.assertTrue(waiting.wait(2))
                d = self.begin_pending_steer()
                events.put(dict(method="local/steerReply", params=accepted(d)))
                # Simulate 45 seconds reviewing the approval. The turn reader
                # cannot consume the queued acknowledgement until we respond.
                self.assertIsNotNone(d.approval_started)
                d.approval_started -= 45
                d.deadline -= 45
                self.tools.check_delivery()
                self.assertFalse(d.finished or self.page.send.isEnabled())
                self.assertEqual(self.page.prompt.toPlainText(), d.text)
                self.assertEqual(r.client.send.call_count, 1)
            finally:
                if ws.approvals:
                    ws.change(dict(op="answer", id=next(iter(ws.approvals)), allow=False))
                events.put(dict(method="turn/completed",
                                params=dict(threadId="thread", turn=dict(id="now", status="completed"))))
                watcher.join(2)
        self.assertEqual(outcome[0][0], "Done")
        self.assertTrue(d.accepted)
        self.assertIsNone(d.approval_started)
        self.assertFalse(d.timed_out())
        self.tools.check_delivery()
        self.assertFalse(self.page.prompt.toPlainText() or chat_state.load_drafts(ws, self.profile))
        self.assertEqual(r.chat_rows.count(("You", d.text)), 1)
        self.assertEqual(r.client.send.call_count, 2)
        r.client.send.assert_called_with(dict(id=902, result=dict(decision="decline")))

    def test_approval_after_send_does_not_consume_the_remaining_ack_window(self):
        r, ws = self.run, self.ws
        d = self.begin_pending_steer()
        with ws.lock:
            ws.approvals["local"] = dict(owner=r, blocksReader=True)
            r.activity.question_wait(r)
            d.deadline = d.approval_started + 7
            d.approval_started -= 35
            d.deadline -= 35
            self.tools.check_delivery()
            ws.approvals.clear()
            r.activity.question_wait(r)
        self.tools.check_delivery()
        self.assertFalse(d.finished or d.timed_out())
        with ws.lock:
            # An unrelated approval or a non-blocking event reader must not
            # suppress a real timeout. Only one send may have been attempted.
            ws.approvals["other"] = dict(owner=object(), blocksReader=True)
            ws.approvals["desktop"] = dict(owner=r, blocksReader=False)
            r.activity.question_wait(r)
            ws.approvals.clear()
            d.deadline = 0
        self.tools.check_delivery()
        self.assertTrue(d.finished and r.activity.uncertain)
        self.assertFalse(d.accepted or self.page.send.isEnabled())
        self.assertEqual(self.page.prompt.toPlainText(), d.text)
        self.assertEqual(chat_state.load_drafts(ws, self.profile)["thread"], d.text)
        r.client.send.assert_called_once()

    def test_ack_after_leaving_queue_chat_removes_only_its_saved_text(self):
        d = self.begin_pending_steer()
        self.page.select()
        other = self.page.last_draft
        self.page.prompt.setPlainText(d.text)
        self.page.flush_drafts()
        self.assertEqual(self.page.drafts["thread"], d.text)
        self.run.activity.receive(self.run, accepted(d))
        self.tools.check_delivery()
        self.assertEqual(self.page.prompt.toPlainText(), d.text)
        self.assertEqual(chat_state.load_drafts(self.ws, self.profile), {other:d.text})
        self.assertNotIn("thread", self.page.drafts)
        self.page.select(thread="thread")
        self.assertEqual(self.page.prompt.toPlainText(), "")
        self.assertEqual(self.run.chat_rows.count(("You", d.text)), 1)
        self.run.client.send.assert_called_once()

    def test_ack_after_queue_chat_reload_clears_matching_text_and_keeps_new_edits(self):
        d = self.begin_pending_steer()
        self.page.select(thread="thread")
        self.run.activity.receive(self.run, accepted(d))
        self.tools.check_delivery()
        self.assertFalse(self.page.prompt.toPlainText() or chat_state.load_drafts(self.ws, self.profile))
        self.c.loading, self.c.ready = False, True
        self.refresh()
        d = self.begin_pending_steer()
        self.page.prompt.setPlainText("New edit")
        self.page.select()
        self.run.activity.receive(self.run, accepted(d))
        self.tools.check_delivery()
        self.assertEqual(self.page.drafts["thread"], "New edit")
        self.assertEqual(chat_state.load_drafts(self.ws, self.profile)["thread"], "New edit")

    def test_ack_timer_after_profile_switch_leaves_same_thread_in_other_profile_alone(self):
        d = self.begin_pending_steer()
        chat_state.write_drafts(self.ws, self.other, {"thread":d.text})
        self.run.activity.receive(self.run, accepted(d))
        self.run.job["state"] = "Done"
        self.ws.end_run(self.run)
        self.ws.change(dict(op="settings", profile=self.other, apps=[], mode="ask",
                            notify=False, screen=False, input=False))
        self.refresh()
        self.assertEqual(self.page.profile, self.other)
        self.tools.check_delivery()
        self.assertEqual(self.page.drafts.get("thread"), d.text)
        self.assertEqual(chat_state.load_drafts(self.ws, self.other), {"thread":d.text})
        self.assertNotIn("thread", self.page.profile_drafts[self.profile][0])
        self.assertFalse(chat_state.load_drafts(self.ws, self.profile))

    def test_rejected_steer_after_leaving_queue_chat_keeps_original_draft(self):
        d = self.begin_pending_steer()
        self.page.select()
        self.page.flush_drafts()
        self.run.activity.receive(self.run, dict(id=d.key, error=dict(message="unsupported")))
        self.tools.check_delivery()
        self.assertEqual(self.page.drafts["thread"], d.text)
        self.assertEqual(chat_state.load_drafts(self.ws, self.profile)["thread"], d.text)
        self.page.select(thread="thread")
        self.assertEqual(self.page.prompt.toPlainText(), d.text)

    def test_rejected_send_and_stale_turn_keep_draft(self):
        self.page.prompt.setPlainText("Do not lose me")
        self.page.send.click()
        delivery = self.run.activity.sending
        delivery.writer.join(2)
        self.run.activity.receive(self.run,dict(id=delivery.key,error=dict(message="unsupported")))
        self.tools.check_delivery()
        self.assertEqual(self.page.prompt.toPlainText(),"Do not lose me")
        self.ws.active = None
        self.page.submit()
        self.assertFalse(self.ws.active)
        self.assertEqual(self.page.prompt.toPlainText(),"Do not lose me")
        self.assertEqual(self.run.client.send.call_count,1)

    def test_paid_draft_is_editable_and_recoverable_without_dispatch(self):
        from live_ui import FollowUp
        from PySide6.QtWidgets import QMenu
        self.run.source = "api"
        before = self.ws.file.read_bytes()
        self.page.prompt.setPlainText("A separate follow-up")
        menu = QMenu(self.page)
        self.addCleanup(menu.deleteLater)
        self.tools.populate(menu)
        hold = next(a for a in menu.actions() if a.text().startswith("Hold draft"))
        with patch("live_ui.message", return_value=True):
            hold.trigger()
        self.assertFalse(self.page.prompt.toPlainText())
        self.assertEqual(live.pending_text(self.run), "A separate follow-up")
        editor = FollowUp(self.home, self.run)
        self.addCleanup(editor.deleteLater)
        editor.edit.setPlainText("Updated follow-up")
        editor.apply()
        self.assertEqual(self.run.activity.staged, "Updated follow-up")
        editor = FollowUp(self.home, self.run)
        self.addCleanup(editor.deleteLater)
        editor.discard()
        self.assertFalse(live.pending_text(self.run))
        self.page.prompt.setPlainText("Only when requested")
        with patch("live_ui.message", return_value=True):
            self.tools.queue_after(draft_only=True)
        self.run.activity.close(self.run)
        self.ws.end_run(self.run)
        self.refresh()
        self.assertIn("Held draft", self.tools.button.text())
        self.assertFalse(self.page.prompt.toPlainText() or self.ws.active)
        self.tools.restore(live.held_draft(self.ws))
        self.assertEqual(self.page.prompt.toPlainText(), "Only when requested")
        self.assertIsNone(live.held_draft(self.ws))
        self.assertFalse(self.run.activity.after)
        self.assertEqual(before, self.ws.file.read_bytes())
        self.run.client.send.assert_not_called()
        self.run.client.call.assert_not_called()

    def stage_paid_draft(self):
        self.ws.settings["persistDrafts"] = True
        self.run.source = "api"
        self.page.prompt.setPlainText("Hold for manual review")
        self.page.flush_drafts()
        with patch("live_ui.message", return_value=True):
            self.tools.queue_after(draft_only=True)
        self.run.activity.close(self.run)
        self.ws.end_run(self.run)
        self.refresh()
        held = live.held_draft(self.ws)
        self.assertEqual(held.text, "Hold for manual review")
        self.assertNotIn(held.text, self.ws.file.read_text())
        self.assertFalse(chat_state.load_drafts(self.ws, self.profile))
        return held

    def test_held_followup_survives_queue_rerun_and_activity_eviction(self):
        from PySide6.QtWidgets import QMenu
        held = self.stage_paid_draft()
        ws = self.ws
        rerun = ws.active = w.Run(ws, self.run.job)
        rerun.client, rerun.turn, self.c.last = Mock(), "later", "later"
        self.refresh()
        self.assertIs(live.last_activity(ws), rerun.activity)
        self.assertIn("Held draft", self.tools.button.text())
        self.assertFalse(live.can_defer(rerun))
        for draft_only in (True, False):
            with self.assertRaisesRegex(ValueError, "Restore"):
                live.defer(ws, rerun, self.c.ident, "later", "Overwrite", "", draft_only=draft_only)
        rerun.activity.close(rerun)
        ws.end_run(rerun)
        ws.recent_turns.clear()
        self.refresh()
        self.assertIsNone(live.last_activity(ws))
        self.assertIn("Held draft", self.tools.button.text())
        menu = QMenu(self.page)
        self.addCleanup(menu.deleteLater)
        self.tools.populate(menu)
        restore = next(a for a in menu.actions() if a.text().startswith("Restore held"))
        self.page.prompt.setPlainText("New message")
        restore.trigger()
        self.assertIs(live.held_draft(ws), held)
        self.assertEqual(self.page.prompt.toPlainText(), "New message")
        self.page.prompt.clear()
        self.page.select()
        restore.trigger()
        self.assertFalse(self.page.prompt.toPlainText())
        self.page.select(thread="thread")
        self.assertIs(live.held_draft(ws), held)
        restore.trigger()
        self.assertEqual(self.page.prompt.toPlainText(), held.text)
        self.assertIsNone(live.held_draft(ws))
        self.assertFalse(ws.active)
        self.run.client.send.assert_not_called()
        rerun.client.send.assert_not_called()

    def test_held_draft_scoped_to_profile_folder_and_deleted_thread(self):
        from deletion import _commit
        held = self.stage_paid_draft()
        ws = self.ws
        original = self.c.folder
        self.c.folder = str(self.child)
        self.assertIsNone(live.held_draft(ws))
        self.c.folder = original
        chat_state.forget_threads(ws, self.other, {"thread"})
        self.assertIs(live.held_draft(ws), held)
        with patch.object(ws, "save", side_effect=OSError):
            warning = _commit(ws, Mock(kind="chat", profile=self.profile, ident="thread"), [], [])
        self.assertIn("storage", warning)
        self.assertFalse(ws.held_followups or ws.recent_turns)
        self.tools.restore(held)
        self.assertFalse(self.page.prompt.toPlainText())

    def test_account_loss_clears_only_its_held_drafts(self):
        held = self.stage_paid_draft()
        self.ws.lose_account(self.other)
        self.assertIs(live.held_draft(self.ws), held)
        self.ws.lose_account(self.profile)
        self.assertFalse(self.ws.held_followups)
        self.tools.restore(held)
        self.assertFalse(self.page.prompt.toPlainText())

    def test_failed_followup_restores_its_text_without_first_turn_attachments(self):
        from attachments import Attachment
        ws, c, page = self.ws, self.c, self.page
        ws.active = None
        ws.jobs[0]["state"] = "Done"
        ws.settings["reserve"] = 20
        self.refresh()
        page.add_files([Attachment("first.txt", text="For the first prompt only")])
        page.prompt.setPlainText("Original")
        page.submit()
        first = ws.active
        self.assertEqual(len(first.job["attachments"]), 1)
        self.assertTrue(page.submitted)
        first.client, first.turn, c.last = Mock(), "first", "first"
        first.job["sent"] = True
        c.pending = ""
        live.defer(ws, first, c.ident, first.turn, "Follow-up", "")
        with ws.lock:
            first.activity.close(first)
            ws.end_run(first)
            live.finish_deferred(first, "Done")
        second = ws.active
        self.assertFalse(second.job["attachments"])
        with patch.object(w, "Codex") as codex, patch.object(w, "matches", return_value=True):
            client = codex.return_value
            client.account_type.return_value = "chatgpt"
            client.limits.return_value = dict(allowed=True, exhausted=False,
                                              windows=[dict(left=15, minutes=300, reset=None)])
            second.execute()
            client.call.assert_not_called()
        self.refresh()
        self.assertTrue(c.view()["afterReply"])
        self.assertEqual(page.prompt.toPlainText(), "Follow-up")
        self.assertFalse(page.files or page.submitted or ws.active)
        original = Attachment("manual.txt", text="For this request")
        page.add_files([original])
        page.prompt.setPlainText("New manual request")
        page.submit()
        self.assertFalse(c.view()["afterReply"])
        with patch.object(w, "Codex") as codex, patch.object(w, "matches", return_value=True):
            codex.return_value.account_type.return_value = "invalid"
            ws.active.execute()
        self.refresh()
        self.assertEqual(page.files, [original])
        self.assertEqual(page.prompt.toPlainText(), "New manual request")

    def test_answer_dialog_and_dashboard(self):
        from live_ui import Answer
        self.run.request(request(self.run))
        self.refresh()
        self.assertTrue(self.home.questions.isVisible())
        self.assertIn("Questions", self.tools.button.text())
        dialog = Answer(self.home,self.run,self.run.activity.pending["one"])
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        self.case.pump()
        dialog.save_btn.click()
        self.assertTrue(dialog.error.isVisible())
        dialog.controls["screen"][0].button(1).click()
        dialog.save_btn.click()
        self.refresh()
        self.assertFalse(self.home.questions.isVisible())
        self.assertFalse(dialog.isVisible())
        self.run.client.send.assert_called_once_with(dict(id="one",result=dict(
            answers=dict(screen=dict(answers=["Legacy"])))))

    def test_open_details_and_expand_reduce(self):
        from live_ui import Details
        activity = self.run.activity
        activity.usage = (85,100)
        activity.plan = [dict(step="Inspect",status="completed"),dict(step="Apply",status="pending")]
        activity.action(dict(type="commandExecution",id="c",command="example"),False)
        self.refresh()
        self.assertIn("85%",self.tools.button.text())
        dialog = Details(self.home,activity)
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        self.case.pump()
        self.assertTrue(dialog.plan.isVisible())
        self.assertIn("Apply",dialog.plan.toPlainText())
        self.assertEqual(dialog.meter.value(),85)
        self.assertIn("example",dialog.activity.toPlainText())
        dialog.plan_header.click()
        self.assertFalse(dialog.plan.isVisible())
        dialog.detail.select(False)
        dialog.refresh()
        self.assertNotIn("example",dialog.activity.toPlainText())
        self.assertLessEqual(dialog.height(),dialog.screen().availableGeometry().height())
        dialog.reject()

    def test_busy_transcript_and_output_keep_controls_visible_at_deck_sizes(self):
        import appearance
        import time
        from outputs_ui import pane, preview_text
        from PySide6.QtWidgets import QApplication, QPushButton
        app = QApplication.instance()
        self.addCleanup(appearance.apply, app, app.property("customTheme") or "dark")
        page, win = self.page, self.case.win
        self.c.cursor = "older"
        self.c.messages = [("You", "Review the layout"), ("Codex", "**Report**\nWorking on it.")] * 12
        self.run.job["startedAt"] = time.time() - 63
        self.run.request(request(self.run, prompt=dict(question(), isOther=True)))
        self.run.activity.usage = (90, 100)
        page.proposed_note = "Always ask for local verification"
        page.prompt.setPlainText("Check the smaller window too")
        self.ws.settings["compactMode"] = True
        output = pane(page)
        self.addCleanup(output.close_pane)
        for theme in ("dark", "light"):
            appearance.apply(app, theme)
            for width, height in ((1280, 800), (1024, 640), (853, 533)):
                win.resize(width, height)
                self.refresh()
                for mode in ("regular", "output", "focus"):
                    if mode == "output":
                        preview_text(page, "```csv\nmonth,total\nJan,3\nFeb,-1\n```")
                        deadline = time.monotonic() + 4
                        while output.output is None and time.monotonic() < deadline:
                            self.case.pump()
                            time.sleep(.01)
                        self.assertIsNotNone(output.output)
                        output.chart.select(0)
                    elif mode == "focus":
                        output.close_pane()
                        page.focus.click()
                    self.refresh()
                    self.assertLessEqual(win.width(), width)
                    self.assertLessEqual(win.height(), height)
                    self.assertTrue(page.log.at_bottom())
                    for widget in (page.send, page.stop, page.prompt, page.timer_label, self.tools.button):
                        self.assertTrue(widget.isVisible())
                        self.assertTrue(widget.visibleRegion().contains(widget.rect().center()))
                    for button in page.findChildren(QPushButton):
                        if button.isVisibleTo(page):
                            self.assertGreaterEqual(button.width()+3, button.sizeHint().width(), button.text())
                page.focus.click()
                self.case.pump()

    def test_scaled_dialog_actions_and_results_fit_both_themes(self):
        import appearance
        from live_ui import Answer, Details
        from side_chat import open_side
        from PySide6.QtWidgets import QApplication, QPushButton
        app = QApplication.instance()
        self.addCleanup(appearance.apply, app, app.property("customTheme") or "dark")
        self.run.request(request(self.run, prompt=dict(question(), isOther=True)))
        self.run.activity.plan = [dict(step="Read", status="completed"), dict(step="Test", status="pending")]
        self.run.activity.usage = (90, 100)
        self.refresh()
        for theme in ("dark", "light"):
            appearance.apply(app, theme)
            answer = Answer(self.home, self.run, self.run.activity.pending["one"])
            details = Details(self.home, self.run.activity)
            side = open_side(self.page)
            for box in (answer, details, side):
                box.show()
                for width, height in ((680, 615), (572, 480)):
                    box.resize(width, height)
                    self.case.pump()
                    self.assertLessEqual(box.width(), width)
                    self.assertLessEqual(box.height(), height)
                    self.assertTrue(box.rect().contains(box.actions.geometry()))
                    for button in box.findChildren(QPushButton):
                        if button.isVisibleTo(box):
                            self.assertGreaterEqual(button.width()+3, button.sizeHint().width(), button.text())
                box.reject()
            self.assertGreaterEqual(side.output.height(), 96)
            self.assertGreaterEqual(details.activity.height(), 96)
            answer.deleteLater()
            details.deleteLater()
