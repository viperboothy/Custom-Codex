"""Per-turn controls and evidence for Chat. All mutable state belongs to ws.lock.

Neither direct prompts nor activity payloads go into the shared queue JSON. We
keep a bounded set of summaries for the current workspace, keyed by profile,
canonical folder and thread. Queue follow-ups use the queue's own durable,
version-checked next-turn settings. The two paths never exchange payment consent.
"""
from dataclasses import dataclass, field
from pathlib import Path
import re
import shlex
import time
from uuid import uuid4

from codex_bridge import daemon
from inventory import clean_text
from models import task_selection
from routing import project_rule, allowance
from task_control import command_matches, revision


def wait_seconds(job, now=None):
    """Combined durations for approvals and blocking questions in this turn."""
    total = job.get("approvalSeconds", 0)
    if (since := job.get("waitingSince")) is not None:
        total += max(0, (time.time() if now is None else now) - since)
    return total


def current_run(ws):
    """Only a writer owned by *this workspace* can receive live input."""
    chat = ws.chat
    if ws.closing or ws.account_changed or chat.profile != ws.settings["profile"]:
        return None
    for run in ws.runs:
        job = run.job
        if (job.get("profile"), job.get("folder"), job.get("thread")) != (chat.profile, chat.folder, chat.thread):
            continue
        if job.get("direct"):
            if chat.busy and chat.ident == job["id"]:
                return run
        elif chat.thread and run.turn:
            return run


def active(run):
    return bool(run and run.client and run.turn and run in run.ws.runs
                and not (run.finished.is_set() or run.post or run.hold or run.cancelled
                         or run.ws.closing or run.ws.account_changed)
                and run.ws.settings["profile"] == run.job["profile"])


def chat_key(chat):
    return chat.profile, chat.folder, chat.thread


@dataclass(frozen=True, eq=False)
class HeldDraft:
    """One unsent, in-memory message per chat, independent of recent activity."""
    text: str


def held_draft(ws):
    if not (ws.closing or ws.account_changed or ws.deleting) and ws.chat.profile == ws.settings["profile"]:
        return ws.held_followups.get(chat_key(ws.chat))


def _hold(run, text):
    if not (run.ws.closing or run.ws.account_changed) and run.job.get("thread"):
        key = (run.job["profile"], run.job["folder"], run.job["thread"])
        run.ws.held_followups[key] = HeldDraft(text)


def last_activity(ws):
    run = current_run(ws)
    if run:
        return run.activity
    chat = ws.chat
    data = getattr(ws, "recent_turns", {}).get(chat_key(chat))
    if data and data.turn == chat.last:
        return data


def can_steer(run):
    return (active(run) and not run.job.get("compact") and not run.activity.sending
            and not run.activity.uncertain)


def _reader_waiting(run):
    return any(item.get("owner") is run and item.get("blocksReader")
               for item in run.ws.approvals.values())


def validate(text, size=30000):
    if not isinstance(text, str) or not text.strip() or len(text.strip()) > size or "\x00" in text:
        raise ValueError(f"Enter a message of up to {size:,} characters.")
    return text.strip()


def check_target(ws, run, ident, turn):
    if (not active(run) or current_run(ws) is not run or ws.chat.ident != ident
            or run.turn != turn or ws.chat.failed or ws.deleting or ws.maintenance or ws.media
            or run.job.get("compact")):
        raise ValueError("The turn changed or stopped. Your draft was kept. Review the chat before sending.")
    if Path(run.job["folder"]).resolve() != Path(run.job["folder"]) or not Path(run.job["folder"]).is_dir():
        raise ValueError("The working folder moved. Your draft was kept.")


def steer(ws, run, ident, turn, text, *, paid_confirmed=False):
    """Send once using the server's turn precondition. Only the watcher can mark it accepted."""
    text = validate(text)
    with ws.lock:
        check_target(ws, run, ident, turn)
        if run.activity.uncertain:
            raise ValueError("Delivery is uncertain. Review the conversation after this reply.")
        if not can_steer(run):
            raise ValueError("Please wait for the previous message to be acknowledged.")
        if run.source == "api" and not paid_confirmed:
            raise ValueError("Confirm the additional paid API work first.")
        route = ws.route(run.job)
        if route.source != run.source or run.source not in ("api", "codex"):
            raise ValueError("Allowance or permissions changed. Check the task before sending.")
        request_id = "steer-" + uuid4().hex
        delivery = Delivery(request_id, text)
        delivery.approval_wait(_reader_waiting(run))
        run.activity.sending = delivery
        # A steering reply has its own response path in Codex._read. Normal RPC,
        # cancellation and the reserve interrupt cannot consume or wait on it.
        payload = dict(method="turn/steer", id=request_id, params=dict(
            threadId=ws.chat.thread, expectedTurnId=turn, clientUserMessageId=request_id,
            input=[dict(type="text", text=text, text_elements=[])]))
        try:
            delivery.writer = daemon(_write_steer, run, ident, turn, payload, delivery)
        except RuntimeError:
            run.activity.fail_delivery("Live send could not start. Draft kept.")
        return delivery


