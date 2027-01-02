"""Open evidence for the exact task or project. Following a status never dispatches work."""
import re

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QListWidget, QListWidgetItem

import task_archive
from task_stats import display_status, needs_review, task_complete
from ui_parts import Dialog, button, clipped, label, text_area


DECISIONS = re.compile(
    r"^(?:(?:outstanding|open|pending|next|remaining|required|your) (?:decisions?|approvals?|questions?|actions?)"
    r"|(?:action|approval|decision|review|input|confirmation)s? (?:required|needed|requested)"
    r"|(?:needs?|awaiting) (?:your )?(?:review|approval|input|decision|confirmation)"
    r"|what (?:i |we )?need from you|what (?:you )?need to (?:do|decide|review)|please (?:review|confirm|choose))\b", re.I)
HEADINGS = re.compile(r"^(?:decisions?|blockers?|review|next steps?|to review|questions?|what remains|still open|remaining work)\b", re.I)


def review_line(text):
    """Treat a heading as a scroll hint only. Never turn prose into an approval or a status."""
    fence = ""
    fallback = None
    for i, line in enumerate(text.split("\n")):
        line = line.strip()
        if fence:
            if line.startswith(fence):
                fence = ""
            continue
        if line.startswith(("```", "~~~")):
            fence = line[:3]
            continue
        clean = line.lstrip("#*_•- ").replace("**", "").replace("__", "")
        if DECISIONS.match(clean):
            return i
        if fallback is None and HEADINGS.match(clean) and (line.startswith(("#", "**", "__")) or len(line) < 44):
            fallback = i
    return fallback


def show_in_queue(home, ident):
    home.go(1)
    queue = home.queue
    queue.table.set_selecting(False)
    queue.select_job(ident)
    if queue.output.isHidden():
        queue.toggle_output()
    queue.output.setFocus()


def open_status(home, ident):
    from home import Approve
    from live_ui import _waiting, answer_question
    ws = home.ws
    job = next((j for j in home.queue.jobs if j["id"] == ident), None)
    with ws.lock:
        if ws.closing or ws.account_changed:
            return
        current = next((j for j in ws.jobs if j["id"] == ident), None)
        if not job or not current or task_archive.token(current) != task_archive.token(job):
            home.note("This task changed or left the queue. Select its current status.")
            return
        same_profile = job["profile"] == ws.settings["profile"]
        approval = next((a for a in home.state["approvals"] if a.get("jobId") == ident
                         and a["id"] in ws.approvals), None)
    if same_profile and approval:
        home.dialog(Approve, approval)
    elif job["state"] == "Running":
        run = next((r for r, _ in _waiting(ws)
                    if r.job["id"] == ident and r.job["profile"] == job["profile"]), None)
        if run and same_profile:
            answer_question(home, run)
        else:
            show_in_queue(home, ident)
    elif same_profile and (job.get("reviewTeam") or (job.get("boardPending") and job.get("boardTask"))
                           or display_status(job)[0] == "Review team"):
        from queue_agents import open_team
        open_team(home, job)
    else:
        home.dialog(TaskDetail, job)


def status_text(job, events):
    status, reason = display_status(job)
    steps = job.get("approved") or job.get("plan") or ()
    pending = next((item["step"] for item in steps if item["status"] != "completed"), "")
    lead = [reason, job.get("limitReason"), job.get("waitReason"), job.get("chatHold")]
    if pending:
        lead.append("Next open item  ·  " + pending)
    if job["state"] == "Staged":
        lead.append("Queued for a manual start.")
    if not any(lead):
        lead.append(job.get("outcome") or job.get("reason"))
    summary = "\n".join(dict.fromkeys(filter(None, lead)))
    sections = []
    if status in ("Blocked", "Awaiting testing", "Failed"):
        if job.get("testCommand"):
            sections.append("Project test  ·  " + (job.get("testResult") or "No result") + "\n" + job["testCommand"])
        if job.get("webReport"):
            sections.append("Browser check\n" + job["webReport"])
    reply = task_archive.reply_for(job, events)
    line = None
    if reply:
        if not sections and status in ("Review", "Awaiting approval", "Partially completed", "Turn finished"):
            line = review_line(reply)
        sections.append(reply)
    else:
        sections.append("No reply is saved for this run.")
    if not reply and job.get("outcome") and job["outcome"] != summary:
        sections.append("Last recorded outcome\n" + job["outcome"])
    if steps and (not reply or len(steps) > 1):
        sections.append("Checklist\n" + "\n".join(("✓  " if item["status"] == "completed" else "○  ") +
                                               item["step"] for item in steps))
    return summary, "\n\n".join(sections), line


