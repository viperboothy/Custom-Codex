"""Disposable credentials, simulated wallet failures and read-only billing fixtures."""
from datetime import datetime, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from accounts import Identity
import api_usage as billing
import secure_store
from routing import choose
import workspace as w


class SavedKeyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.owner = Identity("alpha", "user@example.invalid", "test", "")
        self.project, self.admin = "sk-test-project", "sk-admin-test-report"
        self.entries = {}
        self.pending = []
        self.defer = False

        def start(fn, *args):
            if fn.__name__ == "restore":
                self.pending.append(fn) if self.defer else fn()

        def access(scope, action, data=None):
            if action == "read":
                return self.entries.get(scope)
            if action == "write":
                self.entries[scope] = data
            elif action == "delete":
                self.entries.pop(scope, None)
            else:
                self.fail("Unexpected store operation")

        for mock in (patch.object(w, "STATE", folder / "state"),
                     patch.dict(os.environ, {"CUSTOM_CODEX_API_KEY":"", "OPENAI_ADMIN_KEY":""}),
                     patch.dict(w.PROFILES, {"a":folder / "a", "b":folder / "b"}, clear=True),
                     patch.object(w, "daemon", side_effect=start),
                     patch.object(billing.ApiUsage, "refresh"),
                     patch.object(secure_store, "_access", side_effect=access)):
            mock.start()
            self.addCleanup(mock.stop)
        self.ws = self.open()

    def open(self, profile="a", owner=None):
        client = w.Workspace(owner or self.owner, profile)
        self.addCleanup(client.shutdown)
        client.settings["notify"] = False
        return client

    def save(self, selected=("project",)):
        self.ws.configure_api("test", 12, self.project, self.admin, remember=selected)

    def test_credit_saved_separately(self):
        change = dict(op='credit', profile='a', cents=1575, revision=self.ws.key_revision)
        self.ws.change(change)
        self.ws.change(dict(op="stop"))
        self.assertEqual(self.open().view()['api']['credit']['cents'], 1575)
        self.assertIsNone(self.open("b").view()['api']['credit'])
        with self.assertRaises(ValueError):
            self.ws.change(change)
        self.assertEqual(self.ws.settings['budget'], 0)
        self.save()
        self.assertIsNone(self.ws.view()['api']['credit'])

    def test_credit_paste(self):
        for text, expected in [('0',0), ('USD 12.3',1230), ('Credit balance\n$1,200.01',120001),
                               ('$-1.25',-125), ('−$0.04',-4)]:
            self.assertEqual(billing.credit_amount(text), expected)
        for text in ['1,25','', '12.345', '$3.20 $9.20', 'sk-test', '15%', '1e5']:
            with self.assertRaises(ValueError):
                billing.credit_amount(text)

    def test_credit_estimates(self):
        now = datetime(2026,12,30,tzinfo=timezone.utc).timestamp()
        base = dict(connected=True, checked=now-1, spent=5.25)
        entry = billing.credit_snapshot(1234,base,now)
        self.assertIsNone(billing.credit_estimate(entry,base,now))
        later = dict(base, checked=now+90, spent=6.26)
        self.assertEqual(billing.credit_estimate(entry,later,now+91),1133)
        self.assertIsNone(billing.credit_estimate(entry,later,now+1000))
        self.assertIsNone(billing.credit_estimate(entry,dict(later,spent=1),now+91))
        jan = now + 2*86400
        self.assertIsNone(billing.credit_estimate(entry,dict(later,checked=jan),jan))
        self.assertIsNone(billing.credit_estimate(billing.credit_snapshot(1234,{},now),later,now+91))

    def test_stop_and_restart_keep_only_selected_credentials(self):
        self.save()
        self.ws.access.update(screen=True, input=True)
        self.ws.change(dict(op="stop"))
        self.assertFalse(self.ws.settings["enabled"] or any(self.ws.access.values()))
        self.assertEqual(self.ws._project_key, self.project)
        self.assertFalse(self.ws.api.key)
        self.ws.shutdown()
        self.assertFalse(self.ws._project_key or self.ws.api.key)
        other = self.open()
        self.assertFalse(other.settings["enabled"] or other.jobs or other.settings["projects"])
        self.assertEqual(other._project_key, self.project)
        self.assertEqual(other.view()["savedKeys"], ["project"])
        self.assertFalse(other.api.key)
        for output in (other.file.read_bytes(), other.snapshot()):
            for key in (self.project, self.admin):
                self.assertNotIn(key.encode(), output)

    def test_admin_opt_in_replace_and_forget(self):
        self.save({"project", "admin"})
        self.ws.shutdown()
        ws = self.open()
        self.assertEqual(ws.api.key, self.admin)
        ws.configure_api("test", 10, "sk-replaced", remember={"admin", "project"})
        self.assertEqual(self.open()._project_key, "sk-replaced")
        ws.configure_api("test", 0, "", remember={"admin"})
        admin_only = self.open()
        self.assertFalse(admin_only._project_key)
        self.assertEqual(admin_only.api.key, self.admin)
        ws.configure_api("test", 0, "", "", remember=set())
        self.assertFalse(self.entries)
        self.assertFalse(self.open().view()["savedKeys"])

    def test_scope_and_profile_switches(self):
        self.save({"project","admin"})
        self.assertFalse(self.open("b")._project_key)
        self.assertFalse(self.open(owner=Identity("beta", "", "", ""))._project_key)
        self.ws.catalog["b"] = {"threads":[]}
        for profile, present in [("b",False), ("a",True)]:
            self.ws.change(dict(op="settings", profile=profile, mode="ask", notify=False,
                                apps=[], input=False, screen=False))
            self.assertEqual(bool(self.ws._project_key), present)
            self.assertEqual(bool(self.ws.api.key), present)
        self.ws.lose_account("a")
        self.assertFalse(self.ws._project_key or self.ws.api.key)
        self.ws.restore_keys()
        self.assertFalse(self.ws._project_key)

    def test_slow_unlock_cannot_leak_into_next_profile(self):
        self.save()
        self.defer = True
        ws = self.open()
        self.assertEqual(ws.view()["vaultStatus"], "loading")
        ws.catalog["b"] = {"threads":[]}
        ws.change(dict(op="settings", profile="b", mode="ask", notify=False, apps=[],
                       input=False, screen=False))
        self.pending.pop()()
        self.assertFalse(ws._project_key or ws.api.key or ws.saved_keys)

    def test_cancelled_wallet_keeps_previous_key_and_permissions(self):
        self.save()
        original = self.ws.file.read_bytes()
        with patch.object(secure_store, "replace", side_effect=secure_store.StorageError("locked")):
            with self.assertRaises(secure_store.StorageError):
                self.ws.configure_api("another", 250, "sk-replacement", remember={"project"})
        self.assertEqual(self.ws.file.read_bytes(), original)
        self.assertEqual(self.ws._project_key, self.project)
        self.assertEqual(self.open()._project_key, self.project)

    def test_unavailable_secret_retry_and_removal(self):
        self.save()
        with patch.object(secure_store, "read", side_effect=secure_store.StorageError("locked")):
            ws = self.open()
            locked = self.open()
            self.assertFalse(ws._project_key)
            self.assertEqual(ws.view()["vaultStatus"], "locked")
            with self.assertRaises(ValueError):
                ws.configure_api("other", 5, "sk-new")
        ws.restore_keys()
        self.assertEqual(ws._project_key, self.project)
        locked.configure_api("test", 12, "", "", remember=set())
        self.assertFalse(self.entries)

    def test_cancelled_save_while_stopping(self):
        write = secure_store.replace

        def stop(scope, values):
            write(scope, values)
            if values:
                self.ws.change(dict(op="stop"))
        with patch.object(secure_store, "replace", side_effect=stop):
            with self.assertRaisesRegex(ValueError, "session changed"):
                self.save()
        self.assertFalse(self.entries or self.ws._project_key or self.ws.api.key)

    def test_invalid_payload_is_never_loaded(self):
        self.save()
        scope = next(iter(self.entries))
        for data in (b"", b"invalid", b'{"project":"sk-admin-bad"}', b'{"admin":"sk-project"}',
                     b'{"project":"sk-test","extra":"sk-test"}'):
            self.entries[scope] = data
            ws = self.open()
            self.assertFalse(ws._project_key or ws.api.key)
            self.assertEqual(ws.vault_status, "locked")

    def test_no_persistence_for_session_only_or_anonymous(self):
        self.save(set())
        self.assertFalse(self.entries)
        with self.assertRaises(secure_store.StorageError):
            secure_store.scope_id("", "a", Path("."))
        self.ws.change(dict(op="stop"))
        self.assertFalse(self.ws._project_key or self.ws.api.key)

    def test_key_pasted_in_model_field_never_reaches_disk_or_lookup(self):
        with self.assertRaisesRegex(ValueError, "model ID"):
            self.ws.configure_api(self.project, 0, self.project, remember={"project"})
        with self.assertRaisesRegex(ValueError, "model ID"):
            self.ws.test_project_key(self.admin, self.project, self.fail)
        self.assertFalse(self.entries)
        self.assertNotIn(self.project, self.ws.file.read_text())

    def test_storage_must_confirm_written_value(self):
        with patch.object(secure_store, "_access", return_value=None):
            with self.assertRaisesRegex(secure_store.StorageError, "confirm"):
                self.save()
        self.assertFalse(self.ws._project_key or self.ws.saved_keys)


