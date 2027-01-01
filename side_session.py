"""One tool-free, disposable side question. Never acquires the main thread writer."""
from pathlib import Path
import queue
import tempfile
import threading
import time

from accounts import matches
from chat_context import REFERENCE_RULE, turn_context
from codex_bridge import Codex, daemon
from live_control import validate
from queue_policy import daily_hold
from routing import allowance, chat_rule


class SideError(ValueError):
    """Locally authored, displayable cancellation or capability information."""


class SideRequest:
    """Own a single short-lived app-server process. No credentials or histories are copied."""
    def __init__(self, ws, ident, question, context):
        self.ws = ws
        self.ident = ident
        self.profile = ws.chat.profile
        self.folder = ws.chat.folder or ws.scratch()
        self.question = validate(question, 12000)
        self.context = validate(context, 32000) if context.strip() else ""
        self.cancelled = threading.Event()
        self.worker = self.client = None
        self.thread = self.turn = ""
        self.note = "Checking the included allowance…"
        self.reply = ""
        self.tokens = None
        self.done = self.success = False

    def current(self):
        ws = self.ws
        return (not self.cancelled.is_set() and not ws.closing and not ws.account_changed
                and self.profile == ws.settings["profile"] == ws.chat.profile
                and self.ident == ws.chat.ident and self.folder == (ws.chat.folder or ws.scratch()))

    def check(self, limits=None):
        ws = self.ws
        if not self.current() or ws.deleting or ws.maintenance or ws.media:
            raise SideError("This chat is unavailable. Reopen the side conversation.")
        if chat_rule(ws.settings, self.profile, self.folder, ws.scratch()) == "api_only":
            raise SideError("Side questions require included Codex. This folder is paid API only.")
        if daily_hold(ws.settings, "codex"):
            raise SideError("Review the current daily limit before asking another question.")
        if limits is not None and allowance(limits, ws.settings["reserve"]) != "available":
            raise SideError("Side questions require available Codex above your reserve.")

    def start(self):
        ws = self.ws
        with ws.lock:
            self.check()
            if self.worker or ws.side_request:
                raise SideError("Wait for the current side question or stop it first.")
            ws.side_request = self
            try:
                self.worker = daemon(self.execute)
            except RuntimeError:
                ws.side_request = None
                raise SideError("Could not start the side conversation.") from None

    def cancel(self):
        with self.ws.lock:
            if self.done or self.cancelled.is_set():
                return
            self.cancelled.set()
            self.note = "Stopping side reply…"
            if self.client:
                daemon(self.client.interrupt, self.thread, self.turn)

    def open_thread(self, folder):
        started = self.client.call("thread/start", dict(
            cwd=folder, modelProvider="openai", sandbox="read-only", approvalPolicy="never",
            ephemeral=True, isolatedDynamicTools=True, dynamicTools=[], environments=[],
            selectedCapabilityRoots=[], baseInstructions="You are a conversational assistant.",
            developerInstructions=("Answer only the side question using the supplied context. "
                                   "You have no access to files, projects, tools or other conversations. "
                                   "Do not execute or claim to execute any requested action. " + REFERENCE_RULE)))
        thread = started.get("thread") or {}
        sandbox = started.get("sandbox") or {}
        if (started.get("modelProvider") != "openai" or started.get("isolatedDynamicTools") is not True
                or started.get("approvalPolicy") != "never" or sandbox.get("type") != "readOnly"
                or sandbox.get("networkAccess") is not False or thread.get("ephemeral") is not True
                or not thread.get("id")):
            raise SideError("This Codex version did not confirm tool-free, read-only isolation. No question sent.")
        self.thread = thread["id"]

    def execute(self):
        ws = self.ws
        note = "Side conversation unavailable. Check Codex, sign-in and usage."
        success = False
        try:
            with tempfile.TemporaryDirectory(prefix="cc-side-") as folder:
                try:
                    with ws.lock:
                        self.check()
                        self.client = Codex(self.profile)
                    self.client.initialize(inventory=True)
                    if ws.owner and not matches(self.client, ws.owner):
                        ws.lose_account(self.profile)
                        return
                    if self.client.account_type() != "chatgpt":
                        raise SideError("Choose a profile signed in with ChatGPT. Paid API is disabled here.")
                    self.open_thread(str(Path(folder).resolve()))
                    limits = self.client.limits()
                    with ws.lock:
                        self.check(limits or {})
                        if ws.side_request is not self:
                            return
                        self.note = "Waiting for a reply…"
                    turn = self.client.call("turn/start", dict(
                        threadId=self.thread, input=[dict(type="text", text=self.question)],
                        additionalContext=turn_context(dict(imported=self.context)),
                        sandboxPolicy=dict(type="readOnly", networkAccess=False), approvalPolicy="never"))
                    self.turn = turn["turn"]["id"]
                    self.watch()
                    if ws.owner and not matches(self.client, ws.owner):
                        ws.lose_account(self.profile)
                        return
                    note, success = "Side reply complete", True
                finally:
                    if self.client:
                        self.client.close()
        except SideError as exc:
            note = str(exc)
        except Exception:
            # Server/process errors may include sensitive data. Use the
            # generic note and leave the question in the editor for review.
            pass
        finally:
            with ws.lock:
                if not self.current():
                    success, self.reply, note = False, "", "Side reply stopped."
                if ws.side_request is self:
                    ws.side_request = None
                    ws.refresh = True
                    ws.wake.set()
                self.note, self.done, self.success = note, True, success

    def watch(self):
        """Only transcript text and usage for our confirmed ephemeral thread."""
        complete, seen = [], set()
        until = time.monotonic() + 300
        while self.current() and time.monotonic() < until:
            try:
                event = self.client.events.get(timeout=1)
            except queue.Empty:
                continue
            if event is None:
                break
            if "id" in event:
                self.client.send(dict(id=event["id"], error=dict(code=-32601, message="Side tools disabled")))
                continue
            method, p = event.get("method"), event.get("params", {})
            if p.get("threadId") != self.thread:
                continue
            if method == "turn/completed" and p["turn"]["id"] == self.turn:
                if p["turn"].get("status") == "completed" and complete:
                    self.reply = "\n\n".join(complete)
                    return
                break
            if p.get("turnId") != self.turn:
                continue
            item = p.get("item") or {}
            if method == "thread/tokenUsage/updated":
                n = (p.get("tokenUsage", {}).get("total") or {}).get("totalTokens")
                if type(n) is int and 0 <= n < 10**14:
                    self.tokens = n
            if method == "item/agentMessage/delta":
                self.reply = (self.reply + p.get("delta", ""))[:64000]
            if method == "item/completed" and item.get("type") == "agentMessage":
                if item.get("id") and item["id"] in seen:
                    continue
                seen.add(item.get("id"))
                if text := item.get("text"):
                    if len("\n\n".join(complete)) + len(text) > 64000:
                        raise SideError("Side reply too long. Ask a shorter question.")
                    complete.append(text)
                    self.reply = "\n\n".join(complete) + "\n\n"
        raise SideError("Codex could not complete the side reply. Check the question and try again.")