def _write_steer(run, ident, turn, payload, delivery):
    """A slow or disconnected stdio pipe must not block the GUI or the workspace."""
    ws = run.ws
    try:
        with ws.lock:
            if run.activity.sending is not delivery:
                return
            check_target(ws, run, ident, turn)
            if ws.route(run.job).source != run.source:
                raise ValueError
            client = run.client
    except (OSError, ValueError):
        with ws.lock:
            if run.activity.sending is delivery:
                run.activity.fail_delivery("The active turn changed. Draft kept.")
        return
    try:
        client.send(payload)
    except (OSError, ValueError):
        with ws.lock:
            if run.activity.sending is delivery:
                run.activity.fail_delivery("Delivery unknown. Review after this reply.", uncertain=True)


def pending_text(run):
    if run.activity.staged:
        return run.activity.staged
    if run.job.get("direct"):
        return run.activity.after
    return run.job.get("nextSettings", {}).get("instructions", "")


def can_defer(run):
    if (not active(run) or run.job.get("compact") or run.source != "codex"
            or run.job.get("boardTask") or run.activity.uncertain or run.activity.sending
            or (held_draft(run.ws) and not pending_text(run))):
        return False
    if run.job.get("direct"):
        # No implied desktop-tool access, scheduled checks or paid fallback.
        return not run.job.get("pc") and run.job.get("payment") in ("auto", "codex")
    job = run.job
    rule = project_rule(run.ws.settings, job["profile"], job["folder"])["fallback"]
    return (rule == "never" and job.get("nextSettings", {}).get("payment", job.get("payment")) != "api_only")


def defer(ws, run, ident, turn, text, expected, *, draft_only=False):
    """One editable next message. Compare and swap to avoid stale dialog writes."""
    with ws.lock:
        check_target(ws, run, ident, turn)
        if text and not expected and held_draft(ws):
            raise ValueError("Restore the held follow-up before saving another.")
        if pending_text(run) != expected or (expected and bool(run.activity.staged) != draft_only):
            raise ValueError("The follow-up or allowance changed. Review the active task.")
        if draft_only:
            # No payment authorization or queue settings are stored with a draft.
            run.activity.staged = validate(text) if text else ""
        elif run.job.get("boardTask") or (text and not can_defer(run)):
            raise ValueError("The follow-up or allowance changed. Review the active task.")
        elif run.job.get("direct"):
            run.activity.after = validate(text) if text else ""
        else:
            value = validate(text, 12000) if text else ""
            ws.change(dict(op="configure", id=run.job["id"], expected=revision(run.job), instructions=value))


def finish_deferred(run, outcome):
    """Called after end_run under the same lock. Never dispatch on a stop or retry."""
    ws, chat, job, text = run.ws, run.ws.chat, run.job, run.activity.after
    run.activity.after = ""
    if not text or not job.get("direct") or ws.closing or ws.account_changed or chat.ident != job["id"]:
        return
    if (outcome == "Done" and not (run.hold or run.cancelled or ws.active)
            and chat.last == run.turn and chat.thread == job["thread"]
            and chat.profile == ws.settings["profile"] == job["profile"] and chat.folder == job["folder"]
            and allowance(ws.limits, ws.settings["reserve"]) == "available"
            and run.source == "codex" and job.get("payment") in ("codex", "auto")
            and not job.get("pc")):
        try:
            # Reuse the same validation, account, memory, permission and payment
            # gates as an explicit Send. Do not repeat attachments or paid consent.
            ws.send_message(chat.ident, text, payment="codex", mode=job.get("chatMode"),
                            **task_selection(job))
            # We still own ws.lock. Recheck the reserve on the worker's fresh
            # allowance read before allowing the follow-up to reach Codex.
            ws.active.job["afterReply"] = chat.after_reply = True
            return
        except (OSError, ValueError):
            pass
    _hold(run, text)
    chat.note = (chat.note + "  " if chat.note else "") + "Follow-up held. Open Held draft to review it."


