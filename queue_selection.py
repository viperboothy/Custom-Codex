"""Local task pickers for Queue, project blocks and approved roadmap work."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QListWidget, QListWidgetItem

import inventory
import queue_policy
import shared_chat
import task_limits
import task_stats
from routing import FALLBACKS, PAID_RULES, task_payment
from ui_parts import Dialog, button, clipped, label, row, text_area, update_output


class TaskChoices(QListWidget):
    """Large tap targets for choosing work. Rows without checkboxes are informational."""
    def __init__(self, name):
        super().__init__()
        self.setAccessibleName(name)
        self.setObjectName("packages")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setMinimumWidth(140)
        self.pressed_item = None

    def add_choice(self, text, checked=False):
        entry = QListWidgetItem(text, self)
        entry.setToolTip(text)
        if checked is not None:
            entry.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        else:
            entry.setFlags(entry.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
        return entry

    def mark_all(self, checked):
        previous = self.blockSignals(True)
        for i in range(self.count()):
            item = self.item(i)
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.blockSignals(previous)

    def checked_rows(self):
        return [i for i in range(self.count()) if self.item(i).checkState() == Qt.CheckState.Checked]

    def mousePressEvent(self, event):
        self.pressed_item = self.itemAt(event.position().toPoint()) if event.button() == Qt.MouseButton.LeftButton else None
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        toggle = item and item is self.pressed_item and item.flags() & Qt.ItemFlag.ItemIsUserCheckable
        self.pressed_item = None
        before = item.checkState() if toggle else None
        super().mouseReleaseEvent(event)
        # Qt toggles the checkbox itself. Make a tap on the rest of the row equivalent.
        if toggle and item.checkState() == before:
            item.setCheckState(Qt.CheckState.Unchecked if before == Qt.CheckState.Checked else Qt.CheckState.Checked)


class StartReview(Dialog):
    """One explicit review for a selection, a project block or the Projects tab."""
    def __init__(self, home, jobs, group="", preselect=True, filtered=()):
        super().__init__(home, "Start block" if group and preselect else
                         "Project queue tasks" if group else "Start selected tasks", 580, "Start")
        self.home, self.jobs = home, jobs
        settings = home.state["settings"]
        self.settings = settings
        profile = settings["profile"]
        self.completed = {j["id"] for j in home.state["jobs"] if j["profile"] == profile and j["state"] == "Done"}
        self.folders = inventory.folder_index(profile, home.state["catalog"].get(profile, {}), settings,
                                              home.state["jobs"])
        self.enabled = settings["enabled"]
        self.tokens = [queue_policy.selection_token(j, settings) for j in jobs]
        self.start = True
        screen = self.screen().availableGeometry()
        self.resize(min(800, screen.width()-40), min(637, screen.height()-62))
        self.count = label("", "tag")
        self.defaults_btn = button("Batch defaults…",self.defaults,"link",
                                   "Apply model, speed and agent choices to tasks in one project")
        self.outside = filtered
        self.select_all = button("Select all", lambda: self.mark_all(True), "link")
        self.clear = button("Clear", lambda: self.mark_all(False), "link")
        heading = label("", "brand")
        clipped(heading, group or "Review tasks")
        self.body.addLayout(row((heading, 1), self.count,self.defaults_btn,
                                self.select_all, self.clear, gap=6))
        if filtered:
            self.hint(f"Whole block · includes {len(filtered)} hidden by the current queue filter. "
                      "Untick any tasks you want to leave out.")
        self.items = TaskChoices("Choose queue tasks to start or hold for later")
        self.details = text_area("Task folders, allowance and skipped tasks", read=True)
        self.reasons, self.paid = [], set()
        for i, job in enumerate(jobs):
            reason = queue_policy.selection_hold(job, settings["profile"])
            self.reasons.append(reason)
            rule = job["rule"]["fallback"]
            payment = task_payment(job)
            mode = "never" if payment == "legacy" else "api_only" if payment == "api_only" else rule
            if mode in PAID_RULES:
                self.paid.add(i)
            state, detail = task_stats.display_status(job)
            if state == "Staged":
                state = "Queued for later"
            if reason and (state == "Blocked" or job["state"] == "Done"):
                reason = " · ".join(filter(None, (state, detail, "Skipped" if job["state"] == "Done" else reason)))
                self.reasons[-1] = reason
            info = "  ·  ".join(filter(None, (state, detail, task_stats.shared_label(job),
                                              job["rule"]["priority"], FALLBACKS[mode],
                                              "Auto on" if job["auto"] and not job.get("teamWorkers") else "Manual")))
            title = " ".join(job["title"].splitlines())
            if job["id"] in filtered:
                title = "Outside filter  ·  " + title
            self.items.add_choice(title + "\n" + (reason or info), None if reason else preselect)
        self.body.addWidget(self.items, 3)
        self.share = QCheckBox("Use one shared chat")
        self.share_hint = label("", "muted", wrap=True)
        self.split_btn = button("Split into agents…", self.split_one, "compact",
                                "Tick one task to review agent assignments and the combined token limit")
        self.body.addLayout(row(self.share, (self.share_hint, 1), self.split_btn, gap=12))
        self.share.toggled.connect(self.review)
        self.reviewed_rows = ()
        self.warning = label("", "warning", wrap=True)
        self.body.addWidget(self.warning)
        self.body.addWidget(self.details, 2)
        self.hint(("Queue paused. Enable it in the main window before starting. " if not self.enabled else "") +
                  f"Queue holds work for a manual start. Start requests one run per task. Max running is "
                  f"{settings['maxRunning']}. Priority, folder conflicts, dependencies, approvals and limits still apply. "
                  "Existing Auto settings stay in effect after the first start.")
        self.open_one = button("Open in queue", self.open_task, "link", "Open the highlighted task in Queue")
        self.queue_btn = button("Queue selected", self.stage, "compact", "Hold the checked tasks for a manual start")
        self.actions.insertWidget(0, self.open_one)
        self.actions.insertWidget(2, self.queue_btn)
        self.items.itemChanged.connect(self.review)
        import context_menus
        context_menus.bind(self.items, self.task_menu)
        self.items.setCurrentRow(0)
        self.review()

    def defaults(self):
        from batch_ui import open_defaults
        ids = {self.jobs[i]["id"] for i in self.items.checked_rows()}
        if open_defaults(self.home,self.default_key,ids,self.outside):
            self.reject()  # The old start review is no longer current.

    def task_menu(self, menu, index):
        from context_menus import list_menu
        rows = self.items.checked_rows()
        pinned = menu.current
        menu.current = lambda: pinned() and self.items.checked_rows() == rows
        list_menu(self.items, menu, index, noun="task")
        menu.link(self.open_one)
        menu.link(self.defaults_btn)
        if index.row() in rows:
            menu.link(self.split_btn)
        menu.addSeparator()
        menu.buttons(self.select_all, self.clear, self.queue_btn)
        menu.link(self.save_btn, f"Start selected ({len(rows)})")

    def mark_all(self, active):
        self.items.mark_all(active)
        self.review()

    def review(self, *_):
        rows = self.items.checked_rows()
        if tuple(rows) != self.reviewed_rows:
            self.reviewed_rows = tuple(rows)
            # Consent to share history applies only to the exact reviewed set.
            self.share.blockSignals(True)
            self.share.setChecked(False)
            self.share.blockSignals(False)
        chosen = [self.jobs[i] for i in rows]
        from batch_ui import available, describe, project_key
        keys = {project_key(j) for j in chosen or self.jobs}
        self.default_key = next(iter(keys)) if len(keys)==1 else ""
        self.defaults_btn.setEnabled(available(self.home,self.default_key))
        self.defaults_btn.setToolTip("Choose tasks in one visible project to edit defaults")
        teams = [job for job in chosen if job.get("teamWorkers")]
        project = (chosen[0].get("queueOwner") or chosen[0].get("queueProject")) if chosen else None
        problem = shared_chat.unavailable(chosen, self.settings, self.completed, self.folders.get(project, ()))
        self.share.setEnabled(not problem)
        hint = problem or ("One new chat. Tasks run in the order shown and see earlier messages."
                           if self.share.isChecked() else "Off by default. Turn on to share history in one new chat.")
        self.share.setAccessibleDescription(hint)
        self.share.setToolTip(hint)
        self.share_hint.setText(hint)
        count = len(rows)
        self.split_btn.setEnabled(count == 1 or bool(teams))
        self.split_btn.setText(("Review team…" if len(teams)==1 else f"Review teams ({len(teams)})…")
                               if teams else "Split into agents…")
        if teams:
            self.share_hint.setText("Review each team before starting. Other tasks stay in the queue.")
        if not count:
            self.share_hint.setText("Tick one task to split it into agents. Tick several to start or queue them together.")
        skipped = sum(bool(why) for why in self.reasons)
        self.count.setText(f"{count} selected" + (f"  ·  {skipped} skipped" if skipped else ""))
        self.select_all.setEnabled(count + skipped < len(self.jobs))
        self.clear.setEnabled(bool(count))
        self.queue_btn.setEnabled(self.share.isChecked() or any(self.jobs[i]["state"] != "Staged" for i in rows))
        self.save_btn.setEnabled(bool(rows) and self.enabled and not teams)
        self.save_btn.setToolTip("Review the teams first or untick their tasks." if teams else "")
        self.save_btn.setText(f"Start {count} " + ("task" if count == 1 else "tasks"))
        paid = len(self.paid.intersection(rows))
        self.warning.setVisible(bool(paid))
        self.warning.setText(f"Paid API settings apply to {paid} selected. These tasks may incur charges.")
        lines = []
        for n, i in enumerate(rows, 1):
            job = self.jobs[i]
            details = [job.get("groupName", "No project"), job["folder"], job["profile"]]
            if job.get("selectedModel") or job.get("teamWorkers"):
                details.append(describe(job))
            if job.get("pc"):
                details.append("Desktop tools")
            if job.get("dependsOn"):
                details.append("Prerequisites apply")
            if job.get("unattended"):
                details.append("Unattended")
            if limits := task_limits.summary(job):
                details.append(limits)
            prefix = str(n) + ". " if self.share.isChecked() else ""
            lines.append(prefix + self.items.item(i).text().replace("\n", "  ·  ") + "\n" + "  ·  ".join(details))
        if skipped:
            lines.append("Skipped\n" + "\n".join(self.jobs[i]["title"] + "  ·  " + why
                         for i, why in enumerate(self.reasons) if why))
        update_output(self.details, "\n\n".join(lines) or "Tick the tasks you want to work on.")

    def split_one(self):
        rows = self.items.checked_rows()
        from queue_agents import open_team
        targets = [self.jobs[i] for i in rows if len(rows)==1 or self.jobs[i].get("teamWorkers")]
        reviewed = 0
        for job in targets:
            if not open_team(self.home, job):
                break
            reviewed += 1
        if reviewed:
            self.accept()

    def open_task(self):
        row = self.items.currentRow()
        if row >= 0:
            self.reject()
            self.home.go(1)
            self.home.queue.select_job(self.jobs[row]["id"])

    def stage(self):
        self.start = False
        try:
            self.save()
        finally:
            self.start = True

    def apply(self):
        selection = [self.tokens[i] for i in self.items.checked_rows()]
        self.home.ws.change(dict(op="start_selected" if self.start else "queue_selected", selection=selection,
                                 shareChat=self.share.isChecked()))
        self.home.note(("Start requested" if self.start else "Queued for manual start") + f" · {len(selection)} selected")
