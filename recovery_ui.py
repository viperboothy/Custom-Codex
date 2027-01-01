"""Guided update, verified backups and explicit recovery in the native app."""
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QCheckBox, QDialog, QApplication

from approval_ui import ApprovalCentre
from chat_tools_ui import TaskDialog
import recovery
from ui_parts import button, Combo, Dialog, label, message, now_text, row, text_area, update_output


class UpdateSafely(TaskDialog):
    def __init__(self, home, client, archive):
        super().__init__(home, "Update safely", 650, "Prepare update")
        self.resize(690, min(680,self.screen().availableGeometry().height()-50))
        self.client,self.archive=client,archive
        self.prepared=False
        self.waiting=False
        self.hint("Finish running turns or pause now, verify the saved queue, then restart. "
                  "Previously paused tasks stay paused. No work starts on reopening.")
        self.running=label("","positive",wrap=True)
        self.body.addWidget(self.running)
        self.mode=Combo("Update pause point",[("turn","Finish current turns first"),("now","Pause now")])
        self.requests=button("Approvals",lambda:self.home.dialog(ApprovalCentre),"compact")
        self.body.addLayout(row((self.mode,1),self.requests))
        self.body.addWidget(label("Optional project source checkpoints","subhead"))
        self.folders=QListWidget()
        self.folders.setAccessibleName("Folders to copy before updating")
        self.folders.setMinimumHeight(90)
        self.body.addWidget(self.folders,1)
        choices={}
        for j in self.ws.jobs:
            if j["profile"]==self.profile:
                path=j["folder"]
                choices[path]=choices.get(path,False) or bool(j.get("checkpoint") and j["state"]!="Done")
        for path,selected in sorted(choices.items()):
            item=QListWidgetItem(path,self.folders)
            item.setToolTip(path)
            item.setCheckState(Qt.CheckState.Checked if selected else Qt.CheckState.Unchecked)
        self.hint("Supported source files only. Hidden paths, dependencies, large files and common secrets "
                  "are excluded. The private queue copy includes settings, prompts, conversation links and events.")
        self.log=text_area("Verification results",read=True)
        self.log.setMinimumHeight(105)
        self.body.addWidget(self.log,1)
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(400)
        self.finished.connect(self.timer.stop)
        self.finished.connect(self.release)
        self.refresh()

    def release(self,*_):
        if self.waiting:
            with self.ws.lock:
                self.ws.maintenance=False
                self.ws.refresh=True
                self.ws.wake.set()
                self.waiting=False

    def refresh(self):
        if self.prepared or self.working:
            return
        with self.ws.lock:
            run=self.ws.active
            job=run.job if run else None
            self.requests.setText("Approvals · "+str(len(self.ws.approvals)))
            names = "   ·   ".join(r.job["title"][:55] for r in self.ws.runs)
            self.running.setText((("Finishing" if self.waiting else "Running") + f" ({len(self.ws.runs)})  ·  " +
                                  names[:170]) if job else "No running turn")
            self.mode.setEnabled(bool(run and not job.get("direct") and not self.waiting))
            update_output(self.log,"\n".join(j["state"]+"  ·  "+j["title"] for j in self.ws.jobs)
                          or "No queue tasks. Project settings will still be saved.")
        if self.waiting and not run:
            self.stage()

    def set_busy(self,busy):
        for w in (self.save_btn,self.cancel_btn,self.mode,self.folders,self.requests):
            w.setEnabled(not busy)
        if busy:
            self.running.setText("Checking saved data and signed update…")
        else:
            self.release()

    def apply(self):
        if self.prepared:
            return restart(self.home)
        if self.working or self.waiting:
            return False
        with self.ws.lock:
            runs=self.ws.runs
            if any(r.job.get("direct") for r in runs) or self.ws.media:
                raise ValueError("Finish the direct message or media request first.")
            if self.ws.maintenance or self.ws.deleting:
                raise ValueError("Wait for the active operation to finish.")
        if runs and self.mode.currentData()=="now" and not message(self,"Interrupt all running turns?",
                "Check any partial work before resuming after the update.", "Pause now"):
            return False
        with self.ws.lock:
            if self.ws.runs != runs:
                raise ValueError("The running tasks changed. Review before updating.")
            for run in runs:
                if self.mode.currentData()=="now":
                    self.ws.change(dict(op="pause",id=run.job["id"]))
                elif not run.job.get("pauseAfter"):
                    self.ws.change(dict(op="pause_after",id=run.job["id"]))
            self.ws.maintenance=True
            self.waiting=True
        self.save_btn.setEnabled(False)
        self.mode.setEnabled(False)
        self.folders.setEnabled(False)
        self.cancel_btn.setText("Cancel update")
        self.refresh()
        return False

    def stage(self):
        checked=[self.folders.item(i).text() for i in range(self.folders.count())
                 if self.folders.item(i).checkState()==Qt.CheckState.Checked]
        def work():
            from updates_ui import _guard
            with _guard:
                return recovery.prepare(self.ws,self.client,self.archive,checked)
        self.work(work,self.ready)

    def ready(self,result):
        release,captured=result
        self.prepared=True
        self.mode.setEnabled(False)
        self.folders.setEnabled(False)
        self.running.setText("Verified  ·  Custom Codex "+release)
        lines=["✓  Signature and application code verified","✓  Queue and local project links verified",
               "✓  Automatic start held for review"]
        lines.extend(f"{p['folder']}   ·   {p['count']} files verified   ·   {p['skipped']} files or folders excluded"
                     for p in captured)
        self.log.setPlainText("\n".join(lines))
        self.save_btn.setText("Restart now")
        self.cancel_btn.setText("Restart later")

    def reject(self):
        if not self.working:
            super().reject()


