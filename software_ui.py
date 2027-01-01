"""User-initiated, one-at-a-time native package updates."""
import json
import time

from PySide6.QtCore import Qt, QObject, Signal, Slot
from PySide6.QtWidgets import QListWidget, QListWidgetItem

from chat_tools_ui import TaskDialog
from codex_bridge import daemon
from locations import atomic_json
from software_updates import Manager, BREW, WINGET, FLATPAK
from ui_parts import ReadDialog, button, label, line, message, now_text, row

COPY = {
    FLATPAK: "User and system Flatpak apps. SteamOS itself, firmware and non-Flatpak apps stay in the OS updater.",
    WINGET: "Apps with an exact upgrade in the winget source. Use Windows Update for Windows and drivers.",
    BREW: "Homebrew formulae and casks, using your local Homebrew catalogue. Use Software Update for macOS.",
}

def history_path(file):
    # Installed package names are private to this account, outside the shared app updater.
    return file.parent / "program-updates" / (file.stem + ".json")


def program_history(file):
    path = history_path(file)
    try:
        if path.is_symlink() or path.parent.is_symlink() or path.stat().st_size > 512 * 1024:
            return []
        data = json.loads(path.read_text(encoding="utf8"))
        return [entry for entry in data[-100:] if isinstance(entry, dict)
                and type(entry.get("time")) in (int, float) and 0 < entry["time"] < 10**11
                and isinstance(entry.get("text"), str) and len(entry["text"]) <= 550]
    except (OSError, ValueError, TypeError, RecursionError):
        return []


def last_program_check(file):
    entries = program_history(file)
    if not entries:
        return "No installed-program checks recorded yet."
    return "Last program check   " + now_text(entries[-1]["time"]) + "   ·   " + entries[-1]["text"]


def record_result(home, profile, manager, report, package=None):
    # Keep counts and the single approved package, without the command,
    # manager response, complete installed-app catalogue or source URL.
    failed = isinstance(report, ValueError)
    parts = [manager]
    if package:
        parts += ["Update unconfirmed" if failed else "Update completed", package.name,
                  "Offered " + package.details]
    if failed:
        parts.append("Check failed")
    else:
        parts.append(f"{len(report.packages)} available")
        if report.warnings:
            parts.append("Check incomplete")
    entry = dict(time=time.time(), text=" · ".join(parts)[:550])
    path = history_path(home.ws.file)
    try:
        if path.parent.is_symlink() or path.is_symlink():
            raise OSError
        atomic_json(path, [*program_history(home.ws.file)[-99:], entry])
        status = last_program_check(home.ws.file)
    except OSError:
        status = "Could not save program update history. Check storage permissions."
    if failed or package or report.packages or report.warnings:
        home.alerts.program_update(profile, failed, bool(package))
    return status


class ProgramScan(QObject):
    """The account owns an ongoing check so leaving its window cannot discard the result."""
    received = Signal(object)
    ready = Signal(object, str)

    def __init__(self, home, profile, manager):
        super().__init__(home)
        self.home, self.profile, self.manager = home, profile, manager
        self.received.connect(self.finish)
        home.program_scan = self

    def run(self):
        try:
            result = self.manager.scan()
        except ValueError as exc:
            result = exc
        except Exception:
            result = ValueError("The program check could not finish. Check the package manager.")
        try:
            self.received.emit(result)
        except RuntimeError:
            pass  # This account has already been disconnected.

    @Slot(object)
    def finish(self, result):
        home = self.home
        home.program_scan = None
        self.deleteLater()
        if home.ws.closing or home.ws.account_changed:
            return
        status = record_result(home, self.profile, self.manager.name, result)
        self.ready.emit(result, status)


class SoftwareUpdates(TaskDialog):
    def __init__(self, home):
        super().__init__(home,"Installed programs",630)
        self.resize(690,min(560,self.screen().availableGeometry().height()-52))
        pending = getattr(home, "program_scan", None)
        self.manager = pending.manager if pending else Manager()
        self.packages = ()
        self.applying = False
        self.applying_package = None
        name = self.manager.name
        self.body.addWidget(label(name or "No supported manager","subhead"))
        self.hint(COPY.get(name,"This OS has no supported package manager."))
        self.checked = label(last_program_check(self.ws.file), "muted", wrap=True)
        self.history = button("View history", self.open_history, "link")
        self.body.addLayout(row((self.checked, 1), self.history))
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
        self.item_menu(self.apps, self.update_btn, self.check_btn, self.history)
        if not self.manager.path:
            self.report.setText((name+" is unavailable. Install it through your operating system to use this page.")
                                if name else "No manager available.")
        self.set_busy(False)
        if pending:
            self.follow(pending)

    def open_history(self):
        rows = [now_text(e["time"]) + "   ·   " + e["text"] for e in reversed(program_history(self.ws.file))]
        ReadDialog(self, "Installed-program history", "\n\n".join(rows) or
                   "No program updates recorded for this account.").exec()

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
        if self.working or self.disposed or self.ws.closing or self.ws.account_changed:
            return
        pending = getattr(self.home, "program_scan", None)
        if pending:
            self.follow(pending)
            return
        scan = ProgramScan(self.home, self.profile, self.manager)
        self.follow(scan)
        try:
            daemon(scan.run)
        except RuntimeError:
            scan.finish(ValueError("Could not start the program check. Try again later."))

    def follow(self, scan):
        self.working = True
        self.error.hide()
        self.warning.hide()
        self.report.setText("Checking with " + self.manager.name + "… You can close this window.")
        self.packages = ()
        self.filter()
        self.set_busy(True)
        scan.ready.connect(self.checked_result)

    @Slot(object, str)
    def checked_result(self, report, status):
        if not self.disposed:
            self.checked.setText(status)
            self.finish(self.show_report, report)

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
        if self.disposed or self.working or p not in self.packages:
            return
        desc = (f"{p.name}\n{p.identity}  ·  {p.scope}  {p.origin}\n{p.details}\n\n"
                f"{p.manager} will run the installer for this app. It may install required dependencies, "
                "show an OS prompt or close the app. Save your work first. ")
        if p.manager==BREW:
            desc+="Homebrew installs the version available at execution time. "
        desc+="The queue will wait until the operation finishes."
        if not message(self,"Update this program?",desc,"Update this app"):
            return
        if self.disposed or self.working or self.selected() != p or self.profile != self.ws.settings["profile"]:
            return
        with self.ws.lock:
            if (self.ws.active or self.ws.media or self.ws.side_request or self.ws.deleting or self.ws.maintenance or self.ws.approvals
                    or self.ws.closing or self.ws.account_changed):
                self.fail("Finish current tasks and approvals before installing a package.")
                return
            self.ws.maintenance=True
            self.applying=True
            self.applying_package=p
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
        if installing and not self.disposed and not self.ws.closing and not self.ws.account_changed:
            self.checked.setText(record_result(self.home, self.profile, self.manager.name, result, self.applying_package))
        self.applying_package=None
        if isinstance(result,ValueError):
            self.report.setText("Update unconfirmed. Check again before retrying." if installing else
                                "Could not check for updates.")
            self.packages=()
            self.filter()
        super().finish(done,result)
