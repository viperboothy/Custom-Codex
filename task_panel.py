"""Editable task preferences with explicit turn boundaries and permission scopes."""
from copy import deepcopy
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QDoubleSpinBox, QSpinBox, QTabWidget, QWidget,
                               QListWidget, QListWidgetItem)
from approval_ui import ApprovalCentre, MODES, TIMES
from check_controls import CheckOptions
import task_control as control
import task_limits
from routing import PRIORITIES, PAID_RULES, project_rule, task_payment
from models import task_selection
from ui_parts import (Combo, Dialog, button, clipped, col, label, line, message, panel, row, scroller, text_area)


def spin(name, low, high, value, suffix=""):
    box = QSpinBox()
    box.setRange(low, high)
    box.setSuffix(suffix)
    box.setValue(value)
    box.setAccessibleName(name)
    box.setMinimumWidth(90)
    return box


def tick(name, checked=False):
    box = QCheckBox(name)
    box.setChecked(checked)
    return box


def hint(text):
    return label(text, "muted", wrap=True)


def page(tabs, name):
    w = QWidget()
    w.setObjectName("tabPage")
    tabs.addTab(scroller(w), name)
    return col(w, pad=(16, 13, 18, 13), gap=9)


class LimitChoice:
    """A per-draft choice shared by the queue composer and the project wizard."""
    def __init__(self, parent):
        self.parent, self.values = parent, {}
        self.button = button("Task limits…", self.edit, "compact")
        self.button.setAccessibleName("Set Codex and API limits for this task")
        self.clear()

    def clear(self):
        self.values.clear()
        self.button.setText("Task limits…")
        self.button.setToolTip("Choose maximum Codex usage and API cost for this task")

    def edit(self):
        dialog = TaskLimits(self.parent, draft=self.values)
        if dialog.exec():
            summary = task_limits.summary(self.values)
            self.button.setText("Limits set •" if summary else "Task limits…")
            self.button.setToolTip(summary or "No task limits")
        dialog.deleteLater()


