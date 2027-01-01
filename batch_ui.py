"""One project-scoped review shared by Queue, Projects, Roadmap and Settings."""
from PySide6.QtWidgets import QCheckBox

import batch_defaults as defaults
import inventory
import queue_policy
import roadmap
from model_ui import ModelPicker
from models import SPEED_NAMES
from queue_selection import TaskChoices
from ui_parts import Combo, Dialog, button, label, row


def agent_choices():
    return [(1, "Single agent")] + [(n, f"{n} workers") for n in range(2,roadmap.MAX_TEAM+1)]


def project_key(job):
    return job.get("queueOwner") or job.get("linkedProject") or job.get("queueProject") or ""


def available(home, key):
    settings = home.state["settings"]
    return (bool(key) and key.startswith(settings["profile"] + "/")
            and key not in settings.get("hiddenProjects", ())
            and any(p["key"] == key and inventory.assignment(p) for p in home.dashboard.projects))


def open_defaults(home, key="", selected=None, outside=()):
    return home.dialog(BatchDefaults, key, selected, outside)


def describe(job, *, review=True):
    speed = SPEED_NAMES.get(job.get("speed",""), "Unavailable")
    workers = job.get("teamWorkers") if review else None
    return " · ".join(filter(None,(job.get("selectedModel") or "Codex default", job.get("effort"), "Speed " + speed,
                                    f"{workers} workers · Review first" if workers else "")))


def summary(prefs):
    if not prefs:
        return ""
    workers = prefs["workers"]
    return " · ".join(filter(None, (prefs["model"] or "Codex default", prefs["effort"],
                                   "Speed " + SPEED_NAMES[prefs["speed"]],
                                   f"{workers} workers" if workers>1 else "Single agent")))


class BatchDefaults(Dialog):
    def __init__(self, home, key="", selected=None, outside=()):
        super().__init__(home, "Set batch defaults", 610, "Save defaults")
        self.home, self.snapshot = home, home.state
        self.selected, self.outside = selected, outside
        settings = self.snapshot["settings"]
        self.profile = settings["profile"]
        rows = inventory.project_rows(self.snapshot)
        self.projects = {p["key"]:p for p in rows if p["profile"] == self.profile and inventory.assignment(p)
                         and p["key"] not in settings.get("hiddenProjects", ()) and (not key or key == p["key"])}
        screen = self.screen().availableGeometry()
        self.resize(min(725,screen.width()-40),min(644,screen.height()-52))
        self.project = Combo("Project for batch defaults",
                             [(k,p["name"],"\n".join(p["folders"])) for k,p in self.projects.items()], key)
        self.project.setEnabled(len(self.projects)>1)
        self.reset_btn = button("Reset defaults", self.reset, "link",
                                "Clear future preferences and leave existing tasks as they are")
        self.body.addLayout(row(label("Project","subhead"),(self.project,1),self.reset_btn))
        self.model = ModelPicker()
        self.body.addWidget(self.model)
        self.workers = Combo("Agents per task",agent_choices(),1)
        self.future = QCheckBox("Use for future tasks in this project")
        self.future.setChecked(True)
        self.body.addLayout(row(label("Agents per task","subhead"),self.workers,1,self.future))
        self.description = self.hint("")
        self.count = label("", "tag")
        self.all_btn = button("Select all",lambda:self.mark(True),"link")
        self.clear_btn = button("Clear",lambda:self.mark(False),"link")
        self.body.addLayout(row(label("Current tasks","subhead"),self.count,1,self.all_btn,self.clear_btn))
        self.items = TaskChoices("Current tasks to update")
        self.body.addWidget(self.items,1)
        self.item_menu(self.items,self.all_btn,self.clear_btn,noun="task")
        self.notice = self.hint("Only checked tasks change. Billing, approvals, limits and edit access stay the same.")
        self.jobs = []
        self.loading = False
        self.project.currentIndexChanged.connect(self.load_project)
        self.workers.currentIndexChanged.connect(self.load_tasks)
        self.items.itemChanged.connect(self.summary)
        self.future.toggled.connect(self.summary)
        for combo in (self.model.model,self.model.effort,self.model.speed):
            combo.currentIndexChanged.connect(self.summary)
        self.load_project()

    def load_project(self,*_):
        key = self.project.currentData()
        self.loading = True
        self.previous = defaults.read(self.snapshot["settings"],key)
        self.jobs = self.projects.get(key,{}).get("jobs",[])
        self.tokens = [queue_policy.selection_token(j,self.snapshot["settings"],owner=key) for j in self.jobs]
        self.model.refresh(self.snapshot,initial=self.previous)
        self.workers.select(self.previous["workers"])
        self.future.setChecked(True)
        self.items.clear()
        self.loading = False
        self.load_tasks()

    def load_tasks(self,*_):
        if self.loading:
            return
        project = self.projects.get(self.project.currentData())
        checked = ({self.jobs[i]["id"] for i in self.items.checked_rows()}
                   if self.items.count() else self.selected)
        self.items.blockSignals(True)
        self.items.clear()
        self.eligible = 0
        workers = self.workers.currentData() or 1
        for job in self.jobs:
            reason = defaults.skip(job,self.snapshot["settings"])
            if not reason and workers>1:
                reason = defaults.team_problem(self.home.ws, job, project, workers)
            if not reason:
                self.eligible += 1
            title = " ".join(job["title"].splitlines())
            if job["id"] in self.outside:
                title = "Outside filter · " + title
            detail = "Skipped · " + reason if reason else describe(job)
            self.items.add_choice(title + "\n" + detail,
                                  None if reason else checked is None or job["id"] in checked)
        self.items.blockSignals(False)
        self.items.setVisible(bool(self.jobs))
        self.summary()

    def mark(self,checked):
        self.items.mark_all(checked)
        self.summary()

    def reset(self):
        self.model.refresh(self.snapshot,initial=defaults.empty())
        self.workers.select(1)
        self.future.setChecked(True)
        self.mark(False)

    def summary(self,*_):
        if self.loading:
            return
        workers = self.workers.currentData() or 1
        selected = len(self.items.checked_rows())
        skipped = len(self.jobs)-self.eligible
        self.count.setText(f"{selected} selected" + (f" · {skipped} skipped" if skipped else ""))
        self.all_btn.setEnabled(selected < self.eligible)
        self.clear_btn.setEnabled(bool(selected))
        self.save_btn.setText("Save defaults" if self.future.isChecked() else "Apply to selected")
        self.save_btn.setEnabled(bool(self.project.currentData() and (selected or self.future.isChecked())))
        description = ("Single tasks keep their start settings. Tasks waiting for team review stay held for manual start."
                       if workers==1 else
                       f"One lead and {workers} workers per eligible task. Tasks wait for team and budget review. "
                       f"Max running stays at {self.snapshot['settings']['maxRunning']}.")
        if self.model.speed.currentData() in ("priority","ultrafast"):
            description += " Faster speeds can use more Codex allowance."
        self.description.setText(description if self.projects else "Add a project in this profile to save defaults.")

    def apply(self):
        values = dict(defaults.empty(), **self.model.value(), workers=self.workers.currentData())
        selection = [self.tokens[i] for i in self.items.checked_rows()]
        self.home.ws.change(dict(op="batch_defaults",key=self.project.currentData(),values=values,
                                 previous=self.previous,selection=selection,future=self.future.isChecked()))
        note = "Project defaults saved" if self.future.isChecked() else "Task settings saved"
        self.home.note(note + f" · {len(selection)} current tasks")
