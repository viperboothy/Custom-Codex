"""Native queue monitor and local diagnostics. Performance sampling stops when hidden."""
from collections import Counter
import json
import platform
import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QFileDialog, QInputDialog, QListWidget, QListWidgetItem, QTabWidget, QWidget
from chat_tools_ui import save_bytes
from codex_bridge import daemon
from locations import VERSION
from routing import balance
import project_spend
import task_limits
from task_archive import is_archived
import system_usage
from system_usage import bytes_text
from task_stats import display_status, durations, elapsed, forecast, needs_review, report, spend, stale, stamp
from ui_parts import (Combo, Dialog, StatusLink, button, clipped, col, label, panel, row, text_area, update_output,
                      now_text, message)


def diagnostics(state):
    """Allowlist counts. No paths, environment, command line, chat text or account identifiers."""
    jobs = state["jobs"]
    return {"version":VERSION, "os":platform.system(), "cpu":platform.machine(),
            "python":platform.python_version(), "sampled":int(time.time()),
            "task_states":dict(Counter(j["state"] for j in jobs)), "pending_requests":len(state["approvals"]),
            "profiles":len(state["catalog"]), "scan_warnings":len(state["catalogErrors"]),
            "queue_enabled":state["settings"]["enabled"], "allowance_readable":bool(state["limits"]),
            "running_checklists":sum(bool(j.get("continuous")) and j["state"]=="Running" for j in jobs),
            "failed_web_checks":sum(bool(j.get("webFailed")) for j in jobs),
            "failed_project_tests":sum(bool(j.get("testFailed")) for j in jobs),
            "recovery_reviews":sum(bool(j.get("recovered")) for j in jobs)}


def cards(parent, names):
    out = []
    strip = row(gap=9)
    parent.addLayout(strip)
    for name in names:
        card, body = panel("card", gap=5, pad=(12,10,12,13))
        body.addWidget(label(name,"eyebrow"))
        value = StatusLink("brand") if name == "STATUS" else label("—","brand")
        clipped(value, "—")
        body.addWidget(value)
        strip.addWidget(card,1)
        out.append(value)
    return out


