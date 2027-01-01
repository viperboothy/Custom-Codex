"""User-initiated, one-at-a-time native package updates."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QListWidget, QListWidgetItem

from chat_tools_ui import TaskDialog
from software_updates import Manager, BREW, WINGET, FLATPAK
from ui_parts import button, label, line, message, row

COPY = {
    FLATPAK: "User and system Flatpak apps. SteamOS itself, firmware and non-Flatpak apps stay in the OS updater.",
    WINGET: "Apps with an exact upgrade in the winget source. Use Windows Update for Windows and drivers.",
    BREW: "Homebrew formulae and casks, using your local Homebrew catalogue. Use Software Update for macOS.",
}


class SoftwareUpdates(TaskDialog):
    def __init__(self, home):
        super().__init__(home,"Installed programs",630)
        self.resize(690,min(560,self.screen().availableGeometry().height()-52))
        self.manager = Manager()
        self.packages = ()
        self.applying = False
        name = self.manager.name
        self.body.addWidget(label(name or "No supported manager","subhead"))
        self.hint(COPY.get(name,"This OS has no supported package manager."))
        self.search = line("Filter updates by app, package ID or source")
        self.check_btn = button("Check for updates",self.check,"compact")
        self.body.addLayout(row((self.search,1),self.check_btn))
        self.apps = QListWidget()
        self.apps.setObjectName("packages")
        self.apps.setAccessibleName("Available program updates")
        self.apps.setMinimumHeight(105)
        self.body.addWidget(self.apps,1)
        self.info = label("","muted",wrap=True,selectable=True)
        self.body.addWidget(self.info)
        self.report = label("Check for updates when you’re ready. Nothing installs automatically.","positive",wrap=True)
        self.body.addWidget(self.report)
        self.warning = self.hint("")
        self.warning.hide()
        self.update_btn = button("Update selected…",self.update_one,"primary")
        self.actions.insertWidget(0,self.update_btn)
        self.search.textChanged.connect(self.filter)
        self.apps.currentItemChanged.connect(self.select)
        if not self.manager.path:
            self.report.setText((name+" is unavailable. Install it through your operating system to use this page.")
                                if name else "No manager available.")
        self.set_busy(False)

    def set_busy(self, busy):
        self.check_btn.setEnabled(not busy and bool(self.manager.path))
        self.search.setEnabled(not busy and bool(self.packages))
        self.apps.setEnabled(not busy)
        self.update_btn.setEnabled(not busy and self.apps.currentItem() is not None)
        self.actions.itemAt(self.actions.count()-1).widget().setEnabled(not self.applying)

    def accept(self):
        if not self.applying:
            super().accept()

    def reject(self):
        if not self.applying:
            super().reject()

    def check(self):
        if self.working:
            return
        self.warning.hide()
        self.report.setText("Checking installed programs with "+self.manager.name+"…")
        self.packages = ()
        self.filter()
        self.work(self.manager.scan,self.show_report)

    def show_report(self, report, prefix=""):
        self.packages = tuple(sorted(report.packages,key=lambda p:p.name.casefold()))
        self.warning.setText("\n".join(report.warnings))
        self.warning.setVisible(bool(report.warnings))
        n = len(self.packages)
        summary = (f"{n} update"+("s" if n!=1 else "")+" available." if n else
                   "Check incomplete." if report.warnings else "No updates listed by "+self.manager.name+".")
        self.report.setText(prefix+summary)
        self.filter()
        self.set_busy(False)

    def filter(self,*_):
        query = self.search.text().casefold().strip()
        self.apps.clear()
        for p in self.packages:
            if query and query not in " ".join((p.name,p.identity,p.origin,p.scope)).casefold():
                continue
            row = QListWidgetItem(p.name+"   ·   "+p.scope+"\n"+p.details,self.apps)
            row.setData(Qt.ItemDataRole.UserRole,p)
        self.select()

    def selected(self):
        row = self.apps.currentItem()
        return row.data(Qt.ItemDataRole.UserRole) if row else None

    def select(self,*_):
        p = self.selected()
        self.info.setText("  ·  ".join(filter(None,(p.identity,p.origin,p.scope))) if p else
                          "Select one app to review." if self.apps.count() else
                          "No matching programs." if self.packages else "")
        self.update_btn.setEnabled(bool(p) and not self.working)

    def update_one(self):
        p = self.selected()
        if self.working or p not in self.packages:
            return
        desc = (f"{p.name}\n{p.identity}  ·  {p.scope}  {p.origin}\n{p.details}\n\n"
                f"{p.manager} will run the installer for this app. It may install required dependencies, "
                "show an OS prompt or close the app. Save your work first. ")
        if p.manager==BREW:
            desc+="Homebrew installs the version available at execution time. "
        desc+="The queue will wait until the operation finishes."
        if not message(self,"Update this program?",desc,"Update this app"):
            return
        with self.ws.lock:
            if (self.ws.active or self.ws.media or self.ws.deleting or self.ws.maintenance or self.ws.approvals
                    or self.ws.closing or self.ws.account_changed):
                self.fail("Finish current tasks and approvals before installing a package.")
                return
            self.ws.maintenance=True
            self.applying=True
        self.report.setText("Updating "+p.name+" and checking the result…")
        self.warning.hide()
        self.work(lambda:self.manager.upgrade(p),
                  lambda r:self.show_report(r,p.manager+" updated "+p.name+". "))

    def finish(self, done, result):
        installing = self.applying
        if installing:
            with self.ws.lock:
                self.ws.maintenance=False
                self.applying=False
                self.ws.wake.set()
        if isinstance(result,ValueError):
            self.report.setText("Update unconfirmed. Check again before retrying." if installing else
                                "Could not check for updates.")
            self.packages=()
            self.filter()
        super().finish(done,result)
