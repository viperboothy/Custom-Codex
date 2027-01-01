"""Review a single queue request as a bounded, project-local agent team."""
from PySide6.QtWidgets import QTabWidget
import queue_policy
import roadmap
from roadmap_work import fit, short_label, _tokens
from task_panel import page, tick, spin, hint
from ui_parts import Combo, Dialog, label, line, panel, row, text_area


# Suggested scopes are editable. Workers have no write access by default.
DUTIES = (
    ("Scope", "Trace the affected code and requirements. Identify the smallest safe change."),
    ("Verification", "Review the tests and identify missing checks and concrete failure cases."),
    ("Compatibility", "Check upgrade, compatibility and rollback risks."),
    ("Usability", "Check navigation, accessibility and smaller screens."),
    ("Reliability", "Review cancellation, error handling and recovery."),
    ("Performance", "Identify repeated work and likely resource bottlenecks."),
    ("Documentation", "Check instructions, examples and release notes against the request."),
    ("Integration", "Review dependencies, interfaces and integration risks."),
)


class SplitTask(Dialog):
    def __init__(self, home, job):
        super().__init__(home, "Split into agents", 640, "Create team")
        self.home, self.job = home, job
        self.ids = []
        self.expected = queue_policy.selection_token(job, home.state["settings"],
                                                     owner=job.get("queueProject") or "")
        self.projects = {
            p["key"]: p for p in home.dashboard.projects
            if p["profile"] == job["profile"] and job["folder"] in p["folders"]
            and (not job.get("projectId") or job["projectId"] == p.get("projectId"))
        }
        fit(self, 740, 680)
        self.body.addWidget(short_label(job["title"], "brand"))
        tabs = self.tabs = QTabWidget()
        tabs.setAccessibleName("Review queue team")
        self.body.addWidget(tabs,1)
        setup = page(tabs, "Team and budget")
        setup.addWidget(hint("A lead plans the work. Review the assignments before workers start. "
                             "The lead combines their reports into one result. This replaces the single task."))
        self.project = Combo("Team project", [(k,p["name"],job["folder"]) for k,p in self.projects.items()],
                             job.get("linkedProject") or job.get("queueProject"))
        setup.addLayout(row(label("Project","subhead"), (self.project,1)))
        self.number = spin("Number of workers",2,roadmap.MAX_TEAM,2)
        limit = home.state["settings"]["maxRunning"]
        self.parallel = spin("Concurrent workers",1,2,min(2,limit))
        self.tokens = _tokens(job.get("limitTokens",0))
        self.tokens.setSpecialValueText("Set a limit")
        if job.get("limitTokens"):
            self.tokens.setMaximum(job["limitTokens"])
        setup.addLayout(row(label("Workers","subhead"),self.number,1,label("Concurrent","subhead"),self.parallel))
        setup.addLayout(row(label("Combined Codex tokens","subhead"),1,self.tokens))
        self.summary = hint("")
        setup.addWidget(self.summary)
        setup.addWidget(label("Original request","subhead"))
        brief = text_area("Original queue request",read=True)
        brief.setPlainText(roadmap.team_request(job))
        brief.setMinimumHeight(90)
        setup.addWidget(brief,1)
        roles = page(tabs,"Assignments")
        roles.addWidget(hint("Edit the suggested duties here. Readers can inspect one folder together. "
                             "Editors with overlapping folders take turns. Give editors independent folders for parallel changes."))
        self.workers = []
        for i,(title,task) in enumerate(DUTIES,1):
            card, fields = panel("inset",pad=10)
            role = line(f"Worker {i} name")
            role.setMaxLength(48)
            role.setText(title)
            folder = Combo(f"Worker {i} folder")
            write = tick("Allow edits")
            write.setAccessibleName(f"Allow worker {i} to edit files")
            work = line(f"Worker {i} assignment")
            work.setMaxLength(600)
            work.setText(task)
            fields.addLayout(row((role,2),(folder,3),write))
            fields.addWidget(work)
            self.workers.append((card,role,work,folder,write))
            roles.addWidget(card)
            write.toggled.connect(self.update_review)
            work.textChanged.connect(self.update_review)
            role.textChanged.connect(self.update_review)
        roles.addStretch(1)
        self.auto = tick("Start the lead now and continue automatically after my review")
        self.auto.setEnabled(home.state["settings"]["enabled"])
        self.body.addWidget(self.auto)
        self.hint("Included Codex usage only. Individual approvals stay on. No paid fallback or desktop access.")
        self.number.valueChanged.connect(self.update_review)
        self.parallel.valueChanged.connect(self.update_review)
        self.tokens.valueChanged.connect(self.update_review)
        self.auto.toggled.connect(self.update_review)
        self.project.currentIndexChanged.connect(self.populate)
        self.populate()
        self.cancel_btn.setDefault(True)
        self.cancel_btn.setFocus()

    def populate(self, *_):
        project = self.projects.get(self.project.currentData(),{})
        for _,_,_,folder,_ in self.workers:
            folder.fill(project.get("folders",()),self.job["folder"])
        self.update_review()

    def update_review(self, *_):
        count = self.number.value()
        self.parallel.setMaximum(count)
        for i,(card,*_) in enumerate(self.workers):
            card.setVisible(i<count)
        limit = self.home.state["settings"]["maxRunning"]
        per = self.tokens.value()//(count+2)
        edit = sum(w.isChecked() for *_,w in self.workers[:count])
        self.summary.setText(f"{per:,} tokens each across {count+2} turns, including both lead turns. "
            f"Up to {min(self.parallel.value(),limit)} workers at once with Queue → Max running set to {limit}. "
            + (f"{edit} workers can edit files." if edit else
               "All workers are read-only. Choose Allow edits on Assignments for development."))
        why = roadmap.split_hold(self.home.ws,self.job)
        if not why and not self.project.currentData():
            why = "Choose Assign project… first and add the working folder to a project in this profile."
        self.error.setText(why)
        self.error.setVisible(bool(why))
        self.save_btn.setEnabled(not why and per>0 and all(n.text().strip() and w.text().strip()
                                 for _,n,w,_,_ in self.workers[:count]))
        self.save_btn.setText("Create team and start lead" if self.auto.isChecked() else "Create team · Manual")

    def apply(self):
        roles = [dict(role=name.text(),work=task.text(),folder=folder.currentData(),readOnly=not edit.isChecked(),
                      model=self.job.get("selectedModel",""))
                 for _,name,task,folder,edit in self.workers[:self.number.value()]]
        self.ids = roadmap.split_task(self.home.ws,self.project.currentData(),self.job["id"],self.expected,
                                     roles,self.parallel.value(),self.tokens.value(),self.auto.isChecked())
        self.home.note("Team created. Review the lead’s plan in Projects → Roadmap and goals.")
