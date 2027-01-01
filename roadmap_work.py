"""Queue review, human checkpoints and live role activity for a single local roadmap item."""
import re

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QTabWidget, QWidget

import roadmap
import batch_defaults
from models import SPEED_NAMES
import task_limits
from queue_selection import TaskChoices
from routing import PENDING
from task_panel import TaskLimits, hint, page, spin, tick
from task_stats import report, timing
from ui_parts import (Combo, Dialog, button, clipped, col, label, line, message, panel, row, scroller,
                      text_area, update_output)


def fit(box, width, height):
    screen = box.screen().availableGeometry()
    box.resize(min(width, screen.width()-36), min(height, screen.height()-60))


def short_label(text, kind="subhead"):
    out = label("", kind)
    clipped(out, text)
    return out


def _tokens(value=0):
    control = spin("Combined Codex token limit", 0, task_limits.TOKEN_MAX, value)
    control.setGroupSeparatorShown(True)
    control.setMinimumWidth(150)
    return control


def no_limit_option(tokens, *, checked=False, locked=False):
    option = tick("No limit", checked)
    option.setAccessibleName("No limit on combined Codex tokens")
    option.setEnabled(not locked)
    option.setToolTip("The original task limit stays in place." if locked else
                      "Remove only the combined token cap. Your Codex allowance, reserve and daily limits still apply.")
    def toggle(value):
        tokens.setEnabled(not value)
        tokens.setVisible(not value)
    option.toggled.connect(toggle)
    if checked:
        toggle(True)
    return option


def _models(home, project):
    prefs = batch_defaults.read(home.state["settings"],project["key"])
    catalog = home.state["catalog"][project["profile"]].get("models", {})
    values = [("", "Codex default")]
    for ident, info in catalog.items():
        caption = info.get("name",ident)
        if ident == prefs["model"]:
            caption += " · " + " · ".join(filter(None,(prefs["effort"],SPEED_NAMES[prefs["speed"]])))
        values.append((ident,caption))
    if prefs["model"] and prefs["model"] not in catalog:
        values.append((prefs["model"],"Unavailable · " + prefs["model"]))
    return values