class Monitor(Dialog):
    sampled = Signal(object)

    def __init__(self, home, ident="", tab=0):
        super().__init__(home,"Monitor",730,action=None)
        self.home=home
        self.profile=home.ws.settings["profile"]
        self.resize(902,min(685,self.screen().availableGeometry().height()-50))
        self.sampling=False
        self.counters=None
        self.next_sample=0
        self.sampled.connect(self.receive)
        self.jobs=Combo("Select a task")
        self.selected=ident
        self.find=button("Open in Queue", self.goto,"compact")
        self.settings=button("Task settings",self.configure,"compact")
        self.body.addLayout(row((self.jobs,1),self.find,self.settings))
        self.tabs=QTabWidget()
        self.tabs.setAccessibleName("Monitor views")
        self.body.addWidget(self.tabs,1)
        body=self.page("Live")
        self.summary=cards(body,["STATUS","ACTIVE TIME","WAITING","CODEX LEFT"])
        self.eta=label("","muted")
        body.addWidget(self.eta)
        self.progress=label("","positive")
        clipped(self.progress,"")
        body.addWidget(self.progress)
        rail=row(gap=14)
        body.addLayout(rail,1)
        left=col(gap=7)
        left.addWidget(label("Latest activity","subhead"))
        self.activity=text_area("Choose a task to see its timeline.",read=True)
        left.addWidget(self.activity,1)
        rail.addLayout(left,3)
        right=col(gap=7)
        self.attention_label=label("Needs attention","subhead")
        right.addWidget(self.attention_label)
        self.attention=QListWidget()
        self.attention.setAccessibleName("Tasks to review")
        self.attention.itemClicked.connect(self.jump)
        right.addWidget(self.attention,1)
        self.approvals=button("Review requests",self.review,"compact")
        import context_menus
        context_menus.bind(self.attention, self.issue_menu)
        right.addWidget(self.approvals)
        rail.addLayout(right,2)
        self.cost=label("","muted",wrap=True)
        body.addWidget(self.cost)
        body=self.page("Report")
        self.detail=text_area("No task selected.",read=True)
        body.addWidget(self.detail,1)
        self.confirm=button("Confirm cost…",self.confirm_spend,"compact")
        self.export_btn=button("Export report…",self.export,"primary")
        self.saved=button("Last saved report",self.last_report,"link")
        body.addLayout(row(self.saved,1,self.confirm,self.export_btn))
        body.addWidget(label("Review task names, file paths and project details before sharing.","muted",wrap=True))
        body=self.page("Resources")
        self.resource=cards(body,["PC MEMORY","CPU","APP + CHILDREN","DISK FREE"])
        self.sort=Combo("Resource order",[("ram","Most memory"),("cpu","Most CPU"),("family","Custom Codex and children")])
        self.sort.currentIndexChanged.connect(self.show_resources)
        self.sample_time=label("Reading local counters…","muted")
        body.addLayout(row((self.sort,1),(self.sample_time,1)))
        self.processes=QListWidget()
        self.processes.setAccessibleName("Local process names, memory use and CPU use")
        body.addWidget(self.processes,1)
        body.addWidget(label("Only process names and counters are read. Child processes include helpers and builds. "
                             "Memory shared by multiple processes can be counted more than once. macOS CPU is a "
                             "time average. Samples stay in this window.","muted",wrap=True))
        body=self.page("Notifications")
        self.alerts=text_area("No alerts yet.",read=True)
        body.addWidget(self.alerts,1)
        body.addWidget(label("Latest 200 alerts for this account, filtered to this profile. "
                             "Read approval decisions in Approvals.","muted",wrap=True))
        body=self.page("Diagnostics")
        body.addWidget(label("Shareable technical summary","subhead"))
        body.addWidget(label("This local report contains version information, feature status and counts. "
                             "It excludes file paths, project and process names, keys and chats.","muted",wrap=True))
        self.tech=text_area("Technical summary",read=True)
        body.addWidget(self.tech,1)
        body.addLayout(row(1,button("Save diagnostics…",lambda:self.save("Custom Codex diagnostics.json",
                       self.tech.toPlainText(), "JSON (*.json)"),"primary")))
        self.tabs.setCurrentIndex(tab)
        self.tabs.currentChanged.connect(self.refresh)
        self.jobs.currentIndexChanged.connect(self.changed)
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(900)
        self.finished.connect(self.timer.stop)
        self.refresh()

    def page(self, title):
        page=QWidget()
        page.setObjectName("tabPage")
        self.tabs.addTab(page,title)
        return col(page,pad=15,gap=10)

    def changed(self,*_):
        self.selected=self.jobs.currentData() or ""
        self.refresh()

    def issue_menu(self, menu, index):
        key = index.data(Qt.ItemDataRole.UserRole)
        if key:
            menu.entry("Show in monitor", lambda: self.jobs.select(key))
            menu.entry("Open task status", lambda: self.open_status(key))
            menu.copy("Copy issue", index.data())
        menu.link(self.approvals)

    def jump(self,item):
        key=item.data(Qt.ItemDataRole.UserRole)
        if key:
            self.jobs.select(key)

    def goto(self):
        self.home.go(1)
        self.home.queue.select_job(self.selected)
        self.accept()

    def open_status(self, ident):
        from status_ui import open_status
        self.accept()
        open_status(self.home, ident)

    def review(self):
        from approval_ui import ApprovalCentre
        self.home.dialog(ApprovalCentre)

    def configure(self):
        from model_ui import TaskModel
        if self.job:
            self.home.dialog(TaskModel,self.job)
            self.refresh()

    def save(self,name,value,types="Text file (*.txt)"):
        dest,_=QFileDialog.getSaveFileName(self,"Save local report",name,types)
        if dest:
            try:
                save_bytes(dest,(value+"\n").encode())
            except (OSError,ValueError) as exc:
                message(self,"Could not save report",str(exc))

    def export(self):
        self.save("Development report.txt",self.detail.toPlainText())

    def last_report(self):
        from ui_parts import ReadDialog
        if self.job and self.job.get("lastReport"):
            ReadDialog(self,"Last saved report",self.job["lastReport"]).exec()

    def confirm_spend(self):
        j=self.job
        if not j:
            return
        dollars,ok=QInputDialog.getDouble(self,"Confirm this task’s cost",
            "Enter the full provider total for this task in USD. This sets its spending estimate. "
            "Folder limits and organisation reports stay separate.",j.get("spentMicros",0)/1e6,0,1e6,6)
        if ok and message(self,"Use this total?",f"USD {dollars:.6f} · {j['title']}\n"
                          "A lower total can allow an eligible automatic task to run again.","Confirm"):
            self.home.change("task_spend",id=j["id"],dollars=dollars)
            self.refresh()

    def refresh(self,*_):
        s=self.home.state
        if self.home.ws.closing or self.profile!=s["settings"]["profile"]:
            self.reject()
            return
        jobs=[j for j in s["jobs"] if j["profile"]==self.profile and not is_archived(j)]
        self.jobs.fill([(j["id"],j["title"],display_status(j)[0]+"   ·   "+j["folder"]) for j in jobs] or
                       [("","No tasks in this profile")],self.selected)
        self.selected=self.jobs.currentData()
        self.job=j=next((j for j in jobs if j["id"]==self.selected),None)
        self.find.setEnabled(bool(j))
        self.settings.setEnabled(bool(j and j["state"]!="Done"))
        idx=self.tabs.currentIndex()
        if idx==2:
            if self.isVisible() and time.monotonic()>=self.next_sample and not self.sampling:
                self.sampling=True
                def sample():
                    try:
                        data=system_usage.sample()
                    except Exception:
                        data=None
                    try:
                        self.sampled.emit(data)
                    except RuntimeError:
                        pass
                daemon(sample)
            return
        if idx==4:
            update_output(self.tech,json.dumps(diagnostics(s),indent=2))
            return
        if idx==3:
            entries=[e for e in s["settings"].get("notifications",[]) if e["profile"]==self.profile]
            update_output(self.alerts,"\n\n".join(stamp(e["time"])+"   ·   "+e["kind"]+"   ·   "+e["title"]+
                          "\n"+e["text"] for e in reversed(entries)))
            return
        if idx==1:
            self.confirm.setEnabled(bool(j and j.get("paidTurns") and j["state"]!="Running"))
            self.saved.setEnabled(bool(j and j.get("lastReport")))
            self.export_btn.setEnabled(bool(j))
            update_output(self.detail,report(j,s["events"]) if j else "")
            return
        active,waiting=durations(j) if j else (0,0)
        status=("Approval" if j.get("waitingSince") else "Check activity" if stale(j)
                else display_status(j)[0]) if j else "Idle"
        left=balance(s["limits"])
        for widget,val in zip(self.summary,[status,elapsed(active),elapsed(waiting),
                                            f"{left:g}%" if left is not None else "Checking"]):
            clipped(widget,val)
        self.summary[0].set_action((lambda: self.open_status(j["id"])) if j else None)
        if j:
            self.summary[0].setToolTip("Open task status  ·  " + status)
        clipped(self.eta, forecast(s))
        events=[e for e in s["events"] if j and e["job"]==j["id"]]
        rows=[stamp(e["time"])+"  ·  "+e["kind"]+"\n"+e["text"][:450] for e in events[-60:]]
        stream = s.get("streams", {}).get(j["id"], "" if "streams" in s else s["live"]) if j else ""
        if j and j["state"]=="Running" and stream:
            rows.append("Live output\n"+stream[-720:])
        update_output(self.activity,"\n\n".join(reversed(rows)))
        items=(j.get("approved") or j.get("plan") or []) if j else []
        n=sum(i["status"]=="completed" for i in items)
        current=next((a["step"] for a in items if a["status"]=="inProgress"),"")
        if not current and j and j.get("continuous") and j["state"]=="Running" and n<len(items):
            current=next(a["step"] for a in items if a["status"]!="completed")
        text=(f"{n} of {len(items)} recorded items complete" if items else "No recorded plan")
        clipped(self.progress,text+("   ·   "+current if current else ""))
        flags=[]
        for x in jobs:
            label, detail = display_status(x)
            if x.get("waitingSince"):
                reason = "Approval"
            elif stale(x):
                reason = "No recent activity"
            elif needs_review(label):
                reason = " · ".join(filter(None,(label,detail)))
            elif x["state"]=="Waiting":
                reason = x.get("waitReason") or x.get("reason") or label
            elif x["state"] in ("Review","Failed","Paused"):
                reason = detail or label
            else:
                continue
            flags.append((x["id"],x["title"],reason))
        if getattr(self,"flags",None)!=flags:
            self.flags=flags
            self.attention.clear()
            for ident,title,reason in flags:
                item=QListWidgetItem(title+"\n"+reason,self.attention)
                item.setData(Qt.ItemDataRole.UserRole,ident)
                item.setToolTip(title+" · "+reason)
            if not flags:
                self.attention.addItem("No queue issues to review")
        self.approvals.setText(f"Approvals  ·  {len(s['approvals'])} pending")
        text=""
        if j:
            costs=project_spend.summary(s["settings"],j)
            text=(task_limits.summary(j) or spend(j))+f"\nFolder estimate this month  ·  USD {costs['month']:.4f}"
            if s["api"].get("connected") and s["api"].get("spent") is not None:
                text+=f"    ·    Organisation reported USD {s['api']['spent']:.2f}"
        self.cost.setText(text)

    def receive(self,data):
        self.sampling=False
        self.next_sample=time.monotonic()+3
        self.counters=data
        if data:
            self.show_resources()
        else:
            self.sample_time.setText("Could not read local counters. Retrying…")

    def show_resources(self,*_):
        data=self.counters
        if not data:
            return
        for w,value in zip(self.resource,[bytes_text(data["used"]),f"{data['cpu']:.1f}%",
                                          bytes_text(data["app"]) if data["app"] else "Unavailable",
                                          bytes_text(data["space"])]):
            clipped(w,value)
        self.sample_time.setText(f"{bytes_text(data['total'])} RAM   ·   {stamp(data['at'])}")
        view=self.sort.currentData()
        items=sorted((x for x in data["rows"] if (x[3] or x[0] in data["family"])
                      and (view!="family" or x[0] in data["family"])),
                     key=lambda x:x[4] if view=="cpu" else x[3],reverse=True)
        pos=self.processes.verticalScrollBar().value()
        self.processes.clear()
        for pid,_,name,rss,cpu in items[:60]:
            family="  ·  Custom Codex" if pid in data["family"] else ""
            usage = bytes_text(rss) if rss else "Memory unavailable"
            self.processes.addItem(f"{name}   ·   PID {pid}    |    {usage}    ·    {cpu:.1f}% CPU"+family)
        self.processes.verticalScrollBar().setValue(pos)
