"""One interactive conversation in memory. Codex owns the durable thread history."""
from pathlib import Path
import threading
import time
from uuid import uuid4

from accounts import matches
from chat_context import library
from chat_state import load_timing, save_timing
from codex_bridge import Codex, daemon, turn_still_open
from inventory import assignment, clean_text, indexed_rows
from live_control import wait_seconds
from routing import DIRECT_PAID, chat_rule


def history_rows(turns, times=None):
    rows = []
    for turn in reversed(turns):
        for item in turn.get("items", []):
            if item.get("type") == "userMessage":
                text = "\n".join(part.get("text", "") for part in item.get("content", []) if part.get("type") == "text")
                rows.append(("You", text or "[Attachment]"))
                stamp, fallback = item.get("startedAtMs"), turn.get("startedAt")
            elif item.get("type") == "agentMessage" and item.get("text"):
                rows.append(("Codex", item["text"]))
                stamp, fallback = item.get("completedAtMs"), turn.get("completedAt")
            else:
                continue
            if times is not None:
                times.append(stamp / 1000 if isinstance(stamp, (int, float)) else fallback)
    return rows


class Conversation:
    def __init__(self, ws):
        self.ws = ws
        self.reader = self.follower = None
        self.reset()

    def reset(self, folder="", thread="", title="New chat", project=""):
        if self.reader:
            daemon(self.reader.close)
            self.reader = None
        self.stop_following()
        self.poll_at = self.visible_until = 0
        self.tail_size = 0
        self.tail_rows = None
        self.external_active = self.ready = self.older_page = False
        self.ident = uuid4().hex
        self.profile = self.ws.settings["profile"]
        self.folder, self.thread, self.title = folder, thread, title
        self.project = project
        self.payment_revision = 0
        self.paid_approval = None
        self.messages = []
        self.times = []
        self.started_at = self.ended_at = None
        self.wait_seconds = None
        self.origin = None
        self.seen_pages = set()
        self.last = self.cursor = self.updated = None
        self.note = self.unsent = self.pending = ""
        self.after_reply = False
        self.source = ""
        self.busy = self.loading = self.failed = False

    def payment_policy(self, payment):
        ws = self.ws
        rule = chat_rule(ws.settings, self.profile, self.folder, ws.scratch())
        return (self.ident, self.profile, self.folder, self.project, payment, self.payment_revision,
                ws.key_revision, ws.settings["apiModel"], ws.settings["budget"], ws.settings["reserve"], rule)

    def can_reuse_payment(self):
        return bool(self.thread and self.paid_approval == (self.thread, self.payment_policy("api_only")))

    def forget_payment(self):
        # Also invalidate an approval still in flight. Never write consent to local storage.
        self.payment_revision += 1
        self.paid_approval = None

    def continue_copy(self, snapshot, folder="", project=""):
        with self.ws.lock:
            self.select(folder=folder, project=project)
            self.origin = snapshot
            self.title = snapshot.title
            self.messages = list(snapshot.rows)
            self.note = "Synced copy · Review before sending. " + (
                "Uses your selected project." if project else "No project or desktop access inherited.")

    def held(self):
        if not self.thread:
            return ""
        if any(j["thread"] == self.thread and j["profile"] == self.profile and j["state"] not in ("Done", "Failed")
               for j in self.ws.jobs):
            return "This chat has a queue task. Use Queue or start a new chat."
        if self.external_active or any(t["id"] == self.thread and t.get("active") for t in self.ws.threads):
            return "This chat is active elsewhere. Wait for it to finish."
        return ""

    def queue_run(self):
        if self.thread:
            for run in self.ws.runs:
                job = run.job
                if (not job.get("direct") and getattr(run, "turn", None) and
                        (job["profile"], job.get("thread"), job["folder"]) == (self.profile, self.thread, self.folder)):
                    return run

    def with_reply(self, run):
        # A read started mid-turn may already contain the same prompt and some
        # completed items. Replace just that turn with the writer's live copy.
        rows = self.messages
        if self.last == run.turn and self.tail_size:
            rows = rows[:-self.tail_size]
        return rows + run.chat_rows

    def with_times(self, run, total, ended=None):
        prior = total - len(run.chat_rows)
        times = self.times[:prior]
        times.extend([None] * (prior - len(times)))
        observed = getattr(run, "chat_times", ())
        for i, (role, _) in enumerate(run.chat_rows):
            fallback = run.job.get("startedAt") if role.startswith("You") else ended
            times.append(observed[i] if i < len(observed) and observed[i] is not None else fallback)
        return times

    def append_message(self, role, text):
        self.times.extend([None] * (len(self.messages) - len(self.times)))
        self.messages.append((role, text))
        self.times.append(time.time())

    def finish_timer(self, run):
        self.started_at, self.ended_at = run.job.get("startedAt"), time.time()
        self.wait_seconds = wait_seconds(run.job, self.ended_at)
        if getattr(run, "turn", None) and (run.job.get("sent") or not run.job.get("direct")):
            try:
                save_timing(self.ws, run.job, run.turn, self.ended_at, self.wait_seconds)
            except OSError:
                # Local storage failure must never interrupt cleanup or cause
                # automatic resubmission of a completed or paid request.
                self.note = (self.note + "  " if self.note else "") + "Could not save the reply timer."

    def finish_queue(self, run):
        if self.queue_run() is not run:
            return
        self.forget_payment()
        self.messages = self.with_reply(run)
        self.note = ""
        self.finish_timer(run)
        self.times = self.with_times(run, len(self.messages), self.ended_at)
        self.tail_size = len(run.chat_rows)
        if run.live:
            self.append_message("Codex · partial", run.live)
            self.tail_size += 1
        self.last, self.updated = run.turn, None
        self.ready, self.external_active = True, False
        self.tail_rows = None
        self.failed = False

    def view(self):
        run = self.queue_run()
        timed_run = run or (self.ws.active if self.busy else None)
        messages = self.with_reply(run) if run else list(self.messages)
        times = self.with_times(run, len(messages)) if run else list(self.times)
        if self.pending:
            messages.append(("You · sending", self.pending))
            times.append(self.started_at)
        block = self.held() if not self.busy else ""
        if run:
            block = "Live from Queue · Use Queue to control this task."
        return dict(id=self.ident, profile=self.profile, folder=self.folder, thread=self.thread, title=self.title,
                    project=self.project, paidApproved=self.can_reuse_payment(),
                    messages=messages, times=times, startedAt=run.job.get("startedAt") if run else self.started_at,
                    endedAt=None if run else self.ended_at,
                    waitSeconds=wait_seconds(timed_run.job) if timed_run else self.wait_seconds,
                    waiting=bool(timed_run and timed_run.job.get("waitingSince")),
                    note=self.note, busy=self.busy, loading=self.loading, source=self.source,
                    blocked=block, failed=self.failed, older=bool(self.cursor), olderPage=self.older_page,
                    following=bool(run or self.external_active),
                    live=run.live if run else self.ws.live if self.busy else "",
                    unsent=self.unsent, afterReply=self.after_reply)

    def select(self, folder="", thread="", older=False, project=None):
        ws = self.ws
        with ws.lock:
            if ws.closing or ws.account_changed or self.profile != ws.settings["profile"]:
                raise ValueError("Reconnect your account.")
            if self.busy:
                raise ValueError("Finish or stop the current reply first.")
            if older:
                if self.loading or not self.cursor:
                    return
            elif thread:
                t = next((t for t in ws.visible_threads() if t["id"] == thread and not t.get("archived")), None)
                if t and t.get("cwd"):
                    overrides = ws.settings.get("threadProjects", {}).get(self.profile, {})
                    chosen = overrides.get(thread, project if project is not None else t.get("project") or "")
                    if thread in ws.settings.get("linkedChatProjects", {}).get(self.profile, {}):
                        chosen = ""
                    self.reset(t["cwd"], thread, t["title"], chosen)
                elif thread == self.thread:
                    self.reset(self.folder, thread, self.title, self.project)
                else:
                    raise ValueError("This conversation is unavailable. Refresh local chats.")
            else:
                self.reset(folder, project=project or "")
                return
            self.stop_following()
            self.older_page = bool(older)
            self.loading = True
            self.note = "Loading conversation…"
            daemon(self._history, self.ident, self.profile, self.folder, self.thread, self.cursor)

    def follow_local(self, catalog):
        """Follow the same saved thread without taking a writer or touching the editor."""
        ws = self.ws
        if (not self.thread or self.loading or self.busy or ws.active or ws.deleting or ws.media
                or catalog.get("loading") or ws.closing or ws.account_changed):
            return
        item = next((t for t in catalog["threads"] if t["id"] == self.thread), None)
        if not item or item.get("archived") or item.get("cwd") != self.folder:
            self.failed = True
            self.forget_payment()
            self.note = "Chat moved, archived or unavailable. Refresh and choose it again before sending."
            return
        self.title = item["title"]
        if not catalog.get("warning"):
            rows = indexed_rows(self.profile, catalog, ws.settings, ws.jobs)
            project = next((assignment(p) for p in rows if any(t["id"] == self.thread for t in p["threads"])), "")
            if self.thread in ws.settings.get("linkedChatProjects", {}).get(self.profile, {}):
                project = ""
            if project != self.project:
                self.forget_payment()
                self.project = project
        if item.get("active") or item.get("historyError") or not item.get("lastTurn"):
            return
        if item["lastTurn"] == self.last and not self.failed and not self.external_active:
            return
        self.forget_payment()
        self.stop_following()
        self.loading = True
        self.note = "Loading new replies from the local Codex profile…"
        daemon(self._history, self.ident, self.profile, self.folder, self.thread, None, True)

    def stop_following(self):
        if self.follower:
            self.follower.set()
            self.follower = None

    def can_follow(self):
        ws = self.ws
        writing = any((r.job.get("profile"), r.job.get("thread")) == (self.profile, self.thread)
                      for r in ws.runs)
        return (self.ready and self.thread and not (self.loading or self.busy or self.failed
                or ws.closing or ws.account_changed or ws.deleting or ws.media or writing)
                and self.profile == ws.settings["profile"]
                and library(ws.settings, self.profile).get("liveLocal", True))

    def pulse(self):
        """Called only while Chat is visible. Keep at most one read-only follower."""
        now = time.monotonic()
        self.visible_until = now + 1.5
        if not self.can_follow():
            self.stop_following()
        elif not self.follower and now >= self.poll_at:
            self.follower = threading.Event()
            daemon(self._follow, self.follower, self.profile, self.folder, self.thread)

    def _follow(self, stop, profile, folder, thread):
        # Poll just this thread, never resume or start a writer, scan a project,
        # send a message or publish edits. Discard stale reads after navigation.
        ws, client = self.ws, None

        def current():
            return (self.follower is stop and not stop.is_set() and self.can_follow()
                    and self.visible_until > time.monotonic())

        try:
            while not stop.is_set():
                with ws.lock:
                    if not current():
                        return
                    last = self.last
                if not client:
                    client = Codex(profile)
                    client.initialize(inventory=True)
                if ws.owner and not matches(client, ws.owner):
                    with ws.lock:
                        if current():
                            ws.lose_account(profile)
                    return
                info = client.call("thread/read", {"threadId": thread}, timeout=8)["thread"]
                if Path(info["cwd"]).resolve() != Path(folder) or info.get("id", thread) != thread:
                    with ws.lock:
                        if current():
                            self.failed = True
                            self.forget_payment()
                            self.note = "The chat moved. Select it again before sending."
                    return
                args = dict(threadId=thread, limit=2, sortDirection="desc", itemsView="summary", deferImages=True)
                page = client.call("thread/turns/list", args, timeout=8)
                data = page["data"]
                if last and data and not any(t["id"] == last for t in data):
                    # Several turns can arrive between two reads. Recover the full head.
                    page = client.call("thread/turns/list", dict(args, limit=30, itemsView="full"), timeout=12)
                    data = page["data"]
                with ws.lock:
                    if not current() or self.last != last:
                        return
                    changed = bool(data and (data[0]["id"] != last or turn_still_open(data[0]) != self.external_active
                                   or (self.tail_rows is not None and history_rows(data[:1]) != self.tail_rows)))
                if changed and ws.owner and not matches(client, ws.owner):
                    with ws.lock:
                        if current():
                            ws.lose_account(profile)
                    return
                with ws.lock:
                    if not current() or self.last != last:
                        return
                    if changed:
                        self.forget_payment()
                        was_active = self.external_active
                        self._merge(info, page, refresh=True)
                        if was_active != self.external_active or self.last != last:
                            ws.scan.set()
                    delay = 1 if self.external_active else 3
                stop.wait(delay)
        except Exception:
            # A transient reader error must never erase the previous history or
            # draft. Fall back to the normal index and retry with a new reader.
            with ws.lock:
                if self.follower is stop:
                    self.poll_at = time.monotonic() + 8
        finally:
            if client:
                client.close()
            with ws.lock:
                if self.follower is stop:
                    self.follower = None

    def _merge(self, info, page, cursor=None, refresh=False):
        data = page["data"]
        if cursor:
            self.seen_pages.add(cursor)
            if page.get("nextCursor") in self.seen_pages:
                raise ValueError("Repeated history page")
            times = []
            self.messages = history_rows(data, times) + self.messages
            self.times = times + self.times
            self.cursor = page.get("nextCursor")
            self.note = ""
            return
        overlap = None
        if refresh and self.last and not self.failed:
            overlap = next((i for i, t in enumerate(data) if t["id"] == self.last), None)
        if overlap is not None:
            # Keep older pages and friendly labels on locally sent messages.
            # An external turn can gain new replies without changing its ID.
            if self.tail_size and (self.external_active or (overlap == 0 and self.tail_rows is not None)):
                self.messages = self.messages[:-self.tail_size]
                self.times = self.times[:-self.tail_size]
                overlap += 1
            self.messages.extend(history_rows(data[:overlap], self.times))
        else:
            self.seen_pages.clear()
            self.times = []
            self.messages = history_rows(data, self.times)
            self.cursor = page.get("nextCursor")
        self.last = data[0]["id"] if data else None
        self.updated = info.get("updatedAt")
        self.tail_rows = history_rows(data[:1])
        self.tail_size = len(self.tail_rows)
        self.external_active = bool(data and turn_still_open(data[0]))
        if not data:
            self.started_at = self.ended_at = self.wait_seconds = None
        elif not refresh or overlap != 0:
            timing = (None if self.external_active else
                      load_timing(self.ws, self.profile, self.thread, self.last))
            self.started_at, self.ended_at, self.wait_seconds = timing or (
                data[0].get("startedAt"), data[0].get("completedAt"), None)
        self.failed, self.ready = False, True
        self.note = ""

    def _history(self, ident, profile, folder, thread, cursor, refresh=False):
        ws = self.ws
        client = None
        try:
            client = Codex(profile)
            with ws.lock:
                if self.ident != ident or ws.closing or ws.account_changed:
                    return
                self.reader = client
                last = self.last
            client.initialize(inventory=True)
            if ws.owner and not matches(client, ws.owner):
                return ws.lose_account(profile)
            info = client.call("thread/read", {"threadId": thread})["thread"]
            if Path(info["cwd"]).resolve() != Path(folder) or info.get("id", thread) != thread:
                raise ValueError
            args = dict(threadId=thread, sortDirection="desc", limit=30, itemsView="full", deferImages=True)
            if cursor:
                args["cursor"] = cursor
            page = client.call("thread/turns/list", args)
            if ws.owner and not matches(client, ws.owner):
                return ws.lose_account(profile)
            with ws.lock:
                if self.ident != ident or ws.closing or ws.account_changed:
                    return
                if not cursor and self.last != last:
                    # The queue finished while this read was pending. Preserve
                    # its accepted response and prepend the earlier history.
                    if not refresh:
                        history = [t for t in page["data"] if t["id"] != self.last]
                        times = []
                        self.messages = history_rows(history, times) + self.messages
                        self.times = times + self.times
                        self.cursor = page.get("nextCursor")
                    return
                self._merge(info, page, cursor, refresh)
        except Exception:
            with ws.lock:
                if self.ident == ident and not self.queue_run() and (cursor or not self.ready):
                    self.failed = not cursor
                    self.note = "Could not read this chat. Reload it or start a new one."
        finally:
            if client:
                client.close()
            with ws.lock:
                if self.ident == ident:
                    self.reader = None
                    self.loading = self.older_page = False

    def prepare(self, ident, prompt, pc, payment="codex"):
        if self.ws.closing or self.ws.account_changed or self.profile != self.ws.settings["profile"] or ident != self.ident:
            raise ValueError("The chat changed. Select it again.")
        if self.busy or self.ws.active:
            raise ValueError("Another turn is running. Wait for it to finish.")
        if self.loading or self.failed:
            raise ValueError("Wait for the conversation to load or reload it.")
        if self.held():
            raise ValueError(self.held())
        if not prompt or len(prompt) > 30000:
            raise ValueError("Enter a message of up to 30,000 characters.")
        if pc and not any(self.ws.access.values()):
            raise ValueError("Configure Desktop access before enabling desktop tools.")
        self.stop_following()
        self.source = ""
        self.after_reply = False
        self.busy, self.unsent, self.note = True, "", ("Checking API access…" if payment in DIRECT_PAID
                                                     else "Checking Codex allowance…")
        self.pending = prompt
        if not self.thread:
            self.title = clean_text(prompt, 80)
        local = self.project.startswith("folder/")
        return dict(id=self.ident, direct=True, folder=self.folder, thread=self.thread, title=self.title,
                    profile=self.profile, updated=self.updated, lastTurn=self.last, prompt=prompt,
                    pc=bool(pc), payment=payment, runs=1, sent=False, state="Running",
                    projectId="" if local else self.project, localProject=self.project if local else "")

    def event(self, job, kind, text):
        if job["id"] != self.ident:
            return
        if kind == "Codex" and text:
            self.append_message("Codex", text)
            self.note = "Working…"
        elif kind == "Browser result":
            self.append_message("Browser", text)
        elif kind in ("Browser", "Checkpoint"):
            self.note = kind + " · " + clean_text(text, 150)
        elif kind == "Action":
            self.note = "Working · " + clean_text(text, 150)
        elif kind in ("Approval needed", "Desktop", "Approved", "Denied", "Desktop unavailable"):
            self.note = kind + " · " + clean_text(text, 150)