class QueueItems(Dialog):
    """Choose visible approved items and review all steps before adding any jobs."""
    def __init__(self, board, rows):
        super().__init__(board, "Select approved work", 675, "Queue selected")
        self.home, self.project, self.rows = board.home, board.project, rows
        self.defaults = batch_defaults.read(self.home.state["settings"],self.project["key"])
        self.start = False
        fit(self, 900, 620)
        self.count = label("", "tag")
        self.body.addLayout(row((short_label(self.project["name"], "brand"), 1), self.count,
                                button("Select all", lambda: self.mark(True), "link"),
                                button("Clear", lambda: self.mark(False), "link")))
        self.items = TaskChoices("Approved roadmap items in the current view")
        self.preview = text_area("Approved scope, restrictions and steps", read=True)
        self.body.addLayout(row((self.items, 2), (self.preview, 3)), 1)
        for item in rows:
            reason = roadmap.waiting(board.records, item)
            detail = reason or f"{item['priority']}  ·  {item['kind']}  ·  Steps {len(roadmap.steps_for(item))}"
            self.items.add_choice(item["title"] + "\n" + detail, None if reason else False)
        self.folder = Combo("Working folder for all selected items", self.project["folders"])
        self.model = Combo("Codex model for all selected items", _models(self.home, self.project),self.defaults["model"])
        self.tokens = _tokens()
        self.tokens.setSpecialValueText("No extra cap")
        self.tokens.setAccessibleName("Codex token limit per roadmap item")
        self.body.addLayout(row((label("Working folder", "subhead"), 3),
                                (label("Model", "subhead"), 2), label("Token cap per item", "subhead")))
        self.body.addLayout(row((self.folder, 3), (self.model, 2), self.tokens))
        self.test = line("Optional test after each step, e.g. python3 -m unittest")
        self.test.setMaxLength(512)
        self.body.addWidget(self.test)
        self.share = self.hint("")
        self.enabled = self.home.state["settings"]["enabled"]
        self.hint(("Queue paused. Enable it in the main window before starting. " if not self.enabled else "") +
                  "Queue holds all steps for later. Start requests one run per step in order within each item. "
                  "Codex only, with individual approvals and existing checkpoints. Auto, teams and desktop tools are off.")
        self.start_btn = button("Start selected", self.start_now, "compact")
        self.review_teams = button("Review teams…",self.review_each,"compact",
                                   "Review each selected item with 2–8 steps. Each team requires its own budget.")
        self.actions.insertWidget(0,self.review_teams)
        if self.defaults["workers"]>1:
            self.save_btn.setText("Queue without teams")
        self.actions.addWidget(self.start_btn)
        self.items.currentRowChanged.connect(self.show_item)
        self.item_menu(self.items, self.review_teams, self.save_btn, self.start_btn)
        self.items.itemChanged.connect(self.update_count)
        self.tokens.valueChanged.connect(self.update_count)
        self.folder.currentIndexChanged.connect(self.update_count)
        self.items.setCurrentRow(0)
        self.update_count()

    def show_item(self, i):
        if i >= 0:
            item = self.rows[i]
            update_output(self.preview, roadmap.scope(item) + "\n\nSteps\n" +
                          roadmap.step_lines(roadmap.steps_for(item)))
            self.preview.verticalScrollBar().setValue(0)

    def mark(self, active):
        self.items.mark_all(active)
        self.update_count()

    def update_count(self, *_):
        sizes = [len(roadmap.steps_for(self.rows[i])) for i in self.items.checked_rows()]
        n = sum(sizes)
        self.count.setText(f"{len(sizes)} selected  ·  {n} " + ("task" if n == 1 else "tasks"))
        limit = self.tokens.value()
        enough = not limit or limit >= max(sizes, default=0)
        self.share.setText("Allow at least one token per step." if not enough else
                           f"Each item shares its cap equally between its steps. Total cap {limit*len(sizes):,} tokens."
                           if limit else "Daily limits and your Codex reserve apply to every task.")
        available = bool(sizes and enough and self.folder.currentData())
        self.save_btn.setEnabled(available)
        self.review_teams.setEnabled(bool(sizes) and all(2<=n<=roadmap.MAX_TEAM for n in sizes))
        self.start_btn.setEnabled(available and self.enabled)
        self.start_btn.setText("Start without teams" if self.defaults["workers"]>1 else
                               f"Start {n} " + ("task" if n == 1 else "tasks"))

    def review_each(self):
        reviewed = 0
        for i in self.items.checked_rows():
            box = QueueReview(self.home,self.project,self.rows[i])
            box.team.setChecked(True)
            box.folder.select(self.folder.currentData())
            box.model.select(self.model.currentData())
            box.tokens.setValue(self.tokens.value())
            box.test.setText(self.test.text())
            for _,folder,model in box.workers:
                folder.select(self.folder.currentData())
                model.select(self.model.currentData())
            if not box.exec():
                break
            reviewed += 1
        if reviewed:
            self.home.note(f"Created {reviewed} reviewed team(s). Review each lead’s plan before workers start.")
            self.accept()

    def start_now(self):
        self.start = True
        try:
            self.save()
        finally:
            self.start = False

    def apply(self):
        selected = [self.rows[i] for i in self.items.checked_rows()]
        ids = roadmap.queue_items(self.home.ws, self.project["key"], selected, folder=self.folder.currentData(),
                                  model=self.model.currentData(), budget=self.tokens.value(),
                                  test=self.test.text(), start=self.start, expected_defaults=self.defaults)
        self.home.note(("Start requested" if self.start else "Queued for manual start") + f" · {len(ids)} tasks")