class TaskLimits(Dialog):
    """Review cumulative usage. Editing a task never gives it a new budget baseline."""
    def __init__(self, parent, job=None, draft=None):
        super().__init__(parent, "Task limits", 575, action="Save limits" if job else "Use limits")
        self.job, self.draft = job, draft
        self.complete = bool(job and job.get("limitComplete"))
        self.previous = dict(job or draft or {})
        self.expected = control.revision(job) if job else None
        if job:
            title = label("", "subhead")
            clipped(title, job["title"], job["folder"])
            self.body.addLayout(row((title, 1), label(job["state"], "tag")))
        if job and job.get("limitReason"):
            self.body.addWidget(label(job["limitReason"], "warning", wrap=True))
        if self.complete:
            self.hint("The result arrived as the task reached a limit. Accept it to mark this task done. "
                      "This will not start another turn.")
            answer = text_area("Review the result in Queue.", read=True)
            answer.setPlainText(next((e["text"] for e in reversed(parent.state["events"])
                                if e.get("job") == job["id"] and e.get("kind") == "Codex"
                                and e.get("run") == job["runs"]), job.get("outcome", "")))
            answer.setMinimumHeight(145)
            self.body.addWidget(answer, 1)
            self.save_btn.setText("Accept completed task")
        else:
            self.hint("The first limit reached pauses this task for review, even in continuous development. "
                      "Reaching a Codex limit never triggers paid fallback.")
        self.percent = spin("Maximum Codex percentage points", 0, 100, 0, " pts")
        self.tokens = spin("Maximum Codex tokens", 0, task_limits.TOKEN_MAX, 0)
        self.dollars = QDoubleSpinBox()
        self.dollars.setAccessibleName("Maximum task API cost in US dollars")
        self.dollars.setDecimals(2)
        self.dollars.setRange(0, 1_000_000)
        self.dollars.setPrefix("$")
        self.dollars.setSingleStep(0.1)
        self.boxes = (self.percent, self.tokens, self.dollars)
        self.readings = []
        card, body = panel("card", gap=12, pad=14)
        for field, name, widget in zip(task_limits.FIELDS,
                ("Codex allowance", "Codex tokens", "Paid API  ·  USD"), self.boxes):
            widget.setSpecialValueText("No limit")
            widget.setGroupSeparatorShown(True)
            widget.setMinimumWidth(182)
            widget.setValue(self.previous.get(field, 0))
            widget.setEnabled(not self.complete)
            reading = label("", "muted", wrap=True)
            self.readings.append(reading)
            left = col(gap=3)
            left.addWidget(label(name, "subhead"))
            left.addWidget(reading)
            pair = row(left, widget, gap=12)
            pair.setStretch(0, 1)
            body.addLayout(pair)
        self.body.addWidget(card)
        self.acknowledge = tick("I reviewed the missing Codex readings. Keep the recorded totals.")
        missing = bool(job and (job.get("missingAllowance") or job.get("missingTokens")))
        if missing and not self.complete:
            self.body.addWidget(self.acknowledge)
        else:
            self.acknowledge.hide()
        if not self.complete:
            self.hint("Enter 0 to turn a limit off. Totals carry across turns and restarts. "
                      "Saving applies these limits immediately and leaves paid permissions unchanged.")
            self.hint("A drop from 80% to 75% uses 5 points. Other account activity can count during "
                      "a run. Codex reports tokens. API costs use configured text rates. "
                      "Requests can exceed a limit before usage is reported.")
            if job and job.get("unpricedTurns") and job["state"] != "Running":
                self.hint("Some API costs are missing. Use Monitor → Report → Confirm cost.")
        self.usage = task_limits.usage(self.previous)
        for widget in self.boxes:
            widget.valueChanged.connect(self.show_usage)
        self.show_usage()
        if job and job["state"] == "Running":
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh)
            self.timer.start(500)
            self.finished.connect(self.timer.stop)
        self.resize(608, min(485, self.screen().availableGeometry().height() - 55))

    def refresh(self):
        ws = self.parent().ws
        with ws.lock:
            current = next((j for j in ws.jobs if j["id"] == self.job["id"]), None)
            if not current or self.expected != control.revision(current):
                self.timer.stop()
                self.save_btn.setEnabled(False)
                self.error.setText("The task changed. Reopen Task limits to review its new state.")
                self.error.show()
                return
            self.usage = task_limits.usage(current)
        self.show_usage()

    def show_usage(self, *_):
        formatters = (lambda v: f"{v:g} pt" if v == 1 else f"{v:g} pts", lambda v: f"{v:,}", lambda v: f"\u0024{v:,.4f}")
        for used, box, label_, fmt in zip(self.usage, self.boxes, self.readings, formatters):
            maximum = box.value()
            detail = fmt(used) + " used"
            if maximum:
                detail += "   ·   " + (fmt(maximum-used) + " left" if maximum > used else "Limit reached")
            label_.setText(detail)

    def apply(self):
        data = task_limits.values({k: w.value() for k, w in zip(task_limits.FIELDS, self.boxes)})
        if self.job is None:
            self.draft.clear()
            self.draft.update({k: v for k, v in data.items() if v})
            return
        raised = [k for k, v in data.items() if self.previous.get(k) and (not v or v > self.previous[k])]
        if raised and not self.complete and not message(self, "Increase task limits?",
                "This task can use more allowance. Eligible paid work can charge your API key. "
                "Folder rules and your personal reserve still apply.", "Change limits"):
            return False
        self.parent().ws.change(dict(op="task_limits", id=self.job["id"], expected=self.expected,
                                  acceptComplete=self.complete, acceptUnknown=self.acknowledge.isChecked(), **data))


