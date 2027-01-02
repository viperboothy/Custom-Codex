"""Queue, task composer and live activity."""
from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QBoxLayout, QButtonGroup, QCheckBox, QDialog, QFileDialog, QWidget

from inventory import clean_text, indexed_rows, folder_project, project_roots, queue_owners
from locations import HOME
from model_ui import ModelPicker, TaskModel
from models import SPEED_NAMES
from queue_blocks import QueueTable, project_groups
from queue_selection import StartReview
from task_panel import LimitChoice, TaskLimits
import task_limits
import task_stats
import queue_policy
from queue_settings import Schedule
from routing import FOLDER_OPTIONS, PAID_RULES, PRIORITIES, checklist_billing, project_rule, sort_group
from settings_ui import Rules, confirm_api, confirm_task_api
from ui_parts import (Dialog, Combo, StatusLink, button, clipped, col, label, layout, line, view_label,
                      message, now_text, row, scroller, separator, text_area, update_output)
from workspace import project_folder

CONTINUE = ("Continue the unfinished work in this thread. First review what is already complete "
            "and check the current project files. Avoid repeating completed actions. "
            "If the goal is already met, report that and stop.")


def event_text(event):
    heading = "  ·  ".join(x for x in [now_text(event["time"]), event["kind"], event["title"]] if x)
    return heading + "\n" + event["text"]


FOLLOW = "@follow"
TRACK = "@track"


def project_choices(projects, profile, owner, current=FOLLOW, inferred=None):
    """Keep project IDs distinct when roots, display names or profiles overlap."""
    choices = [(FOLLOW, "Automatic" + (" · " + inferred if inferred else " · Chat or folder"),
                "Follow the original chat or working folder"),
               ("", "No project", "Keep this task in Queue only")]
    ordered = sorted(projects, key=lambda p: (p["profile"] != profile, p["name"].casefold(), p["key"]))
    for project in ordered:
        other = project["profile"] != profile
        if other and not owner:
            continue
        path = next(iter(project["roots"]), "No project folder")
        name = project["name"] + "  ·  " + project["profile"]
        detail = ("Dashboard link only  ·  " if other else "") + path
        choices.append((project["key"], name, detail))
    if current != TRACK and not any(x[0] == current for x in choices):
        choices.append((current, "Project unavailable", "Refresh or choose a different project"))
    return choices


class MoveTask(Dialog):
    def __init__(self, home, job):
        import task_control
        super().__init__(home, "Move task to another profile", 556, "Move task")
        self.home, self.job = home, job
        self.expected = task_control.revision(job)
        self.body.addWidget(label(job["title"], "subhead", wrap=True))
        self.hint("From " + view_label(job["profile"]) + "   ·   Keep the working folder\n" + job["folder"])
        choices = [(p, view_label(p), p) for p in home.ws.catalog
                   if p != job["profile"] and p not in home.ws.catalog_errors and home.ws.owner]
        self.profile = self.field("Move to", Combo("Destination profile", choices))
        self.project = self.field("Project", Combo("Destination project"))
        self.profile.currentIndexChanged.connect(self.populate)
        self.populate()
        self.hint("The original conversation stays in its profile. Find it under More → Previous chats. "
                  "Files and task history stay in place.")
        self.hint("Completed work stays finished." if job["state"] == "Done" else
                  "The task arrives paused. Review the request before starting a new chat there. "
                  "Included usage only, default model, desktop access off and fresh command approvals.")
        why = task_control.transfer_hold(home.ws.jobs, job)
        if not choices or not why and job["profile"] not in home.ws.catalog:
            why = "Connect both local profiles to the same account, then refresh."
        if why:
            self.error.setText(why)
            self.error.show()
            self.save_btn.setEnabled(False)
        self.cancel_btn.setDefault(True)
        self.cancel_btn.setFocus()

    def populate(self, *_):
        projects = [r for r in self.home.dashboard.projects if r["profile"] == self.profile.currentData()]
        candidates = project_roots(projects)
        match = folder_project(self.job["folder"], candidates)
        current = next((r for r in projects if r["key"] == self.job.get("queueProject")), match)
        values = [("", "No project · Queue only")]
        values.extend((p["key"], p["name"], next(iter(p["roots"]), "No folder")) for p in projects)
        self.project.fill(values, current["key"] if current else "")

    def apply(self):
        j = self.job
        self.home.ws.change(dict(op="move_profile", id=j["id"], profile=j["profile"], folder=j["folder"],
                                 expected=self.expected, thread=j["thread"], previous=j.get("queueProject"),
                                 target=self.profile.currentData(), queueProject=self.project.currentData()))
        self.home.note("Moved to " + view_label(self.profile.currentData()) +
                       (" · Completed" if j["state"] == "Done" else " · Paused"))


class AssignProject(Dialog):
    def __init__(self, home, job):
        super().__init__(home, "Assign project", 555, "Save assignment")
        self.home, self.job = home, job
        self.body.addWidget(label(job["title"], "subhead", wrap=True))
        self.hint("Working folder  ·  " + job["profile"] + "\n" + job["folder"])
        rows = home.dashboard.projects
        self.targets = {p["key"]: p for p in rows}
        current = job.get("queueProject", FOLLOW)
        inferred = self.targets.get(job.get("linkedProject"), {}).get("name") if current == FOLLOW else ""
        choices = project_choices(rows, job["profile"], home.ws.owner, current, inferred)
        if (job["folder"] != home.ws.scratch() and not any(
                p["profile"] == job["profile"] and job["folder"] in p["roots"] for p in home.dashboard.tracked)):
            choices.append((TRACK, "Add this working folder as a project", job["folder"]))
        self.project = self.field("Dashboard project", Combo("Assign task to project", choices, current))
        self.detail = self.hint("")
        self.hint("Choosing a project also assigns this task’s chat. The chat keeps its history, folder, "
                  "profile and permissions. Running work continues.")
        if job.get("continuous"):
            self.hint("The existing continuous checklist stays with its original project.")
        self.project.currentIndexChanged.connect(self.describe)
        self.describe()

    def describe(self, *_):
        key = self.project.currentData()
        target = self.targets.get(key)
        if target:
            text = target["profile"] + "  ·  " + next(iter(target["roots"]), "No project folder")
            if target["profile"] != self.job["profile"]:
                text += "\nLinked locally across profiles. The task still runs in " + self.job["profile"] + "."
        elif key == TRACK:
            text = "This creates a local project for the existing folder in " + self.job["profile"] + "."
        elif key == FOLLOW:
            text = "Follow the chat’s assignment or the closest tracked working folder."
        elif key == "":
            text = "Show this task in Queue only."
        else:
            text = "This project is missing or hidden. Choose another project or restore it first."
        self.detail.setText(text)

    def apply(self):
        job = self.job
        choice = self.project.currentData()
        key = (None if choice == FOLLOW else job["profile"] + "/folder/" + job["folder"]
               if choice == TRACK else choice)
        undo = self.home.chat.undo
        before = undo.assignment(job["profile"], job["thread"], job["id"])
        self.home.ws.change(dict(op="queue_project", id=job["id"], profile=job["profile"],
                                 folder=job["folder"], expected=job.get("queueProject"),
                                 queueProject=key, track=choice == TRACK))
        if key != job.get("queueProject"):
            self.home.queue.reveal_after_move = job["id"]
        self.home.note(("Task and chat assigned." if job.get("thread") else
                        "Task assigned. Its new chat will join this project.") if key else
                       "Queue link updated. Chat assignment kept.")
        if self.home.ws.settings["profile"] == job["profile"]:
            undo.moved_chat(job["profile"], job["thread"], before, job["id"])


class TaskOptions(Dialog):
    def __init__(self, parent):
        super().__init__(parent, "Queue options", 510, action=None)
        self.body.addWidget(label("Run and auto-resume", "subhead"))
        self.hint("Starts an eligible task when the queue is on. If allowance runs low, your reserve and "
                  "the folder’s paid fallback rule apply. Leave this off to start the task manually.")
        self.body.addWidget(label("Continuous development", "subhead"))
        self.hint("Review a saved checklist. Each turn handles one item. Missing confirmation pauses the task. "
                  "The folder rule determines when paid turns can start. Choose your reserve to switch at "
                  "that percentage, or 0% to wait for confirmed exhaustion. Fallback ends above your reserve.")
        self.body.addWidget(label("Paid API only", "subhead"))
        self.hint("Choose this for the whole folder, or tick it for one task in a paid-enabled folder. "
                  "Every turn uses your project key, even with Codex available. If the API is unavailable, "
                  "the task waits. Cost reports may lag.")
        self.body.addWidget(label("Browser check and checkpoint", "subhead"))
        self.hint("Verify the site at three sizes after each turn. A failed check pauses the task. "
                  "Checkpoints save local source copies. Project health shows both histories.")
        self.body.addWidget(label("Desktop tools", "subhead"))
        self.hint("For tasks that need another app’s controls, use Desktop → Configure and select the app. "
                  "You approve each click, text entry and screenshot. Shared content can go to Codex. "
                  "Leave this off for ordinary file edits and command-line tests.")