class TaskDetail(Dialog):
    def __init__(self, home, job):
        status, _ = display_status(job)
        super().__init__(home, "Queued" if status == "Staged" else status, 580, action=None)
        self.home, self.job = home, job
        title = label("", "subhead")
        clipped(title, job["title"])
        self.body.addWidget(title)
        summary, text, self.line = status_text(job, home.state["events"])
        self.context = label(summary[:350] + ("…" if len(summary) > 350 else ""), "muted", wrap=True, selectable=True)
        self.context.setMaximumHeight(86)
        self.context.setToolTip(summary)
        self.context.setVisible(bool(summary))
        self.body.addWidget(self.context)
        self.reply = text_area("Saved task evidence", read=True)
        self.reply.setAccessibleName("Task evidence, run " + str(job["runs"]))
        self.reply.setPlainText(text)
        self.body.addWidget(self.reply, 1)
        self.body.addWidget(label(f'{job["profile"]}   ·   Run {job["runs"]}   ·   Saved task details', "muted"))
        self.actions.insertWidget(0, button("Open in Queue", lambda: self.follow("queue"), "compact"))
        if job.get("linkedChat"):
            self.actions.insertWidget(1, button("Open chat", lambda: self.follow("chat"), "compact"))
        if job.get("boardTask") and job.get("linkedProject"):
            self.actions.insertWidget(1, button("Roadmap", lambda: self.follow("board"), "compact"))
        if status in ("Blocked", "Awaiting testing") and (job.get("webCheck") or job.get("testCommand")):
            self.actions.insertWidget(1, button("View checks", lambda: self.follow("checks"), "compact"))
        if status == "Blocked":
            dependencies = [job.get("sharedChat", {}).get("after"), *job.get("dependsOn", ())]
            self.blocker = next((j["id"] for key in dependencies for j in home.queue.jobs
                                 if key and j["id"] == key and j["profile"] == job["profile"]
                                 and j["state"] in ("Failed", "Review")), None)
            if self.blocker:
                self.actions.insertWidget(1, button("Prerequisite", lambda: self.follow("dependency"), "compact"))
        self.resize(710, min(630, self.screen().availableGeometry().height() - 48))

    def showEvent(self, event):
        super().showEvent(event)
        self.reply.setFocus()
        if self.line is not None:
            QTimer.singleShot(0, self, self.jump)

    def jump(self):
        block = self.reply.document().findBlockByNumber(self.line)
        cursor = QTextCursor(block)
        cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
        self.reply.setTextCursor(cursor)
        self.reply.centerCursor()

    def follow(self, where):
        home, job = self.home, self.job
        self.accept()
        current = next((j for j in home.queue.jobs if j["id"] == job["id"]), None)
        if (home.ws.account_changed or home.ws.closing or not current
                or task_archive.token(current) != task_archive.token(job)):
            home.note("This task changed. Reopen its status.")
            return
        if where == "queue":
            show_in_queue(home, job["id"])
        elif where == "chat" and current.get("linkedChat") == job["linkedChat"]:
            home.open_chat(thread=job["linkedChat"])
        elif where == "checks":
            from review_ui import open_task
            open_task(home, current)
        elif where == "dependency":
            open_status(home, self.blocker)
        elif where == "board" and current.get("linkedProject") == job["linkedProject"]:
            from roadmap_ui import open_board
            open_board(home, {"key": job["linkedProject"]}, selected=job["boardTask"])


def open_project_status(home, key):
    project = next((p for p in home.dashboard.projects if p["key"] == key), None)
    if not project:
        home.note("Refresh Projects and select a visible project.")
        return
    if project.get("directChat"):
        home.go(3)
        return
    jobs = project["jobs"]
    attention = [j for j in jobs if j.get("waitingSince")
                 or display_status(j)[0] in ("Failed", "Review", "Review team", "Interrupted")
                 or needs_review(display_status(j)[0])]
    running = [j for j in jobs if j["state"] == "Running"]
    if project.get("inProgress") and running:
        targets = running
    elif project.get("checklistStatus") and project["checklistStatus"] != "Completed" and project["folders"]:
        from review_ui import open_project
        matching = [folder for folder, record in project.get("diskReviews", {}).items()
                    if record.status == project["checklistStatus"]]
        open_project(home, dict(project, folders=matching) if matching else project)
        return
    else:
        targets = attention or [j for j in jobs if not task_complete(j)] or jobs
    if len(targets) == 1:
        open_status(home, targets[0]["id"])
    elif targets:
        home.dialog(ProjectTargets, project, targets)
    elif project.get("archivedJobs"):
        from archive_ui import open_history
        open_history(home, key)
    elif project.get("checklistStatus") and project["folders"]:
        from review_ui import open_project
        open_project(home, project)
    else:
        home.open_project(key)
        home.dashboard.show_overview()


class ProjectTargets(Dialog):
    def __init__(self, home, project, targets):
        super().__init__(home, "Project status", 530, "Open status")
        self.home, self.key = home, project["key"]
        self.hint(project["name"] + "  ·  Select a task to see its result, hold or active request.")
        self.items = QListWidget()
        self.items.setAccessibleName("Task statuses")
        for job in targets:
            status, detail = display_status(job)
            item = QListWidgetItem(status + "    ·    " + job["title"], self.items)
            item.setToolTip(job["title"] + "\n" + (detail or job.get("outcome", "")))
            item.setData(Qt.ItemDataRole.UserRole, job["id"])
        self.items.setCurrentRow(0)
        self.items.itemActivated.connect(self.save)
        self.body.addWidget(self.items, 1)
        self.item_menu(self.items, self.save_btn, noun="task")
        self.resize(620, min(440, self.screen().availableGeometry().height() - 48))

    def save(self, *_):
        ident = self.items.currentItem().data(Qt.ItemDataRole.UserRole)
        self.accept()
        if any(p["key"] == self.key and any(j["id"] == ident for j in p["jobs"])
               for p in self.home.dashboard.projects):
            open_status(self.home, ident)
        else:
            self.home.note("This project changed. Reopen its status.")
