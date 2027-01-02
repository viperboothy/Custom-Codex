"""An account-local inbox for queue alerts and status changes seen by the desktop."""
import json
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QCheckBox, QListWidget, QListWidgetItem

from locations import atomic_json
from queue_policy import daily_hold
from routing import allowance
from ui_parts import Dialog, button, label, line, now_text, row, text_area


TARGETS = {
    "task": "Open task", "chat": "Open chat", "approval": "Review approvals",
    "question": "Review questions", "programs": "Installed programs", "project": "Project budget",
    "allowance": "View allowance", "spend": "View billing", "schedule": "View daily limits",
    "sync": "Review sync", "updates": "View updates", "recovery": "Review saved work",
}

def project_budget(home, profile, folder):
    from project_health import Health
    dialog = Health(home, profile, folder)
    dialog.select_tab(2)
    return dialog


def timestamp(value):
    return type(value) in (int, float) and 0 < value < 10**11


def queue_entries(settings):
    history = settings.get("notifications")
    if isinstance(history, list):
        for entry in history[-200:]:
            if (isinstance(entry, dict) and timestamp(entry.get("time")) and
                    all(isinstance(entry.get(field), str) for field in ("title", "profile", "job", "kind", "text"))):
                yield entry


def load(path):
    """This file never contains request details, commands, message text or credentials."""
    try:
        if path.is_symlink() or path.parent.is_symlink() or path.stat().st_size > 512 * 1024:
            return [], {}, {}
        data = json.loads(path.read_text(encoding="utf8"))
        entries = [e for e in data["items"][-200:] if isinstance(e, dict) and
                   all(isinstance(e.get(k), str) for k in ("target", "profile", "kind", "text", "job", "thread"))
                   and e["target"] in TARGETS and timestamp(e.get("time"))]
        seen = {p: when for p, when in data["seen"].items() if timestamp(when)}
        active = {p: {k for k in keys if isinstance(k, str)}
                  for p, keys in data["active"].items() if isinstance(keys, list)}
        return entries, seen, active
    except (ValueError, TypeError, KeyError, RecursionError, AttributeError, OSError):
        return [], {}, {}