class ReviewChecklist(Dialog):
    def __init__(self, parent, folder, steps, fallback, payment, model):
        super().__init__(parent, "Continuous development", 530, "Queue checklist")
        self.hint(folder)
        if parent.checks.verify.isChecked():
            self.hint("Required browser check · " + parent.checks.choice + ". Keep local screenshots and run saved tests.")
        if parent.checks.backup.isChecked():
            self.hint("Save supported local source files before each turn.")
        self.hint(f"Open items · {len(steps)}. Run one per turn in this chat. "
                  "Each tick relies on the completion report. Missing confirmation pauses for review.")
        if "api_only" in (payment, fallback):
            scope = "This task" if payment == "api_only" else "Folder rule"
            self.billing = self.hint(scope + " · Paid API only. Every item can charge your project key, even "
                                     "when Codex is available. If paid access is unavailable the task waits.")
        elif fallback in PAID_RULES:
            self.billing = self.hint(checklist_billing(fallback, parent.home.state["settings"]["reserve"]))
        else:
            self.billing = self.hint("Codex only. This checklist waits at your reserve. Allowing paid use for "
                                     "this folder later will also apply to this task.")
        if fallback in PAID_RULES:
            self.hint("API model · " + model + ". Paid turns run without another prompt and cost reports can lag.")
            self.save_btn.setText("Approve and queue")
            self.cancel_btn.setDefault(True)
        preview = text_area("", read=True)
        preview.setPlainText("\n".join(f"{i}. {step}" for i, step in enumerate(steps, 1)))
        preview.setMinimumHeight(160)
        self.body.addWidget(preview)

    def apply(self):
        pass


