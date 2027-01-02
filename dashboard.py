"""Project dashboard and evidence panel. Opening a chat here never dispatches work."""
from PySide6.QtCore import Qt, QTimer, QPoint
from PySide6.QtWidgets import (QFileDialog, QListWidget, QListWidgetItem, QMenu, QProgressBar, QStackedWidget,
                               QWidget, QSizePolicy)

from review_ui import ReviewIndex, open_project
import archive_ui
from project_review import summaries, REVIEW
from inventory import GOALS, TURN, assignment, clean_text, project_rows
from chat_tools_ui import Notebook
from chat_context import note_values
from chat_state import task_order
from locations import HOME
from project_table import Table, completed_queue, file_checks, progress_percent, project_progress
from task_stats import display_status
from queue_selection import StartReview
from project_wizard import ProjectWizard
from roadmap_ui import open_board
from routing import FALLBACKS, PRIORITIES, project_rule
from workspace import project_folder
from settings_ui import CHECKED, Checklist, Rules, confirm_api, tick_item
from ui_parts import (Combo, ReadDialog, StatusLink, button, clipped, col, label, layout, line, message,
                      now_text, panel, row, scroller, separator)


def queue_completion(project):
    total = completed_queue(project)
    if not total:
        return ""
    return "Task complete" if total == 1 else f"All {total} tasks complete"


def browser_text(project):
    lines = [project["name"], project["profile"] + " · " + project["status"]]
    if complete := queue_completion(project):
        lines.append("Queue · " + complete)
    if checks := file_checks(project):
        lines.append(checks)
    if project.get("checklistStatus"):
        lines.append("Project checklist · " + project["checklistStatus"])
        if project.get("checklistDetail"):
            lines.append(project["checklistDetail"])
    lines.extend(["Last activity   " + now_text(project["updated"]), "", "FOLDERS", *project["folders"]])
    for source, items in project["evidence"]:
        lines.extend(["", source.upper()])
        lines.extend(("[x] " if done else "[ ] ") + step for step, done in items)
    if project["jobs"]:
        lines.extend(["", "QUEUE"])
        for job in project["jobs"]:
            lines.append("    ·    ".join(filter(None, (job["title"], *display_status(job)))))
            if job["state"] != "Done":
                lines.append(job["prompt"])
    if project["threads"]:
        lines.extend(["", "LOCAL CHATS"])
        for t in project["threads"]:
            lines.append(thread_summary(t) + "    ·    " + now_text(t["updated"]))
            if t.get("goal"):
                lines.append(GOALS.get(t["goal"]["status"], "Goal") + "  ·  " + t["goal"]["objective"])
    if not project["evidence"] and not project["remaining"]:
        lines.extend(["", "No checklist or goal recorded. Add an item to start tracking work here."])
    return "\n".join(lines)


def thread_status(t):
    return ("Archived" if t.get("archived") else "In progress" if t.get("active") else
            "Limit reached" if t.get("limited") else TURN.get(t.get("turn"), "Local chat"))


def chat_choice(project, thread):
    owner = thread.get("profile", project["profile"])
    if owner == project["profile"]:
        return thread["id"]
    return "other/" + owner + "/" + thread["id"]


def thread_summary(t):
    return t["title"] + "   ·   " + thread_status(t)


class WorkList(QListWidget):
    def sizeHint(self):
        # Reserve the actual minimum in the scroll panel's height calculation.
        # Ignoring it lets wrapped project details push this list over the chats.
        size = super().sizeHint()
        size.setHeight(self.minimumHeight())
        return size