class NoticeLog:
    def __init__(self, file):
        self.path = file.parent / "notifications" / (file.stem + ".json")
        self.items, self.seen, self.active = load(self.path)
        self.busy = None
        self.error = ""

    def save(self):
        try:
            if self.path.parent.is_symlink() or self.path.is_symlink():
                raise OSError()
            atomic_json(self.path, dict(items=self.items, seen=self.seen,
                                       active={k: sorted(v) for k, v in self.active.items()}))
            self.error = ""
        except OSError:
            self.error = "Local notification history could not be saved. Check storage permissions."

    def forget_thread(self, profile, thread):
        cleaned = [e for e in self.items if (e["profile"], e["thread"]) != (profile, thread)]
        if cleaned != self.items:
            self.items = cleaned
            self.save()

    def program_update(self, profile, failed, installing):
        kind = ("Program update unconfirmed" if failed and installing else
                "Program check failed" if failed else "Program updated" if installing else "Program check")
        self.items.append(dict(profile=profile, target="programs", time=time.time(), kind=kind,
                               text="Review the last check and program history in Settings → Updates.",
                               job="", thread=""))
        self.items = self.items[-200:]
        self.save()

    def observe(self, home):
        """Use existing readings without polling providers or blocking the scheduler."""
        s, ws = home.state, home.ws
        settings, chat = s["settings"], s["chat"]
        profile = settings["profile"]
        previous = self.active.get(profile, set())
        current = set()
        new = []

        def mark(key, target, kind, text, job="", thread="", request=""):
            if key:
                current.add(key)
                if key in previous:
                    return
            new.append(dict(profile=profile, target=target, time=time.time(), kind=kind,
                            text=text, job=job, thread=thread, request=request))

        balance = allowance(s.get("limits"), settings["reserve"])
        if s.get("error"):
            mark("allowance", "allowance", "Allowance unavailable", "Check the current profile and refresh allowance.")
        elif balance in ("blocked", "reserved", "empty"):
            reason = {"reserved": "Reserve reached", "empty": "Allowance exhausted",
                      "blocked": "Allowance on hold"}[balance]
            mark(balance, "allowance", reason, "Review the current usage windows and personal reserve.")
        elif balance == "available" and previous.intersection(("allowance", "blocked", "reserved", "empty")):
            mark("", "allowance", "Allowance available", "An updated reading shows available allowance above reserve.")
        report = s["api"]
        if report.get("error") or report.get("awaitingLimit"):
            mark("spend-report", "spend", "Check paid usage", "The latest API spending report needs review.")
        elif report.get("left") is not None and report["left"] <= 0:
            mark("spend-limit", "spend", "Spending limit reached", "Review reported API costs and limits.")
        for source in ("api", "codex"):
            hold = daily_hold(settings, source)
            if hold:
                mark("daily-" + source, "schedule", "Daily limit", hold)
        if (s.get("threadError") or s.get("catalogErrors", {}).get(profile) or
                ws.sync.status.startswith("Could not sync") or
                any(key.startswith(profile + "/") for key in ws.brief_errors.copy())):
            mark("sync", "sync", "Sync needs attention", "Check local apps and linked briefs in Sync.")
        if ws.recovery_notice:
            mark("recovery", "recovery", "Review saved work", "Review recovery information before resuming work.")
        monitor = getattr(home.host, "updates", None)
        if monitor and monitor.prepared:
            mark("prepared-" + monitor.prepared, "updates", "Restart to update",
                 "A verified update is ready. Review the queue before restarting.")
        elif monitor and monitor.offer:
            mark("offer-" + monitor.offer[1].release, "updates", "Update available",
                 "Review the available version and verification status in Settings → Updates.")
        if monitor and getattr(monitor, "check_failed", False):
            mark("update-error", "updates", "Update check failed", "Check the source in Settings → Updates.")

        # Queue alerts already live in workspace.settings.notifications. Only supplement them.
        for req in s["approvals"]:
            if req.get("jobId") == chat["id"]:
                mark("approval-" + req["id"], "approval", "Approval needed", "Chat requested approval.",
                     job=chat["id"], thread=chat["thread"], request=req["id"])
        if chat["busy"] and (profile, chat["thread"]) in s.get("pendingQuestions", ()):
            with ws.lock:
                for run in ws.runs:
                    if (run.job.get("direct") and run.job["id"] == chat["id"]
                            and run.job["profile"] == profile and getattr(run, "activity", None)):
                        for question in run.activity.pending.values():
                            mark("question-" + question.notice, "question", "Question",
                                 "Codex asked a question in Chat.", job=chat["id"],
                                 thread=chat["thread"], request=question.notice)
        if not chat["busy"] and self.busy == (profile, chat["id"]):
            mark("", "chat", "Reply finished" if not chat["note"] else "Review reply",
                 "Open the conversation to check the outcome.", thread=chat["thread"])
        self.busy = (profile, chat["id"]) if chat["busy"] else None

        minutes = settings.get("durationAlert", 0)
        threshold = f"{minutes} minute" + ("" if minutes == 1 else "s")
        now = time.time()
        def duration(started, job="", thread=""):
            if type(minutes) is int and minutes > 0 and timestamp(started) and now - started >= minutes * 60:
                mark(f"duration-{job}-{started}", "task" if job else "chat", "Duration alert",
                     ("Task" if job else "Reply") + " running for at least " + threshold + ".",
                     job=job, thread=thread)
        if chat["busy"]:
            duration(chat.get("startedAt"), thread=chat["thread"])
        for job in s["jobs"]:
            if job["profile"] != profile:
                continue
            if job.get("recovered"):
                mark("recovered-" + job["id"], "task", "Interrupted task", "Review before resuming.", job=job["id"])
            if job["state"] == "Running":
                duration(job.get("startedAt"), job=job["id"])
            if job.get("waitReason") in ("Project daily API limit reached", "Project monthly API limit reached",
                                        "Unpriced API work · review the project budget"):
                mark("project-limit-" + job["id"], "project", "Check project spending",
                     job["waitReason"] + ". Review the limit in Project health.", job=job["id"])
        if current != previous or new:
            self.active[profile] = current
            self.items = (self.items + new)[-200:]
            self.save()
        if settings["notify"] and any(e["kind"] == "Duration alert" for e in new):
            home.host.alert.emit("Duration alert", "Work has been running for at least " + threshold + ".")

    def rows(self, settings):
        profile = settings["profile"]
        entries = [e for e in self.items if e["profile"] == profile]
        for e in queue_entries(settings):
            if e["profile"] == profile:
                target = {"Approval needed": "approval", "Question": "question"}.get(e["kind"], "task")
                entries.append(dict(e, target=target))
        return sorted(entries, key=lambda e: e["time"], reverse=True)[:200]

    def unread(self, settings):
        profile = settings["profile"]
        seen = self.seen.get(profile, 0)
        return min(200, sum(e["profile"] == profile and e["time"] > seen
                            for source in (self.items, queue_entries(settings)) for e in source))

    def mark_read(self, settings):
        rows = self.rows(settings)
        if rows:
            self.seen[settings["profile"]] = rows[0]["time"]
            self.save()