class Composer(QWidget):
    def __init__(self, home):
        super().__init__()
        self.home = home
        self.setObjectName("card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.mapping = {}
        self.folder_path = ""
        self.last = self.key = None
        self.active_profile = ""
        self.rule_cache = None
        box = col(self, gap=7, pad=14)
        self.heading = label("New task", "brand")
        self.badge = label("", "tag")
        self.head_row = row(self.heading, 1, self.badge)
        box.addLayout(self.head_row)
        self.thread = Combo("Codex chat")
        self.thread.currentIndexChanged.connect(self.change_thread)
        self.destination = col(gap=7)
        self.destination.addWidget(self.thread)
        self.title = line("Task name (optional)")
        self.destination.addWidget(self.title)
        box.addLayout(self.destination)
        self.project_rows = {}
        self.thread_projects = {}
        self.project = Combo("Queue project")
        self.project.currentIndexChanged.connect(self.choose_project)
        self.project_row = row(label("Project", "subhead"), (self.project, 1))
        box.addLayout(self.project_row)
        from batch_ui import agent_choices
        self.workers = Combo("Agents for this task",agent_choices(),1)
        self.workers.setMinimumWidth(110)
        self.workers.setMaximumWidth(140)
        self.preferred_workers = 1
        self.workers.currentIndexChanged.connect(self.choose_workers)
        self.batch_info = None
        self.project_row.addWidget(self.workers)
        self.compact = False
        self.folder = Combo("Working folder")
        self.folder.currentIndexChanged.connect(self.choose_folder)
        self.browse = button("Browse…", self.pick)
        box.addLayout(row((self.folder, 1), self.browse))
        self.prompt = text_area("Tell Codex what to do in this folder…")
        self.prompt.setObjectName("queuePrompt")
        self.prompt.installEventFilter(self)
        box.addWidget(self.prompt, 1)
        self.fill_prompt = button("Use continuation prompt", self.continue_text, "link")
        self.hint = label("Ctrl + Enter to queue", "small")
        self.prompt_row = row(self.fill_prompt, 1, self.hint)
        box.addLayout(self.prompt_row)
        self.picker = ModelPicker()
        box.addWidget(self.picker)
        self.priority = Combo("Project priority", PRIORITIES)
        self.fallback = Combo("Folder allowance", FOLDER_OPTIONS)
        box.addLayout(row((label("Priority", "subhead"), 2), (label("Folder allowance", "subhead"), 3)))
        box.addLayout(row((self.priority, 2), (self.fallback, 3)))
        self.auto = QCheckBox("Run and auto-resume")
        self.auto.setChecked(True)
        self.pc = QCheckBox("Desktop tools")
        self.pc.setToolTip("Use Desktop → Configure first. Approve each click, text entry and screenshot.\n"
                           "File edits and command-line tests normally work with this off.")
        box.addLayout(row(self.auto, 1, self.pc))
        self.continuous = QCheckBox("Continuous development")
        self.continuous.setToolTip("Run your approved checklist one item per turn in the same chat.\n"
                                   "Follows Folder allowance. Stops after the last item.")
        self.continuous.toggled.connect(self.update_note)
        self.options_help = button("How it works", lambda: self.home.dialog(TaskOptions), "link",
                                   "Explain auto-resume, continuous development and desktop tools")
        self.defaults_btn = button("Batch defaults…", self.edit_defaults, "link")
        box.addLayout(row(self.continuous, 1, self.defaults_btn, self.options_help))
        from check_controls import CheckOptions
        self.checks = CheckOptions(lambda: self.folder_path)
        box.addWidget(self.checks)
        self.api_only = QCheckBox("Use API from the start for this task only")
        self.api_only.setToolTip("Requires a paid folder rule. Use API for every turn of just this task,\n"
                                 "including every checklist item, even if Codex is available.")
        box.addWidget(self.api_only)
        self.project_key = None
        self.note = label("", "muted")
        box.addWidget(self.note)
        self.send = button("Queue task", self.submit, "primary")
        self.limits = LimitChoice(self)
        self.limits.button.clicked.connect(self.update_note)
        self.checks.verify.toggled.connect(self.update_note)
        self.cancel = button("Close", lambda: self.window().reject(), "quiet", "Keep this draft until you switch profile or quit")
        box.addLayout(row(self.limits.button, 1, self.cancel, self.send))
        self.pc.toggled.connect(self.update_note)
        self.auto.toggled.connect(self.update_note)
        self.api_only.toggled.connect(self.update_note)
        self.fallback.currentIndexChanged.connect(self.update_note)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        short = event.size().height() < 588
        compact = event.size().height() < 530
        if self.compact != compact:
            self.compact = compact
            if compact:
                self.prompt_row.removeWidget(self.fill_prompt)
                self.destination.removeWidget(self.title)
                self.destination.removeWidget(self.thread)
                self.head_row.setStretch(1, 0)
                self.head_row.insertWidget(1, self.title, 1)
                self.head_row.insertWidget(2, self.fill_prompt)
                self.project_row.addWidget(self.thread, 1)
            else:
                self.head_row.removeWidget(self.fill_prompt)
                self.head_row.removeWidget(self.title)
                self.head_row.setStretch(1, 1)
                self.project_row.removeWidget(self.thread)
                self.destination.addWidget(self.thread)
                self.destination.addWidget(self.title)
                self.prompt_row.insertWidget(0, self.fill_prompt)
            self.hint.setVisible(not compact)
            self.chat_heading()
        self.destination.setDirection(QBoxLayout.Direction.LeftToRight if short else QBoxLayout.Direction.TopToBottom)
        pad = 9 if compact else 14
        self.layout().setContentsMargins(pad,pad,pad,pad)
        self.layout().setSpacing(3 if compact else 6 if short else 7)

    def chat_heading(self):
        linked = bool(self.thread.currentData())
        self.heading.setText(("Task" if self.compact else "Continue chat") if linked else "New task")
        self.fill_prompt.setText("Use prompt" if self.compact else "Use continuation prompt")
        self.fill_prompt.setToolTip("Fill the task instructions with the continuation prompt")
        self.fill_prompt.setVisible(linked or not self.compact)

    def eventFilter(self, target, event):
        if target is self.prompt and event.type() == QEvent.Type.KeyPress:
            if (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and
                    event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier)):
                self.submit()
                return True
        return super().eventFilter(target, event)

    def choose_workers(self):
        self.preferred_workers = self.workers.currentData()
        self.update_note()

    def update_note(self):
        settings = self.home.state["settings"]
        self.continuous.setEnabled(self.auto.isChecked())
        if not self.auto.isChecked():
            self.continuous.setChecked(False)
        fallback = self.fallback.currentData()
        # This override is useful only when the folder would normally switch
        # later. Keep a rejected request visible so it can be corrected.
        if fallback == "api_only":
            self.api_only.setChecked(False)
        self.api_only.setVisible(fallback in ("empty", "reserve") or self.api_only.isChecked())
        only = self.api_only.isChecked() or fallback == "api_only"
        self.picker.setEnabled(not only)
        can_split = bool(self.defaults_btn.isEnabled() and not (only or self.pc.isChecked()
                         or self.continuous.isChecked() or self.thread.currentData()
                         or self.checks.verify.isChecked() or self.limits.values.get("limitPercent")))
        # An incompatible draft is single-agent. Restore the draft's choice if it becomes eligible again.
        blocked = self.workers.blockSignals(True)
        self.workers.select(self.preferred_workers if can_split else 1)
        self.workers.blockSignals(blocked)
        self.workers.setEnabled(can_split)
        self.workers.setToolTip("Choose workers for team review." if can_split else
                                "Teams need a new Codex task without a checklist, desktop tools, "
                                "automatic checks or a percentage limit in a project in this profile.")
        if self.api_only.isChecked() and fallback not in PAID_RULES:
            copy = "Choose a paid folder rule to use this option."
        elif only:
            scope = "Folder" if fallback == "api_only" else "Task"
            copy = scope + "   ·   Paid API only   ·   " + settings["apiModel"]
        elif not self.auto.isEnabled():
            copy = "Manual start only. Wait for the original chat to finish."
        elif self.pc.isChecked() and not any(self.home.state["access"].values()):
            copy = "Waiting for desktop access. Configure it before this task can run."
        elif self.continuous.isChecked():
            if fallback == "reserve" and settings["reserve"]:
                copy = f'Checklist · Paid API at {settings["reserve"]}% reserve or below'
            elif fallback in PAID_RULES:
                copy = "Checklist · Paid API at confirmed 0%"
            else:
                copy = "Project checklist · Codex only · pauses if blocked"
        elif self.workers.isEnabled() and self.workers.currentData() > 1:
            copy = "Held for team review. Choose Review team in Queue to confirm duties and budget."
        elif not settings["enabled"]:
            copy = "Queue stopped. Enable it to run tasks."
        elif self.auto.isChecked():
            copy = "Starts when eligible. These rules apply to this folder."
        else:
            copy = "Waits for you to choose Run once."
        clipped(self.note, copy)

    def refresh(self, state, rows):
        settings = state["settings"]
        profile = settings["profile"]
        if self.active_profile != profile:
            self.active_profile = profile
            self.limits.clear()
            self.badge.setText(profile)
            self.folder_path = ""
            self.mapping = {}
            self.thread.clear()
            self.prompt.clear()
            self.title.clear()
            self.pc.setChecked(False)
            self.checks.reset()
            self.continuous.setChecked(False)
            self.api_only.setChecked(False)
            self.project_key = None
            self.project_rows = {}
            self.thread_projects = {}
            self.project.fill([], None)
            self.key = self.rule_cache = None
        key = (state["revision"], settings.get("batchDefaults"),settings["projects"].get(profile), tuple(settings["folders"]), tuple(settings.get("hiddenProjects", [])),
               tuple((j["id"], j.get("thread"), j["state"]) for j in state["jobs"]),
               tuple((p["key"], p["name"], tuple(p["folders"])) for p in rows))
        self.update_note()
        self.picker.refresh(state, self.mapping.get(self.thread.currentData()))
        if self.key == key:
            return
        self.key = key
        selected = self.thread.currentData()
        self.mapping = {t["id"]: t for t in state["threads"] if not t.get("archived") and t["cwd"]}
        self.project_rows = {p["key"]: p for p in rows}
        self.thread_projects = {t["id"]: p for p in rows for t in p["threads"]
                                if t.get("profile", p["profile"]) == profile}
        choices = [("", "New chat")]
        for t in self.mapping.values():
            status = "In progress" if t["active"] else now_text(t["updated"])
            owner = self.thread_projects.get(t["id"], {}).get("name")
            choices.append((t["id"], t["title"], "   ·   ".join(filter(None, (owner, status, t["cwd"])))))
        if selected and selected not in self.mapping:
            choices.append((selected, "Chat unavailable · choose again"))
        self.thread.fill(choices, selected)
        paths = {path: Path(path).name if path in p["shared"] else p["name"]
                 for p in rows if p["profile"] == profile for path in p["folders"]}
        if self.folder_path:
            paths.setdefault(self.folder_path, Path(self.folder_path).name)
        options = [(path, name if name == Path(path).name else name + "  ·  " + Path(path).name, path)
                   for path, name in paths.items()]
        self.folder.fill([("", "Choose project folder…")] + sorted(options, key=lambda x: (x[1].casefold(), x[0])),
                         self.folder_path)
        self.change_thread()

    def change_thread(self, *_):
        thread_id = self.thread.currentData()
        t = self.mapping.get(thread_id)
        self.picker.refresh(self.home.state, t)
        self.folder.setEnabled(not thread_id)
        self.browse.setEnabled(not thread_id)
        self.fill_prompt.setEnabled(bool(t))
        self.chat_heading()
        busy = bool(t and t.get("active"))
        if busy:
            self.auto.setChecked(False)
        self.auto.setEnabled(not busy)
        self.update_note()
        if t:
            self.ensure_folder(t["cwd"])
        self.choose_folder()

    def update_project(self):
        thread = self.thread.currentData()
        active = [p for p in self.project_rows.values() if p["profile"] == self.active_profile]
        implied = (self.thread_projects.get(thread) if thread else
                   folder_project(self.folder_path, project_roots(active)))
        current = self.project.currentData()
        if current is None:
            current = FOLLOW
        choices = project_choices(self.project_rows.values(), self.active_profile, self.home.ws.owner,
                                  current, (implied or {}).get("name"))
        self.project.fill(choices, current)
        self.project_key = (implied or {}).get("key") if current == FOLLOW else current
        self.apply_defaults()
        target = self.project_rows.get(current)
        if target and (target["profile"] != self.active_profile or self.folder_path not in target["folders"]):
            self.project.setToolTip(self.project.toolTip() + "\nThe task and chat will be linked here. The working folder sets the allowance.")

    def edit_defaults(self):
        from batch_ui import open_defaults
        if open_defaults(self.home,self.project_key):
            self.apply_defaults(force=True)

    def apply_defaults(self,force=False):
        import batch_defaults
        from inventory import assignment
        project = self.project_rows.get(self.project_key)
        state = self.home.state
        eligible = bool(project and project["profile"] == self.active_profile and assignment(project)
                        and self.project_key not in state["settings"].get("hiddenProjects",()))
        self.defaults_btn.setEnabled(eligible)
        prefs = batch_defaults.read(state["settings"],self.project_key) if eligible else batch_defaults.empty()
        info = (self.active_profile,self.project_key,self.thread.currentData(),prefs)
        if force or self.batch_info != info:
            before = self.batch_info
            self.batch_info = info
            if force or prefs != batch_defaults.empty() or before and before[-1] != batch_defaults.empty():
                self.picker.refresh(state,self.mapping.get(self.thread.currentData()),initial=prefs)
            self.preferred_workers = prefs["workers"]
        self.update_note()

    def choose_project(self, *_):
        target = self.project_rows.get(self.project.currentData())
        # A saved conversation always keeps its original working directory.
        if target and not self.thread.currentData() and target["roots"]:
            current = Path(self.folder_path)
            if not self.folder_path or not any(current.is_relative_to(root) for root in target["roots"]):
                self.ensure_folder(target["roots"][0])
        self.update_project()
        self.update_note()

    def choose_folder(self, *_):
        path = self.folder.currentData() or ""
        if path != self.folder_path:
            self.checks.reset()
            self.api_only.setChecked(False)
        self.folder_path = path
        self.update_project()
        self.folder.setToolTip(self.folder_path or "Choose a project folder")
        state = self.home.state
        rule = project_rule(state["settings"], self.active_profile, self.folder_path)
        key = (self.active_profile, self.folder_path, rule)
        if key != self.rule_cache:
            self.priority.select(rule["priority"])
            self.fallback.select(rule["fallback"])
            self.rule_cache = key

    def ensure_folder(self, path):
        if self.folder.findData(path) == -1:
            self.folder.addItem(path, path)
        self.folder.select(path)

    def pick(self):
        directory = QFileDialog.getExistingDirectory(self, "Choose a project folder", self.folder_path or str(HOME))
        if directory:
            self.ensure_folder(directory)

    def continue_text(self):
        if not self.prompt.toPlainText().strip() or message(self, "Replace the draft?",
                "Use the default continuation instructions for this chat.", "Replace"):
            self.prompt.setPlainText(CONTINUE)
        self.prompt.setFocus()

    def forget_chat(self, ident, name):
        if self.thread.currentData() != ident:
            return
        if self.title.text() == name[:90]:
            self.title.clear()
        if self.prompt.toPlainText() == CONTINUE:
            self.prompt.clear()
        self.thread.select("")
        self.project.select(FOLLOW)
        self.key = None
        self.auto.setChecked(False)
        self.pc.setChecked(False)
        self.api_only.setChecked(False)

    def prepare(self, project=None, thread=None, browse=False):
        if (self.title.text().strip() or self.prompt.toPlainText().strip()) and not message(self.home,
                "Replace your draft?", "Your current draft has not been queued.", "Replace"):
            return False
        self.pc.setChecked(False)
        self.checks.reset()
        self.limits.clear()
        self.title.clear()
        self.prompt.clear()
        self.continuous.setChecked(False)
        self.api_only.setChecked(False)
        self.project.select(FOLLOW)
        self.thread.select(thread["id"] if thread else "")
        if thread:
            self.title.setText(thread["title"][:90])
            if project and thread.get("profile", project["profile"]) != project["profile"]:
                self.project.select(project["key"])
            self.continue_text()
        else:
            folder = project["folders"][0] if project and project["folders"] else ""
            self.ensure_folder(folder)
            if project:
                self.project.select(project["key"])
            self.change_thread()
        if browse:
            self.pick()
        self.apply_defaults(force=True)
        self.prompt.setFocus()
        return True

    def submit(self):
        try:
            folder = project_folder(self.folder_path)
        except (OSError, ValueError) as exc:
            message(self, "Choose a local project folder", str(exc))
            return
        prompt = self.prompt.toPlainText().strip()
        checklist_key, approved = None, None
        fallback = self.fallback.currentData()
        settings = self.home.state["settings"]
        original = project_rule(settings, self.active_profile, folder)["fallback"]
        payment = "api_only" if self.api_only.isChecked() else "project"
        if payment == "api_only" and fallback not in PAID_RULES:
            message(self, "This folder is Codex only", "Select a paid rule under Folder allowance first. "
                    "You will review the affected folder before it changes.")
            return
        selection = self.project.currentData()
        link = None if selection == FOLLOW else selection
        if link and link not in self.project_rows:
            message(self, "Project unavailable", "Refresh projects or choose a different project.")
            return
        if self.continuous.isChecked():
            matches = [p for p in self.home.dashboard.projects if p["profile"] == self.active_profile
                       and folder in p["folders"] and (not self.project_key or p["key"] == self.project_key)]
            if len(matches) != 1:
                message(self, "Choose a checklist in this profile", "A continuous checklist must belong to "
                        "the working folder and queue profile. Choose Automatic or start from the project.")
                return
            checklist_key, approved = matches[0]["key"], matches[0]["manual"]
            steps = [i["step"] for i in approved if i["status"] != "completed"]
            if not steps:
                message(self, "No open items", "Use + Checklist in Projects to add or import unfinished work.")
                return
            if not ReviewChecklist(self, folder, steps, fallback, payment, settings["apiModel"]).exec():
                return
            prompt = prompt or "Complete and verify the assigned checklist item."
        if not prompt:
            self.prompt.setFocus()
            return
        if not checklist_key and payment == "api_only" and not confirm_task_api(self, folder, settings["apiModel"]):
            return
        if fallback != original and not confirm_api(self, [folder], fallback):
            return
        title = self.title.text().strip() or clean_text(prompt, 75)
        project_key = None
        if not self.thread.currentData() and link:
            target = self.project_rows[link]
            if target["profile"] == self.active_profile and folder in target["folders"]:
                project_key = link
        workers = self.workers.currentData() if self.workers.isEnabled() else 1
        if self.home.change("add", profile=self.active_profile, folder=folder, prompt=prompt, title=title,
                            workers=workers,
                            auto=self.auto.isChecked(), pc=self.pc.isChecked(), thread=self.thread.currentData(),
                            projectKey=project_key, queueProject=link, continuous=checklist_key, approved=approved,
                            payment=payment, expectedRule=original, **self.checks.value(), **self.limits.values,
                            priority=self.priority.currentData(), fallback=fallback, **self.picker.value()):
            self.title.clear()
            self.prompt.clear()
            self.pc.setChecked(False)
            self.checks.reset()
            self.continuous.setChecked(False)
            self.api_only.setChecked(False)
            self.project.select(FOLLOW)
            self.thread.select("")
            self.apply_defaults(force=True)
            self.limits.clear()
            self.home.note(("Review team   ·   " if workers>1 else "Queued   ·   ") + title)
            self.home.queue.select_latest()
            self.home.queue.editor.accept()