class QueueReview(Dialog):
    """Show the exact folders, duties and spending boundaries before the first task can start."""
    def __init__(self, home, project, item):
        super().__init__(home, "Queue approved work", 665, "Add to queue")
        self.home, self.project, self.item = home, project, item
        self.ids = []
        fit(self, 752, 688)
        steps = roadmap.steps_for(item)
        self.count = len(steps)
        self.body.addLayout(row((short_label(item["title"], "brand"), 1), label(item["priority"], "tag")))
        folders = project["folders"]
        models = _models(home, project)
        self.defaults = batch_defaults.read(home.state["settings"],project["key"])
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("Review work and agents")
        self.body.addWidget(self.tabs, 1)
        overview = page(self.tabs, "Scope and limits")
        self.team = tick("Coordinate a team for independent steps")
        self.team.setEnabled(2 <= self.count <= roadmap.MAX_TEAM)
        overview.addWidget(self.team)
        self.explain = hint("")
        overview.addWidget(self.explain)
        self.folder = Combo("Working folder", folders)
        self.model = Combo("Codex model", models,self.defaults["model"])
        self.folder_label = label("Working folder", "subhead")
        self.model_label = label("Model", "subhead")
        overview.addLayout(row((self.folder_label, 3), (self.model_label, 2)))
        overview.addLayout(row((self.folder, 3), (self.model, 2)))
        self.tokens = _tokens()
        self.tokens.setSpecialValueText("No task cap")
        self.no_limit = no_limit_option(self.tokens)
        self.parallel = spin("Maximum concurrent agents", 1, self.count,
                             min(self.count, home.state["settings"]["maxRunning"]))
        self.parallel_label = label("Concurrent agents", "subhead")
        overview.addLayout(row(label("Combined Codex tokens", "subhead"), 1, self.no_limit, self.tokens))
        overview.addLayout(row(self.parallel_label, 1, self.parallel))
        self.share = hint("")
        overview.addWidget(self.share)
        self.test = line("Optional test after each step, e.g. python3 -m unittest")
        self.test.setMaxLength(512)
        overview.addWidget(self.test)
        overview.addWidget(hint("A selected test must pass after edits in each worker's folder. "
                                "Missing evidence or an unconfirmed step blocks its dependants."))
        overview.addWidget(label("Approved scope", "subhead"))
        scope = text_area("Reviewed goal, criteria and restrictions", read=True)
        scope.setPlainText(roadmap.scope(item) + "\n\n" + roadmap.step_lines(steps))
        scope.setMinimumHeight(138)
        overview.addWidget(scope, 1)
        roles = page(self.tabs, "Assignments")
        roles.addWidget(hint("A read-only lead proposes assignments for your review. Workers can edit in their "
                             "selected folders. A final read-only lead turn combines their reports. "
                             "Overlapping folders run one at a time."))
        self.workers = []
        if self.team.isEnabled():
            for i, step in enumerate(steps, 1):
                card, fields = panel("inset", pad=10)
                fields.addWidget(label(f"{i}. " + step["text"], "subhead", wrap=True))
                role = line(f"Role for worker {i}")
                role.setMaxLength(48)
                role.setText(f"Worker {i}")
                folder = Combo(f"Folder for worker {i}", folders)
                model = Combo(f"Model for worker {i}", models,self.defaults["model"])
                fields.addLayout(row((role, 2), (folder, 3), (model, 2)))
                roles.addWidget(card)
                self.workers.append((role, folder, model))
        roles.addStretch(1)
        self.auto = tick("Run eligible tasks automatically and resume after allowance resets")
        self.body.addWidget(self.auto)
        self.hint("Codex-only folders. Desktop tools and paid fallback are off. Existing queue, permission "
                  "and allowance rules still apply. With Auto off, choose Run once for each task.")
        self.team.toggled.connect(self.update_fields)
        self.no_limit.toggled.connect(self.update_fields)
        self.tokens.valueChanged.connect(self.update_fields)
        self.auto.toggled.connect(self.update_fields)
        self.team.setChecked(self.team.isEnabled() and self.defaults["workers"]==self.count)
        self.update_fields()

    def update_fields(self, *_):
        team = self.team.isChecked()
        self.tabs.setTabVisible(1, team)
        self.no_limit.setVisible(team)
        unlimited = team and self.no_limit.isChecked()
        self.tokens.setEnabled(not unlimited)
        self.tokens.setVisible(not unlimited)
        self.parallel.setVisible(team)
        self.parallel_label.setVisible(team)
        self.folder_label.setText("Lead folder" if team else "Working folder")
        self.model_label.setText("Lead model" if team else "Model")
        text = (f"Review {self.count} roles on Assignments. Workers can edit their folders after you approve "
                "the lead’s plan." if team else
                f"{self.count} task(s), one after the other. Teams need 2–8 independent steps.")
        if self.defaults["workers"]>1 and self.defaults["workers"] != self.count:
            text += f" Your default is {self.defaults['workers']} workers. Roadmaps use one worker per approved step."
        self.explain.setText(text)
        count = self.count + 2 * team
        tokens = self.tokens.value()
        self.tokens.setSpecialValueText("Set a limit" if team else "No task cap")
        if unlimited:
            text = f"No limit on combined tokens across {count} tasks. Your daily limits and reserve still apply."
        elif team and tokens < count:
            text = f"Enter at least {count} tokens or choose No limit. Include both lead turns."
        elif tokens:
            text = f"{tokens // count:,} tokens per task across {count} tasks. Readings can arrive late."
        else:
            text = "No extra task limit. The queue's daily limits and personal reserve still apply."
        self.share.setText(text)
        self.save_btn.setEnabled(bool(self.folder.currentData()) and (unlimited or not team and not tokens or tokens >= count))
        self.save_btn.setText(f"Queue {count} " + ("task" if count == 1 else "tasks") +
                              (" · Auto" if self.auto.isChecked() else " · Manual"))

    def apply(self):
        unlimited = self.team.isChecked() and self.no_limit.isChecked()
        self.ids = roadmap.make_batch(
            self.home.ws, self.project["key"], self.item, folder=self.folder.currentData(),
            team=self.team.isChecked(), automatic=self.auto.isChecked(),
            budget=0 if unlimited else self.tokens.value(), no_limit=unlimited,
            parallel=self.parallel.value(), test=self.test.text(), model=self.model.currentData(),
            expected_defaults=self.defaults,
            roles=[dict(role=name.text(), folder=folder.currentData(), model=model.currentData())
                   for name, folder, model in self.workers])


