"""Side conversations with disposable workspaces and a local Responses fixture."""
import json
import os
import unittest
from unittest.mock import Mock, patch

import test_live_tasks
import test_queue_projects
import test_workspace
import workspace as w
from side_session import SideRequest, SideError


def allowance(left=75):
    return dict(allowed=True, exhausted=False, windows=[dict(left=left, minutes=300)])


@unittest.skipUnless(os.environ.get("CC_TEST_CLIENT") == "1", "Requires the local Codex CLI")
class Transport(unittest.TestCase):
    def test_side_reply_stays_separate_while_main_task_continues(self):
        fixture = test_live_tasks.LocalTransport()
        with (fixture.fixture() as (ws, server, folder),
              patch.object(w.Codex, "limits", return_value=allowance())):
            server.requests = []
            server.release_stream.set()
            chat = ws.chat
            chat.select(folder)
            ws.send_message(chat.ident, "Run a private main task")
            self.assertTrue(server.started.wait(30), chat.note)
            main = ws.active
            messages = list(chat.messages)
            thread = chat.thread
            req = SideRequest(ws, chat.ident, "My separate question", "Only this selection")
            req.start()
            req.worker.join(30)
            self.assertTrue(req.done and req.success, req.note)
            self.assertEqual(req.reply, "OFFLINE_OK")
            self.assertEqual(req.tokens, 13)
            self.assertEqual(server.sources, ["codex", "codex"])
            self.assertEqual(len(server.requests), 2)
            payload = server.requests[-1]
            self.assertFalse(payload.get("tools"))
            encoded = json.dumps(payload)
            self.assertIn("Only this selection", encoded)
            self.assertIn("My separate question", encoded)
            self.assertNotIn("private main task", encoded)
            self.assertNotIn(folder, encoded)
            self.assertNotEqual(thread, req.thread)
            self.assertEqual(chat.messages, messages)
            self.assertEqual(chat.thread, thread)
            self.assertIs(main, ws.active)
            self.assertTrue(main.worker.is_alive())
            self.assertIsNone(ws.side_request)
            self.assertNotIn("My separate question", ws.file.read_text())
            server.finish.set()
            main.worker.join(30)
            self.assertFalse(ws.active or chat.note, chat.note)

    def test_stop_all_cancels_pending_side_only_request(self):
        fixture = test_live_tasks.LocalTransport()
        with (fixture.fixture() as (ws, server, folder),
              patch.object(w.Codex, "limits", return_value=allowance())):
            ws.chat.select(folder)
            req = SideRequest(ws, ws.chat.ident, "Question", "")
            req.start()
            self.assertTrue(server.started.wait(30), req.note)
            with self.assertRaises(SideError):
                SideRequest(ws, ws.chat.ident, "Next", "").start()
            server.interrupted = True
            ws.change(dict(op="stop"))
            req.worker.join(15)
            self.assertTrue(req.cancelled.is_set() and req.done, req.note)
            self.assertFalse(req.success or req.reply)
            self.assertIsNone(ws.side_request)


def supported():
    return dict(thread=dict(id="isolated", ephemeral=True), modelProvider="openai",
                isolatedDynamicTools=True, approvalPolicy="never", sandbox=dict(type="readOnly", networkAccess=False))