class Dashboard(QWidget):
    def __init__(self, home):
        super().__init__()
        self.home, self.ws = home, home.ws
        self.projects, self.selection = [], None
        self.tracked, self.hidden = [], set()
        self.last = None
        self.reviews = ReviewIndex(self)
        self.current_key = ""
        self.thread_key = None
        self.list_changed = False
        body = layout(self, gap=14)
        left = col(gap=11)
        self.title = label("Projects", "heading")
        self.number = label("", "tag")
        self.new = button("New task", lambda: self.home.compose(None), "compact")
        self.wizard = button("+ New project", lambda: self.home.dialog(ProjectWizard), "primary")
        self.add = button("Add folder", self.add_folder, "compact",
                          "Track a local project folder without queueing a task")
        left.addLayout(row(self.title, self.number, 1, self.add, self.new, self.wizard, gap=6))
        self.search = line("Search projects, paths or chats")
        self.search.textChanged.connect(self.filter)
        self.filter_by = Combo("Show projects", [("all", "All projects"), ("project", "Named projects"),
            ("hidden", "Hidden projects"), ("todo", "Work left"), ("attention", "Needs review"),
            ("paid", "API allowed"), ("running", "In progress")])
        self.sort = Combo("Sort projects", [("activity", "Recent"), ("priority", "Priority"), ("az", "Name")])
        self.filter_by.setMaximumWidth(156)
        self.sort.setMaximumWidth(114)
        for combo in [self.filter_by, self.sort]:
            combo.currentIndexChanged.connect(self.filter)
        left.addLayout(row((self.search, 4), (self.filter_by, 2), (self.sort, 2)))
        self.table = Table()
        self.table.chosen.connect(self.show_detail)
        self.table.click_cell.connect(self.click)
        self.table.doubleClicked.connect(self.double_click)
        self.list_stack = QStackedWidget()
        self.list_stack.addWidget(self.table)
        empty, empty_body = panel()
        empty_body.addStretch(1)
        self.empty_title = label("", "heading", wrap=True)
        self.empty_copy = label("", "muted", wrap=True)
        for w in (self.empty_title, self.empty_copy):
            w.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_body.addWidget(w)
        empty_body.addStretch(1)
        self.list_stack.addWidget(empty)
        left.addWidget(self.list_stack, 1)
        self.hint = label("", "muted")
        self.hint.setMinimumWidth(1)
        self.hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        left.addWidget(self.hint)
        body.addLayout(left, 7)

        self.side_stack = QStackedWidget()
        self.side_stack.setMinimumWidth(315)
        self.side_stack.setMaximumWidth(540)
        body.addWidget(self.side_stack, 4)
        side, detail = panel(pad=14, gap=9)
        self.detail_content=detail
        self.detail_scroll = scroller(side)
        self.side_stack.addWidget(self.detail_scroll)
        placeholder, content = panel()
        content.addWidget(label("GET STARTED", "eyebrow"))
        content.addWidget(label("Your own workspace", "heading", wrap=True))
        content.addWidget(label("Set up a project, chat and queue together, or track an existing folder.",
                                "muted", wrap=True))
        content.addWidget(button("New project", lambda: self.home.dialog(ProjectWizard), "primary"))
        content.addWidget(button("Choose a folder", self.add_folder))
        content.addStretch(1)
        self.side_stack.addWidget(placeholder)

        self.kind = label("PROJECT", "eyebrow")
        self.overview = button("Full details", self.show_overview, "link")
        self.visibility = button("Hide", self.toggle_visibility, "link")
        self.delete_project = button("Delete project…", lambda: self.home.delete_project(self.selection),
                                     "remove", "Delete this project and keep its files and chats")
        detail.addLayout(row(self.kind, 1, self.visibility, self.delete_project))
        self.name = label("", "brand", selectable=True)
        self.memory = button("Memory", lambda: self.home.dialog(Notebook, self.selection), "link",
                             "Saved notes about the build, decisions and remaining work")
        detail.addLayout(row((self.name, 1), self.memory, self.overview))
        self.meta = StatusLink(wrap=True)
        self.queue_summary = label("", "tag", wrap=True)
        self.history = button("Task archive", self.show_history, "link",
                              "Archive completed tasks or restore tasks from an earlier cycle")
        self.history.hide()
        detail.addLayout(row((self.queue_summary, 1), self.history))
        self.queue_tasks = button("Open in queue", self.view_tasks, "link",
                                  "Select tasks in this project to queue, start or open individually")
        self.queue_tasks.hide()
        detail.addLayout(row((self.meta, 1), self.queue_tasks))
        self.checklist_note = label("", "muted", wrap=True, selectable=True)
        detail.addWidget(self.checklist_note)
        self.path = label("", "muted", selectable=True)
        self.folder_rules = button("Folder rules", lambda: self.home.dialog(Rules, self.selection), "link")
        from check_controls import project_tools
        self.preview = button("Browser preview", lambda: project_tools(self.home, self.selection["profile"],
                              self.selection["folders"], True), "compact", "Open the local website and run browser tests")
        self.health = button("Project health", lambda: project_tools(self.home, self.selection["profile"],
                             self.selection["folders"]), "compact", "View checks, checkpoints, budgets and reports")
        detail.addLayout(row((self.path, 1), self.folder_rules))
        detail.addLayout(row((self.preview, 1), (self.health, 1)))
        self.verify = button("Verify completion",lambda:open_project(self.home,self.selection),"compact",
                             "Check progress files, run local tests and review unfinished work")
        self.builds = button("Testing builds",lambda:open_project(self.home,self.selection,True),"compact",
                             "Prepare testing build, install an update or roll back a local copy")
        detail.addLayout(row((self.verify,1),(self.builds,1)))
        self.roadmap = button("Roadmap and goals", lambda: open_board(self.home, self.selection), "compact",
                              "Plan work, review goals and coordinate local agents")
        detail.addWidget(self.roadmap)
        detail.addWidget(separator())
        self.progress = label("", "subhead")
        self.edit = button("Edit checklist", lambda: self.home.dialog(Checklist, self.selection), "link")
        detail.addLayout(row((self.progress, 1), self.edit))
        self.meter = QProgressBar()
        self.meter.setTextVisible(False)
        self.meter.setAccessibleName("Tracked progress")
        detail.addWidget(self.meter)
        self.work = WorkList()
        self.work.setAccessibleName("Remaining work and my checklist")
        self.work.setWordWrap(True)
        self.work.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.work.itemChanged.connect(self.toggle_step)
        self.work.itemDoubleClicked.connect(self.open_step)
        self.work.setMinimumHeight(62)
        detail.addWidget(self.work, 1)
        detail.addWidget(separator())
        self.chat_title = label("Chats", "subhead")
        self.last_text = button("Read last turn", self.read_turn, "link")
        self.direct = button("Open in Chat", self.open_chat, "link")
        self.new_chat = button("+ New chat", self.start_chat, "link", "Start a new conversation in this project")
        detail.addLayout(row(self.chat_title, 1, self.new_chat, self.direct))
        self.chat = Combo("Project chats")
        self.chat.currentIndexChanged.connect(self.select_thread)
        self.delete_chat = button("Delete chat…", lambda: self.home.delete_chat(self.selected_thread()),
                                  "remove", "Permanently delete the selected chat")
        detail.addLayout(row((self.chat, 1), self.delete_chat))
        self.chat_info = StatusLink(wrap=True)
        detail.addLayout(row((self.chat_info, 1), self.last_text))
        self.new_here = button("New task here", self.start_task)
        self.resume = button("Continue in queue", self.continue_chat, "primary")
        detail.addLayout(row((self.new_here, 1), (self.resume, 1)))
        self.switch = button("Switch queue profile", self.activate_profile, "primary")
        detail.addWidget(self.switch)
        self.switch.hide()
        self.side_stack.setCurrentIndex(1)
        import context_menus
        context_menus.bind(self.table, self.project_menu)
        context_menus.bind(self.work, self.work_menu)

    def project_menu(self, menu, index):
        project = self.table.current()
        if not project or not self.selection or self.selection["key"] != project["key"]:
            return
        key = project["key"]
        menu.current = lambda: bool(self.selection and self.selection["key"] == key and self.isVisible())
        menu.entry("Open project status", lambda: self.click(project, 1), key not in self.hidden)
        menu.buttons(self.overview, self.queue_tasks, self.history, self.roadmap)
        from batch_ui import available, open_defaults
        menu.entry("Set batch defaults…",lambda: open_defaults(self.home,key),available(self.home,key))
        menu.addSeparator()
        menu.buttons(self.new_here, self.new_chat, self.switch)
        menu.addSeparator()
        menu.buttons(self.verify, self.builds)
        tools = menu.section("Project tools")
        tools.buttons(self.edit, self.memory, self.folder_rules, self.health, self.preview)
        tools.addSeparator()
        tools.copy("Copy project name", project["name"])
        paths = project["folders"]
        tools.copy("Copy folder path" if len(paths) == 1 else "Copy folder paths", "\n".join(paths))
        menu.addSeparator()
        menu.buttons(self.visibility, self.delete_project)

    def work_menu(self, menu, index):
        import context_menus
        if self.work.currentItem().toolTip():
            menu.entry("View work item…", lambda: self.open_step(self.work.currentItem()))
        menu.link(self.edit)
        context_menus.list_menu(self.work, menu, index, noun="step")

    def refresh(self, state):
        jobs = state["jobs"]
        settings = state["settings"]
        chat = state["chat"]
        current_chat = (chat["profile"], chat["project"], chat["thread"]) if chat["busy"] else None
        key = (self.reviews.revision,current_chat, state["revision"], settings["projects"], settings["checklists"], settings.get("hiddenProjects"), settings.get("addedProjects"), settings["profile"],
               settings["archived"], [(j["id"], j["profile"], j["state"], j["thread"], j.get("modified"),
                                      j.get("plan"), j.get("chatHold"), j.get("waitForRelease"), j.get("queueProject"),
                                      j.get("taskStatus"), j.get("taskDetail"), j.get("taskArchive")) for j in jobs])
        self.scanning = state["scanning"]
        if key != self.last:
            self.last = key
            # Only named projects and folders deliberately tracked in this profile.
            self.hidden = set(settings.get("hiddenProjects", []))
            self.tracked = [p for p in project_rows(state) if assignment(p)]
            for item in self.tracked:
                summaries(item,self.reviews.results)
            if current_chat:
                profile, project, thread = current_chat
                for item in self.tracked:
                    if (project and item["profile"] == profile and assignment(item) == project) or (
                        not project and thread and any((t.get("profile", item["profile"]), t["id"]) == (profile, thread)
                                                       for t in item["threads"])
                    ):
                        item["inProgress"] = True
                        item["directChat"] = True
                        break
            self.projects = [p for p in self.tracked if p["key"] not in self.hidden]
            self.filter()
        self.show_roadmap_progress()
        paths = [f for p in self.projects for f in p["folders"]]
        self.reviews.refresh(paths,tuple((j["id"],j["state"]) for j in jobs))
        warnings = state.get("catalogErrors", {})
        names = sum(r["kind"] == "project" for r in self.projects)
        folders = len(self.projects) - names
        copy = f"{names + folders} projects   ·   " + (
                "Syncing local chats…" if self.scanning else "Click a status for details, or a priority or API rule to change it")
        if warnings:
            copy = "  ".join(k + " · " + v for k, v in warnings.items())
        clipped(self.hint, copy)
        if not self.tracked:
            self.empty_message()

    def show_roadmap_progress(self):
        project = self.selection
        records = self.home.state["settings"].get("roadmaps", {}).get((project or {}).get("key"), {})
        title = "Roadmap and goals"
        if records:
            verified = sum(i.get("status") == "Verified" for i in records.values())
            title += f"  ·  {verified}/{len(records)} verified"
        self.roadmap.setText(title)

    def empty_message(self):
        if self.tracked:
            title, text = "No matches", "Change the search or filter to see more projects."
        elif self.scanning:
            title, text = "Finding your projects…", "Reading the local Codex project list and saved chats."
        else:
            title, text = "No local projects yet", "Add a folder to set its priority, track work or queue a task."
        self.empty_title.setText(title)
        self.empty_copy.setText(text)

    def add_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Track a local project folder", str(HOME))
        if not path:
            return
        try:
            path = project_folder(path)
        except (ValueError, OSError) as exc:
            message(self, "Choose a project folder", str(exc))
            return
        settings = self.home.state["settings"]
        profile = settings["profile"]
        rule = project_rule(settings, profile, path)
        if self.home.change("project", folder=path, profile=profile, track=True, **rule):
            self.search.clear()
            self.filter_by.select("all")
            for i, p in enumerate(self.table.records.rows):
                if p["profile"] == profile and path in p["folders"]:
                    self.table.selectRow(i)
                    self.table.scrollTo(self.table.records.index(i, 0))
                    break
            self.home.note("Tracking folder   ·   " + path)

    def filter(self, *_):
        query = self.search.text().strip().casefold()
        which = self.filter_by.currentData()
        result = []
        for p in self.tracked:
            if (p["key"] in self.hidden) != (which == "hidden"):
                continue
            if which == "project" and p["kind"] != which:
                continue
            if which == "paid" and not any(r["fallback"] != "never" for r in p["rules"].values()):
                continue
            if which == "running" and not p["inProgress"]:
                continue
            if which == "todo" and not p["remaining"]:
                continue
            if (which == "attention" and p.get("checklistStatus") not in REVIEW and
                    p["status"] not in ("Review", "Failed", "Interrupted", "Limit reached", "Budget reached",
                                        "Paused", *REVIEW)):
                continue
            if query and not any(query in s.casefold() for s in [p["name"], p["profile"], *p["folders"],
                                         *(t["title"] for t in p["threads"]), *p["remaining"]]):
                continue
            result.append(p)
        if self.sort.currentData() == "priority":
            result.sort(key=lambda p: PRIORITIES.index(p["priority"]) if p["priority"] in PRIORITIES else 3)
        elif self.sort.currentData() == "az":
            result.sort(key=lambda p: p["name"].casefold())
        self.number.setText(str(len(result)) if which == "hidden" or len(result) == len(self.projects) else
                            str(len(result)) + " of " + str(len(self.projects)))
        self.table.update_rows(result)
        self.list_stack.setCurrentIndex(0 if result else 1)
        if not result:
            self.empty_message()

    def click(self, project, column):
        if column == 1:
            from status_ui import open_project_status
            open_project_status(self.home, project["key"])
            return
        if column < 2 or not project["folders"]:
            return
        prop = "priority" if column == 2 else "fallback"
        values = {p: p for p in PRIORITIES} if column == 2 else FALLBACKS
        menu = QMenu(self)
        menu.setMinimumWidth(175 if column == 2 else 220)
        for key, text in values.items():
            action = menu.addAction(text)
            action.setCheckable(True)
            action.setChecked(project[prop] == key)
            action.setData(key)
        menu.addSeparator()
        folder = menu.addAction("Edit by folder…")
        idx = self.table.records.index(self.table.currentIndex().row(), column)
        rect = self.table.visualRect(idx)
        action = menu.exec(self.table.viewport().mapToGlobal(rect.bottomLeft() + QPoint(5, -10)))
        if action == folder:
            self.home.dialog(Rules, project)
        elif action and action.data() != project[prop]:
            self.change_policy(project, prop, action.data())
        menu.deleteLater()

    def change_policy(self, project, prop, value):
        paths = project["folders"]
        if prop == "fallback" and not confirm_api(self, paths, value, project["shared"]):
            return False
        success = self.home.change("group", key=project["key"], profile=project["profile"],
                                   folders=paths, **{prop: value})
        if success:
            self.home.note("Saved for " + project["name"] + "  ·  " + str(len(paths)) +
                           (" folder" if len(paths) == 1 else " folders"))
        return success

    def double_click(self, index):
        if index.isValid() and index.column() == 0 and self.selection:
            self.show_overview()

    def toggle_visibility(self):
        p = self.selection
        if not p:
            return
        hide = p["key"] not in self.hidden
        if hide and not message(self, "Hide " + p["name"] + "?",
                "Files, chats and queued work stay in place. Running tasks continue. "
                "Choose Hidden projects in the filter to restore it.", "Hide"):
            return
        self.home.change("visibility", key=p["key"], profile=p["profile"], hide=hide)

    def show_overview(self):
        self.home.dialog(ReadDialog, "Project details", browser_text(self.selection))

    def open_project(self, key):
        self.search.clear()
        self.filter_by.select("all")
        self.filter()
        for i, row in enumerate(self.table.records.rows):
            if row["key"] == key:
                self.table.selectRow(i)
                self.table.scrollTo(self.table.records.index(i, 0))
                self.show_detail(row)
                break

    def show_history(self):
        if self.selection:
            archive_ui.open_history(self.home, self.selection["key"])

    def view_tasks(self):
        ids = {j["id"] for j in (self.selection or {}).get("jobs", [])}
        jobs = [j for j in self.home.queue.jobs if j["id"] in ids]
        if len(jobs) == 1:
            self.home.go(1)
            self.home.queue.select_job(jobs[0]["id"])
        elif jobs:
            self.home.dialog(StartReview, jobs, self.selection["name"], False)

    def show_detail(self, p):
        last_id = self.chat.currentData() if self.selection and p and self.selection["key"] == p["key"] else None
        self.selection = p
        self.show_roadmap_progress()
        self.side_stack.setCurrentIndex(0 if p else 1)
        if not p:
            return
        self.visibility.setText("Restore" if p["key"] in self.hidden else "Hide")
        self.kind.setText("PROJECT" if p["kind"] == "project" else "ADDED PROJECT")
        clipped(self.name, p["name"])
        scope = p["key"].removeprefix(p["profile"] + "/")
        notes = note_values(self.home.state["settings"], p["profile"], scope)[1]
        self.memory.setText("Memory •" if notes else "Memory")
        status = "Chat in progress" if p.get("directChat") else p["status"]
        checklist = p.get("checklistStatus")
        checks = file_checks(p)
        if checks and checklist == status:
            status = "Checks · " + status
        elif checklist and checklist != status:
            status = "Checklist · " + checklist + "   ·   " + status
        self.meta.setText(status + "   ·   " + now_text(p["updated"]))
        self.meta.set_action((lambda: self.click(p, 1)) if p["key"] not in self.hidden else None)
        self.meta.setToolTip("Open project status" if self.meta.action else "")
        complete = queue_completion(p)
        candidates, archived = archive_ui.members(p, self.home.state["settings"]["profile"])
        self.history.setVisible(bool(candidates or archived) and p["key"] not in self.hidden)
        self.history.setText(f"Task archive ({len(archived)})" if archived else "Archive tasks…")
        if archived and not complete:
            complete = f'{len(p["jobs"])} current  ·  {len(archived)} archived'
        self.queue_summary.setText(complete)
        self.queue_summary.setVisible(bool(complete))
        reason = p.get("checklistDetail")
        self.checklist_note.setVisible(bool(checks or reason))
        self.checklist_note.setText("\n".join(filter(None, (checks, "Review " + reason if reason else ""))))
        self.queue_tasks.setVisible(bool(p["jobs"]))
        self.queue_tasks.setText("Open in queue" if len(p["jobs"]) == 1 else f'Select queue tasks ({len(p["jobs"])})…')
        paths = p["folders"]
        if paths:
            caption = str(len(paths)) + " folders" if len(paths) > 1 else paths[0]
            clipped(self.path, caption, "\n".join(paths))
        else:
            clipped(self.path, "No local folder")
        self.folder_rules.setEnabled(bool(paths))
        self.preview.setEnabled(bool(paths))
        self.health.setEnabled(bool(paths))
        self.verify.setEnabled(bool(paths))
        self.builds.setEnabled(bool(paths))
        progress = project_progress(p)
        self.meter.setVisible(bool(progress))
        if progress:
            done, total, source = progress
            caption = (f"{progress_percent(done,total)}  ·  {done}/{total}   {source}" if total
                       else "0%  ·  Ready for new tasks")
            files = ", ".join(r.name for r in p.get("diskReviews",{}).values())
            clipped(self.progress, caption, caption + ("  ·  " + files if source.startswith("Project file") else ""))
            self.meter.setAccessibleDescription(f"{source} · {done} of {total} complete")
            self.meter.setRange(0, max(1, total))
            self.meter.setValue(done)
        else:
            clipped(self.progress, "Remaining work")
        self.edit.setText("Edit checklist" if p["manual"] else "+ Checklist")
        self.work.blockSignals(True)
        pos = self.work.verticalScrollBar().value() if self.current_key == p["key"] else 0
        self.current_key = p["key"]
        self.work.clear()
        manual = set()
        running = next((j for j in p["jobs"] if j["state"] == "Running"), {})
        current = None
        if running.get("continuous") == p["key"] and running.get("approved") == p["manual"]:
            current = next((n for n, step in enumerate(p["manual"]) if step["status"] != "completed"), None)
        plan = {step["step"] for step in running.get("plan") or [] if step["status"] == "inProgress"}
        if running:
            plan.add(running["title"])

        def mark(entry):
            entry.setText("●  In progress  ·  " + entry.text())
            font = entry.font()
            font.setBold(True)
            entry.setFont(font)

        for i, item in enumerate(p["manual"]):
            manual.add(item["step"])
            entry = tick_item(self.work, clean_text(item["step"], 160), item["status"] == "completed")
            entry.setData(Qt.ItemDataRole.UserRole, i)
            entry.setToolTip(item["step"])
            if current == i:
                mark(entry)
        for step in p["remaining"]:
            if step not in manual and step != reason:
                active = step in plan
                entry = QListWidgetItem(("" if active else "•  ") + clean_text(step, 175), self.work)
                entry.setToolTip(step)
                if active:
                    mark(entry)
        if not self.work.count():
            msg = ("Review the project hold above." if reason else
                   "No open tracked items." if p["evidence"] else
                   "No checklist or goal recorded. Add a checklist to track this project.")
            QListWidgetItem(msg, self.work)
        self.work.blockSignals(False)
        self.work.verticalScrollBar().setValue(pos)
        threads = p["threads"]
        self.chat_title.setText("Local chats   " + str(len(threads)))
        self.chat.fill([(chat_choice(p, t), t["title"], t.get("profile", p["profile"]) + "   ·   " +
                         thread_status(t) + "   ·   " + now_text(t["updated"]))
                        for t in threads] or [("", "No chats in this project")],
                       last_id)
        self.chat.setEnabled(bool(threads))
        self.select_thread()

    def toggle_step(self, item):
        i = item.data(Qt.ItemDataRole.UserRole)
        if i is None or not self.selection:
            return
        p = self.selection
        items = [dict(s) for s in p["manual"]]
        items[i]["status"] = "completed" if item.checkState() == CHECKED else "pending"
        # Let the native itemChanged event finish before repopulating its list.
        QTimer.singleShot(0, self, lambda: self.home.change("checklist", key=p["key"], profile=p["profile"],
                                                           items=items))

    def open_step(self, item):
        if item.toolTip():
            self.home.dialog(ReadDialog, "Work item", item.toolTip())

    def selected_thread(self):
        return next((t for t in self.selection["threads"]
                     if chat_choice(self.selection, t) == self.chat.currentData()), None)

    def select_thread(self, *_):
        if not self.selection:
            return
        t = self.selected_thread()
        p = self.selection
        active_profile = p["profile"] == self.home.state["settings"]["profile"]
        self.memory.setVisible(active_profile)
        self.roadmap.setVisible(active_profile and p["key"] not in self.hidden)
        self.delete_project.setVisible(active_profile)
        owner = (t or {}).get("profile", p["profile"])
        active_chat = owner == self.home.state["settings"]["profile"]
        self.delete_chat.setVisible(active_chat and bool(t))
        self.last_text.setEnabled(bool(t and not t.get("archived") and
                                       (t.get("request") or t.get("reply") or t.get("goal"))))
        self.direct.setVisible(bool(t))
        self.direct.setEnabled(bool(t and t.get("cwd") and not t.get("archived")))
        self.new_chat.setVisible(p["key"] not in self.hidden)
        self.last_text.setVisible(bool(t))
        self.new_here.setVisible(active_profile)
        self.new_here.setEnabled(bool(p["folders"]))
        self.resume.setVisible(active_chat)
        self.switch.setVisible(not active_chat)
        self.switch.setText("Use " + owner + " for the queue")
        self.resume.setEnabled(False)
        note = "Choose New chat. The conversation appears here after the first message."
        self.job_id = None
        if t:
            queued = max((job for job in self.home.state["jobs"] if job["profile"] == owner and
                          job["thread"] == t["id"] and job["state"] not in ("Done", "Failed")),
                         key=task_order, default=None)
            if t.get("archived"):
                note = "Archived · restore in Codex to continue."
            elif queued:
                self.job_id = queued["id"]
                self.resume.setEnabled(True)
                note = queued.get("chatHold") or ("In queue · Automatic" if queued["auto"] else "In queue · Manual start")
                status, detail = display_status(queued)
                if queued["state"] == "Running":
                    note = "In progress · " + owner
                elif status in REVIEW:
                    note = " · ".join(filter(None, (status, detail)))
                elif queued["state"] == "Staged":
                    note = "Queued for manual start"
                elif queued.get("limitReason"):
                    note = queued["limitReason"] + " · Review in Queue"
                elif queued.get("waitForRelease") and not queued.get("chatHold"):
                    note = "Still open in Codex. Open the queue for retry instructions."
            elif t["active"]:
                self.resume.setEnabled(bool(t.get("lastTurn") and t.get("cwd")))
                note = "Active in Codex. Queue for manual start after this turn."
            elif not t["cwd"]:
                note = "This chat has no local working folder."
            else:
                self.resume.setEnabled(True)
                note = "Updated " + now_text(t["updated"])
                if t.get("limited"):
                    note = "Usage limit reached. Queue a continuation when ready."
        self.resume.setText("Open in queue" if self.job_id else
                            "Queue for later" if t and t["active"] and not t.get("archived") else "Continue in queue")
        self.chat_info.setText(note)
        from status_ui import open_status
        self.chat_info.set_action((lambda: open_status(self.home, self.job_id)) if self.job_id else None)
        self.chat_info.setToolTip("Open task status" if self.job_id else "")

    def activate_profile(self):
        profile = (self.selected_thread() or {}).get("profile", self.selection["profile"])
        if message(self, "Switch queue profile?", "Only tasks in " + profile +
                   " will run. Session keys and desktop permissions will be cleared. "
                   "The new profile can load its own remembered keys.", "Switch profile"):
            try:
                self.home.switch_profile(profile)
            except ValueError as exc:
                message(self, "Cannot switch profile", str(exc))

    def read_turn(self):
        t = self.selected_thread()
        if not t:
            return
        data = [t["title"], now_text(t["updated"])]
        if t.get("goal"):
            data.extend(["", "GOAL", t["goal"]["objective"]])
        data.extend(["", "LAST REQUEST", t.get("request") or "No saved request.",
                     "", "LAST REPLY", t.get("reply") or "No saved reply."])
        self.home.dialog(ReadDialog, "Latest turn summary", "\n".join(data))

    def open_chat(self):
        thread = self.selected_thread()
        if thread and self.home.use_profile(thread.get("profile", self.selection["profile"]), "Open this conversation"):
            self.home.open_chat(thread=thread["id"])

    def start_chat(self):
        project = self.selection
        if self.ws.chat.busy:
            self.home.note("Finish or stop the current reply first.")
            return
        if (project and project["key"] not in self.hidden
                and self.home.use_profile(project["profile"], "Start a chat in " + project["name"])):
            self.home.open_chat(folder=self.home.chat.project_folder(project), project=assignment(project))

    def start_task(self):
        self.home.compose(self.selection)

    def continue_chat(self):
        if self.job_id:
            self.home.go(1)
            self.home.queue.select_job(self.job_id)
        elif self.resume.isEnabled():
            self.home.compose(self.selection, self.selected_thread())
