"""Project-local planning, approval and verification. Adding an idea never submits work."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QFileDialog, QListWidget, QListWidgetItem, QProgressBar,
                               QTabWidget)

from inventory import clean_text
import roadmap
import roadmap_files
from roadmap_work import QueueItems, QueueReview, Work, fit, short_label
from routing import PRIORITIES
from task_panel import hint, page
from ui_parts import (Combo, Dialog, button, label, line, message, now_text, panel,
                      row, text_area, update_output)

USER = Qt.ItemDataRole.UserRole
CHECKED = Qt.CheckState.Checked


def open_board(home, project=None, *, text="", thread="", folder="", selected=None):
    """Chat can open a prefilled proposal without changing its thread or submitting a task."""
    profile = home.state["settings"]["profile"]
    options = [p for p in home.dashboard.projects if p["profile"] == profile]
    if project:
        project = next((p for p in options if p["key"] == project["key"]), None)
        if not project:
            message(home, "Roadmap unavailable",
                    "Switch to the matching profile, then refresh or restore this project in Projects.")
            return False
    if not project:
        matches = [p for p in options if thread and any(
            t["id"] == thread and t.get("profile", profile) == profile for t in p["threads"])]
        if not matches and folder:
            matches = [p for p in options if folder in p["folders"]]
        if len(matches) == 1:
            project = matches[0]
        elif options:
            chooser = Dialog(home, "Choose a project", 500, "Continue")
            pick = chooser.field("Local roadmap", Combo("Project", [
                (p["key"], p["name"], p["folders"][0] if p["folders"] else "") for p in options]))
            chooser.apply = lambda: True
            if chooser.exec():
                project = next((p for p in options if p["key"] == pick.currentData()), None)
            chooser.deleteLater()
            if not project:
                return False
        else:
            message(home, "No project selected", "Add or restore a project in this profile first.")
            return False
    if text:
        if home.dialog(Editor, project, None, False, text, thread):
            home.note("Proposal saved in " + project["name"] + " · Projects → Roadmap")
            return True
        return False
    return home.dialog(Board, project, selected) if selected else home.dialog(Board, project)


def _field(body, name, placeholder, value):
    body.addWidget(label(name, "subhead"))
    editor = text_area(placeholder)
    editor.setPlainText(value)
    editor.setMinimumHeight(92)
    body.addWidget(editor, 1)
    return editor


class Editor(Dialog):
    def __init__(self, parent, project, item=None, goal=False, text="", thread=""):
        super().__init__(parent, "Edit proposal" if item else "New goal" if goal else "New roadmap item",
                         625, "Save proposal")
        fit(self, 735, 680)
        self.home = getattr(parent, "home", parent)
        self.key, self.item, self.saved = project["key"], item, ""
        data = item or {}
        self.body.addWidget(short_label(project["name"], "positive"))
        self.title = line("Title")
        self.title.setMaxLength(140)
        self.title.setText(data.get("title", clean_text(text, 100)))
        self.body.addWidget(self.title)
        tabs = self.tabs = QTabWidget()
        tabs.setAccessibleName("Proposal details")
        self.body.addWidget(tabs, 1)
        body = page(tabs, "Overview")
        self.kind = Combo("Type", roadmap.KINDS, data.get("kind", "Goal" if goal else "Idea"))
        self.priority = Combo("Priority", PRIORITIES, data.get("priority", "Normal"))
        self.milestone = line("Optional milestone")
        self.milestone.setMaxLength(65)
        self.milestone.setText(data.get("milestone", ""))
        body.addLayout(row((label("Type", "subhead"), 2), (label("Priority", "subhead"), 2),
                           (label("Milestone", "subhead"), 3)))
        body.addLayout(row((self.kind, 2), (self.priority, 2), (self.milestone, 3)))
        self.details = _field(body, "Details", "Describe the request, issue or objective", data.get("details", text))
        self.criteria = _field(body, "Completion criteria", "What should the final result demonstrate?",
                               data.get("criteria", ""))
        work = page(tabs, "Steps and limits")
        self.restrictions = _field(work, "Restrictions", "Boundaries to include in every task for this item",
                                   data.get("restrictions", ""))
        work.addLayout(row(label("One step per line", "subhead"), 1,
                           button("Use criteria", self.from_criteria, "compact"),
                           button("Use project checklist", self.from_checklist, "compact")))
        self.checklist = project.get("manual", [])
        self.steps = text_area("Inspect the interface\n[approval] Review design\n[hardware] Prepare device test")
        self.steps.setPlainText(roadmap.step_lines(data.get("steps", [])))
        self.steps.setMinimumHeight(110)
        work.addWidget(self.steps, 2)
        work.addWidget(hint("Goals need completion criteria and 1–32 steps. Add [approval] or [hardware] at the "
                            "start of a step to require your confirmation before dependent work. "
                            "Teams can split 2–8 independent steps between agents."))
        links = page(tabs, "Prerequisites and chat")
        linked = data.get("thread", thread)
        threads = self.home.state["catalog"].get(project["profile"], {}).get("threads", [])
        self.chat = Combo("Reference conversation", [("", "No conversation linked")] +
            [(t["id"], t["title"], t.get("cwd", "")) for t in threads if not t.get("archived") or t["id"] == linked],
            linked)
        links.addWidget(label("Reference conversation", "subhead"))
        links.addWidget(self.chat)
        links.addWidget(hint("A link is for navigation only. No chat contents are added to queue tasks."))
        links.addWidget(label("Items that must be verified first", "subhead"))
        self.dependencies = QListWidget()
        self.dependencies.setAccessibleName("Prerequisites")
        self.dependencies.setObjectName("packages")
        records = roadmap.board(self.home.state["settings"], self.key)
        for ident, other in records.items():
            if ident != data.get("id"):
                entry = QListWidgetItem(other["status"] + " · " + other["title"], self.dependencies)
                entry.setData(USER, ident)
                entry.setCheckState(CHECKED if ident in data.get("dependencies", []) else Qt.CheckState.Unchecked)
        if self.dependencies.count():
            links.addWidget(self.dependencies, 1)
        else:
            links.addWidget(hint("Add another item to select a prerequisite."))
            links.addStretch(1)
        self.hint("Saving here only updates the local roadmap. Edits return an item to Proposed. "
                  "Keep credentials out of the roadmap and review imported text before approval.")

    def _fill(self, text):
        if not text.strip():
            message(self, "No steps available", "Enter criteria or add unfinished project checklist items first.")
            return
        if self.steps.toPlainText().strip() and not message(
                self, "Replace steps?", "This replaces the steps in this proposal only.", "Replace"):
            return
        self.steps.setPlainText(text)

    def from_criteria(self):
        self._fill(self.criteria.toPlainText())

    def from_checklist(self):
        self._fill("\n".join(s["step"] for s in self.checklist if s["status"] != "completed"))

    def apply(self):
        deps = [self.dependencies.item(i) for i in range(self.dependencies.count())]
        data = dict(title=self.title.text(), kind=self.kind.currentData(), priority=self.priority.currentData(),
                    milestone=self.milestone.text(), thread=self.chat.currentData(), details=self.details.toPlainText(),
                    criteria=self.criteria.toPlainText(), restrictions=self.restrictions.toPlainText(),
                    steps=self.steps.toPlainText(), dependencies=[x.data(USER) for x in deps if x.checkState() == CHECKED])
        self.saved = roadmap.save_item(self.home.ws, self.key, data, self.item)


class Evidence(Dialog):
    def __init__(self, parent, item):
        self.owner, self.item = parent, item
        self.status = "Verified" if item["status"] == "Implemented" else "Implemented"
        verifying = self.status == "Verified"
        super().__init__(parent, "Verify completion" if verifying else "Accept implementation", 565,
                         "Mark verified" if verifying else "Mark implemented")
        fit(self, 640, 570)
        self.body.addWidget(short_label(item["title"]))
        info = text_area("Criteria and restrictions", read=True)
        info.setPlainText(roadmap.scope(item) + "\n\n" + roadmap.step_lines(item["steps"]) +
                          ("\n\nImplementation\n" + item["implementation"] if verifying else ""))
        self.body.addWidget(info, 1)
        self.hint("Check that the acceptance criteria are met, including any required hardware checks."
                  if verifying else "Describe what changed. Verification is a separate decision.")
        self.note = text_area("Tests, device checks and evidence" if verifying else "Implementation notes")
        self.body.addWidget(self.note, 1)

    def apply(self):
        roadmap.transition(self.owner.home.ws, self.owner.key, self.item, self.status, self.note.toPlainText())


class ImportReview(Dialog):
    def __init__(self, parent, rows):
        super().__init__(parent, "Review imported proposals", 600, "Import proposals")
        self.owner, self.rows, self.saved = parent, rows, []
        fit(self, 875, 612)
        self.hint("Check the items to add as proposals. Existing work stays unchanged. "
                  "Approval, completion, chat links and tasks will not be imported.")
        self.body.addLayout(row(label("Items to add", "subhead"), 1,
                                button("All", lambda: self.mark(True), "compact"),
                                button("None", lambda: self.mark(False), "compact")))
        self.items = QListWidget()
        self.items.setAccessibleName("Items to import")
        self.items.setObjectName("packages")
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.preview = text_area("Preview proposed roadmap entries", read=True)
        self.body.addLayout(row((self.items, 2), (self.preview, 3)), 1)
        for i, row_ in enumerate(rows, 1):
            data = roadmap.fields(row_)
            parts = [str(i), data["kind"], data["priority"]]
            if data["milestone"]:
                parts.append(data["milestone"])
            if row_.get("references"):
                parts.append("Requires " + ", ".join(str(n+1) for n in row_["references"]))
            content = " · ".join(parts) + "\n" + roadmap.scope(data)
            if data["steps"]:
                content += "\n\nSteps\n" + roadmap.step_lines(data["steps"])
            entry = QListWidgetItem(f"{i}. " + data["title"], self.items)
            entry.setData(USER, content)
            entry.setToolTip(data["title"])
            entry.setCheckState(CHECKED)
        self.items.currentItemChanged.connect(lambda entry, _: self.preview.setPlainText(entry.data(USER)))
        self.items.itemChanged.connect(self.count)
        self.items.setCurrentRow(0)
        self.count()

    def mark(self, include):
        self.items.blockSignals(True)
        for i in range(self.items.count()):
            self.items.item(i).setCheckState(CHECKED if include else Qt.CheckState.Unchecked)
        self.items.blockSignals(False)
        self.count()

    def count(self, *_):
        self.selected = [i for i in range(self.items.count()) if self.items.item(i).checkState() == CHECKED]
        self.save_btn.setText("Import " + str(len(self.selected)) + " of " + str(len(self.rows)))
        self.save_btn.setEnabled(bool(self.selected))

    def apply(self):
        numbers = {i: n for n, i in enumerate(self.selected)}
        proposals = []
        for i in self.selected:
            refs = self.rows[i].get("references", [])
            missing = next((r for r in refs if r not in numbers), None)
            if missing is not None:
                raise ValueError(f"Item {i+1} requires item {missing+1}. Include its prerequisite before importing.")
            proposals.append(dict(self.rows[i], references=[numbers[r] for r in refs]))
        self.saved = roadmap.import_items(self.owner.home.ws, self.owner.key, proposals)


class Export(Dialog):
    def __init__(self, parent, name, content, notes):
        super().__init__(parent, "Draft release notes" if notes else "Export roadmap", 580, "Save Markdown…")
        self.filename = name
        fit(self, 720, 595)
        self.hint("Check for sensitive details before saving. " + (
                  "Edit the draft below. The original roadmap will stay unchanged." if notes else
                  "The file includes details and evidence. Queue tasks and conversation links are omitted."))
        self.preview = text_area("Markdown content", read=not notes)
        self.preview.setPlainText(content)
        self.body.addWidget(self.preview, 1)

    def apply(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save Markdown", self.filename, "Markdown (*.md *.markdown)")
        if not path:
            return False
        roadmap_files.write(path, self.preview.toPlainText())


def _status(item, jobs):
    if item["status"] != "Queued":
        return item["status"]
    batch = roadmap.members(item, jobs)
    if roadmap.returned(item, batch):
        return "Work returned"
    if check := next((j.get("boardPending") for j in batch if j.get("boardPending")), ""):
        return check + " needed"
    if any(j["state"] in ("Review", "Paused", "Failed") or j.get("waitingSince") for j in batch):
        return "Needs review"
    return "Running" if any(j["state"] == "Running" for j in batch) else "Queued"


class Board(Dialog):
    def __init__(self, home, project, selected=None):
        super().__init__(home, "Project roadmap", 705, None)
        self.home, self.key, self.project = home, project["key"], project
        self.signature = None
        self.records = {}
        self.item = None
        fit(self, 970, 694)
        self.count = label("", "tag")
        self.add = button("+ Item", self.add_item, "compact")
        self.goal = button("+ Goal", lambda: self.editor(goal=True), "primary")
        self.select_approved = button("Select approved…", self.choose_items, "compact",
                                      "Choose approved items in this view to queue or start together")
        self.body.addLayout(row((short_label(project["name"], "brand"), 1), self.count,
                                self.select_approved, self.add, self.goal))
        self.search = line("Search title, criteria, details or milestone")
        self.filter = Combo("Filter roadmap", [("all", "All items"), ("Idea", "Ideas"), ("Bug", "Bugs"),
                            ("Feature", "Features"), ("Goal", "Goals"),
                            ("Proposed", "Proposed"), ("Approved", "Approved"), ("Queued", "Queue work"),
                            ("Implemented", "Implemented"), ("Verified", "Verified")])
        self.milestone = Combo("Filter by milestone")
        self.body.addLayout(row((self.search, 3), (self.filter, 2), (self.milestone, 2)))
        self.list = QListWidget()
        self.list.setAccessibleName("Roadmap in priority order")
        self.list.setObjectName("packages")
        self.list.setMinimumWidth(150)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        card, right = panel(pad=13)
        self.status = label("", "positive")
        self.edit = button("Edit…", self.edit_item, "link")
        self.remove = button("Remove…", self.delete_item, "remove")
        right.addLayout(row((self.status, 1), self.edit, self.remove))
        self.title = label("", "brand", wrap=True)
        right.addWidget(self.title)
        self.progress = QProgressBar()
        self.progress.setAccessibleName("Tasks returned")
        self.progress.setTextVisible(False)
        right.addWidget(self.progress)
        self.summary = label("", "muted", wrap=True)
        right.addWidget(self.summary)
        self.details = text_area("Scope and evidence", read=True)
        right.addWidget(self.details, 1)
        self.open_chat = button("Chat", self.follow, "link", "Open the linked conversation")
        self.review = button("Activity", self.activity, "compact", "Review steps, agent activity and evidence")
        self.implemented = button("Record work…", self.accepted, "link", "Record work completed outside the queue")
        self.primary = button("Review…", self.advance, "primary")
        right.addLayout(row(self.open_chat, self.review, self.implemented, 1, self.primary, gap=5))
        pair = row((self.list, 2), (card, 3), gap=12)
        self.body.addLayout(pair, 1)
        self.importer = button("Import…", self.import_file, "compact")
        self.exporter = button("Export…", self.export_file, "compact")
        self.notes = button("Draft release notes…", lambda: self.export_file(True), "compact")
        from batch_ui import open_defaults, available
        self.defaults_btn = button("Batch defaults…",lambda:open_defaults(home,self.key),"compact")
        self.defaults_btn.setEnabled(available(home,self.key))
        for i, widget in enumerate((self.importer, self.exporter, self.notes,self.defaults_btn)):
            self.actions.insertWidget(i, widget)
        self.list.currentItemChanged.connect(self.select)
        self.item_menu(self.list, self.primary, self.review, self.open_chat, self.implemented,
                       self.edit, self.select_approved, self.defaults_btn,self.remove)
        self.search.textChanged.connect(self.populate)
        self.filter.currentIndexChanged.connect(self.populate)
        self.milestone.currentIndexChanged.connect(self.populate)
        self.refresh(selected)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.finished.connect(self.timer.stop)

    def refresh(self, selected=None):
        state = self.home.state
        if state["settings"]["profile"] != self.project["profile"] or self.home.ws.closing:
            self.reject()
            return
        records = roadmap.board(state["settings"], self.key)
        changes = tuple((k, r["revision"]) for k, r in records.items())
        events = tuple((j["id"], j["state"], j.get("boardPending"), bool(j.get("waitingSince")))
                       for j in state["jobs"] if j.get("queueProject") == self.key and j.get("boardTask"))
        if not selected and self.signature == (changes, events):
            return
        self.signature = changes, events
        self.records = records
        self.jobs = [j for j in state["jobs"] if j.get("queueProject") == self.key and j.get("boardTask")]
        done = sum(r["status"] == "Verified" for r in records.values())
        self.count.setText(f"{done} of {len(records)} verified")
        self.milestone.fill([("", "All milestones")] +
                            sorted({i["milestone"] for i in records.values() if i["milestone"]}),
                            self.milestone.currentData())
        self.notes.setEnabled(bool(records))
        self.exporter.setEnabled(bool(records))
        self.populate(selected=selected)

    def populate(self, *_, selected=None):
        current = selected or (self.item or {}).get("id")
        query = self.search.text().casefold().strip()
        which, milestone = self.filter.currentData(), self.milestone.currentData()
        self.list.blockSignals(True)
        self.list.clear()
        index = 0
        self.candidates = []
        for record in sorted(self.records.values(), key=lambda r: PRIORITIES.index(r["priority"])):
            if which not in ("all", record["kind"], record["status"]) or milestone and record["milestone"] != milestone:
                continue
            if query and not any(query in record[k].casefold() for k in roadmap.TEXT_FIELDS):
                continue
            if record["status"] == "Approved":
                self.candidates.append(record)
            status = _status(record, self.jobs)
            entry = QListWidgetItem(record["title"] + "\n" + "  ·  ".join(
                (record["priority"], record["kind"], status)), self.list)
            entry.setData(USER, record["id"])
            entry.setToolTip(entry.text())
            if record["id"] == current:
                index = self.list.count() - 1
        self.list.setCurrentRow(index)
        self.list.blockSignals(False)
        self.select_approved.setEnabled(bool(self.candidates and self.project["folders"]))
        self.select()

    def select(self, *_):
        current = self.list.currentItem()
        item = self.item = self.records[current.data(USER)] if current else None
        if not item:
            self.title.setText("No matching items" if self.records else "Plan the next change")
            self.status.setText("Roadmap")
            self.summary.setText("Adjust the filters." if self.records else
                                 "Add an idea or a bug, or create a goal with steps and completion criteria.")
            self.details.setVisible(False)
            for w in (self.edit, self.remove, self.progress, self.open_chat, self.primary,
                      self.implemented, self.review):
                w.setVisible(False)
            return
        self.details.show()
        stage = item["status"]
        self.title.setText(item["title"])
        self.status.setText(_status(item, self.jobs))
        self.edit.setVisible(stage in ("Proposed", "Approved", "Implemented"))
        self.edit.setText("Revise…" if stage == "Implemented" else "Edit…")
        self.remove.setVisible(stage != "Queued")
        self.open_chat.setVisible(bool(item["thread"]))
        self.implemented.setVisible(stage == "Approved")
        batch = roadmap.members(item, self.jobs)
        self.review.setVisible(bool(batch))
        self.progress.setVisible(bool(batch))
        self.progress.setRange(0, len(item.get("work", [])) or 1)
        self.progress.setValue(sum(j["state"] == "Done" for j in batch))
        detail = [item["priority"] + " priority", item["kind"], item["milestone"]]
        if batch:
            detail.append(f"{self.progress.value()} of {self.progress.maximum()} tasks returned")
        self.summary.setText("  ·  ".join(t for t in detail if t))
        contents = []
        if item.get("assists"):
            contents.append("Original task on hold\nReview the combined report in Activity. Choose Accept work "
                            "when satisfied, or close the batch in Activity to cancel it. The original task needs "
                            "a manual start afterward. The team cannot mark checklist items complete.")
        for title, text in (("Details", item["details"]), ("Completion criteria", item["criteria"]),
                            ("Restrictions", item["restrictions"]), ("Steps", roadmap.step_lines(item["steps"])),
                            ("Prerequisites", "\n".join(self.records[k]["title"] for k in item["dependencies"])),
                            ("Implementation", item["implementation"]), ("Verification", item["verification"])):
            if text:
                contents.append(title + "\n" + text)
        reason = roadmap.waiting(self.records, item)
        if stage == "Approved" and not self.project["folders"]:
            reason = reason or "Choose a project with a working folder to queue tasks."
        if reason:
            contents.insert(0, reason)
        elif stage == "Proposed":
            contents.append("Approving this proposal saves your decision. Queueing requires a separate action.")
        contents.append("Last updated · " + now_text(item.get("modified")))
        update_output(self.details, "\n\n".join(contents))
        self.details.verticalScrollBar().setValue(0)
        self.primary.setVisible(stage != "Verified")
        self.primary.setEnabled(not (stage == "Approved" and reason))
        if stage == "Queued":
            self.primary.setText("Accept work…" if roadmap.returned(item, batch) else "Manage work…")
            self.review.setVisible(roadmap.returned(item, batch))
        else:
            self.primary.setText({"Proposed":"Approve…", "Approved":"Queue…", "Implemented":"Verify…"}.get(stage, ""))

    def updated(self, selected=None):
        self.home.refresh()
        if selected:
            self.search.clear()
            self.filter.select("all")
            self.milestone.select("")
        self.signature = None
        self.refresh(selected)

    def add_item(self):
        self.editor()

    def choose_items(self):
        box = QueueItems(self, self.candidates)
        if box.exec():
            self.updated()
        box.deleteLater()

    def edit_item(self):
        if self.item["status"] == "Implemented" and not message(
                self, "Revise this implementation?",
                "Saving your changes returns the item to Proposed and clears the implementation note. "
                "Previous task reports stay in Queue.", "Revise"):
            return
        self.editor(self.item)

    def editor(self, item=None, goal=False):
        box = Editor(self, self.project, item, goal)
        if box.exec():
            self.updated(box.saved)
        box.deleteLater()

    def delete_item(self):
        item = self.item
        if item and message(self, "Remove this roadmap item?", item["title"] +
                            "\nIts local notes and evidence will be removed. Existing files, chats and completed "
                            "queue tasks will remain.", "Remove", True):
            try:
                roadmap.remove(self.home.ws, self.key, item)
                self.updated()
            except (ValueError, OSError) as exc:
                message(self, "Cannot remove this item", str(exc))

    def advance(self):
        item = self.item
        if not item:
            return
        if item["status"] == "Proposed":
            if message(self, "Approve this proposal?", item["title"] +
                       "\nThis records approval only. It does not start development.", "Approve"):
                try:
                    roadmap.transition(self.home.ws, self.key, item, "Approved")
                    self.updated(item["id"])
                except (ValueError, OSError) as exc:
                    message(self, "Approval unavailable", str(exc))
        elif item["status"] == "Approved":
            box = QueueReview(self.home, self.project, item)
            if box.exec():
                self.updated(item["id"])
            box.deleteLater()
        elif item["status"] == "Queued" and not roadmap.returned(item, self.jobs):
            self.activity()
        else:
            self.accepted()

    def accepted(self):
        box = Evidence(self, self.item)
        if box.exec():
            self.updated()
        box.deleteLater()

    def follow(self):
        thread = self.item.get("thread")
        if thread and any(t["id"] == thread and not t.get("archived") for t in self.home.state["threads"]):
            self.accept()
            self.home.open_chat(thread=thread)
        else:
            message(self, "Chat unavailable", "Refresh your chats or restore the linked conversation first.")

    def activity(self):
        box = Work(self, self.item)
        box.exec()
        box.deleteLater()
        self.updated()

    def import_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import roadmap", "", "Markdown (*.md *.markdown *.txt)")
        if not path:
            return
        try:
            box = ImportReview(self, roadmap_files.read(path))
            if box.exec():
                self.updated(box.saved[0])
            box.deleteLater()
        except (ValueError, OSError) as exc:
            message(self, "Cannot import roadmap", str(exc))

    def export_file(self, notes=False):
        if notes:
            content = roadmap_files.release_notes(self.project["name"], self.records,
                                                  self.milestone.currentData() or None)
        else:
            content = roadmap_files.markdown(self.project["name"], self.records)
        box = Export(self, "Release notes.md" if notes else "Roadmap.md", content, notes)
        box.exec()
        box.deleteLater()