class NotificationCentre(Dialog):
    def __init__(self, home):
        super().__init__(home, "Notifications", 590, action=None)
        self.home = home
        self.log = home.alerts
        self.profile = home.state["settings"]["profile"]
        self.last = None
        self.resize(700, min(595, self.screen().availableGeometry().height() - 58))
        self.search = line("Find a task or notification")
        self.unread = QCheckBox("Unread only")
        self.body.addLayout(row((self.search, 1), self.unread))
        self.entries = QListWidget()
        self.entries.setObjectName("packages")
        self.entries.setAccessibleName("Notifications in this profile")
        self.entries.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.entries.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body.addWidget(self.entries, 2)
        self.empty = label("", "muted", wrap=True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.body.addWidget(self.empty, 2)
        self.details = text_area("Notification details", read=True)
        self.body.addWidget(self.details, 1)
        self.info = label("", "muted", wrap=True)
        self.body.addWidget(self.info)
        self.read = button("Mark all read", self.mark_read, "compact")
        self.open_btn = button("Open", self.open_item, "primary")
        self.item_menu(self.entries, self.open_btn, self.read)
        self.actions.insertWidget(0, self.read)
        self.actions.insertWidget(1, self.open_btn)
        self.entries.currentItemChanged.connect(self.selected)
        self.entries.itemDoubleClicked.connect(self.open_item)
        self.search.textChanged.connect(self.refresh)
        self.unread.toggled.connect(self.refresh)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(900)
        self.finished.connect(self.timer.stop)
        self.refresh()

    def mark_read(self):
        self.log.mark_read(self.home.state["settings"])
        self.home.refresh()
        self.refresh()

    def refresh(self, *_):
        settings = self.home.state["settings"]
        if self.home.ws.closing or self.profile != settings["profile"]:
            self.reject()
            return
        seen = self.log.seen.get(self.profile, 0)
        rows = self.log.rows(settings)
        query = self.search.text().casefold().strip()
        key = rows, seen, query, self.unread.isChecked()
        if key == self.last:
            return
        self.last = key
        previous = self.item()
        self.entries.clear()
        keep = 0
        for e in rows:
            new = e["time"] > seen
            text = "   ·   ".join(filter(None, (e["kind"], e.get("title", ""), now_text(e["time"]))))
            if (self.unread.isChecked() and not new) or query not in (text + " " + e["text"]).casefold():
                continue
            item = QListWidgetItem(("●   " if new else "") + text, self.entries)
            item.setData(Qt.ItemDataRole.UserRole, e)
            if e == previous:
                keep = self.entries.count() - 1
        self.entries.setCurrentRow(keep)
        empty = self.entries.count() == 0
        self.empty.setText("No notifications match this view." if rows else
                           "No notifications yet. Task updates and alerts for this profile will appear here.")
        self.empty.setVisible(empty)
        self.entries.setVisible(not empty)
        self.details.setVisible(not empty)
        self.selected()
        self.read.setEnabled(bool(self.log.unread(settings)))
        self.info.setText(self.log.error or "Latest 200 alerts for this profile. Marking them read keeps the history.")

    def item(self):
        selected = self.entries.currentItem()
        return selected.data(Qt.ItemDataRole.UserRole) if selected else None

    def selected(self, *_):
        event = self.item()
        self.open_btn.setEnabled(bool(event))
        self.open_btn.setText(TARGETS[event["target"]] if event else "Open")
        self.details.setPlainText("\n".join(filter(None, (
            event["kind"], event.get("title"), event["text"]))) if event else "")

    def open_item(self, *_):
        e, home = self.item(), self.home
        if not e or home.ws.closing or home.ws.account_changed or self.profile != home.ws.settings["profile"]:
            return
        self.accept()
        target = e["target"]
        if target == "question":
            from live_control import active
            from live_ui import Answer
            with home.ws.lock:
                match = next(((r, q) for r in home.ws.runs if r.job["id"] == e["job"]
                              and r.job["profile"] == self.profile and getattr(r, "activity", None)
                              and active(r) for q in r.activity.pending.values()
                              if not q.answering and q.notice == e.get("request")), None)
            if match:
                home.dialog(Answer, *match)
                return
            target = "chat" if e.get("thread") else "task"
        if target in ("task", "project"):
            job = next((j for j in home.state["jobs"] if j["id"] == e["job"] and j["profile"] == self.profile), None)
            if job and target == "project":
                home.dialog(project_budget, self.profile, job["folder"])
            elif job:
                from task_archive import is_archived
                if is_archived(job):
                    from archive_ui import open_history
                    open_history(home)
                elif job["state"] in ("Review", "Failed"):
                    from status_ui import open_status
                    open_status(home, job["id"])
                else:
                    home.go(1)
                    home.queue.select_job(e["job"])
            else:
                home.note("This task is no longer in the queue.")
        elif target == "chat":
            chat = home.state["chat"]
            if not e["thread"] or e["thread"] == chat["thread"]:
                home.go(3)
            elif chat["busy"]:
                home.note("Finish the active reply before opening another conversation.")
            elif any(t["id"] == e["thread"] for t in home.state["threads"]):
                home.open_chat(thread=e["thread"])
            else:
                home.note("This conversation is unavailable. Refresh local chats.")
        elif target == "approval":
            from approval_ui import ApprovalCentre
            from home import Approve
            request = next((r for r in home.state["approvals"]
                            if r["id"] == e.get("request") and r.get("jobId") == e["job"]), None)
            if request:
                home.dialog(Approve, request)
            else:
                home.dialog(ApprovalCentre, None, "history")
        elif target == "allowance":
            home.usage_details()
        elif target == "spend":
            from settings_ui import Billing
            home.dialog(Billing)
        elif target == "schedule":
            from queue_settings import Schedule
            home.dialog(Schedule)
        elif target == "sync":
            home.sync_apps()
        elif target == "updates":
            home.open_updates()
        elif target == "programs":
            from software_ui import SoftwareUpdates
            home.dialog(SoftwareUpdates)
        elif target == "recovery":
            from recovery_ui import RestartReview
            home.dialog(RestartReview)