def compact(ws, ident, thread):
    """Prepare an included, read-only direct run without sending an artificial message."""
    from workspace import DirectRun
    with ws.lock:
        chat = ws.chat
        if (not thread or thread != chat.thread or ws.maintenance or ws.media or ws.deleting
                or not chat.ready or chat.loading or chat.failed or chat.busy or ws.active or chat.held()):
            raise ValueError("Open an available, idle conversation before compacting.")
        folder = ws.chat_folder(ident)
        if allowance(ws.limits, ws.settings["reserve"]) != "available" or ws.route(dict(
                         direct=True, folder=folder, profile=chat.profile, payment="codex",
                         pc=False, chatMode="assistant")).source != "codex":
            raise ValueError("Compaction requires available included Codex above your reserve.")
        chat.forget_payment()
        job = chat.prepare(ident, "Compact conversation", False)
        job.update(chatMode="assistant", compact=True)
        chat.pending = ""
        ws.start_run(DirectRun(ws, job))


def _questions(params):
    items = params.get("questions")
    if not isinstance(items, list) or not 1 <= len(items) <= 8:
        raise ValueError("Invalid question list.")
    result = {}
    for item in items:
        if not isinstance(item, dict) or item.get("isSecret"):
            raise ValueError("Secret requests are not accepted through Chat.")
        ident = validate(item.get("id"), 160)
        if ident in result or ident != item["id"]:
            raise ValueError("Invalid question ID.")
        options = item.get("options") or []
        if not isinstance(options, list) or len(options) > 12:
            raise ValueError("Invalid question options.")
        choices = {}
        for option in options:
            if not isinstance(option, dict):
                raise ValueError("Invalid question option.")
            key = validate(option.get("label"), 256)
            if key in choices or key != option["label"]:
                raise ValueError("Invalid question option.")
            detail = option.get("description") or ""
            if not isinstance(detail, str) or len(detail) > 4096:
                raise ValueError("Invalid question description.")
            choices[key] = detail
        header = item.get("header") or ""
        if not isinstance(header, str) or len(header) > 500:
            raise ValueError("Invalid question heading.")
        result[ident] = dict(prompt=validate(item.get("question"), 8192), title=header, choices=choices,
                             other=not choices or item.get("isOther") is True)
    return result


@dataclass(eq=False)
class Request:
    key: object
    questions: dict
    blocking: bool
    answering: bool = False
    # Each app-server process can reuse RPC identifiers. Keep notification
    # links unique without persisting a question or answer.
    notice: str = field(default_factory=lambda: uuid4().hex)


def ask(run, msg):
    """Do not block watch(). It must still handle cancellation, events and limits."""
    p = msg.get("params") or {}
    request_id = msg["id"]
    with run.lock:
        try:
            if (not active(run) or p.get("threadId") != run.job["thread"] or p.get("turnId") != run.turn
                    or type(request_id) not in (int, str) or request_id in run.activity.pending
                    or len(run.activity.pending) >= 12 or run.job.get("compact")):
                raise ValueError("Question belongs to an unavailable turn.")
            questions = _questions(p)
        except ValueError:
            run.client.send({"id":request_id, "error":{"code":-32602, "message":"Unsupported question"}})
            return
        request = Request(request_id, questions, p.get("isBlocking") is not False)
        run.activity.pending[request_id] = request
        run.activity.question_wait(run)
        run.ws.record(run.job, "Question", "Open Questions to respond to Codex.", True, request=request.notice)


def answer(run, request, values):
    with run.lock:
        activity = run.activity
        if (not active(run) or activity.pending.get(request.key) is not request or request.answering):
            raise ValueError("This question has expired. No answer was sent.")
        replies = {}
        if values is not None:
            for key, question in request.questions.items():
                text = validate(values.get(key), 4000)
                if not question["other"] and text not in question["choices"]:
                    raise ValueError("Choose a listed answer.")
                replies[key] = dict(answers=[text])
        request.answering = True
        try:
            run.client.send(dict(id=request.key, result=dict(answers=replies)))
        except (OSError, ValueError):
            raise ValueError("Codex disconnected. Answer delivery is unknown.") from None
        finally:
            activity.resolve(run, request.key)
        run.ws.record(run.job, "Question", "Answer sent" if replies else "Question skipped")


