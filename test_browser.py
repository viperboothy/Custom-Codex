"""Real Chromium checks and app-server workflows. Only disposable local data and simulated replies."""

import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import codex_bridge
import dev_server
import project_history as history
import project_spend as spend
import test_app_sync as clients
import web_preview as web
import workspace as w

PAGE = """<!doctype html><html lang="en"><title>Garden guide</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{font-family:sans-serif}h1{font-size:1.4rem}</style>
<h1 id="top">Garden</h1><a href="#topics">Topics</a>
<details id="topics"><summary>Planting</summary><p>How deep?</p></details>
<label for="test">Search</label><input id="test"><button id="go">Run</button>
<p id="result">Waiting</p>
<script>go.onclick = () => { result.textContent = test.value.toUpperCase(); }</script></html>"""
TEST = [
    {"action": "click", "selector": "summary"},
    {"action": "expanded", "selector": "details"},
    {"action": "focus", "selector": "#test"},
    {"action": "fill", "selector": "#test", "value": "garden"},
    {"action": "tab"},
    {"action": "focused", "selector": "#go"},
    {"action": "click", "selector": "#go"},
    {"action": "contains", "selector": "#result", "value": "GARDEN"},
]


class Files(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / "Test [website"
        self.store = self.root / "history"
        self.folder.mkdir()
        self.index = self.folder / "index.html"
        self.index.write_text(PAGE, encoding="utf8")

    def test_download_links_check_metadata_without_serving_files(self):
        page = web.Site(str(self.folder), "auto")
        for name in ("Example-Windows.zip", "app-Linux.tar.gz", "SHA256SUMS.txt"):
            download = self.folder / name
            download.write_bytes(b"test file")
            with patch("web_preview.stable_read", side_effect=AssertionError("read archive")):
                page.lookup(name, link=True)
                with self.assertRaises(ValueError):
                    page.read(name)
            self.assertFalse(page.changed())
        with self.assertRaises(FileNotFoundError):
            page.lookup("missing.zip", link=True)
        for bad in ("private/asset.zip", "../archive.zip", "notes.txt", "config.json", ".cache/app.tar.gz"):
            with self.assertRaises(ValueError):
                page.lookup(bad, link=True)
        self.assertFalse(page.changed())
        (self.folder/"app-Linux.tar.gz").unlink()
        self.assertTrue(page.changed())

    def test_static_file_isolation_and_port_scope(self):
        for name in (
            "../../index.html",
            "/index.html",
            "/etc/shadow",
            "..\\test.htm",
            "CON.htm",
            "x.htm:ads",
            ".env",
            "home.py",
            ".git/config.json",
            "auth.json",
            "node_modules/foo/index.html",
            "secret.key",
            "src//index.html",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                web.check_path(name)
        for url in (
            "https://example.invalid",
            "http://127.0.0.1:47371",
            "http://127.0.0.1:0",
            "http://localhost:5000",
            "http://127.0.0.1:5000/",
            "http://127.0.0.1:70000",
        ):
            self.assertFalse(web.server_url(url))
            with self.assertRaises(ValueError):
                web.check_choice(url)
        self.assertTrue(web.server_url("http://127.0.0.1:5173"))
        canon = web.Site(self.folder, web.AUTO)
        self.assertEqual(canon.read("index.html")[0], "text/html")
        self.assertFalse(canon.changed())
        self.index.write_text("Changed")
        self.assertTrue(canon.changed())
        self.assertNotIn("OPENAI_API_KEY", web.browser_env())
        with patch.dict(
            os.environ,
            {
                "QTWEBENGINE_DISABLE_SANDBOX": "1",
                "QTWEBENGINE_REMOTE_DEBUGGING": "9999",
                "OPENAI_API_KEY": "demo",
                "CUSTOM_CODEX_API_KEY": "demo",
            },
        ):
            options = web.browser_env()
            for name in (
                "OPENAI_API_KEY",
                "CUSTOM_CODEX_API_KEY",
                "QTWEBENGINE_DISABLE_SANDBOX",
                "QTWEBENGINE_REMOTE_DEBUGGING",
            ):
                self.assertNotIn(name, options)

    def test_static_fallback_and_nested_read(self):
        self.index.unlink()
        with self.assertRaisesRegex(ValueError, "No start page"):
            web.start_page(self.folder)
        dest = self.folder / "dist"
        dest.mkdir()
        (dest / "index.html").write_text(PAGE)
        self.assertEqual(web.Site(self.folder, "auto").root, dest)
        self.assertEqual(web.start_page(self.folder), "dist/index.html")
        with self.assertRaises(ValueError):
            web.start_page(self.folder, "missing.html")
        with self.assertRaises(ValueError):
            web.Site(self.folder, "http://127.0.0.1:5173").read("index.html")

    def test_links_and_special_files_rejected(self):
        target = self.root / "other.html"
        target.write_text(PAGE)
        try:
            (self.folder / "link.html").symlink_to(target)
            (self.folder / "linked").symlink_to(self.root, target_is_directory=True)
            (self.folder / "another.html").hardlink_to(target)
        except OSError:
            self.skipTest("Link creation not permitted")
        for name in ("link.html", "linked/other.html", "another.html"):
            with self.assertRaises(ValueError):
                web.start_page(self.folder, name)
        self.assertEqual(set(history.scan(self.folder, self.store)[0]), {"index.html"})

    def test_bounded_interactions(self):
        self.assertEqual(len(web.test_steps(TEST)), 8)
        for value in (
            [{"action": "shell"}],
            [{"action": "click", "selector": ""}],
            TEST * 3,
            [{"action": "click", "selector": "x" * 260}],
            [{"action": "fill", "selector": "#email"}],
        ):
            with self.assertRaises(ValueError):
                web.test_steps(value)
        history.put_steps(self.store, TEST)
        self.assertEqual(history.saved_steps(self.store), web.test_steps(TEST))

    def test_partial_reports_rejected(self):
        with self.assertRaises(ValueError):
            web.validate_report({"entry": "index.html", "sizes": []}, "index.html")
        with self.assertRaises(ValueError):
            web.validate_report({"entry": "another.html"}, "index.html")
        with self.assertRaises(ValueError):
            web.validate_report({"entry": "index.html", "sizes": [{}] * 3}, "index.html")
        sizes = [
            dict(name=n, width=w, height=h, errors=[], warnings=[], files=1, links=0) for n, w, h in web.SIZES
        ]
        report = dict(entry="index.html", sizes=sizes, tests=1)
        self.assertTrue(web.passed(report))
        with self.assertRaises(ValueError):
            web.validate_report(report, "index.html", 2)
        sizes[-1]["files"] = 0
        self.assertFalse(web.passed(report))
        sizes.pop()
        self.assertFalse(web.passed(report))

    def test_worker_timeout_releases_owner_and_pipes(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import Mock

        worker = [sys.executable, "-E", "-B", "-c", "import time,sys;sys.stdin.readline();time.sleep(8)"]
        owner = SimpleNamespace(
            lock=threading.RLock(), cancelled=False, hold=False, web_process=None, check=Mock()
        )
        with (
            patch("web_preview.engine_available", return_value=True),
            patch("web_preview.browser_command", return_value=worker),
        ):
            with self.assertRaisesRegex(ValueError, "timed out"):
                web.verify(self.folder, "auto", owner, timeout=0.5)
        self.assertIsNone(owner.web_process)
        owner.check.assert_called_once()

    def test_dev_command_only_explicit_installed_framework(self):
        with self.assertRaises(ValueError):
            dev_server.command(self.folder, "anything", 6789)
        with self.assertRaises(ValueError):
            dev_server.command(self.folder, "Vite", 6789)
        file = self.folder / dev_server.PROGRAMS["Vite"]
        file.parent.mkdir(parents=True)
        file.write_text("fixture")
        with patch("dev_server.shutil.which", return_value=str(self.root / "node")):
            args = dev_server.command(self.folder, "Vite", 5173)
            self.assertIn("127.0.0.1", args)
            self.assertIn("--strictPort", args)
            with self.assertRaises(ValueError), patch("dev_server.subprocess.Popen") as popen:
                dev_server.Server(self.folder, "Vite", 5173, ["other"])
            popen.assert_not_called()


@unittest.skipUnless(os.getenv("CC_TEST_BROWSER") == "1", "Requires bundled Qt WebEngine")
class BrowserTests(unittest.TestCase):
    setUp = Files.setUp

    def test_load_actions_keyboard_and_screens(self):
        history.put_steps(self.store, TEST)
        result = history.verify_page(self.store, self.folder, "auto")
        self.assertTrue(web.passed(result), web.report_text(result))
        self.assertEqual(result["tests"], 8)
        (dest,) = history.captures(self.store)
        for name, width, height in web.SIZES:
            raw = (dest / (name.lower() + ".png")).read_bytes()
            self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual([int.from_bytes(raw[i : i + 4], "big") for i in [16, 20]], [width, height])
        self.assertNotIn("GARDEN", json.dumps(result))

    def test_download_target_checked_without_exposing_its_contents(self):
        self.index.write_text(PAGE + '<a download href="app.zip">Get the app</a>')
        archive = self.folder / "app.zip"
        archive.write_bytes(b"fixture file contents")
        checked = history.verify_page(self.store, self.folder, "auto")
        self.assertTrue(web.passed(checked), web.report_text(checked))
        self.assertNotIn("fixture file contents", json.dumps(checked))
        self.assertFalse(history.source_changed(self.folder, checked))
        self.assertTrue(all("existence only" in str(size["warnings"]) for size in checked["sizes"]))
        archive.unlink()
        self.assertTrue(history.source_changed(self.folder, checked))
        missing = web.verify(self.folder, "auto")
        self.assertFalse(web.passed(missing))
        self.assertIn("app.zip", web.report_text(missing))

    def test_page_errors_overflow_and_accessibility(self):
        self.index.write_text("""<!doctype html><title>Bad</title>
        <link rel="stylesheet" href="missing.css"><h1>Test</h1>
        <div style="width:600px;background:white;color:#eee">Low contrast</div>
        <button tabindex=2></button><img src="missing.jpg">
        <a href="#bad">Broken link</a><a href="no.html">Nowhere</a>
        <script>throw new Error('PRIVATE_TOKEN_SENTINEL')</script>""")
        report = web.verify(self.folder, "auto")
        self.assertFalse(web.passed(report))
        errors = " ".join(report["sizes"][0]["errors"])
        warnings = " ".join(report["sizes"][0]["warnings"])
        for word in ("missing.css", "missing.jpg", "JavaScript", "broken link", "no.html"):
            self.assertIn(word, errors)
        for word in ("contrast", "label", "alternative", "focus order", "viewport"):
            self.assertIn(word, warnings)
        self.assertNotIn("overflow", errors)
        self.assertIn("overflow", str(report["sizes"][2]["errors"]))
        self.assertNotIn("PRIVATE_TOKEN_SENTINEL", str(report))

    def test_blank_content_and_failed_action(self):
        self.index.write_text("<!doctype html><title>Blank</title><div hidden>Hidden</div>")
        result = web.verify(self.folder, "auto", steps=[dict(action="click", selector="#missing")])
        self.assertFalse(web.passed(result))
        self.assertIn("No visible", str(result))
        self.assertIn("target missing", str(result))

    def test_broken_state_after_last_click_is_detected(self):
        self.index.write_text(PAGE + '<script>go.onclick = () => document.body.innerHTML=""</script>')
        result = web.verify(self.folder, "auto", steps=[dict(action="click", selector="#go")])
        self.assertFalse(web.passed(result))
        self.assertTrue(all("No visible" in str(layout["errors"]) for layout in result["sizes"]))

    def test_last_saved_pass_does_not_survive_missing_start_page(self):
        report = history.verify_page(self.store, self.folder, "auto")
        self.assertTrue(web.passed(report))
        self.assertFalse(history.source_changed(self.folder, report))
        self.index.unlink()
        self.assertTrue(history.source_changed(self.folder, report))
        with self.assertRaisesRegex(ValueError, "No start page"):
            history.verify_page(self.store, self.folder, "auto")
        new, old = list(history.reports(self.store))
        self.assertFalse(web.passed(new[1]))
        self.assertIn("No start page", web.report_text(new[1]))
        self.assertTrue(web.passed(old[1]))

    def server(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                data = PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return seen, dev_server.origin(server.server_port)

    def test_local_server_and_no_external_requests(self):
        seen, url = self.server()
        self.index.write_text(
            PAGE
            + f'<link rel="stylesheet" href="{url}/online.css"><script>fetch("{url}/private").catch(()=>0)</script>'
        )
        local = web.verify(self.folder, "auto")
        self.assertEqual(seen, [])
        self.assertIn("skipped", web.report_text(local))
        external = web.verify(self.folder, url)
        self.assertTrue(web.passed(external), web.report_text(external))
        self.assertEqual(seen.count("/"), 3)

    def test_js_module_and_fetch_relative_local_assets(self):
        (self.folder / "data.json").write_text('{"count":4}')
        (self.folder / "init.mjs").write_text(
            'document.querySelector("h1").textContent=String((await (await fetch("./data.json")).json()).count)'
        )
        self.index.write_text(PAGE + '<script type="module" src="./init.mjs"></script>')
        report = web.verify(self.folder, "auto", steps=[dict(action="contains", selector="h1", value="4")])
        self.assertTrue(web.passed(report), web.report_text(report))

    def test_cancel_stalled_script(self):
        self.index.write_text("<h1>Test</h1><script>for(;;){}</script>")
        with self.assertRaisesRegex(ValueError, "timed out"):
            web.verify(self.folder, "auto", timeout=1.1)

    @unittest.skipUnless(shutil.which("node"), "Node required for the local server fixture")
    def test_start_and_close_local_dev_server(self):
        script = self.folder / dev_server.PROGRAMS["Vite"]
        script.parent.mkdir(parents=True)
        script.write_text(
            'require("node:http").createServer((q,s)=>{s.end("ok")}).listen(Number(process.env.PORT),"127.0.0.1");'
        )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        args = dev_server.command(self.folder, "Vite", port)
        server = dev_server.Server(self.folder, "Vite", port, args)
        self.addCleanup(server.close)
        for _ in range(80):
            if dev_server.available(port):
                break
            time.sleep(0.05)
        self.assertTrue(dev_server.available(port))
        server.close()
        server.proc.wait(timeout=8)
        self.assertFalse(dev_server.available(port))


@unittest.skipUnless(
    os.getenv("CC_TEST_BROWSER") == "1" and os.getenv("CC_TEST_CLIENT") == "1",
    "Requires bundled Codex and Qt WebEngine",
)
class BrowserClient(unittest.TestCase):
    def setUp(self):
        self.client = clients.LocalClients()
        self.addCleanup(self.client.doCleanups)
        self.client.setUp()
        self.ws = self.client.ws
        self.folder = str(self.client.folder)
        self.server = self.client.server
        self.server.requests = []
        self.index = self.client.folder / "index.html"
        self.index.write_text(PAGE)
        self.store = history.storage(self.ws, "local", self.folder)

    def test_direct_turn_presents_only_authorized_browser_tool(self):
        ws = self.ws
        ws.chat.select(self.folder)
        ws.send_message(
            ws.chat.ident, "Verify my site.", mode="development", webCheck="auto", checkpoint=True
        )
        ws.worker.join(58)
        self.assertFalse(ws.chat.busy or ws.chat.note, ws.chat.note)
        self.assertEqual(ws.chat.messages[-1][0], "Browser")
        self.assertIn("Local checks passed", ws.chat.messages[-1][1])
        (request,) = self.server.requests
        self.assertIn("verify_website", json.dumps(request["tools"]))
        self.assertNotIn("approved_apps", json.dumps(request["tools"]))
        self.assertIn("verify_website", json.dumps(request["input"]))
        self.assertEqual(len(history.checkpoints(self.store)), 1)
        self.assertEqual(len(history.captures(self.store)), 2)
        self.assertFalse(ws.jobs or ws.settings["enabled"])

    def test_completed_marker_stalls_on_browser_failure_and_one_fix_advances(self):
        ws = self.ws
        ws.settings["enabled"] = True
        self.server.checklists = []
        ws.change(
            dict(
                op="project",
                folder=self.folder,
                profile="local",
                track=True,
                priority="Normal",
                fallback="never",
            )
        )
        key = "local/folder/" + self.folder
        steps = [
            dict(step="Look at the webpage", status="pending"),
            dict(step="Check links", status="pending"),
        ]
        ws.change(dict(op="checklist", key=key, items=steps, profile="local"))
        ws.change(
            dict(
                op="add",
                folder=self.folder,
                title="Test site",
                prompt="Verify changes",
                pc=False,
                webCheck="auto",
                checkpoint=True,
                auto=True,
                continuous=key,
                approved=steps,
            )
        )
        job = ws.jobs[-1]
        self.index.write_text(PAGE + '<a href="#missing">Broken</a>')

        def run():
            ws.limits = dict(allowed=True, exhausted=False, windows=[dict(left=52)])
            ws.checked = time.time()
            with ws.lock:
                ws.schedule("local")
            ws.worker.join(55)
            self.assertIsNone(ws.active)

        run()
        self.assertEqual(job["state"], "Review")
        self.assertTrue(job["webFailed"])
        self.assertIn("broken link", job["webReport"])
        self.assertEqual(ws.settings["checklists"][key], steps)
        ws.schedule("local")
        self.assertIsNone(ws.active)
        original = job["thread"]
        with self.assertRaises(ValueError):
            ws.change(dict(op="run", id=job["id"]))
        with self.assertRaises(ValueError):
            ws.change(dict(op="fix", id=job["id"], report="old"))
        self.index.write_text(PAGE)
        ws.change(dict(op="fix", id=job["id"], report=job["webReport"]))
        run()
        self.assertEqual(job["thread"], original)
        self.assertFalse(job["webFailed"])
        self.assertEqual(job["state"], "Queued")
        self.assertEqual([s["status"] for s in ws.settings["checklists"][key]], ["completed", "pending"])
        self.assertEqual(len(self.server.checklists), 2)
        self.assertIn("one fix", self.server.checklists[-1])

    def test_real_paid_protocol_usage_stays_local_and_blocks_followup(self):
        ws = self.ws
        endpoint = f"http://127.0.0.1:{self.server.server_port}/v1"
        self.server.sources = []

        def account(client):
            return self.client.original_account(client) if client.paid_model else "chatgpt"

        with (
            patch.object(w.Codex, "account_type", account),
            patch.object(codex_bridge, "API_ENDPOINT", endpoint),
        ):
            ws.configure_api("gpt-5.4-mini", 0, project_key="sk-paid-fixture")
            ws.set_project("local", self.folder, "Normal", "api_only")
            ws.chat.select(self.folder)
            spend.configure(ws, "local", self.folder, "gpt-5.4-mini", 0.01, 5, [1000, 100, 2000])
            ws.send_message(
                ws.chat.ident, "Check local website", mode="development", payment="api_only", webCheck="auto"
            )
            stop = time.monotonic() + 22
            while not ws.approvals and ws.chat.busy and time.monotonic() < stop:
                time.sleep(0.03)
            self.assertTrue(ws.approvals, ws.chat.note)
            request = next(iter(ws.approvals.values()))["public"]
            ws.change(dict(op="answer", id=request["id"], allow=True, remember=True))
            ws.worker.join(55)
            self.assertFalse(ws.chat.busy or ws.chat.note, ws.chat.note)
            self.assertEqual(ws.chat.messages[-1][0], "Browser")
            view = spend.summary(ws.settings, dict(profile="local", folder=self.folder))
            self.assertEqual(view["turns"], 1)
            self.assertEqual(view["incomplete"], 0, view)
            self.assertAlmostEqual(view["today"], 0.014)
            with self.assertRaisesRegex(ValueError, "daily"):
                ws.send_message(ws.chat.ident, "Blocked", mode="development", payment="api_only")
            self.assertEqual(self.server.sources, ["api"])
            self.assertNotIn("sk-paid-fixture", ws.file.read_text())


if __name__ == "__main__":
    unittest.main()
