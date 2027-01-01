"""Prepare, review and switch local versions of a project without overwriting a live installation."""
from pathlib import Path
import re
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog

import project_builds as builds
from build_launcher import start
from chat_tools_ui import TaskDialog
from locations import HOME, LINUX
from ui_parts import button, label, message, row, text_area


class Builds(TaskDialog):
    def __init__(self,home,folder):
        super().__init__(home,"Testing builds",640)
        self.folder=folder
        self.resize(680,min(580,self.screen().availableGeometry().height()-52))
        self.hint("Prepare a local copy from a preview manifest or a self-contained app you’ve built in a "
                  "project subfolder. Install and roll back only that copy. Your original app stays in place.")
        self.source=label(folder,"subhead",wrap=True,selectable=True)
        self.body.addWidget(self.source)
        self.prepare_btn=button("Prepare testing build…",self.prepare,"primary")
        self.browse=button("Choose built program…",self.choose,"compact")
        self.body.addLayout(row(self.prepare_btn,self.browse,1))
        self.versions=text_area("Build versions and local storage",read=True)
        self.versions.setMinimumHeight(120)
        self.body.addWidget(self.versions,1)
        self.install=button("Install locally…",self.activate,"compact")
        self.preview=button("Run preview…",lambda:self.launch("prepared"),"compact")
        self.run=button("Open installed copy…",lambda:self.launch("current"),"compact")
        self.undo=button("Roll back…",lambda:self.activate(True),"compact")
        self.body.addLayout(row(self.preview,self.install,self.run,self.undo,gap=5))
        self.notice=label("","positive",wrap=True,selectable=True)
        self.body.addWidget(self.notice)
        self.shortcut=button("Desktop shortcut…",self.link,"link")
        self.shortcut.setVisible(LINUX)
        self.open_btn=button("Open builds folder",self.open_folder,"link")
        self.actions.insertWidget(0,self.shortcut)
        self.actions.insertWidget(1,self.open_btn)
        self.state,self.records={},{}
        self.load()

    def accept(self):
        if not self.working:
            super().accept()

    def reject(self):
        if not self.working:
            super().reject()

    def load(self):
        try:
            self.state,self.records=builds.describe_versions(self.folder)
        except (ValueError,OSError) as exc:
            self.fail(exc)
        display=[]
        for key,title in (("prepared","Prepared"),("current","Installed"),("previous","Previous")):
            if key in self.state:
                version=self.state[key]
                r=self.records[key]
                display.append(f"{title}  ·  {r['name']}  ·  {version[:12]}\n"
                               f"{len(r['hashes'])} files  ·  {r['size']/1048576:.2f} MiB  ·  {r['entry']}")
        self.versions.setPlainText("\n\n".join(display) if display else
                 "No local build yet.\n\nUse custom-codex-preview.json for a reviewed project file list. "
                 "Alternatively, choose the executable inside a dedicated build output folder. "
                 "Preparation copies files without executing build scripts.")
        self.set_busy(False)

    def set_busy(self,busy):
        ready=self.state.get("prepared")
        current=self.state.get("current")
        for widget in (self.prepare_btn,self.browse,self.actions.itemAt(self.actions.count()-1).widget()):
            widget.setEnabled(not busy)
        self.preview.setEnabled(not busy and bool(ready))
        self.install.setEnabled(not busy and bool(ready and ready!=current))
        self.install.setText("Update copy…" if current else "Install locally…")
        self.run.setEnabled(not busy and bool(current))
        self.shortcut.setEnabled(not busy and bool(current))
        self.undo.setEnabled(not busy and bool(self.state.get("previous")))
        self.open_btn.setEnabled(not busy and bool(self.state))
        if not busy:
            self.notice.clear()

    def choose(self):
        path,_=QFileDialog.getOpenFileName(self,"Select a trusted executable in the output folder",self.folder)
        if path:
            self.prepare(path)

    def prepare(self,exe=None):
        if not exe and not (Path(self.folder)/builds.MANIFEST).exists():
            return self.choose()
        try:
            descriptor=builds.describe(self.folder,exe)
        except (ValueError,OSError) as exc:
            self.fail(exc)
            return
        what=(str(len(descriptor["files"]))+" listed files" if "files" in descriptor else
              "the entire output folder, including subfolders")
        if not message(self,"Prepare a separate local build?",
                  f"{descriptor['name']}\nFrom  ·  {descriptor['source']}\nEntry  ·  {descriptor['entry']}\n\n"
                  f"This will copy {what} to local app storage. Confirm it contains no private files. "
                  "Nothing runs or gets published.","Prepare build"):
            return
        self.notice.setText("Copying and checking build files…")
        self.work(lambda:builds.prepare(self.folder,descriptor),self.prepared)

    def prepared(self,result):
        self.load()
        self.notice.setText("Build "+result[0][:12]+" verified. Run a preview or install the copy.")

    def activate(self,rollback=False):
        expected=self.state.copy()
        key="previous" if rollback else "prepared"
        if key not in expected:
            return
        name=self.records[key]["name"]
        action="Roll back" if rollback else "Update copy" if "current" in expected else "Install locally"
        if not message(self,action+"?",name+"  ·  "+expected[key][:12]+
                       "\n\nOnly the local copy managed by Custom Codex will change. Close any open preview "
                       "before switching versions. App data is separate from version rollback.",action):
            return
        self.notice.setText("Checking the selected build…")
        self.work(lambda:builds.activate(self.folder,expected,rollback),self.installed)

    def installed(self,record):
        self.load()
        self.notice.setText(record["name"]+"  ·  Installed locally. Open the copy to test it.")

    def launch(self,key):
        version=self.state.get(key)
        if not version:
            return
        rec=self.records[key]
        flags="  --demo  --no-auth" if rec["kind"]=="python-demo" else ""
        if not message(self,"Open this local build?",
                       f"{rec['name']}  ·  {version[:12]}\n{rec['entry']}{flags}\n\n"
                       "This program runs as your user outside the Codex sandbox. Only launch trusted builds. "
                       "A separate program folder does not restrict access to your PC.","Open build"):
            return
        root=builds.storage(self.folder)
        self.notice.setText("Verifying the files before launch…")
        self.work(lambda:start(root,version),self.launched)

    def launched(self,proc):
        self.notice.setText("Launch requested. Check the new window." if proc.poll() is None else
                            f"Program exited with code {proc.returncode}. Check the build and its dependencies.")

    def open_folder(self):
        path=builds.storage(self.folder)
        if not path.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.fail("Could not open the local build directory.")

    def link(self):
        name=re.sub(r"[^\w .()-]","_",self.records["current"]["name"]).strip(" .") or "Local testing build"
        path=HOME/"Desktop"/(name+".desktop")
        if not message(self,"Create a desktop shortcut?",str(path)+"\n\nIt will launch the installed "
                       "local copy and follow future updates and rollbacks. Keep Custom Codex installed here.",
                       "Create shortcut"):
            return
        self.work(lambda:builds.linux_shortcut(self.folder,path),
                  lambda result:self.notice.setText("Shortcut saved to "+str(result)))
