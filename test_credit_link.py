"""Client, local HTTP and cross-language tests with synthetic Billing data."""
from copy import deepcopy
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from accounts import Identity
from credit_link import CreditLink, FRESH, INTERVAL, ROOT, TAB_URL, export_extension, proof
import workspace as w


class CreditLinkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.owner = Identity("private-fixture", "test@example.invalid", "plus", "")
        for option in (patch.object(w, "STATE", self.path),
                       patch.dict(w.PROFILES, {"Test": self.path / "office", "Other": self.path / "home"}, clear=True),
                       patch.dict(os.environ, {"CUSTOM_CODEX_API_KEY": "", "OPENAI_ADMIN_KEY": ""}),
                       patch.object(w, "daemon", return_value=None),
                       patch.object(w, "CreditLink", side_effect=lambda ws: CreditLink(ws, port=0))):
            option.start()
            self.addCleanup(option.stop)
        self.new_workspace()

    def new_workspace(self, owner=None, profile="Test"):
        self.ws = w.Workspace(owner or self.owner, profile)
        self.ws.settings.update(notify=False, enabled=False)
        self.addCleanup(self.ws.shutdown)
        self.link = self.ws.credit_link

    def http(self, data=None, *, path="message", headers=None, status=200):
        h = {"X-Custom-Codex": "credit-1", "Content-Type": "application/json", **(headers or {})}
        conn = http.client.HTTPConnection("127.0.0.1", self.link.server.server_port, timeout=1.5)
        try:
            conn.request("GET" if data is None else "POST", "/custom-codex-credit/" + path,
                         None if data is None else json.dumps(data), h)
            r = conn.getresponse()
            self.assertEqual(r.status, status)
            self.assertIsNone(r.getheader("Access-Control-Allow-Origin"))
            self.assertEqual(r.getheader("Cache-Control"), "no-store")
            raw = r.read().decode("utf8")
            return json.loads(raw) if raw and data is not None else raw
        finally:
            conn.close()

    def pair(self):
        ticket = self.link.begin().split("#", 1)[1]
        self.assertNotIn(ticket, self.ws.snapshot().decode())
        reply = self.http(dict(ticket=ticket))
        self.key = reply["key"]
        self.assertNotEqual(self.key, ticket)
        self.assertTrue(self.link.snapshot()["paired"])
        self.assertFalse(self.link.snapshot()["live"])
        self.assertNotIn(self.key, self.ws.file.read_text())
        self.assertNotIn(self.key, self.ws.snapshot().decode())
        self.assertNotIn(ticket, self.ws.file.read_text())
        return ticket

    def signed(self, value, command="check"):
        challenge = secrets.token_hex(32)
        result = self.http(dict(challenge=challenge))
        n = result["nonce"]
        self.assertEqual(result["command"], command)
        self.assertEqual(result["proof"], proof(self.key, "app:" + challenge + ":" + n + ":" + command))
        return dict(value=value, nonce=n, proof=proof(self.key, "tab:" + n + ":" + value))

    def test_setup_private_single_use_and_optional(self):
        self.assertIsNone(self.link.server)
        ticket = self.link.begin().split("#")[1]
        self.assertEqual(self.link.begin().split("#")[1], ticket)
        self.assertIn(ticket[:6].upper(), self.link.snapshot()["message"])
        # Real browsers may speculatively open an idle socket.
        with socket.create_connection(("127.0.0.1", self.link.server.server_port)):
            setup = self.http(path="setup")
            self.assertIn("Connect this browser", setup)
            self.assertNotIn(ticket, setup)
            self.assertIn(TAB_URL, self.http(path="reader.user.js"))
        self.http(path="setup?x", status=404)
        self.http(dict(ticket=""), status=403)
        self.http(dict(ticket=secrets.token_hex(32)), status=403)
        self.assertEqual(self.pair(), ticket)
        self.http(dict(ticket=ticket), status=403)
        self.http(path="setup", status=404)
        if os.name == "posix":
            self.assertEqual(self.link._path().stat().st_mode & 0o077, 0)

    def test_signed_display_and_staleness_only(self):
        self.ws.change(dict(op="add", folder=str(self.path), title="Manual", prompt="Wait",
                            pc=False, auto=False, priority="High", fallback="empty"))
        self.pair()
        before = deepcopy(self.ws.jobs), deepcopy(self.ws.events), deepcopy(self.ws.settings)
        packet = self.signed("1234")
        self.assertEqual(self.http(packet), {"ok": True})
        self.http(packet, status=403)
        report = self.ws.view()["api"]
        self.assertEqual(report["credit"]["cents"], 1234)
        self.assertIsNone(report["estimate"])
        self.assertTrue(report["link"]["live"])
        self.assertEqual(report["credit"]["source"], "billing")
        self.assertEqual(self.http(self.signed("ready")), {"ok": True})
        self.assertEqual(self.ws.view()["api"]["credit"], report["credit"])
        self.link.seen -= 156
        self.assertFalse(self.link.snapshot()["live"])
        self.http(self.signed("ready"))
        self.link.last -= FRESH + 1
        self.assertFalse(self.link.snapshot()["live"])
        self.http(self.signed("missing"))
        self.assertFalse(self.link.snapshot()["live"])
        self.assertEqual(self.ws.view()["api"]["credit"]["cents"], 1234)
        self.ws.change(dict(op="refresh"))
        self.http(self.signed("0", "refresh"))
        self.assertEqual(self.ws.view()["api"]["credit"]["cents"], 0)
        self.link.last -= 5
        self.http(self.signed("-15"))
        self.assertEqual(self.ws.view()["api"]["credit"]["cents"], -15)
        self.link.last -= 5
        self.http(self.signed("10000"))
        self.assertEqual(self.ws.view()["api"]["credit"]["cents"], 10000)
        settings = deepcopy(self.ws.settings)
        settings.pop("credits")
        self.assertEqual((self.ws.jobs, self.ws.events, settings), before)
        self.assertIsNone(self.ws.active)

    def test_guide_is_same_origin_temporary_and_keeps_pairing_explicit(self):
        ticket = self.link.begin().split("#")[1]
        headers = {"Origin": "http://" + self.link.server.address}
        page = self.http(path="setup")
        self.assertIn("guide.js", page)
        self.assertIn("Install reader", page)
        self.assertIn("Copy reader folder path", page)
        script = self.http(path="guide.js")
        self.assertIn("visibilitychange", script)
        self.assertNotIn(ticket, page + script)
        request = dict(ticket=ticket, action="extension")
        for h in ({}, {"Origin":"null"}, {"Origin":"https://platform.openai.com"}):
            self.http(request, path="guide", headers=h, status=403)
        for pkt in (dict(request, ticket="f"*64), dict(request, action="open"),
                    dict(request, path="other"), dict(ticket=ticket)):
            self.http(pkt, path="guide", headers=headers, status=403)
        self.assertFalse((self.path/"browser").exists())
        folder = Path(self.http(request, path="guide", headers=headers)["folder"])
        self.assertEqual(folder, self.path / "browser" / "Custom Codex Credit")
        self.assertEqual((folder/"credit_reader.user.js").read_bytes(), (ROOT/"credit_reader.user.js").read_bytes())
        self.assertFalse(self.link.snapshot()["detected"])
        result = self.http(dict(request, action="detected"), path="guide", headers=headers)
        self.assertGreater(result["expiresIn"], 0)
        self.assertTrue(self.link.snapshot()["detected"])
        self.assertFalse(self.link.snapshot()["paired"])
        self.assertIsNone(self.ws.active)
        self.pair()
        self.http(request, path="guide", headers=headers, status=403)
        self.http(path="guide.js", status=404)
        self.assertFalse(self.link.snapshot()["detected"])

    def test_packet_validation(self):
        self.pair()
        packet = self.signed("25")
        for header, bad in [("X-Custom-Codex",""), ("Content-Type","text/plain"),
                            ("Host","unrelated.invalid"), ("Origin","https://example.invalid")]:
            self.http(packet, headers={header:bad}, status=403)
        self.http([], status=400)
        self.http(dict(value="x"*530), status=400)
        for bad in [dict(packet, value=25), dict(packet, value="55"), dict(packet, value=False),
                    dict(packet, extra="invalid"), dict(packet, nonce=None), dict(packet, proof="")]:
            self.http(bad, status=403)
        self.link.pending[packet["nonce"]] = time.monotonic() - 1
        self.http(packet, status=403)
        for bad in ["100.05", "012", "-100000000000000", "USD", "12\n", "", "enable"]:
            self.http(self.signed(bad), status=403)
        self.assertIsNone(self.ws.view()["api"]["credit"])
        self.assertFalse(self.ws.settings["enabled"])

    def test_reopen_switch_and_disconnect(self):
        self.pair()
        path = self.link._path()
        self.http(self.signed("900"))
        self.ws.change(dict(op="stop"))
        self.assertTrue(self.link.key)
        with self.assertRaises(ValueError):
            self.ws.change(dict(op="credit", cents=123, profile="Test", revision=self.ws.key_revision))
        old_server = self.link.server
        old = self.link
        self.ws.shutdown()
        self.assertIsNone(old.receive(old_server, {"challenge": secrets.token_hex(32)}))
        self.new_workspace(self.owner, "Other")
        self.assertIsNone(self.link.server)
        self.assertIsNone(self.ws.view()["api"]["credit"])
        self.ws.shutdown()
        self.new_workspace(Identity("separate", "other@example.invalid", "plus", ""))
        self.assertIsNone(self.link.server)
        self.assertIsNone(self.ws.view()["api"]["credit"])
        self.ws.shutdown()
        self.new_workspace()
        self.assertEqual(self.link.key, self.key)
        self.assertFalse(self.link.snapshot()["live"])
        self.http(self.signed("1000", "refresh"))
        self.assertTrue(self.link.snapshot()["live"])
        self.link.disconnect()
        self.assertFalse(path.exists())
        self.assertIsNone(self.link.server)
        self.assertFalse(self.link.snapshot()["live"])
        self.ws.change(dict(op="credit", profile="Test", cents=345, revision=self.ws.key_revision))
        self.ws.shutdown()
        self.new_workspace()
        self.assertIsNone(self.link.server)
        self.assertEqual(self.ws.view()["api"]["credit"]["cents"], 345)

    def test_expiration_and_signout(self):
        ticket = self.link.begin().split("#")[1]
        with self.ws.lock:
            self.link.expires = time.monotonic() - 1
            self.assertIsNone(self.link.receive(self.link.server, {"ticket":ticket}))
            self.assertNotEqual(self.link.begin().split("#")[1], ticket)
        self.pair()
        self.ws.lose_account("Test")
        self.assertIsNone(self.link.server)
        with self.assertRaises(ValueError):
            self.link.begin()

    def test_new_key_revokes_pairing_and_last_credit(self):
        self.pair()
        self.http(self.signed("500"))
        self.ws.configure_api("fixture", 0, project_key="sk-sample")
        self.assertFalse(self.link.key)
        self.assertIsNone(self.ws.view()["api"]["credit"])
        self.assertFalse(self.link._path().exists())
        self.assertFalse(self.ws.settings["enabled"])

    def test_busy_port_has_explanation(self):
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            self.link.port = other.getsockname()[1]
            with self.assertRaisesRegex(ValueError, "unavailable"):
                self.link.begin()
            self.assertIsNone(self.link.server)
        self.pair()

    def test_storage_failure_rolls_back(self):
        self.pair()
        data = self.signed("1000")
        with patch.object(self.ws, "save", side_effect=OSError("full")):
            self.http(data, status=400)
        self.assertIsNone(self.ws.view()["api"]["credit"])
        self.http(self.signed("1000"))

    def test_export_is_a_static_reader(self):
        self.pair()
        folder = export_extension(self.path / "browser")
        manifest = json.loads((folder / "manifest.json").read_text())
        self.assertEqual(manifest["permissions"], ["storage", "alarms"])
        self.assertEqual(manifest["host_permissions"], ["http://127.0.0.1/*"])
        self.assertIn(TAB_URL.split("#")[0]+"*", manifest["content_scripts"][0]["matches"])
        self.assertEqual(len(list(folder.iterdir())), 3)
        for file in folder.iterdir():
            self.assertNotIn(self.key, file.read_text())
        self.assertEqual((folder/"credit_reader.user.js").read_bytes(), (ROOT/"credit_reader.user.js").read_bytes())

    def test_upgrade_without_changing_local_pairing(self):
        self.pair()
        key = self.link.key
        self.http(self.signed("1200"))
        self.link.configure("estimate", True)
        self.link.configure("estimate", False)
        self.link.configure("auto", True)
        self.assertTrue(self.link.snapshot()["pendingAuto"])
        self.assertFalse(self.link.snapshot()["auto"])
        self.assertIn("pending", self.link.snapshot()["message"])
        self.assertFalse(self.send("background")["id"])
        self.link.tick(lambda url: self.fail("Unsupported reader must not launch a tab"))
        self.http(path="reader.user.js", status=404)
        installer = self.link.installer()
        self.assertEqual(installer, "http://" + self.link.server.address + "/custom-codex-credit/reader.user.js")
        self.assertIn("@grant        window.close", self.http(path="reader.user.js"))
        self.http(path="setup", status=404)
        self.http(path="guide.js", status=404)
        self.link.install_until = time.monotonic()-1
        self.http(path="reader.user.js", status=404)
        self.assertEqual(self.link.key, key)
        self.assertFalse(self.link.snapshot()["setup"])
        self.assertEqual(self.ws.view()["api"]["credit"]["cents"], 1200)
        self.ws.shutdown()
        self.new_workspace()
        self.assertTrue(self.link.snapshot()["pendingAuto"])
        self.link.configure("estimate", True)
        self.send("1201")
        self.assertTrue(self.link.snapshot()["pendingAuto"])
        self.link.last = 0
        self.send("firefox:1202")
        self.assertTrue(self.link.snapshot()["auto"])
        self.assertTrue(self.link.snapshot()["estimate"])
        self.assertFalse(self.link.snapshot()["pendingAuto"])
        self.assertEqual(self.link.key,key)
        self.assertFalse(self.send("background")["id"])
        self.link.last = 0
        self.send("chromium:1203")
        self.assertFalse(self.link.snapshot()["auto"], "Changing browser must not inherit consent")

    def test_pending_browser_check_can_be_cancelled(self):
        for cancel in ("checkbox", "paused", "account", "disconnect"):
            with self.subTest(cancel=cancel):
                self.pair()
                self.link.configure("auto", True)
                self.link.configure("estimate", True)
                self.link.configure("estimate", False)
                self.assertTrue(self.link.snapshot()["pendingAuto"])
                if cancel == "checkbox":
                    self.link.configure("auto", False)
                elif cancel == "disconnect":
                    self.link.disconnect()
                    self.pair()
                else:
                    self.send(cancel)
                self.assertFalse(self.link.snapshot()["pendingAuto"])
                self.send("chromium:7300")
                self.assertFalse(self.link.snapshot()["auto"])
                self.link.request()
                self.assertFalse(self.send("background")["id"])
                self.link.disconnect()

    def send(self, value, status=200):
        packet = self.signed(value, "refresh" if self.link.refresh else "check")
        return self.http(packet, status=status)

    def test_firefox_one_scheduled_visit_per_interval(self):
        self.pair()
        self.send("firefox:2233")
        opened = []
        def tick():
            self.link.tick(lambda url: opened.append(url) is None)
        target = self.link.last + INTERVAL
        with patch("credit_link.time.time", return_value=target+20):
            tick()
        self.assertFalse(opened, "No browser launches before opt-in")
        self.link.configure("auto", True)
        with patch.object(self.ws.api,"refresh") as refresh:
            self.ws.refresh_paid_usage()
            refresh.assert_called_once()
        self.assertFalse(self.link.refresh,"Paid chat messages must not open a tab each time")
        with patch("credit_link.time.time", return_value=target-.1):
            tick()
        self.assertFalse(opened)
        with patch("credit_link.time.time", return_value=target):
            tick()
            tick()
            self.assertEqual(len(opened), 1)
            self.assertTrue(self.link.snapshot()["checking"])
            token = self.link.check_id
            self.assertEqual(opened[0], TAB_URL+"-"+token)
            self.assertNotIn(self.key, opened[0])
            self.assertNotIn(token, self.ws.file.read_text())
            self.send("firefox:"+secrets.token_hex(32)+":666", 403)
            self.send("chromium:"+token+":1", 403)
            self.send("firefox:"+token+":unexpected", 403)
            self.assertTrue(self.send("firefox:"+token+":begin")["ok"])
            value = "firefox:"+token+":1899"
            packet = self.signed(value)
            result = self.http(packet)
            self.assertEqual(result["finish"], proof(self.key,"finish:"+packet["nonce"]+":"+value))
            self.http(packet, status=403)
            self.send(value,403)
            self.assertFalse(self.link.snapshot()["checking"])
            self.assertTrue(self.link.snapshot()["live"])
            tick()
        with patch("credit_link.time.time", return_value=target+INTERVAL-1):
            self.assertTrue(self.link.snapshot()["live"])
            tick()
        self.assertEqual(len(opened), 1)
        self.assertEqual(self.ws.view()["api"]["credit"]["cents"],1899)
        self.assertFalse(self.ws.jobs or self.ws.settings["enabled"] or self.ws.events)

    def test_chromium_signed_poll_only_on_demand(self):
        self.pair()
        self.send("chromium:4567")
        self.assertEqual(self.send("background")["id"], "")
        self.link.configure("auto", True)
        self.assertEqual(self.send("background")["id"], "")
        self.link.request()
        self.link.tick(lambda url:self.fail("Chromium must never launch via the OS"))
        packet = self.signed("background", "refresh")
        result = self.http(packet)
        token = result["id"]
        self.assertEqual(len(token),64)
        self.assertEqual(result["proof"],proof(self.key,"open:"+packet["nonce"]+":"+token))
        self.assertEqual(self.send("background")["id"], "")
        self.assertTrue(self.send("chromium:"+token+":0")["ok"])
        self.assertEqual(self.ws.view()["api"]["credit"]["cents"],0)
        self.send("chromium:"+token+":stuck")
        self.assertTrue(self.link.snapshot()["paused"])
        self.link.request()
        self.assertEqual(self.send("background")["id"], "")
        self.link.request(retry=True)
        new = self.send("background")["id"]
        self.assertTrue(new and new != token)
        self.link.configure("auto", False)
        self.send("chromium:"+new+":99",403)
        self.assertEqual(self.ws.view()["api"]["credit"]["cents"],0)
        self.assertFalse(self.link.snapshot()["auto"])

    def test_check_timeout_pause_persists_and_retry_needs_user(self):
        self.pair()
        self.send("firefox:4051")
        self.link.configure("auto", True)
        self.link.request()
        self.link.tick(lambda u: True)
        old = self.link.check_id
        self.link.deadline = time.monotonic()-1
        self.send("firefox:"+old+":100",403)
        self.assertTrue(self.link.snapshot()["paused"])
        self.link.request()
        self.link.tick(lambda u: self.fail("Retry must be explicit"))
        self.ws.shutdown()
        self.new_workspace()
        self.assertTrue(self.link.snapshot()["paused"])
        self.link.tick(lambda u: self.fail("Restart should preserve the pause"))
        self.link.request(retry=True)
        self.link.tick(lambda u: False)
        self.assertIn("default browser",self.link.snapshot()["message"])
        for result in ("missing","account","busy","menu"):
            self.link.request(retry=True)
            self.link.tick(lambda u: True)
            self.send("firefox:"+self.link.check_id+":"+result)
            self.assertTrue(self.link.snapshot()["paused"])
            self.assertEqual(self.ws.view()["api"]["credit"]["cents"],4051)
        self.link.disconnect()
        self.pair()
        self.assertFalse(self.link.options)
        self.assertFalse(self.link.snapshot()["auto"])

    def test_cost_projection_works_with_legacy_reader_and_browser_closed(self):
        self.pair()
        self.ws.api.report = dict(connected=True, checked=time.time()-15, spent=10, busy=False)
        self.send("1599")
        original = self.ws.view()["api"]["credit"]
        self.link.seen = 0
        self.ws.api.report.update(checked=original["saved"]+1,spent=11.85)
        with patch("workspace.time.time",return_value=original["saved"]+5):
            self.assertIsNone(self.ws.view()["api"]["estimate"])
            self.link.configure("estimate",True)
            api = self.ws.view()["api"]
            self.assertTrue(api["creditBase"])
            self.assertEqual(api["estimate"],1414)
            self.assertEqual(api["credit"],original)
            self.ws.api.report["spent"]=9
            self.assertFalse(self.ws.view()["api"]["creditBase"])
        self.link.tick(lambda u: self.fail("Estimates should never open a browser"))
        self.ws.api.report["spent"]=12
        self.ws.api.report["checked"]-=960
        self.assertIsNone(self.ws.view()["api"]["estimate"])
        self.ws.shutdown()
        self.new_workspace()
        self.ws.api.report = dict(connected=True,checked=time.time(),spent=12,busy=False)
        self.assertIsNone(self.ws.view()["api"]["estimate"],"Session-only baseline reused")
        self.assertEqual(self.ws.view()["api"]["credit"],original)
        self.link.disconnect()
        self.assertFalse(self.link.snapshot()["estimate"])

    @unittest.skipUnless(shutil.which("node"), "Node is required for the browser script test")
    def test_reader_in_both_browser_adapters(self):
        for browser in ("chromium", "firefox"):
            with self.subTest(browser=browser):
                url = self.link.begin()
                result = subprocess.run(["node", str(Path(__file__).with_name("test_credit_reader.cjs")), str(ROOT), browser],
                                        input=url, text=True, capture_output=True, timeout=25)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("complete", result.stdout)
                self.assertEqual(self.link.snapshot()["message"], "The Billing tab paused. Open the sync tab to resume.")
                self.assertEqual(self.ws.view()["api"]["credit"]["cents"], 4567)
                self.assertFalse(self.ws.settings["enabled"])
                self.assertFalse(self.ws.events)
                self.link.disconnect()