class QueueLine(StatusLink):
    """Keep long task names and status messages out of the adjacent controls."""
    def __init__(self, text, kind):
        super().__init__(kind)
        clipped(self, text)
        self.update_text(text)

    def update_text(self, text, tip=None):
        self.full_text = text
        self.setAccessibleName(tip or text)
        self.setToolTip(tip or text)
        self.fit()

    def fit(self):
        self.setText(self.fontMetrics().elidedText(
            self.full_text, Qt.TextElideMode.ElideRight, self.contentsRect().width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()


class QueuePage(QWidget):
    def __init__(self, home):
        super().__init__()
        self.home = home
        self.last = None
        self.selected = None
        box = layout(self, gap=14)
        left = col(gap=9)
        self.count = label("", "tag")
        self.enabled = button("+  New task", lambda: self.home.compose(None), "primary")
        self.parallel = Combo("Maximum simultaneous queue tasks", [(i, str(i)) for i in range(1, queue_policy.MAX_RUNNING+1)], 1)
        self.parallel.setFixedWidth(66)
        self.parallel.currentIndexChanged.connect(self.change_parallel)
        self.schedule = button("Schedule and limits", lambda: self.home.dialog(Schedule), "compact",
                               "Quiet hours and shared daily Codex and API limits")
        self.drain = button("Pause after current tasks", lambda: self.home.change("drain"), "compact",
                            "Stop new starts. Running turns can finish. Enable the queue to resume.")
        self.filters = QButtonGroup(self)
        self.filter_by = {}
        self.jobs = []
        self.first_view = True
        self.reveal_after_move = None
        for key, text in (("work", "In queue"), ("needs", "Needs me"), ("all", "All tasks")):
            control = button(text, self.filter_rows, "nav")
            control.setCheckable(True)
            self.filters.addButton(control)
            self.filter_by[key] = control
        self.filter_by["all"].setChecked(True)
        self.filter_by["needs"].setToolTip("Approvals, paused tasks, manual starts and work to review")
        self.upcoming = button("Up next", self.show_next, "link")
        self.next_line = QueueLine("", "muted")
        self.upcoming_id = ""
        self.more_actions = button("More", self.actions_menu, "compact", "Pause after turn, duplicate or review this task")
        self.more_actions.setEnabled(False)
        self.model = button("Task settings…", lambda: self.home.dialog(TaskModel, self.selected), "link")
        self.model.setEnabled(False)
        self.jump = button("● Running", self.show_running, "link")
        self.jump.setAccessibleName("Show running task")
        self.jump.hide()
        left.addLayout(row(label("Task queue", "heading"), self.count, self.jump, 1,
                           label("Max running", "muted"), self.parallel, self.schedule, self.drain, self.enabled, gap=7))
        self.view = button("Project blocks ▾", self.view_menu, "compact",
                           "Group tasks by project or show one priority list. Collapsing a project never pauses it.")
        self.select_tasks = button("Select tasks", self.toggle_selection, "compact",
                                   "Select tasks to queue or start together. Ctrl or Shift click also works.")
        self.select_tasks.setCheckable(True)
        left.addLayout(row(*self.filter_by.values(), self.view, self.select_tasks,
                           self.upcoming, (self.next_line, 1), gap=6))
        self.table = QueueTable(home.ws.file)
        self.table.view_changed.connect(self.view_label)
        self.table.start_block.connect(self.start_block)
        self.view_label()
        self.table.setMinimumHeight(110)
        self.table.chosen.connect(self.pick)
        self.table.click_cell.connect(self.priority_menu)
        self.table.doubleClicked.connect(self.open_row)
        left.addWidget(self.table, 3)
        self.run = button("Run once", lambda: self.act("run"), "compact")
        self.pause = button("Pause", lambda: self.act("pause"), "compact")
        self.auto = button("Auto off", lambda: self.act("auto"), "compact")
        self.open_chat = button("Open chat", self.open_chat_link, "link")
        self.open_project = button("Open project", self.open_project_link, "link")
        self.assign = button("Assign project…", self.assign_project, "link",
                             "Change the dashboard project for this task without moving its work")
        self.up = button("↑", lambda: self.act("up"), "compact", "Move up in the same priority")
        self.down = button("↓", lambda: self.act("down"), "compact", "Move down in the same priority")
        self.rule = button("Rules", self.rules, "compact")
        self.remove = button("Remove", lambda: self.act("remove"), "compact")
        self.tools = [self.run, self.pause, self.auto, self.up, self.down, self.rule, self.remove]
        self.single_bar = QWidget()
        self.single_bar.setLayout(row(*self.tools, self.more_actions, 1, self.model, gap=4))
        left.addWidget(self.single_bar)
        self.batch_bar = QWidget()
        self.selection_count = label("", "tag")
        self.select_all = button("Select all", self.table.mark_all, "compact",
                                 "Select all eligible tasks in this view, excluding collapsed projects")
        self.clear_tasks = button("Clear", lambda: self.table.mark_all(False), "link")
        self.queue_selected = button("Queue selected", self.stage_tasks, "compact",
                                     "Hold selected tasks in the queue until you explicitly start them")
        self.start_selected = button("Start selected…", self.start_tasks, "primary",
                                     "Review a single run request for each selected task")
        self.batch_bar.setLayout(row(self.selection_count, self.select_all, self.clear_tasks, 1,
                                     self.queue_selected, self.start_selected, gap=6))
        self.batch_bar.hide()
        left.addWidget(self.batch_bar)
        self.reason = QueueLine("Queue is empty", "muted")
        self.split_agents = button("Split into agents…", self.split_task, "compact",
                                   "Choose one unfinished task to plan a team")
        left.addLayout(row((self.reason, 1), self.split_agents, self.assign, self.open_chat, self.open_project, gap=6))
        left.addWidget(separator())
        self.caption = QueueLine("Task output", "subhead")
        self.web = button("Preview", lambda: self.website(True), "link")
        self.health = button("Health", lambda: self.website(False), "link")
        self.fix = button("Fix and retest", self.fix_failed, "compact")
        self.fix.hide()
        self.limits = button("Limits…", lambda: self.home.dialog(TaskLimits, self.selected), "link",
                             "Review Codex usage and paid API limits for this task")
        self.limits.setAccessibleName("Task limits for selected queue task")
        self.fold_output = button("Hide output", self.toggle_output, "link")
        left.addLayout(row((self.caption, 1), self.fold_output, self.limits, self.fix, self.web, self.health,
                           button("Full activity", self.full_history, "link")))
        self.output = text_area("Responses and actions from the selected task will appear here.", read=True)
        left.addWidget(self.output, 1)
        box.addLayout(left, 6)
        self.editor = QDialog(home)
        self.editor.setWindowTitle("New task · Custom Codex")
        self.editor.setWindowIcon(home.windowIcon())
        self.editor.setMinimumSize(430, 380)
        self.editor.resize(638, min(780, self.editor.screen().availableGeometry().height() - 58))
        self.composer = Composer(home)
        self.composer.setMinimumHeight(438)
        self.scroll = scroller(self.composer)
        col(self.editor, pad=12).addWidget(self.scroll)
        self.editor.finished.connect(self.draft_status)
        import context_menus
        context_menus.bind(self.table, self.row_menu)
        context_menus.readout(self.output, self.output_actions)
        context_menus.dialog(self.editor)

    def output_actions(self, menu):
        job = self.selected
        current = self.menu_target(job) if job else lambda: not self.selected
        menu.addAction("Full activity", lambda: self.full_history() if current() else None)
        menu.addAction(self.fold_output.text(), self.fold_output.click)

    def toggle_output(self):
        visible = self.output.isHidden()
        self.output.setVisible(visible)
        self.fold_output.setText("Hide output" if visible else "Show output")
        if self.table.currentIndex().isValid():
            self.table.scrollTo(self.table.currentIndex())

    def view_label(self):
        text = "Project blocks" if self.table.grouped else "Priority list"
        self.view.setText(text + " ▾")
        self.view.setAccessibleName("Queue view · " + text)

    def view_menu(self):
        from archive_ui import open_history
        from PySide6.QtWidgets import QMenu
        table = self.table
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        for grouped, name in ((True, "Project blocks"), (False, "Priority list")):
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(grouped == table.grouped)
            action.triggered.connect(lambda _, value=grouped: table.set_grouped(value))
        if table.grouped:
            menu.addSeparator()
            for closed, name in ((False, "Expand all in this view"), (True, "Collapse all in this view")):
                action = menu.addAction(name)
                action.setEnabled(any(h.collapsed != closed for h in table.records.headings.values()))
                action.triggered.connect(lambda _, value=closed: table.fold_all(value))
        menu.addSeparator()
        menu.addAction("Archived tasks…", lambda: open_history(self.home))
        menu.popup(self.view.mapToGlobal(self.view.rect().bottomLeft()))

    def open_row(self, index):
        if not self.table.records.selecting and index.column() not in (1, 3) and self.table.records.record_at(index.row()):
            self.open_linked()

    def toggle_selection(self):
        self.table.set_selecting(self.select_tasks.isChecked())
        self.table.setFocus()

    def checked_jobs(self):
        return [j for j in self.jobs if j["id"] in self.table.checked]

    def split_task(self):
        from queue_agents import open_team
        if self.table.records.selecting:
            chosen = self.checked_jobs()
            if len(chosen) == 1:
                open_team(self.home, chosen[0])
        elif self.selected:
            open_team(self.home, self.selected)
        else:
            block = self.table.records.headings.get(self.table.currentIndex().row())
            jobs = [j for j in self.jobs if not block or j["groupKey"] == block.key]
            if jobs:
                self.home.dialog(StartReview, jobs, block.name if block else "Select one task to split", False)

    def show_team_action(self, job):
        reviewing = bool(job and (job.get("reviewTeam") or job.get("boardTask") or job.get("teamWorkers")))
        self.split_agents.setText("Review team…" if reviewing else "Split into agents…")
        self.split_agents.setEnabled(bool(job or (self.jobs and not self.table.records.selecting)))
        self.split_agents.setToolTip("Open the plan, assignments and results in Roadmap and goals" if reviewing
                                     else "Select one unfinished task. Expand the project if its tasks are hidden.")

    def stage_tasks(self):
        settings = self.home.state["settings"]
        tokens = [queue_policy.selection_token(j, settings) for j in self.checked_jobs()]
        if tokens and self.home.change("queue_selected", selection=tokens):
            self.home.note(f"Queued for manual start · {len(tokens)} selected")

    def start_tasks(self):
        jobs = self.checked_jobs()
        if jobs and self.home.dialog(StartReview, jobs):
            self.table.set_selecting(False)

    def start_block(self, heading):
        jobs = [j for j in self.jobs if j["groupKey"] == heading.key]
        if jobs:
            shown = {j["id"] for j in self.table.records.rows}
            filtered = {j["id"] for j in jobs if j["id"] not in shown}
            self.home.dialog(StartReview, jobs, heading.name, True, filtered)

    def show_selection(self, current):
        jobs = self.checked_jobs()
        count = len(jobs)
        self.show_team_action(jobs[0] if count == 1 else None)
        total = len(self.table.records.eligible)
        enabled = self.home.state["settings"]["enabled"]
        self.select_all.setEnabled(count < total)
        self.clear_tasks.setEnabled(bool(count))
        self.selection_count.setText(f"{count} selected")
        self.queue_selected.setEnabled(any(j["state"] != "Staged" for j in jobs))
        self.start_selected.setText("Start selected…" if enabled else "Review selected…")
        self.start_selected.setToolTip("Review a single run request for each selected task" if enabled else
                                       "Select two or more tasks to review shared chat options. Starts stay paused.")
        self.start_selected.setEnabled(bool(count) if enabled else count >= 2)
        self.caption.update_text("Selected tasks")
        if not total:
            text = "No selectable tasks in view. Try All tasks or expand a project."
        elif count == 1:
            text = "One task selected · choose Split into agents to review a team."
        elif current and current.get("selectionHold"):
            text = current["title"] + " · " + current["selectionHold"]
        elif not enabled:
            text = ("Starts paused. Review selected to use one shared chat, or queue separately for later."
                    if count >= 2 else "Starts paused. Select two or more tasks to review shared chat options.")
        else:
            text = "Tick tasks or select a block. Queue holds them for later. Start requests one run each."
        self.reason.update_text(text)
        update_output(self.output, "\n".join("  ·  ".join((j["rule"]["priority"], j["groupName"], j["title"]))
                                              for j in jobs) or "Select a task by tapping its row or pressing Space.")

    def open_editor(self):
        self.home.go(1)
        self.editor.open()
        self.editor.raise_()
        self.editor.activateWindow()
        self.composer.prompt.setFocus()

    def draft_status(self, *_):
        draft = self.composer.prompt.toPlainText().strip() or self.composer.title.text().strip()
        self.enabled.setText("Resume draft" if draft else "+  New task")

    def change_parallel(self, *_):
        value = self.parallel.currentData()
        if value and value != self.home.ws.settings["maxRunning"]:
            if not self.home.change("queue_policy", maxRunning=value):
                self.set_parallel(self.home.ws.settings["maxRunning"])

    def set_parallel(self, value):
        blocked = self.parallel.blockSignals(True)
        self.parallel.select(value)
        self.parallel.blockSignals(blocked)
        self.parallel.setToolTip("Run up to " + str(value) + " tasks at once. Shared folders, chats and checklists wait. "
                                 "Lowering this number lets existing turns finish.")

    def linked_jobs(self, state, projects):
        from roadmap import in_batch
        from task_archive import is_archived
        profile = state["settings"]["profile"]
        threads = {t["id"]: t for t in state["threads"] if not t.get("archived") and t.get("cwd")}
        # Use the dashboard's assignment, including unique roots and explicit unlinks.
        owners = queue_owners(projects)
        hidden = set(state["settings"].get("hiddenProjects", ()))
        rows = []
        for job in state["jobs"]:
            if is_archived(job):
                continue
            row = dict(job)
            row["selectionHold"] = queue_policy.selection_hold(job, profile)
            row["question"] = (job["profile"], job["thread"]) in state.get("pendingQuestions", ())
            if state["settings"].get("showTimers", True):
                row["turnClock"], row["timeDetail"] = task_stats.timing(job)
            row["waitDetail"] = task_stats.waiting_details(job, state)
            row["canPrioritize"] = (job["profile"] == profile and job["state"] != "Done" and not job.get("ownerHold")
                                    and not job.get("reviewTeam")
                                    and not (job.get("boardClosed") or in_batch(state["settings"], job))
                                    and (job["state"] == "Running" or not job.get("nextSettings")))
            row["folderPriority"] = project_rule(state["settings"],job["profile"],job["folder"])["priority"]
            row["completionStatus"], row["completionDetail"] = task_stats.display_status(job)
            linked = []
            thread = threads.get(job.get("thread")) if job["profile"] == profile else None
            project = owners.get((job["profile"], job["id"]))
            row["queueOwner"] = project["key"] if project else job.get("queueProject") or ""
            if thread:
                linked.append("Chat: " + thread["title"])
                row["linkedChat"] = thread["id"]
                row["chatName"] = thread["title"]
            if project and project["key"] in hidden:
                row["projectName"] = "Hidden project"
                linked.insert(0, "Project unavailable")
            elif project:
                row["linkedProject"] = project["key"]
                row["projectName"] = project["name"]
                row["projectProfile"] = project["profile"]
                linked.insert(0, project["name"] + (" · " + project["profile"] if project["profile"] != job["profile"] else ""))
            elif job.get("queueProject"):
                linked.insert(0, "Project unavailable")
            if linked:
                row["linked"] = " · ".join(linked)
            row["needsMe"] = bool(row.get("needsMe") or task_stats.needs_review(row["completionStatus"]))
            rows.append(row)
        groups = project_groups(rows)
        from batch_ui import summary
        summaries = {key:summary(prefs) for key,prefs in state["settings"].get("batchDefaults",{}).items()
                     if key not in hidden and key.startswith(profile + "/")}
        for row in rows:
            row["groupKey"], row["groupName"] = groups[row["queueOwner"]]
            row["batchSummary"] = summaries.get(row["queueOwner"],"")
        return rows

    def refresh(self, state, projects):
        self.composer.refresh(state, projects)
        jobs = self.linked_jobs(state, self.home.dashboard.tracked)
        settings = state["settings"]
        self.set_parallel(settings["maxRunning"])
        self.drain.setVisible(settings["enabled"])
        if not self.editor.isVisible():
            self.draft_status()
        limits = [key for key in ("dailyTokens", "dailyUSD", "dailyPercent", "quiet") if settings.get(key)]
        self.schedule.setText("Schedule and limits" + (" •" if limits else ""))
        key = (jobs, settings["enabled"], settings["profile"], settings["maxRunning"], state.get("upNext"),
               state.get("quiet"))
        if self.last != key:
            self.last, self.jobs = key, jobs
            running = [j for j in jobs if j["state"] == "Running"]
            attention = [j for j in jobs if j["needsMe"]]
            work = [j for j in jobs if self.in_queue(j)]
            self.count.setVisible(not running)
            self.count.setText("Idle" if settings["enabled"] else "Paused")
            self.jump.setVisible(bool(running))
            self.jump.setText(f"●  {len(running)} / {settings['maxRunning']} running")
            self.jump.setToolTip("Show next running task\n" + "\n".join(j["title"] for j in running))
            self.filter_by["work"].setText(f"In queue  {len(work)}")
            self.filter_by["needs"].setText(f"Needs me  {len(attention)}")
            self.filter_by["all"].setText(f"All tasks  {len(jobs)}")
            if self.first_view and jobs:
                self.first_view = False
                if work and attention:
                    self.filter_by["work"].setChecked(True)
            self.upcoming_id = state.get("upNext")
            candidate = next((j for j in jobs if j["id"] == self.upcoming_id), None)
            wait = next((j for j in work if j["state"] != "Running"), None)
            self.table.upcoming = self.upcoming_id
            if candidate:
                line = "  ·  ".join((candidate["rule"]["priority"], candidate["groupName"], candidate["title"]))
            elif not settings["enabled"]:
                line = "Finishing current turns · new starts paused" if running else "Queue paused"
            elif state.get("quiet"):
                line = state["quiet"]
            elif wait:
                line = wait.get("waitReason") or wait["reason"]
                self.upcoming_id = wait["id"]
            else:
                line = "No automatic starts waiting"
            self.upcoming.setEnabled(bool(self.upcoming_id))
            self.upcoming.setText("On hold" if self.upcoming_id and not candidate else "Up next")
            self.next_line.update_text(line, line + ("\n" + candidate["waitReason"] if candidate else ""))
            self.filter_rows()
        if self.selected:
            self.show_log()

    @staticmethod
    def in_queue(job):
        return job["state"] in ("Running", "Staged") or (job["state"] in ("Queued", "Waiting", "Ready")
                                             and not job["needsMe"])

    def filter_rows(self):
        jobs = self.jobs
        if self.filter_by["needs"].isChecked():
            jobs = [j for j in jobs if j["needsMe"]]
        elif self.filter_by["work"].isChecked():
            jobs = [j for j in jobs if self.in_queue(j)]
        self.table.update_rows(jobs)
        if self.reveal_after_move:
            ident, self.reveal_after_move = self.reveal_after_move, None
            self.table.reveal(ident)

    def show_next(self):
        if self.upcoming_id:
            self.select_job(self.upcoming_id)
            self.table.setFocus()

    def show_running(self):
        ids = [j["id"] for j in self.jobs if j["state"] == "Running"]
        if ids:
            current = (self.selected or {}).get("id")
            self.select_job(ids[(ids.index(current) + 1) % len(ids)] if current in ids else ids[0])
            self.table.setFocus()

    def select_latest(self):
        with self.home.ws.lock:
            if self.home.ws.jobs:
                self.select_job(self.home.ws.jobs[-1]["id"])

    def select_job(self, ident):
        if not self.table.reveal(ident) and any(j["id"] == ident for j in self.jobs):
            self.filter_by["all"].setChecked(True)
            self.filter_rows()
            self.table.reveal(ident)

    def website(self, show_browser):
        from check_controls import project_tools
        if self.selected:
            job=self.selected
            project_tools(self.home,job["profile"],[job["folder"]],show_browser,job.get("webCheck") or "auto")

    def fix_failed(self):
        from run_checks import MAX_FIXES
        job = self.selected
        if not job or not job.get("webFailed"):
            return
        number = job.get("fixes", 0)+1
        if message(self, f"Try one fix and retest?  ·  {number} of {MAX_FIXES}",
                   job.get("webReport","")[:1400] + "\n\nUse one more model turn. Paid repairs require approval. "
                   "A successful checklist item lets the approved queue continue.", "Fix and retest"):
            self.home.change("fix", id=job["id"], report=job.get("webReport"))

    def priority_menu(self, job, column):
        if column == 1 and not self.table.records.selecting:
            from status_ui import open_status
            open_status(self.home, job["id"])
            return
        if column != 3 or not job.get("canPrioritize"):
            return
        from PySide6.QtWidgets import QMenu
        from task_control import revision
        menu = QMenu(self)
        current = job.get("nextSettings", {}).get("taskPriority", job.get("taskPriority", ""))
        for key in ("", *PRIORITIES):
            action = menu.addAction(key or "Follow folder · " + job["folderPriority"])
            action.setCheckable(True)
            action.setChecked(current == key)
            action.setData(key)
            if current != key:
                action.triggered.connect(lambda _=False, choice=key: self.home.change(
                    "configure", id=job["id"], expected=revision(job), taskPriority=choice))
        idx = self.table.records.index(self.table.currentIndex().row(), column)
        menu.popup(self.table.viewport().mapToGlobal(self.table.visualRect(idx).bottomLeft()))
        menu.aboutToHide.connect(menu.deleteLater)

    def menu_target(self, job):
        expected = queue_policy.selection_token(job, self.home.state["settings"])
        def current():
            return bool(self.selected and self.isVisible() and not self.home.ws.closing and
                        queue_policy.selection_token(self.selected, self.home.state["settings"]) == expected)
        return current

    def row_menu(self, menu, index):
        from archive_ui import open_history
        from task_archive import eligible
        from batch_ui import available, open_defaults, project_key
        table = self.table
        row = index.row()
        block = table.records.headings.get(row)
        selecting = table.records.selecting
        checked = table.checked.copy()
        pinned = menu.current
        menu.current = lambda: pinned() and table.checked == checked and table.records.selecting == selecting
        if block:
            menu.entry("Expand block" if block.collapsed else "Collapse block", lambda: table.toggle(row))
            menu.entry("Start block…", lambda: self.start_block(block))
            jobs = [j for j in self.jobs if j["groupKey"] == block.key]
            key = project_key(jobs[0]) if jobs else ""
            outside = {j["id"] for j in jobs} - {j["id"] for j in table.records.rows}
            menu.entry("Set batch defaults…",lambda: open_defaults(self.home,key,None,outside),
                       available(self.home,key))
            if key and any(j.get("linkedProject") == key and eligible(j) for j in jobs):
                menu.entry("Task archive…", lambda: open_history(self.home, key))
            members = [j for j in table.records.rows if j["groupKey"] == block.key and not j.get("selectionHold")]
            def mark_block():
                table.set_selecting(True)
                table.activate_block(block)
            clear = members and all(j["id"] in checked for j in members)
            menu.entry("Deselect block" if clear else "Select block", mark_block, bool(members))
            if not selecting:
                menu.link(self.split_agents)
            menu.copy("Copy block name", block.name)
        elif (job := table.current()):
            if not selecting:
                menu.current = self.menu_target(job)
                menu.entry("Open task status", lambda: self.priority_menu(job, 1))
                menu.buttons(self.run, self.pause, self.auto)
                menu.addSeparator()
                menu.buttons(self.split_agents, self.open_chat, self.open_project)
                menu.entry("Move task to…", lambda: self.home.dialog(MoveTask, job))
                if (eligible(job) and job.get("linkedProject")
                        and job["profile"] == self.home.state["settings"]["profile"]):
                    menu.entry("Archive task…", lambda: open_history(self.home, job["linkedProject"], job["id"]))
                menu.addSeparator()
            def mark():
                table.set_selecting(True)
                table.mark(job)
            menu.entry("Deselect task" if job["id"] in checked else "Select task", mark,
                       job["id"] in table.records.eligible)
            if not selecting:
                settings = menu.section("Task settings")
                settings.link(self.model, "Edit task…")
                key = project_key(job)
                settings.entry("Set batch defaults…",lambda: open_defaults(self.home,key),
                               available(self.home,key))
                settings.buttons(self.limits, self.assign, self.rule)
                settings.link(self.up, "Move up")
                settings.link(self.down, "Move down")
                more = menu.section("More")
                self.more_menu(more, job, compact=True)
                more.entry("Full activity", self.full_history)
                menu.copy("Copy task title", job["title"])
                menu.addSeparator()
                menu.link(self.remove, "Remove…")
        if selecting:
            menu.addSeparator()
            if not block:
                keys = {project_key(j) for j in self.checked_jobs()}
                key = next(iter(keys)) if len(keys) == 1 else ""
                menu.entry("Set batch defaults…",lambda: open_defaults(self.home,key,checked),
                           available(self.home,key))
            menu.buttons(self.queue_selected, self.start_selected)
            if not block and job and checked == {job["id"]}:
                menu.link(self.split_agents)
            menu.buttons(self.select_all, self.clear_tasks, self.select_tasks)

    def actions_menu(self):
        from context_menus import Menu
        if self.selected:
            menu = Menu(self, self.menu_target(self.selected))
            self.more_menu(menu, self.selected)
            menu.open_at(self.more_actions.mapToGlobal(self.more_actions.rect().bottomLeft()))

    def more_menu(self, menu, job, *, compact=False):
        from approval_ui import ApprovalCentre
        from batch_ui import available, open_defaults, project_key
        current = job["profile"] == self.home.state["settings"]["profile"]
        key = project_key(job)
        if not compact:
            menu.entry("Set batch defaults…",lambda:open_defaults(self.home,key), available(self.home,key))
        if job.get("teamWorkers"):
            menu.entry("Use one agent for this task",lambda:self.single_agent(job),current)
        if not compact:
            menu.entry("Move task to…", lambda: self.home.dialog(MoveTask, job))
        from queue_agents import open_team
        if not compact and not (job.get("reviewTeam") or job.get("boardTask")):
            menu.entry("Split into agents…", lambda: open_team(self.home, job))
        if job.get("pastChats"):
            history = menu.section("Previous chats")
            for i, prior in enumerate(reversed(job["pastChats"]), 1):
                history.entry(f'{i} · ' + view_label(prior["profile"]),
                                  lambda checked=False, link=prior: self.previous_chat(link))
        menu.addSeparator()
        from roadmap import in_batch
        managed = in_batch(self.home.state["settings"], job)
        closed = job.get("boardClosed", False)
        if current and (managed or closed):
            from roadmap_ui import open_board
            menu.entry("View roadmap and agents…",
                           lambda: open_board(self.home, {"key": job["queueProject"]}))
        confirm = task_stats.confirmation_choice(job)
        if current and confirm is not None:
            menu.entry("Mark task complete…" if confirm else "Undo task completion…",
                           lambda: self.confirm_task(job, confirm))
        if current and not closed and job["state"] == "Paused" and not job.get("nextSettings") and not job.get("limitComplete"):
            menu.entry("Release manual hold…" if job.get("ownerHold") else "Lock for manual review…",
                           lambda: self.owner_hold(job))
        if job["state"] == "Running":
            menu.entry("Cancel pause after turn" if job.get("pauseAfter") else "Pause after this turn",
                           lambda: self.home.change("pause_after", id=job["id"])).setEnabled(current)
        if current and not job.get("ownerHold") and not job.get("reviewTeam"):
            if (job.get("sharedChat") and not job.get("sent") and not job.get("lastTurn")
                    and job["state"] not in ("Running", "Done")):
                menu.entry("Leave shared chat…", lambda: self.leave_shared(job))
            menu.entry("Duplicate as manual task…", lambda: self.duplicate(job)).setEnabled(not managed and not closed)
            menu.entry("Permissions…", lambda: self.home.dialog(ApprovalCentre, job, "folder"))
        from review_ui import open_task
        from builds_ui import Builds
        menu.entry("Verify completion…",lambda:open_task(self.home,job))
        menu.entry("Prepare testing build…",lambda:self.home.dialog(Builds,job["folder"]))
        menu.entry("Task report…", lambda: self.report(job))
        if current and job.get("nextSettings"):
            menu.entry("Discard pending changes", lambda: self.home.change("clear_changes", id=job["id"]))

    def previous_chat(self, link):
        if self.home.use_profile(link["profile"], "Open the previous conversation"):
            self.home.open_chat(thread=link["thread"])

    def leave_shared(self, job):
        if message(self, "Leave shared chat?",
                   "This task and the remaining tasks in the shared chat will pause. Each will use its own "
                   "chat when started. Earlier tasks and their chat history stay linked.",
                   "Leave shared chat"):
            self.home.change("leave_shared", id=job["id"], expected=job["sharedChat"])

    def confirm_task(self, job, value):
        from task_control import revision
        title = "Mark task complete" if value else "Undo task completion"
        detail = ("This records your review of this reply. Project checks and release approval stay separate."
                  if value else "This restores Turn finished. It leaves the work and its chat in place.")
        if message(self, title + "?", job["title"] + "\n\n" + detail, title):
            self.home.change("confirm_task", id=job["id"], expected=revision(job), value=value)

    def owner_hold(self, job):
        locked = job.get("ownerHold", False)
        if message(self, "Release manual hold?" if locked else "Keep this task for yourself?",
                   "The task stays paused. You can start it manually later." if locked else
                   "This prevents Run once, paid work and Auto. The task stays in Needs me until you release it.",
                   "Release hold" if locked else "Lock for review"):
            self.home.change("owner_hold", id=job["id"], value=not locked)

    def report(self, job):
        from monitor_ui import Monitor
        self.home.dialog(Monitor, job["id"], 1)

    def duplicate(self, job):
        if message(self, "Create a manual copy?", "The copy starts a new chat with the same instructions and "
                   "task allowance. Review its folder rule before starting. Desktop access, dependencies, "
                   "checklist automation and remembered commands are off.", "Duplicate"):
            if self.home.change("duplicate", id=job["id"]):
                self.select_latest()

    def pick(self, job):
        selecting = self.table.records.selecting
        self.single_bar.setVisible(not selecting)
        self.batch_bar.setVisible(selecting)
        self.select_tasks.setChecked(selecting)
        self.select_tasks.setText("Done selecting" if selecting else "Select tasks")
        current = job
        if selecting:
            job = None
        self.selected = job
        self.reason.set_action((lambda: self.priority_menu(job, 1)) if job else None)
        self.show_team_action(job)
        self.more_actions.setEnabled(bool(job))
        self.assign.setVisible(bool(job))
        self.limits.setVisible(bool(job and job["profile"] == self.home.state["settings"]["profile"]
                                    and job["state"] != "Done"))
        self.health.setEnabled(bool(job))
        self.web.setEnabled(bool(job))
        self.fix.setVisible(bool(job and job.get("webFailed")))
        self.open_chat.setVisible(bool(job and job.get("linkedChat")))
        self.open_project.setVisible(bool(job and job.get("linkedProject")))
        if not job:
            self.model.setEnabled(False)
            self.model.setText("Task settings…")
            for control in self.tools:
                control.setEnabled(False)
            if selecting:
                self.show_selection(current)
                return
            heading = self.table.records.headings.get(self.table.currentIndex().row())
            self.reason.update_text("Select a task for actions. All projects share one priority order." if heading else
                                    "No tasks in this view." if self.jobs else
                                    "Add a task to begin. The highest eligible priority runs first.")
            self.caption.update_text(heading.name if heading else "Task output")
            self.output.clear()
            return
        enabled = self.home.state["settings"]["enabled"]
        other = job["profile"] != self.home.state["settings"]["profile"]
        status = job["state"]
        self.model.setEnabled(not other and status != "Done")
        effective = dict(job, **job.get("nextSettings", {}))
        choice = effective.get("selectedModel") or "Codex default"
        if effective.get("effort"):
            choice += " · " + effective["effort"]
        choice += " · Speed " + SPEED_NAMES.get(effective.get("speed", ""), "Unavailable")
        self.model.setText("Next turn •" if job.get("nextSettings") else "Task settings…")
        tip = ("Next turn · " if job.get("nextSettings") else "Task · ") + choice
        if job.get("confirmedSpeed"):
            tip += "\nRunning now · " + SPEED_NAMES[job["confirmedSpeed"]]
        self.model.setToolTip(tip)
        limits = task_limits.summary(job)
        self.limits.setText("Review limits…" if job.get("limitReason") else "Limits •" if limits else "Limits…")
        self.limits.setToolTip(limits or "Set Codex and API limits for this task")
        self.run.setEnabled(enabled and not other and not job.get("chatHold") and status not in ("Running", "Done")
                            and not job.get("limitComplete") and not task_limits.reached(job))
        if job.get("webFailed"):
            from run_checks import MAX_FIXES
            limit = job.get("maxFixes", MAX_FIXES)
            self.fix.setEnabled(self.run.isEnabled() and job.get("fixes", 0) < limit)
            self.fix.setToolTip("Repair limit reached. Review the project." if job.get("fixes", 0) >= limit else
                                "Review this failure before requesting one more turn")
            self.run.setEnabled(False)
        self.pause.setEnabled(status in ("Running", "Ready", "Waiting", "Queued", "Staged"))
        self.pause.setText("Pause now" if status == "Running" else "Pause")
        self.pause.setToolTip("Interrupt this turn now. Choose More to pause after this turn." if status == "Running" else "Pause this task")
        will_auto = job.get("nextSettings", {}).get("auto", job["auto"])
        self.auto.setText("Disable auto" if will_auto else "Enable auto")
        self.auto.setEnabled(status != "Done" and not job.get("manualTurn"))
        self.auto.setToolTip("Run once after the original chat finishes." if job.get("manualTurn") else
                             "Change automatic resume after this turn." if status == "Running" else
                             "Turn automatic start and resume off" if will_auto else "Turn automatic start and resume on")
        self.rule.setEnabled(True)
        shared = job.get("sharedChat")
        followers = shared and any(j.get("sharedChat", {}).get("after") == job["id"] and j["state"] != "Done"
                                   for j in self.home.state["jobs"])
        self.remove.setEnabled(status != "Running" and not followers)
        self.remove.setToolTip("Leave the shared chat on the next task first." if followers else "")
        from roadmap import in_batch
        managed = in_batch(self.home.state["settings"], job)
        linked = shared and any(j.get("sharedChat", {}).get("batch") == shared["batch"] and j["state"] != "Done"
                                for j in self.home.state["jobs"])
        self.assign.setEnabled(not managed and not job.get("boardClosed") and not linked)
        self.assign.setToolTip("Finish or leave the shared chat before changing its project." if linked else
                               "Change the dashboard project for this task without moving its work")
        if managed or job.get("boardClosed"):
            for control in self.model, self.rule:
                control.setEnabled(False)
            self.model.setToolTip("Governed by this project’s roadmap. Choose More to review the goal and its agents.")
        if managed:
            self.remove.setEnabled(False)
        if job.get("ownerHold"):
            for button_ in (self.run, self.auto, self.rule, self.model, self.limits):
                button_.setEnabled(False)
        else:
            self.limits.setEnabled(True)
        if job.get("boardClosed") or (managed and job.get("boardPending")):
            for control in self.run, self.auto, self.limits:
                control.setEnabled(False)
            self.limits.setToolTip("Review the result in Projects → Roadmap first.")
        peers = [j["id"] for j in self.jobs if j["profile"] == job["profile"]
                 and j["rule"]["priority"] == job["rule"]["priority"] and sort_group(j) == sort_group(job)]
        movable = status != "Running" and not other and job["id"] in peers
        self.up.setEnabled(movable and job["id"] != peers[0])
        self.down.setEnabled(movable and job["id"] != peers[-1])
        for control, delta, direction in ((self.up, -1, "before"), (self.down, 1, "after")):
            if control.isEnabled():
                peer = peers[peers.index(job["id"]) + delta]
                target = next(j for j in self.jobs if j["id"] == peer)
                control.setToolTip("Move " + direction + " “" + target["title"] + "” · " +
                                   target["groupName"] + "\nSame priority across all projects")
            else:
                control.setToolTip("Move within this priority across all projects")
        title = job["title"]
        if job.get("continuous"):
            items = job["approved"]
            done = sum(s["status"] == "completed" for s in items)
            title = f"Checklist {done}/{len(items)} · " + title
        self.caption.update_text(title)
        note = job["reason"] if status in ("Waiting", "Queued", "Ready") or other else status
        if not other and status in ("Waiting", "Queued", "Ready"):
            if job.get("chatHold"):
                note = job["chatHold"] + " · Manual start"
            elif job.get("waitForRelease"):
                note = job["reason"]
            elif not job["auto"] and not job.get("once"):
                note = "Manual start · " + ("Select Run once" if enabled else "Enable queue, then select Run once")
        if job.get("waitReason") and (job["auto"] or job.get("once") or status == "Staged"):
            note = job["waitReason"]
        if status == "Paused":
            note = ("Manual review only · starts locked" if job.get("ownerHold") else
                    "Paused · choose Run once when you’re ready")
        display, evidence = task_stats.display_status(job)
        if status == "Done" or task_stats.needs_review(display):
            note = "  ·  ".join(filter(None, (display, evidence)))
        if job.get("pauseAfter"):
            note = "Pausing after this turn"
        elif job.get("question"):
            note = "Answer the pending question to continue"
        elif job.get("waitingSince"):
            note = "Waiting for approval"
        elif display in ("Blocked", "Awaiting testing"):
            if status not in ("Waiting", "Queued", "Ready"):
                note += " · Review the task report"
        elif job.get("webCheck") and status not in ("Done", "Paused"):
            note += " · Browser check"
        if job.get("limitReason"):
            note = job["limitReason"] + "   ·   Review limits"
        if job.get("waitDetail") and display != "Blocked" and "Manual start" not in note and "Run once" not in note:
            note += "   ·   " + job["waitDetail"]
        if shared := task_stats.shared_label(job):
            note += "   ·   " + shared
        if job.get("teamWorkers"):
            note = f"{job['teamWorkers']} workers · Review the team and budget or choose More → Use one agent."
            self.run.setEnabled(False)
            self.auto.setEnabled(False)
        if job.get("reviewTeam"):
            note = "On hold for the agent team · review its report or close the batch"
            for control in (self.run, self.auto, self.pause, self.rule, self.model, self.assign, self.remove, self.limits):
                control.setEnabled(False)
        # Never bury a prompt for approval or the reason work is waiting
        # behind three live counters. The full details remain accessible.
        detail = "   ·   ".join(filter(None, (note, limits)))
        visible = limits if limits and note == status and status in ("Running", "Paused", "Done") else note
        if job.get("timeDetail"):
            detail += "\n" + job["timeDetail"]
        self.run.setToolTip(detail)
        self.reason.update_text(visible if limits else note + "   ·   " + job["folder"],
                                detail + "\n" + job["folder"])
        self.show_log()

    def assign_project(self, job=None):
        job = job or self.selected
        if job:
            self.home.dialog(AssignProject, job)

    def open_chat_link(self):
        job = self.selected
        if job and job.get("linkedChat"):
            self.home.open_chat(thread=job["linkedChat"])
            self.home.chat.queue_options(job, opening=True)

    def open_project_link(self):
        job = self.selected
        if job and job.get("linkedProject"):
            self.home.open_project(job["linkedProject"])

    def open_linked(self, *_):
        job = self.selected
        if not job:
            return
        if job.get("linkedChat"):
            self.open_chat_link()
        else:
            self.open_project_link()

    def show_log(self):
        j = self.selected
        state = self.home.state
        lines = [event_text(e) for e in state["events"] if e["job"] == j["id"]]
        if not lines or (j.get("ownerHold") and not any(j["prompt"] in line for line in lines)):
            lines.insert(0, j["prompt"])
        stream = state.get("streams", {}).get(j["id"], "" if "streams" in state else state["live"])
        if j["state"] == "Running" and stream:
            lines.append(stream)
        update_output(self.output, "\n\n".join(lines[-45:]), end=True)

    def full_history(self):
        self.home.go(2)
        self.home.activity.which.select(self.selected["id"] if self.selected else "")

    def rules(self):
        j = self.selected
        candidates = [r for r in self.home.dashboard.projects if r["profile"] == j["profile"]
                      and j["folder"] in r["folders"]]
        found = next((r for r in candidates if r["key"] == j.get("linkedProject")),
                     candidates[0] if len(candidates) == 1 else None)
        if not found and j["profile"] in self.home.state["catalog"]:
            # The project link is independent of the actual folder policy.
            state = self.home.state
            rows = indexed_rows(j["profile"], state["catalog"][j["profile"]], state["settings"], state["jobs"])
            found = next((p for p in rows if any(t["id"] == j["id"] for t in p["jobs"])), None)
        if found:
            self.home.dialog(Rules, found, j["folder"])
        else:
            message(self, "Project unavailable", "Refresh the project list or connect the matching profile.")

    def single_agent(self,job):
        import task_control
        if self.home.change("single_agent",id=job["id"],expected=task_control.revision(job)):
            self.home.note("One agent selected for this task. Use Run once to start.")

    def act(self, operation):
        job = self.selected
        if not job:
            return
        if operation == "remove" and not message(self, "Remove this task from the queue?",
                "Activity and its Codex chat will remain on this computer.", "Remove", danger=True):
            return
        if operation == "run" and job["state"] == "Review" and not message(self, "Resume after review?",
                "Check the latest chat and any changes first. This lets Codex continue from the latest turn.",
                "Run once"):
            return
        if operation == "auto" and job["state"] == "Running":
            pending = job.get("nextSettings", {})
            turning_on = not pending.get("auto", job["auto"])
            if turning_on and not message(self, "Enable automatic resume after this turn?",
                    "The queue can continue when allowance is available, using this task’s allowance settings.",
                    "Enable auto"):
                return
            import task_control
            change = dict(auto=turning_on, expected=task_control.revision(job))
            if not turning_on:
                change["unattended"] = False
            self.home.change("configure", id=job["id"], **change)
            return
        if operation in ("up", "down", "remove"):
            try:
                self.home.chat.undo.queue(operation, job["id"])
            except (OSError, ValueError) as exc:
                message(self, "Could not complete the action", str(exc))
            return
        self.home.change(operation, id=job["id"])


class Activity(QWidget):
    def __init__(self, home):
        super().__init__()
        self.home = home
        self.last = self.last_log = None
        body = col(self, gap=10)
        self.which = Combo("Filter task")
        self.which.currentIndexChanged.connect(self.update_log)
        self.search = line("Find in activity")
        self.search.textChanged.connect(self.update_log)
        self.latest = button("Latest", self.scroll_end)
        self.jump = button("● Running", self.show_running, "link")
        self.jump.setAccessibleName("Filter activity by the running task")
        self.jump.hide()
        body.addLayout(row(label("Activity", "heading"), self.jump, 1, (self.which, 2), (self.search, 2), self.latest))
        self.output = text_area("When you queue a task, its instructions, actions and replies appear here.", read=True)
        from context_menus import readout
        readout(self.output, self.output_actions)
        body.addWidget(self.output, 1)
        body.addWidget(label("Showing up to 750 local events, including removed tasks.", "muted"))

    def output_actions(self, menu):
        menu.addAction("Find in activity", self.search.setFocus)
        menu.addAction("Latest", self.latest.click)
        ident = self.which.currentData()
        if ident:
            def show():
                if ident == self.which.currentData() and any(j["id"] == ident for j in self.home.state["jobs"]):
                    self.home.go(1)
                    self.home.queue.select_job(ident)
            menu.addAction("Open in queue", show)

    def show_running(self):
        ids = [j["id"] for j in self.home.state["jobs"] if j["state"] == "Running"]
        if ids:
            current = self.which.currentData()
            self.which.select(ids[(ids.index(current) + 1) % len(ids)] if current in ids else ids[0])
            self.which.setFocus()

    def scroll_end(self):
        bar = self.output.verticalScrollBar()
        bar.setValue(bar.maximum())

    def refresh(self, state):
        jobs = [(j["id"], ("● Running · " if j["state"] == "Running" else "") + j["title"])
                for j in state["jobs"]]
        if jobs != self.last:
            running = next((j for j in state["jobs"] if j["state"] == "Running"), None)
            self.jump.setVisible(bool(running))
            self.jump.setToolTip("Filter activity · " + running["title"] if running else "")
            self.which.fill([("", "All activity"), *jobs], self.which.currentData())
            self.last = jobs
        self.update_log()

    def update_log(self, *_):
        state = self.home.state
        streams = state.get("streams", {})
        selected = self.which.currentData()
        if selected:
            live = streams.get(selected, "" if "streams" in state else state["live"])
        elif len(streams) > 1:
            live = "\n\n".join(j["title"] + "\n" + streams[j["id"]] for j in state["jobs"]
                                if streams.get(j["id"]))
        else:
            live = state["live"]
        key = (state["events"][-1:] if state["events"] else [], live, selected, self.search.text())
        if self.last_log == key:
            return
        self.last_log = key
        _, stream, job_id, query = key
        lines = [event_text(e) for e in state["events"] if not job_id or job_id == e["job"]]
        if stream and (not job_id or any(j["id"] == job_id and j["state"] == "Running" for j in state["jobs"])):
            lines.append(stream)
        if query:
            lines = [s for s in lines if query.casefold() in s.casefold()]
        update_output(self.output, "\n\n".join(lines), end=True)