@dataclass
class Delivery:
    key: str
    text: str
    state: str = "Sending…"
    accepted: bool = False
    finished: bool = False
    writer: object = None
    deadline: float = field(default_factory=lambda: time.monotonic() + 20)
    approval_started: float | None = None

    def approval_wait(self, waiting):
        # Run.approve blocks this turn's event reader. A steering reply can
        # already be in its queue while the user reviews a command or edit.
        if waiting and self.approval_started is None:
            self.approval_started = time.monotonic()
        elif not waiting and self.approval_started is not None:
            self.deadline += max(0, time.monotonic() - self.approval_started)
            self.approval_started = None

    def timed_out(self):
        if self.approval_started is not None and self.writer and not self.writer.is_alive():
            return False
        return time.monotonic() >= self.deadline


def _clean(value, size=1200):
    if not isinstance(value, str):
        return ""
    value = re.sub(r"\bsk-[a-zA-Z0-9_-]{6,}", "[hidden]", clean_text(value, size))
    return re.sub(r"(?i)\b((?:api[_-]?key|password|passwd|token|bearer)[\s=:]+)"
                  r"(?:'[^']*'|\"[^\"]*\"|\S+)", r"\1[hidden]", value)


def _test_command(command, expected):
    """Label the configured test or a recognisable test runner, never infer verification."""
    if len(command) > 8192:
        return "Command"
    if command_matches(command, expected):
        return "Project test"
    try:
        parts = shlex.split(command)
        if len(parts) == 3 and parts[1] in ("-c", "-lc", "-Command"):
            parts = shlex.split(parts[2])
    except (ValueError, TypeError):
        return "Command"
    if not parts:
        return "Command"
    program = Path(parts[0]).name.casefold().removesuffix(".exe")
    module = parts[parts.index("-m")+1:][:1] if "-m" in parts else []
    test = (program in ("pytest", "py.test", "ctest", "vitest", "jest") or
            (program.startswith("python") and module in (["unittest"], ["pytest"])) or
            (program in ("go", "cargo", "dotnet", "npm", "yarn", "pnpm", "mvn") and
             parts[1:2] == ["test"]) or (program == "node" and parts[1:2] == ["--test"]))
    return "Test command" if test else "Command"


def _describe(item, expected):
    """Only observed tool actions belong in the display, never reasoning or raw tool inputs."""
    kind = item.get("type")
    if kind == "commandExecution":
        exit_code = item.get("exitCode")
        code = f"Exit {exit_code}" if type(exit_code) is int else ""
        command = item.get("command")
        title = _test_command(command, expected) if isinstance(command, str) else "Command"
        output = item.get("aggregatedOutput")
        if title != "Command" and isinstance(output, str):
            # Expose only numeric test totals. Raw stdout can contain private data.
            counts = re.findall(r"\b(?:Ran \d{1,9} tests?|\d{1,9} (?:passed|failed|skipped|errors?))\b",
                                output[-2000:], re.I)
            if counts:
                code = " · ".join(([code] if code else []) + counts[-5:])
        return title, _clean(command), code
    if kind == "fileChange":
        changes = item.get("changes") or []
        detail = []
        for change in changes[:24] if isinstance(changes, list) else []:
            if isinstance(change, dict):
                kind = change.get("kind")
                action = kind.get("type") if isinstance(kind, dict) else kind
                name = {"add": "Added ", "delete": "Deleted ", "update": "Edited "}.get(str(action), "")
                detail.append(name + _clean(change.get("path"), 300))
        return "File changes", _clean(" · ".join(detail)), ""
    if kind == "mcpToolCall":
        return "Tool", _clean(item.get("tool")), ""
    if kind == "webSearch":
        return "Search", _clean(item.get("query")), ""
    if kind == "contextCompaction":
        return "Context compaction", "", ""
    if kind == "collabAgentToolCall":
        return "Agent", _clean(item.get("tool")), ""
    if kind == "dynamicToolCall":
        return "Tool", _clean(item.get("tool")), ""
    return "", "", ""