def restart(home):
    ws=home.ws
    if ws.active or ws.media or ws.side_request or ws.deleting or ws.approvals:
        raise ValueError("Finish all requests before restarting.")
    if not message(home,"Restart Custom Codex?", "Save any unsent drafts first. The updated app will check "
                   "the queue when you reconnect.", "Restart"):
        return False
    home.host.restart=True
    QTimer.singleShot(0,home.host.exit_application)
    return True


class RecoveryCopies(Dialog):
    def __init__(self,home):
        super().__init__(home,"Queue recovery",630,action=None)
        self.home=home
        self.ws=home.ws
        self.hint("Verified local copies for this account. Restoring creates a backup of today’s queue, "
                  "then restarts with all unfinished tasks held for review.")
        self.choices=Combo("Verified backup")
        self.choices.currentIndexChanged.connect(self.review)
        self.body.addWidget(self.choices)
        self.info=text_area("Save a copy to protect the current queue.", read=True)
        self.info.setMinimumHeight(174)
        self.body.addWidget(self.info)
        self.body.addLayout(row(button("Save copy",self.keep,"compact"),1,
                                button("Restore and restart…",self.restore,"remove")))
        self.hint("Backups retain queue history, instructions and project settings. They exclude your Codex login, "
                  "API keys, original chat messages and project files. Source checkpoints are in Project health.")
        self.refresh()

    def refresh(self):
        self.points=list(recovery.points(self.ws.file))
        self.choices.fill([(str(p),now_text(info["created"])+"   ·   "+info["label"]) for p,info in self.points])
        self.review()

    def review(self,*_):
        if self.choices.currentData():
            try:
                info,state=recovery.load_point(self.ws.file,Path(self.choices.currentData()))
                self.info.setPlainText("\n".join([str(info["tasks"])+" saved tasks   ·   "+info["label"],""]+
                    [j["state"]+"   ·   "+j["title"] for j in state["jobs"]]))
            except (OSError,ValueError) as exc:
                self.info.setPlainText(str(exc))

    def keep(self):
        try:
            recovery.snapshot(self.ws,"Manual queue copy")
            self.refresh()
        except (OSError,ValueError) as exc:
            message(self,"Unable to save queue",str(exc))

    def restore(self):
        if not self.choices.currentData():
            return
        path=Path(self.choices.currentData())
        if not message(self,"Restore this queue and restart?", "Current tasks and settings will be replaced by the "
                       "selected copy. Review tasks and re-enable connections and permissions yourself. "
                       "Save any unsent drafts first.", "Restore and restart", True):
            return
        with self.ws.lock:
            if (self.ws.active or self.ws.media or self.ws.side_request
                    or self.ws.deleting or self.ws.maintenance):
                self.error.setText("Finish all active work first.")
                self.error.show()
                return
            try:
                recovery.load_point(self.ws.file,path)
                self.ws.maintenance=True
                self.home.host.restore_copy=(self.ws.file,path)
                self.home.host.restart=True
                QTimer.singleShot(0,self.home.host.exit_application)
            except (ValueError,OSError) as exc:
                self.error.setText(str(exc))
                self.error.show()


class RestartReview(Dialog):
    """Show the saved state before any explicit resume. No queue mutation here."""
    def __init__(self, home):
        super().__init__(home, "Review saved work", 615, action="Show in Queue")
        self.home = home
        self.hint(home.ws.recovery_notice or
                  "Custom Codex closed while work was running. Check what finished before continuing.")
        jobs = home.state["jobs"]
        active_profile = home.state["settings"]["profile"]
        self.jobs = {j["id"]: j for j in jobs if j["profile"] == active_profile and j["state"] != "Done"}
        self.choice = Combo("Saved tasks in this profile",
                            [(k, j["title"] + "   ·   " + j["state"]) for k, j in self.jobs.items()])
        self.body.addWidget(self.choice)
        self.details = text_area("No unfinished tasks in this profile.", read=True)
        self.details.setMinimumHeight(140)
        self.body.addWidget(self.details)
        self.hint("Open the task to check its settings. Enabling the queue also releases eligible automatic "
                  "tasks. Paused tasks and work marked Review need Run once.")
        self.cancel_btn.setText("Close")
        self.choice.currentIndexChanged.connect(self.review)
        self.save_btn.setEnabled(bool(self.jobs))
        self.review()

    def review(self, *_):
        j = self.jobs.get(self.choice.currentData())
        if j:
            from task_stats import report
            self.details.setPlainText(report(j, self.home.state["events"]))

    def apply(self):
        key = self.choice.currentData()
        if key and key in {j["id"] for j in self.home.ws.jobs}:
            self.home.go(1)
            self.home.queue.select_job(key)
            self.home.recovery_button.hide()
        else:
            raise ValueError("This task changed. Review the current Queue.")