class TaskPanel:
    def __init__(self, dialog, home, original, model):
        self.dialog, self.home = dialog, home
        self.original = deepcopy(original)
        self.expected = control.revision(original)
        self.job = j = dict(original, **original.get("nextSettings", {}))
        self.running = original["state"] == "Running"
        dialog.job_id = j["id"]
        dialog.folder = j["folder"]
        dialog.continuous = bool(j.get("continuous"))
        state = home.state
        settings = state["settings"]
        dialog.fallback = project_rule(settings, j["profile"], j["folder"])["fallback"]
        dialog.original = task_payment(j)
        dialog.api_model = settings["apiModel"]
        dialog.reserve = settings["reserve"]
        top = label("", "subhead")
        clipped(top, j["title"], j["folder"])
        def assign():
            current = next((row for row in home.queue.table.records.rows if row["id"] == j["id"]), None)
            if current:
                home.queue.assign_project(current)

        self.assign_project = button("Assign project…", assign, "link",
                                     "Organise this task on the dashboard. Saved separately from task settings.")
        self.limits = button("Task limits…", self.edit_limits, "link", "Codex percentage, token and API caps")
        dialog.body.addLayout(row((top,1), self.limits, self.assign_project, label(j["state"], "tag")))
        if self.running:
            dialog.save_btn.setText("Save for next turn")
            dialog.hint("These settings apply next turn. Task limits are saved separately and apply immediately.")
        if original.get("nextSettings"):
            dialog.body.addLayout(row(label("Viewing saved changes for the next turn.", "warning"),
                1, button("Discard changes", self.discard, "remove")))
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("Task settings sections")
        dialog.body.addWidget(self.tabs, 1)
        dialog.resize(704, min(676, dialog.screen().availableGeometry().height()-55))
        body = page(self.tabs, "Run")
        choices = [("project","Follow folder rule"), ("api_only","Paid API only")]
        if dialog.original == "legacy":
            choices.insert(0, ("legacy","Keep original Codex-only approval"))
        dialog.payment = Combo("Task allowance", choices, dialog.original)
        self.priority = Combo("Priority override", [("", "Folder priority"), *PRIORITIES], j.get("taskPriority",""))
        body.addLayout(row((label("Allowance", "subhead"),1), (label("Task priority", "subhead"),1)))
        body.addLayout(row((dialog.payment, 1),(self.priority,1)))
        dialog.billing = hint("")
        body.addWidget(dialog.billing)
        dialog.picker = model()
        current = next((t for t in state["threads"] if t["id"] == j.get("thread")), None)
        dialog.picker.refresh(state, current, task_selection(j))
        body.addWidget(dialog.picker)
        import batch_defaults
        from batch_ui import agent_choices, available, project_key
        self.workers = Combo("Agents for this task",agent_choices(), j.get("teamWorkers",1))
        if j.get("teamWorkers") or (available(home,project_key(j)) and not batch_defaults.skip(j,settings)
                                   and not j.get("thread") and not j.get("continuous")):
            body.addLayout(row(label("Agents for this task","subhead"),self.workers,1))
            body.addWidget(hint("Choosing workers holds this task for team review. Project defaults stay unchanged."))
        dialog.payment.currentIndexChanged.connect(dialog.update_payment)
        dialog.update_payment()
        self.auto = tick("Run and auto-resume", j["auto"])
        self.auto.setEnabled(not j.get("manualTurn"))
        self.pc = tick("Desktop tools", j["pc"])
        body.addLayout(row(self.auto,1,self.pc))
        if j.get("sharedChat"):
            body.addWidget(hint("Shared chat · Each task uses the same project, model and Codex only rule. "
                                "Unsent tasks can leave via Queue → More → Leave shared chat."))
        else:
            body.addWidget(hint("Desktop tools need separate app access and a decision for each action. "
                                "Choose the paid model in API access."))
        self.milestone = line("Milestone, for example 2.0 RC1")
        self.milestone.setMaxLength(65)
        self.milestone.setText(j.get("milestone",""))
        body.addLayout(row(label("Milestone", "subhead"), (self.milestone, 1)))
        body.addWidget(label("Next turn only", "subhead"))
        self.instructions = text_area("Add instructions for the next turn only…")
        self.instructions.setPlainText(j.get("instructions", ""))
        self.instructions.setFixedHeight(92)
        body.addWidget(self.instructions, 1)
        body.addWidget(hint("Saved locally until sent. If this task finishes first, use Run once to send your follow-up."))
        body = page(self.tabs, "Checks")
        dialog.checks = CheckOptions(lambda: dialog.folder, j)
        dialog.original_web = j.get("webCheck", "")
        body.addWidget(dialog.checks)
        body.addWidget(hint("Create a local source recovery point before work. Hidden paths, dependencies, "
                             "large files and common secrets are excluded. Compare files in Project health."))
        body.addWidget(label("Required project test", "subhead"))
        self.test = line("Optional command, for example python3 -m unittest")
        self.test.setText(j.get("testCommand", ""))
        self.test.setMaxLength(512)
        body.addWidget(self.test)
        body.addWidget(hint("Codex must run this command in the working folder and report a successful exit "
                             "after edits. Missing or failed checks block completion. Normal approvals apply."))
        self.report = tick("Save a development report after every turn", j.get("reportEnabled", True))
        body.addWidget(self.report)
        body.addWidget(label("Continuous development", "subhead"))
        options = [("", "Keep this as a single task" if not dialog.continuous else "Stop after this item")]
        self.steps = {}
        with home.ws.lock:
            for key,name,steps in control.choices(home.ws, j):
                options.append((key, name + "  ·  " + str(len(steps)) + " items"))
                self.steps[key] = deepcopy(steps)
        if dialog.continuous and j["continuous"] not in self.steps:
            options.append((j["continuous"], "Keep original checklist"))
            self.steps[j["continuous"]] = j["approved"]
        self.continuous = Combo("Select reviewed checklist", options, j.get("continuous",""))
        if j.get("sharedChat"):
            for control_ in (self.assign_project, dialog.payment, dialog.picker, self.pc, dialog.checks.verify,
                             self.continuous):
                control_.setEnabled(False)
                control_.setToolTip("Unavailable while this task uses a shared chat.")
        body.addWidget(self.continuous)
        self.plan = text_area("Save a project checklist in Projects to use continuous development.", read=True)
        self.plan.setFixedHeight(116)
        body.addWidget(self.plan, 1)
        self.continuous.currentIndexChanged.connect(self.plan_text)
        self.plan_text()
        body = page(self.tabs, "Unattended")
        self.away = tick("Unattended development", j.get("unattended", False))
        self.away.setEnabled(not j.get("manualTurn"))
        body.addWidget(self.away)
        body.addWidget(hint("Turns on auto-resume, checkpoints, reporting and Wait for me. Work stops at "
                             "the end of the task or approved checklist. The computer must stay awake."))
        self.retry = tick("Retry failed project tests with included Codex only", j.get("retryTests", False))
        self.retry.setEnabled(self.away.isChecked())
        body.addWidget(self.retry)
        self.failures = spin("Consecutive failures", 1,10,j.get("maxFailures",3))
        self.repairs = spin("Repair limit per item", 0,3,j.get("maxFixes",3))
        self.stall = spin("Inactivity warning", 1,1440,j.get("stallMinutes",15)," min")
        for title,box in [("Stop after consecutive test failures or limit errors",self.failures),
                          ("Maximum repair attempts per item",self.repairs),
                          ("Notify me after no new output for",self.stall)]:
            body.addLayout(row(label(title),1,box))
        self.limit_summary = hint(task_limits.summary(j) or "No task limits")
        body.addLayout(row((self.limit_summary, 1), button("Task limits…", self.edit_limits, "compact")))
        body.addWidget(hint("The Approvals tab controls remembered commands and how long to wait for you."))
        body.addStretch(1)
        body = page(self.tabs, "Dependencies")
        body.addWidget(label("Start only after these tasks finish", "subhead"))
        body.addWidget(hint("Select any tasks in this profile. A paused task, failed test or missing "
                             "prerequisite keeps this task waiting. Dependencies never start other work."))
        self.depends = QListWidget()
        self.depends.setAccessibleName("Prerequisites")
        self.depends.setMinimumHeight(200)
        body.addWidget(self.depends, 1)
        for other in state["jobs"]:
            if other["profile"] != j["profile"] or other["id"] == j["id"]:
                continue
            item = QListWidgetItem(other["title"] + "   ·   " + other["state"], self.depends)
            item.setToolTip(other["folder"])
            item.setData(Qt.ItemDataRole.UserRole, other["id"])
            item.setCheckState(Qt.CheckState.Checked if other["id"] in j.get("dependsOn",[]) else Qt.CheckState.Unchecked)
        if not self.depends.count():
            body.addWidget(hint("No other tasks in this profile. Add a task to create a dependency."))

        import approval_policy
        body = page(self.tabs, "Approvals")
        prefs = j.get("approvalPolicy", {})
        with home.ws.lock:
            current = approval_policy.policy(home.ws, j)
        self.override = tick("Override folder preferences for this task", bool(prefs))
        self.policy = Combo("Task command policy", MODES, current["mode"])
        self.timeout = Combo("Action timeout", TIMES, current["timeout"])
        body.addWidget(label("Commands outside the sandbox", "subhead"))
        body.addWidget(hint("To reduce repeated prompts, choose Remember for this run or Remember for this "
                            "project when reviewing an eligible command. Only an exact match can be reused."))
        body.addWidget(self.override)
        body.addLayout(row(label("Saved commands"), 1, (self.policy, 2)))
        body.addLayout(row(label("If unanswered"), 1, (self.timeout, 2)))
        body.addWidget(hint("Wait for me keeps the request open while connected. Other requests expire "
                            "without approval. Payments still time out after 110 seconds. Desktop actions "
                            "and changes outside the workspace need separate review."))
        body.addLayout(row(button("Manage folder preferences…", self.approvals, "compact"), 1,
                           button("Saved commands…", lambda: self.home.dialog(ApprovalCentre, self.job, "rules"), "compact")))
        self.override.toggled.connect(self.sync_policy)
        self.away.toggled.connect(self.enable_away)
        self.sync_policy()
        body.addStretch(1)

    def edit_limits(self):
        current = next((j for j in self.home.state["jobs"] if j["id"] == self.job["id"]), None)
        if not current or self.expected != control.revision(current):
            return message(self.dialog, "Task changed", "Reopen Task settings to review the latest state.")
        if self.home.dialog(TaskLimits, current):
            fresh = next((j for j in self.home.state["jobs"] if j["id"] == self.job["id"]), None)
            if not fresh or fresh["state"] != self.original["state"]:
                self.dialog.reject()
                return
            self.expected = control.revision(fresh)
            self.limit_summary.setText(task_limits.summary(fresh) or "No task limits")

    def plan_text(self, *_):
        key = self.continuous.currentData()
        self.plan.setPlainText("\n".join(("✓ " if s["status"]=="completed" else "○ ") + s["step"]
                                         for s in self.steps.get(key, [])))

    def sync_policy(self, *_):
        self.policy.setEnabled(self.override.isChecked())
        self.timeout.setEnabled(self.override.isChecked())

    def enable_away(self, enabled):
        self.retry.setEnabled(enabled)
        if enabled:
            for w in (self.auto, self.dialog.checks.backup, self.report, self.override):
                w.setChecked(True)
            self.timeout.select(0)

    def discard(self):
        if self.home.change("clear_changes",id=self.job["id"]):
            self.dialog.reject()

    def approvals(self):
        self.home.dialog(ApprovalCentre, self.job, "folder")

    def value(self):
        j = self.job
        deps = [self.depends.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.depends.count())
                if self.depends.item(i).checkState()==Qt.CheckState.Checked]
        data = dict(expected=self.expected, taskPriority=self.priority.currentData(), auto=self.auto.isChecked(),
                    pc=self.pc.isChecked(), milestone=self.milestone.text(), instructions=self.instructions.toPlainText(),
                    reportEnabled=self.report.isChecked(), testCommand=self.test.text(), unattended=self.away.isChecked(),
                    retryTests=self.retry.isChecked() and self.away.isChecked(), maxFailures=self.failures.value(),
                    maxFixes=self.repairs.value(), stallMinutes=self.stall.value(),
                    dependsOn=deps, approvalPolicy=(dict(mode=self.policy.currentData(),timeout=self.timeout.currentData())
                                                     if self.override.isChecked() else {}))
        key = self.continuous.currentData()
        if self.workers.currentData() != j.get("teamWorkers",1):
            data["workers"] = self.workers.currentData()
        if key != j.get("continuous", "") or (not self.running and "continuous" in j.get("nextSettings",{})):
            data.update(continuous=key, approved=self.steps.get(key,[]))
        return data

    def confirm(self, data):
        j = self.job
        asks = (data.get("continuous") or (data["auto"] and not j['auto']) or
                (data["unattended"] and not j.get("unattended")) or
                (data["retryTests"] and not j.get("retryTests")))
        if asks:
            text = ("Review the selected folder, tests and allowance before enabling automatic work.\n" +
                    j["folder"] + "\n" + self.dialog.billing.text() + "\n")
            if self.dialog.fallback in PAID_RULES or self.dialog.payment.currentData()=="api_only":
                text += "\nEligible automatic turns can charge your API key."
            if data.get("continuous"):
                text += "\n\n" + self.plan.toPlainText()[:1300]
            if not message(self.dialog, "Confirm automatic work", text, "Save task"):
                return False
        return True