class SpendingTests(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        self.costs = dict(spent=6.25, checked=self.now, connected=True, busy=False)
        self.limit = dict(object="organization.spend_limit", currency="USD", interval="month",
                          threshold_amount=2500, enforcement={"status":"inactive"})

    def response(self, data, code=200):
        stream = BytesIO(json.dumps(data).encode())
        stream.status = code
        return stream

    @patch("api_usage.HTTPSConnection")
    def test_live_shape_and_read_only_requests(self, client):
        costs = dict(data=[dict(results=[dict(amount=dict(value=6.25, currency="usd"))])], has_more=False)
        client.return_value.getresponse.side_effect = [self.response(costs), self.response(self.limit)]
        with patch.dict(os.environ, {"OPENAI_ADMIN_KEY":""}):
            api = billing.ApiUsage()
        api._fetch(api.generation, "sk-admin-fixture")
        report = api.snapshot(0)
        self.assertEqual((report["orgLimit"], report["left"], report["percent"]), (25, 18.75, 75))
        calls = client.return_value.request.call_args_list
        self.assertEqual([call.args[0] for call in calls], ["GET","GET"])
        self.assertTrue(calls[0].args[1].startswith("/v1/organization/costs?"))
        self.assertEqual(calls[1].args[1], "/v1/organization/spend_limit")
        self.assertNotIn("sk-admin-", str(report))

    @patch("api_usage.HTTPSConnection")
    def test_explicit_failed_limit_and_enforcement(self, client):
        client.return_value.getresponse.return_value = self.response(
            dict(self.limit, enforcement=dict(status="enforcing")))
        self.assertTrue(billing.read_spend_limit("test")["enforcing"])
        for bad in [dict(currency="EUR"), dict(interval="week"), dict(threshold_amount=-1),
                    dict(threshold_amount=True), dict(enforcement={"status":"other"})]:
            client.return_value.getresponse.return_value = self.response(dict(self.limit, **bad))
            with self.assertRaises(billing.BillingError):
                billing.read_spend_limit("test")
        client.return_value.getresponse.return_value = self.response({},404)
        self.assertEqual(billing.read_spend_limit("test"),{})

    def test_lower_cap_no_limit_and_stale_costs(self):
        for app, cap, expected, basis in [(0,25,18.75,"organization"),(10,25,3.75,"budget"),
                                          (30,25,18.75,"organization"),(10,5,0,"organization")]:
            result = billing.allowance_report(dict(self.costs,orgLimit=cap),app)
            self.assertEqual((result["left"],result["basis"]), (expected,basis))
        self.assertNotIn("left",billing.allowance_report(self.costs,0))
        self.assertNotIn("left",billing.allowance_report(dict(connected=False),50))
        for moment in [self.now+905, self.now-60]:
            result = billing.allowance_report(self.costs,50,moment)
            self.assertTrue(result["stale"])
            self.assertNotIn("left",result)
            self.assertNotIn("spent",result)
        rollover = datetime(2027,1,1,tzinfo=timezone.utc).timestamp()
        self.assertTrue(billing.allowance_report(dict(self.costs,checked=rollover-1),25,rollover)["stale"])

    def test_enforced_or_used_limit_holds_only_api_fallback(self):
        job = dict(profile="a", folder="fixture", pc=False)
        settings = dict(profile="a", budget=0, reserve=0,
                        projects={"a":{"fixture":{"fallback":"empty"}}})
        for values in [dict(orgLimit=25,enforcing=True),dict(orgLimit=6.25),dict(orgLimit=0)]:
            report = billing.allowance_report(dict(self.costs,**values),0)
            self.assertEqual(report["left"],0)
            empty = dict(windows=[dict(left=0)],allowed=False,exhausted=True)
            full = dict(windows=[dict(left=75)],allowed=True,exhausted=False)
            self.assertFalse(choose(job,settings,empty,True,report,False).source)
            self.assertEqual(choose(job,settings,full,True,report,False).source,"codex")

    def test_limit_query_unavailable_does_not_invent_balance(self):
        with patch.dict(os.environ, {"OPENAI_ADMIN_KEY":""}):
            api = billing.ApiUsage()
        with patch.object(billing,"read_costs",return_value=6.25), \
             patch.object(billing,"read_spend_limit",side_effect=OSError("sk-admin-fixture")):
            api._fetch(api.generation, "sk-admin-fixture")
        self.assertNotIn("left",api.snapshot(0))
        self.assertNotIn("sk-admin-",str(api.report))
        self.assertTrue(api.report["limitError"])
        self.assertEqual(api.snapshot(10)["left"],3.75)

    def test_temporary_outage_cannot_drop_a_reported_limit_between_paid_turns(self):
        with patch.dict(os.environ, {"OPENAI_ADMIN_KEY":""}):
            api = billing.ApiUsage()
        settings = dict(profile="a", budget=0, reserve=0,
                        projects={"a":{"fixture":{"fallback":"api_only"}}})
        job = dict(profile="a", folder="fixture", pc=False)
        api.report = dict(self.costs, orgLimit=5)
        for fail_costs in (True,False):
            with patch.object(billing,"read_costs",return_value=4,side_effect=OSError if fail_costs else None), \
                 patch.object(billing,"read_spend_limit",side_effect=OSError):
                api._fetch(api.generation,"test")
            report = api.snapshot(0)
            self.assertTrue(report["awaitingLimit"])
            self.assertNotIn("left",report)
            self.assertFalse(choose(job,settings,None,True,report,False).source)
        with patch.object(billing,"read_costs",return_value=4), \
             patch.object(billing,"read_spend_limit",return_value=dict(orgLimit=5)):
            api._fetch(api.generation,"test")
        self.assertEqual(choose(job,settings,None,True,api.snapshot(0),False).source,"api")


class ChatPaymentTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name).resolve()
        self.folder = str(path)
        for mock in (patch.object(w,"FILE",path/"state.json"),patch.object(w,"STATE",path/"state"),
                     patch.dict(w.PROFILES,{"local":path},clear=True),
                     patch.dict(os.environ,{"CUSTOM_CODEX_API_KEY":"","OPENAI_ADMIN_KEY":""}),
                     patch.object(w,"daemon",return_value=None),patch.object(billing.ApiUsage,"refresh")):
            mock.start()
            self.addCleanup(mock.stop)
        self.ws = ws = w.Workspace()
        self.addCleanup(ws.shutdown)
        ws.settings.update(notify=False,enabled=False,reserve=20)
        ws.configure_api("paid-example",15,project_key="sk-test-project")
        ws.set_project("local",self.folder,"High","reserve")
        ws.api.report = dict(connected=True,busy=False,checked=time.time(),spent=5.25)
        ws.chat.select(self.folder)
        self.included = Mock()
        self.included.account_type.return_value = "chatgpt"
        self.included.limits.return_value = dict(allowed=True,exhausted=False,windows=[dict(left=20)])
        self.paid = Mock()
        self.paid.start.return_value = "thread"
        self.paid.call.return_value = dict(turn=dict(id="turn"))
        self.paid.events.get.return_value = dict(method="turn/completed",
            params=dict(threadId="thread",turn=dict(id="turn",status="completed")))
        factory = patch.object(w,"Codex",side_effect=lambda *a,**k:self.paid if k.get("paid_model") else self.included)
        self.factory = factory.start()
        self.addCleanup(factory.stop)

    def run_chat(self, mode="auto", approve=None):
        self.ws.send_message(self.ws.chat.ident,"Example prompt",payment=mode)
        run = self.ws.active
        run.approve = Mock(side_effect=approve,return_value=True)
        run.execute()
        self.assertFalse(self.ws.chat.busy or self.ws.active or self.ws.settings["enabled"] or self.ws.jobs)
        return run

    def test_manual_api_requires_an_enabled_folder_access_and_approval(self):
        ws = self.ws
        ws.set_project("local",self.folder,"High","never")
        with self.assertRaisesRegex(ValueError,"Codex only"):
            ws.send_message(ws.chat.ident,"No",payment="api")
        with self.assertRaises(ValueError):
            ws.send_message(ws.chat.ident,"No",payment="wrong")
        self.assertFalse(ws.active or ws.chat.busy)
        ws.set_project("local",self.folder,"High","empty")
        ws.api.report["spent"]=16
        with self.assertRaisesRegex(ValueError,"budget reached"):
            ws.send_message(ws.chat.ident,"No",payment="api")
        ws.api.report["spent"]=1
        run = self.run_chat("api",lambda *a,**k:False)
        run.approve.assert_called_once()
        self.assertTrue(run.approve.call_args.kwargs["payment"])
        self.assertEqual(ws.chat.unsent,"Example prompt")
        self.paid.authenticate_paid.assert_not_called()
        self.included.limits.assert_not_called()
        self.assertFalse(ws.chat.messages)

    def test_general_chat_can_ask_once_or_every_time_without_folder_permission(self):
        ws = self.ws
        ws.chat.select()
        original = json.dumps(ws.settings["projects"])
        declined = self.run_chat("api",lambda *a,**k:False)
        declined.approve.assert_called_once()
        self.assertEqual(ws.chat.unsent,"Example prompt")
        self.paid.authenticate_paid.assert_not_called()
        for n,mode in enumerate(("api","api_only","api_only"),1):
            accepted = self.run_chat(mode)
            accepted.approve.assert_called_once()
            self.assertTrue(accepted.approve.call_args.kwargs["payment"])
            self.assertEqual(accepted.source,"api")
            self.assertEqual(self.paid.call.call_count,n)
            self.assertEqual(ws.chat.folder,ws.scratch())
            self.assertEqual(ws.chat.thread,"thread")
        self.included.limits.assert_not_called()
        self.included.start.assert_not_called()
        self.assertEqual(json.dumps(ws.settings["projects"]),original)
        ws.api.report["spent"]=15
        with self.assertRaisesRegex(ValueError,"budget reached"):
            ws.send_message(ws.chat.ident,"Again",payment="api_only")
        self.assertEqual(self.paid.call.call_count,3)

    def test_general_chat_auto_is_personal_and_requires_confirmed_exhaustion(self):
        ws = self.ws
        ws.chat.select()
        for report in (dict(allowed=True,windows=[dict(left=20)]),
                       dict(allowed=False,windows=[dict(left=0)])):
            self.included.limits.return_value = report
            self.run_chat().approve.assert_not_called()
        self.included.limits.return_value = dict(allowed=False,exhausted=True,windows=[dict(left=0)])
        self.run_chat().approve.assert_called_once()
        self.assertEqual(self.paid.call.call_count,1)
        scratch = Path(ws.scratch())
        task = dict(folder=str(scratch),pc=False,profile="local",payment="api_only")
        self.assertFalse(ws.route(task).source)
        # General chat is a single exact path, never its children or a similarly named folder.
        for path in (scratch/"other",scratch.parent/"different",Path(self.folder)/"chat-folders"/"local"):
            path.mkdir(parents=True)
            ws.chat.select(str(path))
            with self.assertRaisesRegex(ValueError,"Codex only"):
                ws.send_message(ws.chat.ident,"Test",payment="api_only")
        ws.set_project("local",str(scratch),"Normal","never")
        ws.chat.select()
        with self.assertRaisesRegex(ValueError,"Codex only"):
            ws.send_message(ws.chat.ident,"Test",payment="api")
        self.assertEqual(self.paid.call.call_count,1)

    @unittest.skipIf(os.name=="nt","Symlinks may need additional Windows permissions")
    def test_general_chat_rejects_a_redirected_scratch_folder(self):
        ws = self.ws
        ws.chat.select()
        folder = Path(ws.scratch())
        folder.parent.mkdir(parents=True)
        folder.symlink_to(self.folder,target_is_directory=True)
        with self.assertRaisesRegex(ValueError,"regular folder"):
            ws.send_message(ws.chat.ident,"Test",payment="api_only")
        self.assertFalse(ws.active or ws.chat.busy)
        self.paid.authenticate_paid.assert_not_called()

    def test_project_api_only_and_override_keep_approval_and_never_use_codex(self):
        ws = self.ws
        ws.set_project("local",self.folder,"High","api_only")
        ws.limits = dict(allowed=True,windows=[dict(left=100)])
        self.assertFalse(ws.route(dict(direct=True,profile="local",folder=self.folder,pc=False,payment="codex")).source)
        self.included.limits.side_effect = RuntimeError("Do not query included usage")
        self.run_chat("auto").approve.assert_called_once()
        ws.set_project("local",self.folder,"High","empty")
        self.run_chat("api_only").approve.assert_called_once()
        self.included.start.assert_not_called()
        self.included.limits.assert_not_called()
        self.assertEqual(self.paid.call.call_count,2)
        def revoke(*a,**k):
            ws.set_project("local",self.folder,"High","never")
            return True
        self.run_chat("api_only",revoke)
        self.assertEqual(self.paid.call.call_count,2)
        self.assertEqual(ws.chat.unsent,"Example prompt")

    def test_payment_routes_follow_rule_reserve_account_and_budget(self):
        ws = self.ws
        job = dict(profile="local",folder=self.folder,pc=False,payment="auto",direct=True)
        ws.limits = self.included.limits.return_value
        self.assertEqual(ws.route(job).source,"api")
        self.assertEqual(ws.route(dict(job,payment="codex")).source,"codex")
        self.assertEqual(ws.route(dict(job,payment="bad")).source,"")
        ws.set_project("local",self.folder,"Normal","empty")
        self.assertEqual(ws.route(job).source,"")
        ws.limits = dict(allowed=False,exhausted=True,windows=[dict(left=0)])
        self.assertEqual(ws.route(job).source,"api")
        for changes in [dict(spent=15),dict(orgLimit=5),dict(enforcing=True,orgLimit=10),
                        dict(busy=True),dict(checked=time.time()-901),dict(connected=False)]:
            report = dict(ws.api.report,**changes)
            for mode in ("api","auto"):
                self.assertFalse(ws.route(dict(job,payment=mode),report).source)
        for invalid in [None, dict(allowed=False,windows=[dict(left=0)]),
                        dict(allowed=False,windows=[dict(left=5)])]:
            ws.limits = invalid
            self.assertFalse(ws.route(job).source)

    def test_changed_access_or_costs_while_approving_stops_before_login(self):
        for change in ("model","key","budget","report","permission","reserve","allowance","stop"):
            with self.subTest(change=change):
                ws=self.ws
                ws.configure_api("paid-example",15,project_key="sk-test-project")
                ws.settings["reserve"]=20
                ws.set_project("local",self.folder,"High","reserve")
                ws.api.report["spent"]=5.25
                self.included.limits.return_value=dict(allowed=True,windows=[dict(left=20)])
                def modify(*args,**kwargs):
                    self.assertIn("paid-example",args[1])
                    self.assertNotIn("sk-test",args[1])
                    if change=="model":
                        ws.configure_api("new-model",15)
                    elif change=="key":
                        ws.configure_api("paid-example",15,project_key="sk-different")
                    elif change=="budget":
                        ws.change(dict(op="budget",budget=16))
                    elif change=="report":
                        ws.api.report["spent"]=16
                    elif change=="permission":
                        ws.set_project("local",self.folder,"Normal","never")
                    elif change=="reserve":
                        ws.change(dict(op="reserve",reserve=40))
                    elif change=="allowance":
                        self.included.limits.return_value=dict(allowed=True,windows=[dict(left=99)])
                    else:
                        ws.change(dict(op="stop"))
                    return True
                run = self.run_chat(approve=modify)
                run.approve.assert_called_once()
                self.paid.authenticate_paid.assert_not_called()
                self.included.start.assert_not_called()
                self.assertEqual(ws.chat.unsent,"Example prompt")
                self.assertFalse(ws.chat.thread or ws.chat.messages)

    def test_budget_rechecked_after_thread_start_before_prompt(self):
        def expire(*args):
            self.ws.api.report["checked"]-=901
            return "thread"
        self.paid.start.side_effect=expire
        self.run_chat()
        self.paid.authenticate_paid.assert_called_once()
        self.paid.call.assert_not_called()
        self.assertEqual(self.ws.chat.unsent,"Example prompt")

    def test_paid_unknown_delivery_stays_blocked_refreshes_reporting(self):
        self.paid.call.side_effect=OSError("sk-test-project")
        self.ws.api.refresh.reset_mock()
        run=self.run_chat()
        self.assertEqual(self.paid.call.call_count,1)
        self.assertTrue(self.ws.chat.failed)
        self.assertFalse(self.ws.chat.unsent)
        self.assertNotIn("sk-test",self.ws.chat.note)
        self.assertEqual(run.source,"api")
        self.ws.api.refresh.assert_called_once()
        with self.assertRaisesRegex(ValueError,"reload"):
            self.ws.send_message(self.ws.chat.ident,"Again")


if __name__ == "__main__":
    unittest.main()
