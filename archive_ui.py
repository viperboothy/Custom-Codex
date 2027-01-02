"""Local task history. The archive is independent of chat visibility and scheduling."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QListWidget, QListWidgetItem

import task_archive
from project_table import progress_percent
from task_stats import task_complete
from ui_parts import Combo, Dialog, button, clipped, label, line, now_text, row, text_area


def members(project, profile):
    return ([j for j in project["jobs"] if j["profile"] == profile and task_archive.eligible(j)],
            [j for j in project.get("archivedJobs", ()) if j["profile"] == profile])


def open_history(home, key="", selected=""):
    if key and not any(p["key"] == key for p in home.dashboard.projects):
        home.note("Refresh Projects and choose a visible project.")
        return
    home.dialog(TaskHistory, key, selected)


class TaskHistory(Dialog):
    def __init__(self, home, key, selected=""):
        super().__init__(home, "Task archive", 580, "Archive selected")
        self.home, self.key, self.selected = home, key, selected
        profile = home.state["settings"]["profile"]
        if key:
            project = next(p for p in home.dashboard.projects if p["key"] == key)
            self.completed, self.archived = members(project, profile)
            self.completed_count = sum(map(task_complete, project["jobs"]))
            self.total = len(project["jobs"])
            name = project["name"]
        else:
            self.completed = []
            self.archived = [j for j in home.state["jobs"]
                             if j["profile"] == profile and task_archive.is_archived(j)]
            name = "All projects"
        heading = label("", "subhead")
        clipped(heading, name + "  ·  " + profile)
        modes = [("history", f"Archived ({len(self.archived)})")]
        if key:
            modes.insert(0, ("current", f"Completed ({len(self.completed)})"))
        self.mode = Combo("Tasks to show", modes, "current" if self.completed else "history")
        self.body.addLayout(row((heading, 3), (self.mode, 2)))
        self.hint("Only confirmed completed tasks in this profile can be archived. Chats, checks and prerequisites "
                  "stay in place. Restoring a task never starts it.")
        self.search = line("Search by task title or folder")
        self.select_all = button("Select visible", lambda: self.mark(True), "compact")
        self.clear = button("Clear", lambda: self.mark(False), "compact")
        self.body.addLayout(row((self.search, 1), self.select_all, self.clear))
        self.items = QListWidget()
        self.items.setAccessibleName("Choose tasks with the checkboxes or Space")
        self.items.setMinimumHeight(72)
        self.items.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.body.addWidget(self.items, 3)
        self.details = text_area("Select a task to read its saved result.", read=True)
        self.details.setMinimumHeight(70)
        self.body.addWidget(self.details, 2)
        self.preview = label("", "subhead", wrap=True)
        self.body.addWidget(self.preview)
        self.item_menu(self.items, self.select_all, self.clear, noun="task")
        self.items.itemChanged.connect(self.update_preview)
        self.items.currentItemChanged.connect(self.inspect)
        self.mode.currentIndexChanged.connect(self.populate)
        self.search.textChanged.connect(self.filter)
        self.resize(690, min(640, self.screen().availableGeometry().height() - 48))
        self.populate()

    def restoring(self):
        return self.mode.currentData() == "history"

    def populate(self, *_):
        restoring = self.restoring()
        jobs = self.archived if restoring else self.completed
        self.jobs = {j["id"]: j for j in jobs}
        self.tokens = {i: task_archive.token(j) for i, j in self.jobs.items()}
        self.items.blockSignals(True)
        self.items.clear()
        for job in sorted(jobs, key=lambda j: j.get("taskArchive", {}).get("at") or j.get("modified", 0),
                          reverse=True):
            when = job["taskArchive"]["at"] if restoring else job.get("modified")
            item = QListWidgetItem(now_text(when) + "   ·   " + job["title"], self.items)
            item.setData(Qt.ItemDataRole.UserRole, job["id"])
            item.setToolTip(job["title"] + "\n" + job["folder"])
            item.setCheckState(Qt.CheckState.Checked if job["id"] == self.selected else Qt.CheckState.Unchecked)
        self.selected = ""
        self.items.blockSignals(False)
        self.filter()

    def entries(self):
        for i in range(self.items.count()):
            item = self.items.item(i)
            yield item, item.data(Qt.ItemDataRole.UserRole)

    def filter(self, *_):
        query = self.search.text().strip().casefold()
        self.items.blockSignals(True)
        first = chosen = None
        for item, ident in self.entries():
            job = self.jobs[ident]
            hidden = query not in (job["title"] + " " + job["folder"]).casefold()
            item.setHidden(hidden)
            if hidden:
                item.setCheckState(Qt.CheckState.Unchecked)
            elif item.checkState() == Qt.CheckState.Checked:
                chosen = chosen or item
            elif not first:
                first = item
        current = chosen or first
        self.items.setCurrentItem(current)
        self.items.blockSignals(False)
        self.select_all.setEnabled(bool(current))
        self.inspect(current)
        self.update_preview()

    def mark(self, value):
        self.items.blockSignals(True)
        for item, _ in self.entries():
            item.setCheckState(Qt.CheckState.Checked if value and not item.isHidden() else Qt.CheckState.Unchecked)
        self.items.blockSignals(False)
        self.update_preview()

    def selection(self):
        return [self.tokens[i] for item, i in self.entries()
                if not item.isHidden() and item.checkState() == Qt.CheckState.Checked]

    def update_preview(self, *_):
        count = len(self.selection())
        restoring = self.restoring()
        self.save_btn.setEnabled(bool(count))
        self.clear.setEnabled(bool(count))
        self.save_btn.setText(("Restore" if restoring else "Archive") + f" selected ({count})")
        if self.key:
            delta = count if restoring else -count
            done, total = self.completed_count + delta, self.total + delta
            result = f"{done}/{total} tasks complete" if total else "Ready for new tasks"
            self.preview.setText(f"Task progress after this change   ·   {progress_percent(done, total)}   ·   {result}")
        else:
            self.preview.setText(f"{count} selected   ·   Restored tasks return to the queue as completed.")

    def inspect(self, item, *_):
        if not item:
            self.details.setPlainText("No matching tasks." if self.jobs else "No tasks in this view.")
            return
        job = self.jobs[item.data(Qt.ItemDataRole.UserRole)]
        result = (task_archive.reply_for(job, self.home.state["events"]) or job.get("lastReport")
                  or job.get("outcome") or "No saved reply for this run.")
        self.details.setPlainText(job["title"] + "\n" + job["folder"] + "\n\n" + result)

    def apply(self):
        restoring = self.restoring()
        selection = self.selection()
        self.home.ws.change(dict(op="restore_tasks" if restoring else "archive_tasks",
                                 key=self.key, selection=selection))
        self.home.note(("Restored" if restoring else "Archived") + f" {len(selection)} completed " +
                       ("task" if len(selection) == 1 else "tasks"))