class SideGuards(unittest.TestCase):
    def setUp(self):
        self.fixture = test_workspace.QueueTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.ws = ws = self.fixture.ws
        ws.chat.reset(self.fixture.folder, "main")
        ws.settings.update(reserve=20)
        self.question = "Explain a private selection"
        self.request = SideRequest(ws, ws.chat.ident, self.question, "A side-only reference")

    def test_validation_and_unavailable_current_session(self):
        ws = self.ws
        for bad in (" ", "x"*12001, "a\x00b"):
            with self.assertRaises(ValueError):
                SideRequest(ws, ws.chat.ident, bad, "")
        with self.assertRaises(ValueError):
            SideRequest(ws, ws.chat.ident, "Hi", "x"*32001)
        for name in ("closing", "account_changed", "maintenance", "media", "deleting"):
            with self.subTest(name=name), patch.object(ws, name, True), self.assertRaises(SideError):
                self.request.start()
        self.fixture.rules("api_only")
        with self.assertRaisesRegex(SideError, "paid API"):
            self.request.start()
        self.fixture.rules("never")
        with patch("side_session.daily_hold", return_value="Daily limit reached"), self.assertRaises(SideError):
            self.request.start()
        ws.chat.reset(self.fixture.folder, "other")
        with self.assertRaises(SideError):
            self.request.start()
        self.assertIsNone(ws.side_request)

    def test_isolation_requires_every_guard_before_sending_any_context(self):
        req = self.request
        req.client = Mock()
        for key, value in [("modelProvider", "other"), ("isolatedDynamicTools", False),
                           ("thread",dict(id="isolated",ephemeral=False)), ("thread",dict(ephemeral=True)),
                           ("sandbox",dict(type="workspaceWrite")),
                           ("sandbox",dict(type="readOnly", networkAccess=True)),
                           ("approvalPolicy","on-request")]:
            with self.subTest(key=key):
                req.client.call.return_value = dict(supported(), **{key:value})
                with self.assertRaises(SideError):
                    req.open_thread(self.fixture.folder)
                method, opts = req.client.call.call_args.args
                self.assertEqual(method, "thread/start")
                self.assertTrue(opts["ephemeral"] and opts["isolatedDynamicTools"])
                self.assertEqual(opts["dynamicTools"], [])
                self.assertNotIn(self.question, str(opts))
                self.assertNotIn(req.context, str(opts))
                self.assertFalse(req.thread)

    def test_fresh_account_reserve_and_failure_never_try_paid(self):
        ws = self.ws
        for source, limit, error in [("apiKey", allowance(), "ChatGPT"), ("chatgpt", allowance(20), "reserve"),
                                     ("chatgpt", {}, "reserve"), ("chatgpt", allowance(0), "reserve"),
                                     ("chatgpt", RuntimeError("private test failure"), "unavailable")]:
            with self.subTest(source=source, limit=limit), patch("side_session.Codex") as codex:
                client = codex.return_value
                client.account_type.return_value = source
                client.call.return_value = supported()
                if isinstance(limit, dict):
                    client.limits.return_value = limit
                else:
                    client.limits.side_effect = limit
                req = ws.side_request = SideRequest(ws, ws.chat.ident, self.question, "")
                req.execute()
                self.assertIsNone(ws.side_request)
                self.assertTrue(req.done and not req.success)
                self.assertIn(error, req.note)
                self.assertNotIn("private", req.note)
                codex.assert_called_once_with("ChatGPT")
                client.authenticate_paid.assert_not_called()
                client.close.assert_called_once()
                self.assertNotIn("turn/start", str(client.call.call_args_list))

    def test_events_ignore_other_turns_repeated_messages_and_tool_requests(self):
        req = self.request
        req.client, req.thread, req.turn = Mock(), "side", "side-turn"
        def event(method, **params):
            return dict(method=method, params=dict({"threadId":req.thread, "turnId":req.turn}, **params))
        item = dict(type="agentMessage", text="Only the side answer", id="one")
        req.client.events.get.side_effect = [
            dict(id="request",method="item/commandExecution/requestApproval",params={}),
            event("item/agentMessage/delta", turnId="other", delta="irrelevant"),
            event("item/completed",threadId="main",item=dict(item,text="main reply")),
            event("item/completed",item=item), event("item/completed",item=item),
            event("thread/tokenUsage/updated",tokenUsage=dict(total=dict(totalTokens=123))),
            event("turn/completed",turn=dict(id="side-turn",status="completed"))]
        req.watch()
        self.assertEqual(req.reply, item["text"])
        self.assertEqual(req.tokens, 123)
        denied, = req.client.send.call_args.args
        self.assertEqual(denied["id"], "request")
        self.assertIn("error", denied)
        self.assertNotIn("result", denied)


class SideDialog(test_queue_projects.DesktopCase):
    def setUp(self):
        super().setUp()
        self.home.open_chat(thread="thread")
        chat = self.ws.chat
        chat.loading = False
        chat.ready = True
        chat.messages = [("You", "Private main"), ("Codex", "The previous answer")]
        self.refresh()

    def open(self):
        from side_chat import open_side
        dialog = open_side(self.page)
        self.case.pump()
        self.assertIs(dialog, open_side(self.page))
        self.assertTrue(dialog.isVisible())
        self.assertFalse(dialog.isModal())
        return dialog

    def test_explicit_context_and_transfer_never_submit_main_draft(self):
        self.page.prompt.setPlainText("Main draft")
        dialog = self.open()
        self.assertEqual(dialog.context.toPlainText(), "")
        dialog.last_reply()
        self.assertEqual(dialog.context.toPlainText(), "The previous answer")
        dialog.question.setPlainText("Ask on the side")
        with patch.object(SideRequest, "start"):
            dialog.send.click()
            req = dialog.request
            self.assertEqual(req.context, "The previous answer")
            self.assertTrue(dialog.question.isReadOnly())
            self.assertFalse(any(action.isEnabled() for action in dialog.actions_context))
            self.assertTrue(dialog.stop.isVisible())
            req.reply, req.done, req.success, req.tokens = "First reply", True, True, 45
            dialog.refresh()
            self.assertIn("45 tokens", dialog.status.text())
            self.assertEqual(self.page.prompt.toPlainText(), "Main draft")
            self.assertTrue(dialog.context.toPlainText() == dialog.question.toPlainText() == "")
            dialog.question.setPlainText("Follow-up")
            dialog.send.click()
            req = dialog.request
            self.assertIn("First reply", req.context)
            self.assertNotIn("Private main", req.context)
            req.reply, req.done, req.success, req.tokens = "Second reply", True, True, 25
            dialog.refresh()
            self.assertIn("70 total", dialog.status.text())
            dialog.append.click()
            self.assertIn("Second reply", self.page.prompt.toPlainText())
            self.assertNotIn("First reply", self.page.prompt.toPlainText())
            self.assertFalse(self.ws.active or self.ws.chat.busy)
            dialog.include.setChecked(False)
            dialog.question.setPlainText("Ask without previous replies")
            dialog.send.click()
            req = dialog.request
            self.assertEqual(req.context, "")
            dialog.reject()
            self.assertTrue(req.cancelled.is_set())
            self.assertIsNone(self.page.side_dialog)

    def test_selection_stays_editable_until_send_and_switch_cancels_old_reply(self):
        self.page.log.selectAll()
        dialog = self.open()
        self.assertIn("The previous answer", dialog.context.toPlainText())
        dialog.context.setPlainText("Only this text")
        dialog.question.setPlainText("About selected content")
        with patch.object(SideRequest, "start"):
            dialog.send.click()
            req = dialog.request
            self.assertEqual(req.context, "Only this text")
            self.ws.chat.reset(self.case.folder, "different")
            dialog.refresh()
            self.assertTrue(req.cancelled.is_set())
            self.assertIsNone(self.page.side_dialog)
            self.assertFalse(self.page.prompt.toPlainText())