class Checkpoint(Dialog):
    def __init__(self, parent, job):
        gate = job["boardPending"]
        super().__init__(parent, "Review " + gate.lower(), 605,
                         "Approve assignments" if gate == "Delegation" else "Confirm check")
        self.owner, self.job = parent, job
        fit(self, 720, 670)
        container = QWidget()
        stream = col(container, pad=(0, 0, 12, 0))
        self.body.addWidget(scroller(container), 1)
        stream.addWidget(label(job["boardRole"], "subhead"))
        report_view = text_area("Agent report", read=True)
        report_view.setPlainText(job["boardReply"])
        report_view.setMinimumHeight(140)
        stream.addWidget(report_view)
        self.assignments = []
        if gate == "Delegation":
            stream.addWidget(hint("Review each assignment before it can reach a worker. Keep only the approved "
                                  "scope. Workers do not receive the full lead response."))
            workers = [j for j in parent.batch if j["boardStage"] == "step"]
            proposals = re.split(r"(?m)^\s*\d+[.)]\s+", job["boardReply"])[1:]
            for i, worker in enumerate(workers):
                role = worker["boardRole"]
                access = "Read only" if worker.get("chatMode") == "inspect" else "Can edit"
                stream.addWidget(label(role + " · " + access + " · " + worker["folder"], "subhead", wrap=True))
                stream.addWidget(hint(parent.item["steps"][i]["text"]))
                assignment = text_area("Reviewed assignment for " + role)
                if len(proposals) == len(workers):
                    assignment.setPlainText(proposals[i].strip())
                assignment.setFixedHeight(84)
                stream.addWidget(assignment)
                self.assignments.append(assignment)
        else:
            stream.addWidget(hint("Confirm this step only after reviewing its evidence. An agent reply cannot "
                                  "verify a physical test or grant your approval."))
        stream.addStretch(1)
        self.note = line("Record what you approved or verified on the device")
        self.note.setMaxLength(1600)
        self.body.addWidget(self.note)
        self.hint("Eligible automatic work can resume immediately after this decision.")

    def apply(self):
        owner = self.owner
        roadmap.confirm_step(owner.home.ws, owner.key, owner.item, self.job["id"], self.job["runs"],
                             self.note.text(), [a.toPlainText() for a in self.assignments])


