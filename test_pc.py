"""Opt-in Linux test. Only the temporary fixture window can receive input."""
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import workspace as w

NAME = "CustomCodexFixture"
TARGET = """
from linux_ui import require
require("Gtk", "3.0")
from gi.repository import Gtk, GLib
GLib.set_prgname("CustomCodexFixture")
GLib.set_application_name("CustomCodexFixture")
win = Gtk.Window(title="CustomCodexFixture")
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
entry = Gtk.Entry()
entry.get_accessible().set_name("Scratch field")
button = Gtk.Button(label="Confirm sample")
button.connect("clicked", lambda *_: print(entry.get_text(), flush=True))
box.add(entry)
box.add(button)
win.add(box)
win.show_all()
print("READY", flush=True)
Gtk.main()
"""


def read_line(process, timeout=10):
    ready, _, _ = select.select([process.stdout], [], [], timeout)
    if not ready:
        raise AssertionError("Did not receive the expected event from the fixture.")
    return process.stdout.readline().strip()


@unittest.skipUnless(sys.platform.startswith("linux") and os.getenv("CC_TEST_PC") == "1",
                     "Requires a disposable Linux desktop")
class DesktopInteraction(unittest.TestCase):
    def start_process(self, *args):
        # Match the packaged helper even when tests are in a separate directory.
        proc = subprocess.Popen(["/usr/bin/python3", "-B", *args], cwd=w.ROOT,
                                text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        def finish():
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=5)
            proc.stdout.close()
            proc.stdin.close()
        self.addCleanup(finish)
        return proc

    def test_helper_and_mcp(self):
        self.exercise_window(direct=False)

    def test_direct_chat_and_mcp(self):
        self.exercise_window(direct=True)

    def exercise_window(self, direct):
        fixture = self.start_process("-c", TARGET)
        self.assertEqual(read_line(fixture), "READY")
        for _ in range(15):
            if NAME in w.helper("list", {}):
                break
            time.sleep(.15)
        else:
            self.fail("Test window did not appear on the accessibility bus.")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.object(w, "FILE", Path(tmp.name) / "workspace.json"), patch.object(w, "daemon"), \
             patch.dict(os.environ, {"CUSTOM_CODEX_API_KEY": "", "OPENAI_ADMIN_KEY": ""}):
            ws = w.Workspace()
            ws.settings.update(notify=False, apps=[NAME])
            ws.access.update(input=True)
            if direct:
                ws.settings.update(enabled=False)
                ws.chat.select(str(Path(tmp.name).resolve()))
                ws.send_message(ws.chat.ident, "Look at the fixture only", pc=True)
                run = ws.active
                self.assertIsInstance(run, w.DirectRun)
                self.assertFalse(ws.jobs or ws.events)
            else:
                ws.change(dict(op="add", folder=tmp.name, title="PC test", prompt="Test", auto=True, pc=True))
                run = ws.active = w.Run(ws, ws.jobs[0])
        approvals = []

        def approve(title, details):
            approvals.append(title)
            return title in ("inspect_app " + NAME, ) or title.startswith(
                ("type_text " + NAME + " · ", "click " + NAME + " · "))

        run.approve = approve
        with run.desktop_server() as address:
            mcp = self.start_process(str(w.ROOT / "desktop.py"), "mcp", address)

            def tool(name, **kwargs):
                mcp.stdin.write(json.dumps({"id": 1, "jsonrpc": "2.0", "method": "tools/call",
                    "params": {"name": name, "arguments": kwargs}}) + "\n")
                mcp.stdin.flush()
                result = json.loads(read_line(mcp))["result"]
                text = result["content"][0]["text"]
                if result.get("isError"):
                    return text
                return json.loads(text)

            self.assertEqual(tool("approved_apps"), [NAME])
            self.assertIn("outside", tool("inspect_app", app="Other"))
            self.assertIn("off", tool("screenshot"))
            self.assertFalse(approvals)
            controls = tool("inspect_app", app=NAME)
            field = next(x for x in controls if x["name"] == "Scratch field")
            self.assertEqual(tool("type_text", app=NAME, control=field["control"], text="Trial 42"),
                             "Action performed.")
            self.assertIn("Inspect", tool("click", app=NAME, control=field["control"]))
            controls = tool("inspect_app", app=NAME)
            button = next(x for x in controls if x["name"] == "Confirm sample")
            self.assertEqual(tool("click", app=NAME, control=button["control"]), "Action performed.")
            self.assertEqual(read_line(fixture), "Trial 42")
            self.assertEqual(len(approvals), 4)
            if direct:
                self.assertFalse(ws.settings["enabled"])
                self.assertFalse(ws.jobs or ws.events)
            ws.change({"op": "stop"})
            self.assertFalse(ws.access["input"])


if __name__ == "__main__":
    unittest.main()