@dataclass
class TurnActivity:
    """Last observed values, never inferred from an allowance or summed history."""
    turn: str = ""
    plan: list = field(default_factory=list)
    timeline: list = field(default_factory=list)
    pending: dict = field(default_factory=dict)
    usage: tuple = ()
    compacted: bool = False
    after: str = ""
    staged: str = ""
    sending: Delivery | None = None
    uncertain: bool = False
    done: bool = False

    def question_wait(self, run):
        # A user might answer a question while an unrelated approval is
        # outstanding. Charge their overlapping time only once.
        if self.sending:
            self.sending.approval_wait(_reader_waiting(run))
        blocked = any(q.blocking for q in self.pending.values()) or any(
            item.get("owner") is run for item in run.ws.approvals.values())
        job = run.job
        if blocked:
            job.setdefault("waitingSince", time.time())
        elif "waitingSince" in job:
            job["approvalSeconds"] = wait_seconds(job)
            job.pop("waitingSince")
            if not job.get("direct"):
                job["heartbeat"] = time.time()

    def resolve(self, run, key):
        self.pending.pop(key, None)
        self.question_wait(run)

    def fail_delivery(self, reason, *, uncertain=False):
        if self.sending:
            self.uncertain = uncertain
            self.sending.state = reason
            self.sending.finished = True
            self.sending = None

    def receive(self, run, msg):
        delivery = self.sending
        if not delivery or msg.get("id") != delivery.key:
            return
        if not active(run) or msg.get("error") or (msg.get("result") or {}).get("turnId") != run.turn:
            note = ("Live delivery unavailable. Draft kept. Review the chat after this reply."
                    if msg.get("error") else "Delivery unknown. Check the chat before resending.")
            self.fail_delivery(note, uncertain=not msg.get("error"))
            return
        delivery.accepted = delivery.finished = True
        delivery.state = "Message accepted by the active turn."
        self.sending = None
        role = "You · Paid API" if run.source == "api" else "You"
        if run.job.get("direct"):
            if run.ws.chat.ident == run.job["id"]:
                run.ws.chat.append_message(role, delivery.text)
        else:
            run.append_queue_message(role, delivery.text)

    def observe(self, method, p, expected_test=None):
        if method == "turn/plan/updated":
            if not isinstance(p.get("plan"), list):
                return
            self.plan = [dict(step=_clean(s.get("step"), 500), status=s["status"])
                         for s in p["plan"][:200]
                         if isinstance(s, dict) and isinstance(s.get("step"), str) and s.get("step")
                         and s.get("status") in ("completed", "inProgress", "pending")]
        elif method == "thread/tokenUsage/updated":
            usage = p.get("tokenUsage") or {}
            last = usage.get("last") if isinstance(usage, dict) else None
            count = last.get("totalTokens") if isinstance(last, dict) else None
            capacity = usage.get("modelContextWindow") if isinstance(usage, dict) else None
            self.usage = ((count, capacity) if type(count) is int and type(capacity) is int
                          and 0 <= count < 10**14 and 0 < capacity < 10**14 else ())
        elif method == "thread/compacted":
            if not self.compacted:
                self.usage = ()
            self.compacted = True
        elif method in ("item/started", "item/completed"):
            self.action(p.get("item"), method == "item/completed", expected_test)

    def action(self, item, completed, expected_test=None):
        if not isinstance(item, dict):
            return
        kind, description, code = _describe(item, expected_test)
        if not kind:
            return
        if kind == "Context compaction" and completed:
            self.usage = ()
            self.compacted = True
        key = item.get("id")
        now = time.time()
        row = next((r for r in reversed(self.timeline) if key and r["id"] == key), None)
        if row is None:
            row = dict(id=key, title=kind, start=0 if completed else now)
            self.timeline.append(row)
            del self.timeline[:-160]
        if completed or not row.get("end"):
            ms = item.get("durationMs")
            status = _clean(item.get("status"), 60) or ("Completed" if completed else "Running")
            if completed and type(item.get("exitCode")) is int and item["exitCode"] != 0:
                status = "Failed"
            row.update(end=now if completed else 0, detail=description or row.get("detail", ""),
                       code=code, status=status,
                       duration=ms / 1000 if type(ms) is int and ms >= 0 else None)

    def close(self, run):
        self.done = True
        if self.staged:
            _hold(run, self.staged)
            self.staged = ""
        self.pending.clear()
        self.question_wait(run)
        self.fail_delivery("Turn ended. Check the chat before resending your draft.")
        for item in self.timeline:
            if not item["end"]:
                item.update(end=time.time(), status="Unconfirmed")
        if not run.turn or run.ws.closing or run.ws.account_changed:
            return
        self.turn = run.turn
        if not hasattr(run.ws, "recent_turns"):
            run.ws.recent_turns = {}
        cache = run.ws.recent_turns
        key = (run.job["profile"], run.job["folder"], run.job["thread"])
        cache.pop(key, None)
        cache[key] = self
        if len(cache) > 16:
            del cache[next(iter(cache))]