class MoreTokens(Dialog):
    def __init__(self, parent):
        super().__init__(parent, "Combined Codex tokens", 460)
        self.owner = parent
        self.item = item = parent.item
        self.tokens = _tokens(item["budget"])
        self.tokens.setSpecialValueText("Set a limit")
        if item.get("sourceCap"):
            self.tokens.setMaximum(item["sourceCap"])
        locked = item.get("split") and item.get("sourceCap") != 0
        self.no_limit = no_limit_option(self.tokens, checked=item.get("noLimit",False), locked=bool(locked))
        self.body.addLayout(row(label("Token limit", "subhead"), 1, self.no_limit, self.tokens))
        self.no_limit.setVisible(item["team"])
        if locked and "sourceCap" not in item:
            self.hint("This team was saved before original task limits were recorded. Keep a combined limit.")
        elif locked:
            self.hint("You can raise the total up to the original task limit. That limit stays in place.")
        elif item["team"]:
            self.hint("Choose a higher total or select No limit. To set a cap again, clear No limit and enter a total.")
        else:
            self.hint("Choose a higher total for this batch.")
        self.hint("The new total includes usage so far. Individual limits, daily limits and your reserve "
                  "still apply. Eligible automatic work can resume.")
        self.no_limit.toggled.connect(self.review)
        self.tokens.valueChanged.connect(self.review)
        self.review()

    def review(self, *_):
        old = self.item["budget"]
        count = len(self.item["work"])
        self.save_btn.setEnabled(bool(old) if self.no_limit.isChecked() else
                                 self.tokens.value() // count > old // count)

    def apply(self):
        d = self.owner
        unlimited = self.no_limit.isChecked()
        roadmap.raise_budget(d.home.ws, d.key, self.item, 0 if unlimited else self.tokens.value(), no_limit=unlimited)


class Work(Dialog):
    """Read existing snapshots while the real scheduler continues to own all active runs."""
    def __init__(self, parent, item):
        super().__init__(parent, "Team activity" if item["team"] else "Steps and evidence", 655, None)
        self.host, self.home, self.key, self.item = parent, parent.home, parent.key, item
        fit(self, 905, 690)
        self.batch = []
        self.body.addWidget(short_label(item["title"], "brand"))
        self.summary = label("", "muted", wrap=True)
        self.body.addWidget(self.summary)
        self.list = QListWidget()
        self.list.setObjectName("packages")
        self.list.setAccessibleName("Work and status")
        self.list.setMinimumWidth(145)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.detail = text_area("Work and evidence", read=True)
        self.body.addLayout(row((self.list, 2), (self.detail, 3)), 1)
        self.action = button("", self.operate, "primary")
        self.queue = button("Open task", self.open_queue, "compact")
        self.respond = button("Open chat", self.open_request, "compact")
        self.limit = button("Task limits", self.limits, "compact")
        self.more = button("Raise limit…", self.increase, "compact")
        self.end = button("Close batch…", self.stop_batch, "remove")
        self.body.addLayout(row(self.queue, self.respond, self.limit, 1, self.action))
        self.actions.insertWidget(0, self.end)
        self.actions.insertWidget(1, self.more)
        self.list.currentRowChanged.connect(self.show_detail)
        self.item_menu(self.list, self.action, self.queue, self.respond, self.limit, self.more, self.end)
        self.refresh()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.finished.connect(self.timer.stop)

    def selected(self):
        i = self.list.currentRow()
        return self.batch[i] if 0 <= i < len(self.batch) else None

    def refresh(self):
        state = self.home.state
        current = roadmap.board(state["settings"], self.key).get(self.item["id"])
        if not current or not current.get("work"):
            self.reject()
            return
        self.item = current
        self.batch = roadmap.members(current, state["jobs"])
        done = sum(j["state"] == "Done" for j in self.batch)
        amount = roadmap.usage(self.batch)
        cap = f' / {current["budget"]:,}' if current["budget"] else ""
        note = "recorded tokens"
        if any(j.get("missingTokens") for j in self.batch):
            note = ("tokens · Missing readings. Accepted results reserve the full task share." if current["budget"]
                    else "tokens · Some readings are missing")
        text = f"{done} of {len(current['work'])} tasks returned  ·  {amount:,}{cap} {note}"
        if current["team"]:
            if current.get("noLimit"):
                text += "  ·  No limit on combined tokens"
            text += f'  ·  Up to {min(current["parallel"], state["settings"]["maxRunning"])} simultaneous agents'
        if not state["settings"]["enabled"]:
            text += "  ·  Queue paused"
        if any(self.request(j) or self.question(j) for j in self.batch):
            text += "  ·  Select a waiting role to respond"
        self.summary.setText(text)
        active = current["status"] == "Queued"
        self.end.setVisible(active)
        self.more.setText("Team limit…" if current["team"] else "Raise limit…")
        self.more.setVisible(active and bool(current["budget"] or current.get("noLimit")))
        locked = any(j["state"] == "Running" or j.get("ownerHold") for j in self.batch)
        self.more.setEnabled(not locked)
        self.more.setToolTip("Wait for active work to finish and release manual locks." if locked else
                             "Review the combined Codex token limit")
        self.list.blockSignals(True)
        if self.list.count() != len(self.batch):
            self.list.clear()
            for job in self.batch:
                QListWidgetItem("", self.list)
            self.list.setCurrentRow(next((i for i,j in enumerate(self.batch) if j.get("boardPending")
                                         or j["state"] == "Running"), 0))
        for i, job in enumerate(self.batch):
            line_item = self.list.item(i)
            status = job.get("boardPending") or job["state"]
            if self.request(job):
                status = "Approval needed"
            elif self.question(job):
                status = "Question"
            clock, detail = timing(job) if state["settings"].get("showTimers", True) else ("", "")
            line_item.setText(job["boardRole"] + "\n" + status + ("  ·  " + clock if clock else ""))
            line_item.setToolTip(job["title"] + "\n" + job["folder"] + ("\n" + detail if detail else ""))
        self.list.blockSignals(False)
        self.show_detail()

    def show_detail(self, *_):
        j = self.selected()
        self.queue.setEnabled(bool(j))
        self.respond.setVisible(bool(j and (self.request(j) or self.question(j) or self.has_chat(j))))
        self.limit.setEnabled(bool(j and j["state"] != "Done" and not j.get("boardPending")))
        self.action.setVisible(bool(j and self.item["status"] == "Queued" and j["state"] != "Done"))
        if not j:
            self.detail.setPlainText("No queue history available.")
            return
        output = self.home.state.get("streams", {}).get(j["id"]) or j.get("boardReply")
        parts = [j["boardRole"] + " · " + j["folder"]]
        self.respond.setText("Review request…" if self.request(j) else
                             "Answer question…" if self.question(j) else "Open chat")
        if self.request(j):
            parts.append("Approval needed · " + self.request(j)["title"])
        if self.question(j):
            parts.append("This agent has a question for you.")
        if j.get("boardPending"):
            parts.append(j["boardPending"] + " requires your review")
            primary = "Review " + j["boardPending"].lower() + "…"
        elif j["state"] == "Running":
            primary = "Stop agent" if self.item["team"] else "Stop step"
        elif j["state"] in PENDING and (j["auto"] or j.get("once")):
            primary = "Pause task"
        elif j.get("limitComplete"):
            primary = "Review limits…"
        else:
            primary = "Run once"
        self.action.setText(primary)
        self.action.setEnabled(not j.get("ownerHold"))
        if j.get("waitReason"):
            parts.append(j["waitReason"])
        if j.get("limitReason"):
            parts.append(j["limitReason"])
        if j.get("limitComplete") and j.get("boardPending"):
            parts.append("After this review, accept the completed result in Task limits.")
        if j.get("boardEvidence"):
            parts.append("Confirmed by you\n" + j["boardEvidence"])
        if output:
            parts.append("Activity" + (" · live" if j["state"] == "Running" else "") + "\n" + output)
        if j.get("boardDelegation"):
            parts.append("Reviewed assignment\n" + j["boardDelegation"])
        parts.extend([j["prompt"], report(j, self.home.state["events"])])
        update_output(self.detail, "\n\n".join(parts))

    def request(self, job):
        return next((a for a in self.home.state["approvals"] if a.get("jobId") == job["id"]), None)

    def question(self, job):
        return (job["profile"], job["thread"]) in self.home.state.get("pendingQuestions", ())

    def has_chat(self, job):
        return job["profile"] == self.home.state["settings"]["profile"] and any(
            t["id"] == job["thread"] and not t.get("archived") for t in self.home.state["threads"])

    def open_request(self):
        job = self.selected()
        if not job:
            return
        if request := self.request(job):
            from home import Approve
            self.home.dialog(Approve, request)
        elif self.question(job):
            from live_ui import answer_question
            with self.home.ws.lock:
                run = next((r for r in self.home.ws.runs if r.job["id"] == job["id"]), None)
            if run:
                answer_question(self.home, run)
        elif self.has_chat(job):
            self.accept()
            self.host.accept()
            self.home.open_chat(thread=job["thread"])
            return
        self.refresh()

    def operate(self):
        j = self.selected()
        if not j:
            return
        if j.get("boardPending"):
            box = Checkpoint(self, j)
            box.exec()
            box.deleteLater()
        elif j.get("limitComplete"):
            self.limits()
            return
        elif j["state"] == "Running" or (j["state"] in PENDING and (j.get("once") or j["auto"])):
            self.home.change("pause", id=j["id"])
        elif j["state"] != "Done":
            self.home.change("run", id=j["id"])
        self.home.refresh()
        self.refresh()

    def open_queue(self):
        if j := self.selected():
            self.accept()
            self.host.accept()
            self.home.go(1)
            self.home.queue.select_job(j["id"])

    def limits(self):
        if j := self.selected():
            self.home.dialog(TaskLimits, j)
            self.refresh()

    def increase(self):
        box = MoreTokens(self)
        if box.exec():
            self.home.refresh()
            self.refresh()
        box.deleteLater()

    def stop_batch(self):
        if not message(self, "Close this batch?",
                       "Unstarted tasks will be removed. Started tasks stay in Queue and unfinished work is "
                       "held for review. The roadmap item becomes a proposal again.", "Close batch", True):
            return
        try:
            roadmap.close_batch(self.home.ws, self.key, self.item)
            self.accept()
        except (OSError, ValueError) as exc:
            message(self, "Could not close work", str(exc))
