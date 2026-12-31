"""Reviewed milestones, project instructions and editable project starter plans."""
from copy import deepcopy
from pathlib import Path
import time

from task_control import text_field
from project_spend import key

TEMPLATES = {
    "web": ("Website", "Plan the site structure, accessibility requirements and responsive layouts.", [
        "Confirm the target audience, pages and acceptance criteria",
        "Implement the main page and navigation",
        "Check desktop, tablet and phone layouts and keyboard access",
        "Verify forms, routes and release instructions"]),
    "desktop": ("Desktop application", "Plan the main desktop workflows and supported operating systems.", [
        "Confirm user workflows, platform requirements and data locations",
        "Implement the main window, settings and error handling",
        "Test clean launch, restart, recovery and accessibility",
        "Prepare local installers and document platform checks"]),
    "game": ("Game", "Outline an original playable prototype and input scheme.", [
        "Define the objective, controls and win or lose conditions",
        "Build a playable loop with original assets",
        "Test input, saving and performance on target devices",
        "Review asset licences and prepare a local build"]),
    "repository": ("Existing repository", "Inspect the existing project and propose a change plan before editing.", [
        "Read the project instructions and identify the build and test commands",
        "Record the current test baseline and known failures",
        "Implement the reviewed change while preserving unrelated work",
        "Re-run the relevant tests and update the release notes"]),
}
CRITERIA = [("build", "Build verified on target platforms"),("tests", "Required tests passed"),
            ("docs","Documentation and release notes reviewed"), ("issues","Known issues reviewed and accepted")]


def data(settings, job):
    return settings.get("releasePlans",{}).get(key(job), {})


def lines(settings, job, jobs):
    plan = data(settings, job)
    name = plan.get("active")
    if not name:
        return []
    item = plan["milestones"][name]
    result = ["", "MILESTONE   ·   " + name]
    for token, title in CRITERIA:
        result.append(("[x]  " if item.get(token) else "[ ]  ")+title)
    if item.get("notes"):
        result.append("Notes   ·   " + item["notes"])
    selected = [j for j in jobs if j.get("milestone")==name]
    pending = sum(j["state"]!="Done" or j.get("testFailed") or j.get("webFailed") for j in selected)
    if selected:
        result.append(f"Linked tasks   ·   {len(selected)-pending}/{len(selected)} complete")
    if pending:
        result.append("Release blocked by incomplete or failed tasks.")
    elif all(item.get(token) for token, _ in CRITERIA):
        result.append("Manual review complete. Confirm the build being distributed matches the tested revision.")
    else:
        result.append("Finish the release review in Milestones.")
    return result


def save(ws, job, name, notes, checks, instructions, expected):
    name = text_field(name,65,"milestone")
    notes = text_field(notes,3500,"release notes")
    instructions = text_field(instructions,6000,"project instructions")
    if name and not name.isprintable():
        raise ValueError("Use a single line for the milestone name.")
    if not name and (notes or any(checks.values())):
        raise ValueError("Name the milestone before adding release checks.")
    with ws.lock:
        if (ws.closing or ws.account_changed or ws.deleting or job["profile"]!=ws.settings["profile"]
                or str(Path(job["folder"]).resolve(strict=True)) != job["folder"]
                or data(ws.settings,job) != expected):
            raise ValueError("Project changed. Reopen Project health to review it.")
        fresh = deepcopy(expected)
        fresh.update(active=name, instructions=instructions)
        if name:
            milestones=fresh.setdefault("milestones",{})
            if len(milestones)>=100 and name not in milestones:
                raise ValueError("This folder already has 100 milestones.")
            milestones[name]={k:checks.get(k) is True for k,_ in CRITERIA}
            milestones[name].update(notes=notes,time=time.time())
        store=ws.settings.setdefault("releasePlans",{})
        old=store.get(key(job))
        store[key(job)]=fresh
        try:
            ws.save()
        except OSError:
            if old is None:
                store.pop(key(job),None)
            else:
                store[key(job)]=old
            raise
        ws.catalog_revision+=1
        return deepcopy(fresh)


class Milestones:
    def __init__(self,health,body):
        from PySide6.QtWidgets import QCheckBox
        from ui_parts import Combo,button,label,line,row,text_area
        self.health=health
        self.expected=deepcopy(data(health.ws.settings,health.job))
        self.choose=Combo("Saved milestones")
        self.name=line("Name, for example Dev 23, Beta or 2.0 RC1")
        self.name.setMaxLength(65)
        self.notes=text_area("Known issues, evidence, tested build and next steps…")
        self.notes.setMinimumHeight(72)
        self.fields={name:QCheckBox(text) for name,text in CRITERIA}
        body.addLayout(row(label("Milestone","subhead"),(self.choose,1)))
        body.addWidget(self.name)
        body.addWidget(label("Record your review for this build. Linked task test failures also appear in Overview.",
                             "muted",wrap=True))
        for box in self.fields.values():
            body.addWidget(box)
        body.addWidget(self.notes,1)
        self.instructions=text_area("Optional instructions for every future Chat and Queue turn in this exact folder…")
        self.instructions.setMinimumHeight(84)
        self.instructions.setPlainText(self.expected.get("instructions",""))
        body.addWidget(label("Project instructions","subhead"))
        body.addWidget(self.instructions,1)
        body.addWidget(label("Saving sends these instructions with future messages in this folder, including automatic "
                             "tasks. Keep credentials out. No permissions are granted.","muted",wrap=True))
        self.status=label("","positive")
        self.apply=button("Save milestone and instructions",self.save,"primary")
        body.addLayout(row((self.status,1),self.apply))
        self.choose.currentIndexChanged.connect(self.load)
        self.refresh()

    def refresh(self):
        values=[("","New milestone")]+[(n,n) for n in self.expected.get("milestones",{})]
        self.choose.fill(values,self.expected.get("active",""))
        self.load()

    def load(self,*_):
        current=self.choose.currentData()
        self.name.setText(current or "")
        row=self.expected.get("milestones",{}).get(current,{})
        self.notes.setPlainText(row.get("notes",""))
        for k,w in self.fields.items():
            w.setChecked(row.get(k,False))
        self.status.clear()

    def save(self):
        try:
            self.expected=save(self.health.ws,self.health.job,self.name.text(),self.notes.toPlainText(),
                               {k:v.isChecked() for k,v in self.fields.items()},self.instructions.toPlainText(),
                               self.expected)
        except (OSError,ValueError) as exc:
            self.health.fail(exc)
            return
        self.health.error.hide()
        self.refresh()
        self.status.setText("Saved for this folder")
