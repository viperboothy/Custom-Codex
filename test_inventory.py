"""Offline account, dashboard, pagination and policy checks."""
import os
from pathlib import Path
import queue
import tempfile
import unittest
from unittest.mock import Mock, patch

from accounts import identity, login_link, SignIn
import accounts
from codex_bridge import Codex, RpcError
from inventory import checklist, fetch, project_rows, turn_details
from locations import user_home
import workspace as w


def account(name="one", workspace="team"):
    return dict(account=dict(type="chatgpt", email=name + "@example.invalid", planType="plus"),
                userId=name, workspaceRouting={"chatgptAccountId": workspace})


class Accounts(unittest.TestCase):
    def test_scope(self):
        a = identity(account())
        self.assertNotEqual(a.key, identity(account("two")).key)
        self.assertNotEqual(a.key, identity(account("one", "other")).key)
        self.assertIsNone(identity({"account": None}))
        self.assertIsNone(identity({"account": {"type": "apiKey"}}))
        with self.assertRaises(RpcError):
            identity({"account": {"type": "chatgpt"}})
        self.assertNotIn(a.email, a.key)

    def test_homes(self):
        root = Path.home() / "sample user"
        self.assertEqual(user_home(root), root)
        self.assertEqual(user_home(root / ".local/share/chatgpt-home"), root)

    def test_only_valid_sign_in_pages(self):
        for invalid in ("file:///welcome", "https://auth.openai.com.localhost/",
                        "http://auth.openai.com/", "https://user@auth.openai.com/",
                        "https://auth.openai.com:4444"):
            with self.assertRaises(RpcError):
                login_link(invalid)

    @patch("accounts.Codex")
    def test_login_success_ignores_unrelated_notification(self, cls):
        emit = Mock()
        c = cls.return_value
        c.events = queue.Queue()
        c.call.return_value = dict(type="chatgpt", loginId="A", authUrl="https://auth.openai.com/example")
        for name in ("B", "A"):
            c.events.put(dict(method="account/login/completed", params=dict(loginId=name, success=name == "A")))
        c.account.return_value = account()
        job = SignIn("local", "browser", emit)
        job.run()
        self.assertEqual([a.args[1] for a in emit.call_args_list], ["authorize", "checked"])
        self.assertEqual(emit.call_args.args[2]["owner"], identity(account()))
        c.close.assert_called_once()

    @patch("accounts.Codex")
    def test_cancel_device_signin(self, cls):
        def emit(task, event, data):
            if event == "authorize":
                self.assertTrue(data["code"])
                task.cancel()
        c = cls.return_value
        c.call.return_value = dict(type="chatgptDeviceCode", loginId="test", userCode="SAMPLE",
                                   verificationUrl="https://auth.openai.com/example")
        SignIn("local", "device", emit).run()
        self.assertEqual(c.call.call_args.args, ("account/login/cancel", {"loginId": "test"}))
        c.account.assert_not_called()

    @patch("accounts.Codex")
    def test_never_log_out_a_replacement_account(self, cls):
        c = cls.return_value
        c.account.return_value = account("replacement")
        send = Mock()
        SignIn("local", "logout", send, identity(account())).run()
        c.call.assert_not_called()
        self.assertEqual(send.call_args.args[1], "error")

    def test_session_choice_contains_no_login(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(accounts, "STATE", Path(tmp)):
            profile = next(iter(accounts.PROFILES))
            owner = identity(account())
            accounts.remember(profile, owner)
            self.assertEqual(accounts.previous(), (profile, owner.key))
            self.assertNotIn(owner.email, (Path(tmp) / "session.json").read_text())
            accounts.remember(profile, None)
            self.assertEqual(accounts.previous(), (profile, None))


class Discovery(unittest.TestCase):
    def test_real_cursor_shape_and_more_than_100(self):
        c = Codex.__new__(Codex)
        def pages(method, params):
            offset = int(params.get("cursor", "0"))
            self.assertTrue(params["currentAccountOnly"])
            self.assertEqual(params["modelProviders"], [])
            return dict(data=[dict(id=str(i), cwd="/example") for i in range(offset, offset + 100)],
                        nextCursor=str(offset + 100) if offset < 200 else None)
        c.call = Mock(side_effect=pages)
        self.assertEqual(len(c.threads()), 300)
        self.assertEqual(c.call.call_count, 3)

    def test_repeated_cursor_is_rejected(self):
        c = Codex.__new__(Codex)
        c.call = Mock(return_value=dict(data=[], nextCursor="same"))
        with self.assertRaisesRegex(RpcError, "repeated"):
            list(c.pages("project/list"))

    def test_active_in_another_client_requires_an_end_time(self):
        turn = dict(status="interrupted", id="one", startedAt=50, completedAt=None)
        c = Mock()
        c.call.side_effect = [{"data": [turn]}, {"goal": None}]
        details = turn_details(c, dict(id="chat"))
        self.assertEqual(details["turn"], "inProgress")
        self.assertTrue(details["active"])
        c.call.side_effect = [{"data": [dict(turn, completedAt=64)]}, {"goal": None}]
        self.assertEqual(turn_details(c, dict(id="chat"))["turn"], "interrupted")
        bridge = Codex.__new__(Codex)
        bridge.call = Mock(side_effect=[{"thread":{"status":{"type":"notLoaded"}}}, {"data":[turn]}])
        with self.assertRaisesRegex(RpcError, "original chat"):
            bridge.start({"folder": "/example", "thread":"chat", "lastTurn":"one"}, False)
        self.assertEqual(bridge.call.call_count, 2)

    def test_only_explicit_progress(self):
        text = "- [x] Connect\n- [ ] Verify\n~~~\n- [x] example\n~~~\n80% complete"
        self.assertEqual([x["status"] for x in checklist(text)], ["completed", "pending"])
        c = Mock()
        c.call.side_effect = [{"data": [dict(status="completed", id="last", items=[
            dict(type="agentMessage", text=text)])]}, {"goal": {"status": "active", "objective": "Ship"}}]
        t = turn_details(c, dict(id="chat"))
        self.assertEqual(t["goal"]["objective"], "Ship")
        self.assertEqual(len(t["checklist"]), 2)
        self.assertTrue(c.call.call_args_list[0].args[1]["deferImages"])

    @patch("inventory.Codex")
    def test_incompatible_profile_never_reads_history(self, cls):
        c = cls.return_value
        c.account.return_value = account("unrelated")
        publish = Mock()
        fetch("one", identity(account()), {}, True, lambda: False, publish, Mock())
        publish.assert_called_once_with(None)
        c.threads.assert_not_called()
        c.projects.assert_not_called()

    @patch("inventory.Codex")
    def test_inventory_streams_and_caches_summaries(self, cls):
        c = cls.return_value
        c.account.return_value = account()
        c.projects.return_value = []
        c.threads.side_effect = lambda: [dict(id="a", title="A", cwd=str(Path.cwd()),
                                          active=False, updated=55, archived=False)]
        c.call.side_effect = [dict(data=[dict(id="turn", status="interrupted", items=[])]), dict(goal=None)]
        publish = Mock()
        cache = {}
        for _ in range(2):
            fetch("one", identity(account()), cache, False, lambda: False, publish, Mock())
        self.assertTrue(publish.call_args_list[0].args[0]["loading"])
        self.assertEqual(publish.call_args.args[0]["threads"][0]["turn"], "interrupted")
        self.assertEqual(c.call.call_count, 2)


class Projects(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for option in (patch.object(w, "STATE", root / "state"), patch.object(w, "daemon"),
                       patch.dict(os.environ, {"CUSTOM_CODEX_API_KEY": "", "OPENAI_ADMIN_KEY": ""})):
            option.start()
            self.addCleanup(option.stop)
        self.a = root / "first"
        self.b = root / "second"
        self.sub = self.a / "nested"
        self.c = root / "other"
        for p in (self.a, self.b, self.sub, self.c):
            p.mkdir()
        self.paths = [str(self.a), str(self.b)]
        self.owner = identity(account())
        self.profile = next(iter(w.PROFILES))
        self.ws = w.Workspace(self.owner, self.profile)
        self.ws.settings["notify"] = False
        self.catalog = self.ws.catalog[self.profile] = dict(projects=[
            dict(id="1", name="Example", roots=[{"path":p} for p in self.paths]),
            dict(id="2", name="Nested", roots=[{"path":str(self.sub)}]),
            dict(id="3", name="Empty", roots=[])], threads=[
            dict(id="t1", title="Task", active=False, updated=800, cwd=self.paths[1], turn="completed"),
            dict(id="t2", title="Goal", active=False, updated=600, cwd=str(self.sub), turn="interrupted",
                 goal=dict(status="active", objective="Send review", updated=500)),
            dict(id="t3", title="Other", active=False, updated=100, cwd=str(self.c), turn="completed")])
        self.key = self.profile + "/project/1"

    def rows(self):
        return {p["name"]: p for p in project_rows(self.ws.view())}

    def change_group(self, **fields):
        self.ws.change(dict(op="group", profile=self.profile, key=self.key, folders=self.paths, **fields))

    def test_project_grouping_retains_empty_and_unassigned(self):
        rows = self.rows()
        self.assertEqual(set(rows), {"Example", "Empty", "Nested", "other"})
        self.assertEqual(rows["Example"]["folders"], self.paths)
        self.assertEqual([t["id"] for t in rows["Nested"]["threads"]], ["t2"])
        self.assertIn("Send review", rows["Nested"]["remaining"])
        self.assertIsNone(rows["Example"]["progress"])
        self.assertEqual(rows["Nested"]["progress"], (0, 1, "Codex goals"))
        self.assertEqual(rows["Empty"]["status"], "No local chats")

    def test_explicit_id_beats_parent_path(self):
        self.catalog["threads"][2]["project"] = "1"
        rows = self.rows()
        self.assertEqual(len(rows["Example"]["threads"]), 2)
        self.assertNotIn("other", rows)
        self.assertIn(str(self.c), rows["Example"]["folders"])

    def test_checklist_survives_restart(self):
        self.ws.change(dict(op="checklist", profile=self.profile, key=self.key,
            items=[dict(step="One",status="completed"),dict(step="Two",status="pending")]))
        self.ws = w.Workspace(self.owner, self.profile)
        self.ws.catalog[self.profile] = self.catalog
        row = self.rows()["Example"]
        self.assertEqual(row["progress"], (1, 2, "My checklist"))
        self.assertEqual(row["remaining"], ["Two"])
        self.assertFalse(self.ws.jobs)

    def test_mixed_folder_rules_priority_never_grants_payment(self):
        self.ws.change(dict(op="project", folder=self.paths[0], priority="Low", fallback="empty"))
        self.change_group(priority="High")
        row = self.rows()["Example"]
        self.assertEqual(row["priority"], "High")
        self.assertEqual(row["fallback"], "mixed")
        self.assertEqual(row["rules"][self.paths[1]]["fallback"], "never")
        self.assertEqual(self.rows()["Nested"]["fallback"], "never")
        self.change_group(fallback="reserve")
        self.assertEqual(self.rows()["Example"]["fallback"], "reserve")
        self.assertEqual(self.rows()["Nested"]["fallback"], "never")

    def test_removed_folder_cannot_be_granted_and_can_be_revoked(self):
        self.b.rmdir()
        with self.assertRaises(ValueError):
            self.change_group(fallback="empty")
        self.assertEqual(self.ws.settings["projects"], {})
        self.b.mkdir()
        self.change_group(fallback="empty")
        self.b.rmdir()
        self.change_group(fallback="never")
        self.assertEqual(self.rows()["Example"]["fallback"], "never")

    def test_unrelated_paths_rejected(self):
        with self.assertRaises(ValueError):
            self.ws.change(dict(op="group", key=self.key, profile=self.profile, folders=[str(self.c)],
                                priority="High", fallback="reserve"))
        self.assertEqual(self.ws.settings["projects"], {})

    def test_account_data_replaced_and_blocked_after_sign_out(self):
        self.change_group(priority="High", fallback="reserve")
        self.ws.change(dict(op="add", folder=self.paths[0], title="Private", prompt="Work", auto=True, pc=False))
        self.ws.configure_api("gpt-5.4-mini",0,project_key="sk-example")
        self.ws.access["input"] = True
        other = w.Workspace(identity(account("someone-else")), self.profile)
        self.assertFalse(other.jobs or other.settings["projects"])
        self.assertNotEqual(other.file, self.ws.file)
        self.ws.lose_account(self.profile)
        self.assertFalse(self.ws.view()["projectKey"])
        self.assertFalse(any(self.ws.access.values()))
        self.ws.limits = dict(allowed=True, exhausted=False, windows=[dict(left=90)])
        self.ws.schedule(self.profile)
        self.assertIsNone(self.ws.active)
        with self.assertRaises(ValueError):
            self.ws.change(dict(op="enable"))

    def test_read_only_archive(self):
        self.ws.threads = [dict(id="arch", archived=True, active=False, cwd=self.paths[0], updated=55)]
        with self.assertRaises(ValueError):
            self.ws.change(dict(op="add", folder=self.paths[0], thread="arch", prompt="Work",
                                title="test", auto=True, pc=False))

    def test_plan_notifications_drive_next_step(self):
        self.ws.change(dict(op="add", folder=self.paths[1], title="Job", prompt="Work", auto=True, pc=False))
        j = self.ws.jobs[0]
        j["thread"] = "t1"
        self.ws.active = run = w.Run(self.ws, j)
        run.turn = "turn"
        run.client = Mock()
        run.client.events.get.side_effect = [
            dict(method="turn/plan/updated", params=dict(threadId="t1", turnId="turn", plan=[
                dict(step="Connect",status="completed"), dict(step="Test",status="inProgress")])),
            dict(method="turn/completed", params=dict(threadId="t1",turn=dict(id="turn",status="interrupted")))]
        self.assertEqual(run.watch()[0], "Review")
        self.assertEqual(self.rows()["Example"]["progress"], (1, 2, "Task plan"))
        self.assertEqual(self.rows()["Example"]["next"], "Test")


if __name__ == "__main__":
    unittest.main()
