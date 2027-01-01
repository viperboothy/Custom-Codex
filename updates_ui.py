"""Signed releases from a selected folder or GitHub, automatic checks and rollback."""
import json
import re
import threading
import time

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QCheckBox, QFileDialog, QWidget

from chat_tools_ui import TaskDialog
from codex_bridge import daemon
from locations import BUNDLE, HOME, VERSION, atomic_json
from ui_parts import Combo, ReadDialog, button, col, label, line, message, now_text, row, scroller
import github_updates as releases
from updates import BASE_VERSION, STARTUP_NOTICE, updater

_guard = threading.RLock()
_history_lock = threading.Lock()
_check_events = ("Check failed", "No new download", "Release listed", "Update verified")
_events = (*_check_events, "Update prepared", "Return to original requested", "Version opened")
_sources = ("GitHub", "Local folder", "Application")


def history(client):
    """Installation history contains no source paths, repository names or server responses."""
    try:
        path = client.root / "history.json"
        if path.is_symlink() or path.stat().st_size > 65536:
            return []
        data = json.loads(path.read_text(encoding="utf8"))
        return [e for e in data[-100:] if isinstance(e, dict) and e.get("event") in _events
                and e.get("source") in _sources and type(e.get("time")) in (float, int)
                and 0 < e["time"] < 10**11 and isinstance(e.get("version"), str)
                and re.fullmatch(r"(?:[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5})?", e["version"])]
    except (OSError, ValueError, TypeError, RecursionError):
        return []


def log_update(client, event, source=None, version=""):
    entry = dict(event=event, time=time.time(), version=version,
                 source=("Application" if source is None else
                         "GitHub" if source.mode == "github" else "Local folder"))
    try:
        with _history_lock:
            atomic_json(client.root / "history.json", [*history(client)[-99:], entry])
        return True
    except OSError:
        # Losing local history must never change an update decision.
        return False


def log_check(client, source, result):
    event = ("Check failed" if result is None else "No new download" if not result.release
             else "Update verified" if result.data else "Release listed")
    return log_update(client, event, source, result.release if result else "")


def last_check(client):
    return next((e for e in reversed(history(client)) if e["event"] in _check_events), None)


def history_line(entry):
    return "  ·  ".join(filter(None, (now_text(entry["time"]), entry["event"],
                                      entry["version"], entry["source"])))


def last_check_text(client):
    entry = last_check(client)
    return "Last check   " + history_line(entry) if entry else "No update checks recorded yet."


def show_history(parent, client, file=None):
    records = [(event["time"], history_line(event)) for event in history(client)]
    if file:
        from software_ui import program_history
        records.extend((e["time"], now_text(e["time"]) + "  ·  " + e["text"]) for e in program_history(file))
    title = "Update history" if file else "Application update history"
    ReadDialog(parent, title, "\n\n".join(line for _, line in sorted(records, reverse=True)) or
               "No update activity recorded for this installation.").exec()


class UpdateMonitor(QObject):
    detected = Signal(str,object,object,bool)

    def __init__(self, host):
        super().__init__(host)
        self.running = False
        self.timer = QTimer(self)
        self.timer.setInterval(2 * 60 * 60 * 1000)
        self.timer.timeout.connect(self.check)
        self.detected.connect(self.notice)
        self.host = host
        self.offer = None
        self.prepared = ""
        checked = last_check(updater())
        self.check_failed = bool(checked and checked["event"] == "Check failed")
        self.read_pending()
        if BUNDLE:
            self.timer.start()
            QTimer.singleShot(1800, self, self.check)

    def read_pending(self):
        self.prepared = ""
        try:
            client = updater()
            release = client.staged()
            if release and release != client.current:
                self.prepared = release
        except (ValueError,OSError):
            pass

    def notice(self, text, source=None, result=None, prepared=False):
        self.running = False
        if source and releases.settings(updater()) != source:
            return
        if source:
            self.check_failed = result is None
        if prepared:
            self.read_pending()
        if result is not None:
            self.offer = (source,result) if result.release and not prepared else None
        if text and not self.host.ending:
            if self.host.hosted:
                self.host.hosted.note(text)
            self.host.alert.emit("Custom Codex updates", text)

    def check(self):
        if self.running or self.host.ending:
            return
        client = updater()
        source = releases.settings(client)
        if not source.auto:
            return
        self.running = True
        def worker():
            text, result, prepared = "", None, False
            try:
                ws = self.host.ws
                notify_only = source.mode == "github" and (
                    not source.prepare or not ws or ws.active or ws.media or ws.side_request or ws.approvals)
                result = releases.check(client, source, notify_only=bool(notify_only))
                release = result.release
                with _guard:
                    if (release and not self.host.ending and releases.settings(client) == source
                            and client.staged() != release):
                        if (result.data and ws and ws is self.host.ws and not ws.active
                                and not ws.media and not ws.side_request and not ws.approvals):
                            import recovery
                            recovery.prepare(ws, client, result.data, automatic=True)
                            prepared = True
                            text = f"Version {release} is ready. Review your queue on the next launch."
                        else:
                            text = (f"GitHub lists version {release}. Open Settings → Updates to verify it."
                                    if not result.data else
                                    f"Version {release} is available. Open Settings → Updates to review it.")
            except (OSError, ValueError):
                pass  # Offline or invalid sources must not disturb ongoing work.
            log_check(client, source, result)
            if prepared:
                log_update(client, "Update prepared", source, release)
            try:
                self.detected.emit(text,source,result,prepared)
            except RuntimeError:
                pass
        daemon(worker)


class UpdateDialog(TaskDialog):
    def __init__(self, home):
        super().__init__(home, "Application updates", 580, action="Save settings")
        self.client = updater()
        # Keep the confirmation controls reachable on short screens.
        page = QWidget()
        self.body.addWidget(scroller(page), 1)
        self.body = col(page, gap=10, pad=(0, 0, 12, 0))
        screen = self.screen().availableGeometry()
        self.resize(min(675, screen.width() - 42), min(660, screen.height() - 54))
        self.hint(f"Running Custom Codex {VERSION}  ·  Original download {BASE_VERSION}")
        self.history = button("View history", lambda: show_history(self, self.client), "link")
        self.last_check = label(last_check_text(self.client), "muted", wrap=True)
        self.body.addLayout(row((self.last_check, 1), self.history))
        self.monitor = getattr(home.host,"updates",None)
        self.installing = False
        saved = releases.settings(self.client)
        if not self.client.prefs.exists():
            saved = releases.Source(mode="github",repo=releases.DEFAULT_REPO)
        self.source = Combo("Update source", [("folder", "Local folder"), ("github", "GitHub Releases")],
                            saved.mode)
        self.channel = Combo("Release channel", [("stable", "Stable only"),
                             ("prerelease", "Stable + prereleases")], saved.channel)
        self.channel_label = label("Channel", "subhead")
        self.body.addLayout(row(label("Source", "subhead"), (self.source, 1),
                                self.channel_label, (self.channel, 1)))
        self.folder = line("Folder containing signed updates")
        self.folder.setText(saved.folder)
        self.browse = button("Browse…", self.choose, "compact")
        self.repository = line("owner/repository or https://github.com/owner/repository")
        self.repository.setAccessibleName("Public GitHub repository")
        self.repository.setMaxLength(256)
        self.repository.setText(saved.repo or releases.DEFAULT_REPO)
        self.body.addLayout(row((self.folder, 1), self.browse, (self.repository, 1)))
        self.info = self.hint("")
        self.auto = QCheckBox()
        self.auto.setChecked(saved.auto)
        self.body.addWidget(self.auto)
        self.prepare = QCheckBox("Also prepare verified updates when idle for the next launch")
        self.prepare.setChecked(saved.prepare)
        self.body.addWidget(self.prepare)
        self.hint("Automatic checks run on launch and every two hours. A prepared update holds the queue "
                  "for review on the next launch. Runtime changes require a full download.")
        self.status = self.hint(STARTUP_NOTICE or self.state_text())
        self.check_btn = button("Check now", self.check, "compact")
        self.notes = button("Release notes…", self.show_notes, "link")
        self.notes.hide()
        self.rollback = button("Use original version", self.revert, "remove")
        self.copies = button("Queue recovery…", self.open_recovery, "compact")
        self.quick = button("Update and restart…",self.install_now,"primary")
        self.quick.hide()
        self.restart_btn = button("Restart to update…",self.restart_now,"primary")
        self.body.addLayout(row(self.check_btn,self.notes,1,self.quick,self.restart_btn,gap=6))
        from software_ui import SoftwareUpdates
        self.programs = button("Installed programs…",lambda:home.dialog(SoftwareUpdates),"compact")
        self.body.addLayout(row(self.programs,1,self.copies,self.rollback,gap=6))
        self.body.addStretch(1)
        self.rollback.setEnabled(self.client.ready.exists())
        self.change, self.release_notes = None, ""
        self.source.currentIndexChanged.connect(self.change_source)
        self.channel.currentIndexChanged.connect(self.clear_result)
        self.folder.textChanged.connect(self.clear_result)
        self.repository.textChanged.connect(self.clear_result)
        self.auto.toggled.connect(self.auto_changed)
        self.update_source()
        self.pending()
        if self.monitor and self.monitor.offer:
            source,result = self.monitor.offer
            if source==self.options() and result.release:
                if result.data:
                    self.result_found(source,result)
                else:
                    self.release_notes = result.notes
                    self.notes.setVisible(bool(result.notes))
                    self.status.setText(f"Version {result.release} is listed. Check now to verify the download.")

    def pending(self):
        if self.monitor:
            self.monitor.read_pending()
        self.restart_btn.setVisible(bool(self.monitor and self.monitor.prepared and not self.change))

    def restart_now(self):
        from recovery_ui import restart
        try:
            self.pending()
            if self.ws.side_request:
                raise ValueError("Finish the side conversation before restarting.")
            if not self.monitor or not self.monitor.prepared:
                raise ValueError("Check for a verified update first.")
            restart(self.home)
        except (OSError,ValueError) as exc:
            self.fail(exc)

    def install_now(self):
        if self.working or not self.change:
            return
        import recovery
        if (self.ws.active or self.ws.media or self.ws.side_request or self.ws.approvals or
                self.ws.maintenance or self.ws.deleting):
            self.fail("Finish current work or use Update safely to choose when to pause.")
            return
        if not message(self,"Update and restart Custom Codex?",
                       "Save unsent drafts first. A verified local copy of your queue will be saved. "
                       "Automatic starts will wait for review after restart. Choose Update safely instead "
                       "if you want a copy of the project files too.","Update and restart"):
            return
        archive = self.change
        self.installing = True
        def prepare():
            with _guard:
                if self.ws.maintenance:
                    raise ValueError("Another update is underway.")
                return recovery.prepare(self.ws,self.client,archive)
        self.work(prepare,self.restart_verified)

    def restart_verified(self, result):
        release,_ = result
        self.log_prepared(release)
        self.clear_result()
        self.pending()
        if self.monitor:
            self.monitor.offer=None
        self.status.setText(self.state_text())
        try:
            unchanged=self.client.staged()==release
        except (ValueError,OSError):
            unchanged=False
        with self.ws.lock:
            if (self.ws.active or self.ws.media or self.ws.side_request or self.ws.deleting or self.ws.approvals
                    or self.ws.maintenance or not unchanged):
                self.fail("Work or the prepared update changed. Review it before restarting.")
                return
            self.ws.maintenance=True
            self.home.host.restart=True
            QTimer.singleShot(0,self.home.host.exit_application)

    def reject(self):
        if not self.installing:
            super().reject()

    def github(self):
        return self.source.currentData() == "github"

    def options(self):
        return releases.Source(mode=self.source.currentData(), folder=self.folder.text().strip(),
                               repo=self.repository.text().strip(), channel=self.channel.currentData(),
                               auto=self.auto.isChecked(), prepare=self.prepare.isChecked())

    def change_source(self, *_):
        # Consent for background checks belongs to the selected source.
        self.auto.setChecked(False)
        self.prepare.setChecked(False)
        self.clear_result()
        self.update_source()

    def update_source(self):
        github = self.github()
        for widget in (self.repository, self.channel_label, self.channel):
            widget.setVisible(github)
        for widget in (self.folder, self.browse):
            widget.setVisible(not github)
        self.info.setText(
            "Use a public GitHub repository. Check now downloads and verifies the signed update ZIP. "
            "Save settings to remember this source." if github else
            "Choose a local or synced folder containing signed Custom Codex update ZIPs. Leave the ZIPs intact.")
        self.auto.setText("Check GitHub automatically and notify me" if github else
                          "Automatically check and prepare signed updates when idle")
        self.auto_changed()

    def auto_changed(self, *_):
        enabled = self.github() and self.auto.isChecked()
        self.prepare.setVisible(enabled)
        if not enabled:
            self.prepare.setChecked(False)

    def show_notes(self):
        if self.release_notes:
            ReadDialog(self, "GitHub release notes", self.release_notes).exec()

    def open_recovery(self):
        from recovery_ui import RecoveryCopies
        self.home.dialog(RecoveryCopies)

    def clear_result(self, *_):
        self.change, self.release_notes = None, ""
        self.notes.hide()
        self.quick.hide()
        self.restart_btn.setVisible(bool(self.monitor and self.monitor.prepared))
        self.error.hide()
        self.status.setText("Choose Check now to verify updates from this source.")
        self.check_btn.setText("Check now")

    def state_text(self):
        try:
            staged = self.client.staged()
            if staged and staged != self.client.current:
                return "Version " + staged + " will run after you quit and reopen the app."
        except (OSError, ValueError):
            return "An update could not be verified. The original download is available."
        return "No pending update."

    def choose(self):
        folder = QFileDialog.getExistingDirectory(self, "Select update folder", self.folder.text() or str(HOME))
        if folder:
            self.folder.setText(folder)

    def set_busy(self, busy):
        for control in (self.folder, self.browse, self.source, self.repository, self.channel, self.notes,
                        self.auto,self.prepare,self.check_btn,self.save_btn,self.copies,self.programs,
                        self.quick,self.restart_btn,self.cancel_btn):
            control.setEnabled(not busy)
        self.rollback.setEnabled(not busy and self.client.ready.exists())
        checking = "Checking GitHub Releases and verifying the signature…" if self.github() else "Checking signatures…"
        if self.installing:
            checking = "Saving the queue and preparing the verified release…"
        if not busy:
            self.installing=False
        self.status.setText(checking if busy else self.state_text())

    def log_prepared(self, release):
        if not log_update(self.client, "Update prepared", self.options(), release):
            self.last_check.setText("Could not save update history.")

    def apply(self):
        with _guard:
            self.options().save(self.client)
        monitor = getattr(self.home.host, "updates", None)
        if monitor and monitor.offer and monitor.offer[0]!=releases.settings(self.client):
            monitor.offer=None
        if monitor and self.auto.isChecked():
            monitor.check()

    def check(self):
        if self.change:
            if self.ws.side_request:
                self.fail("Finish the side conversation before preparing the update.")
                return
            try:
                from recovery_ui import UpdateSafely
                box = UpdateSafely(self.home, self.client, self.change)
                box.exec()
                if box.prepared:
                    self.log_prepared(self.client.staged())
                    if self.monitor:
                        self.monitor.offer=None
                    self.clear_result()
                    self.pending()
                    self.status.setText(self.state_text())
                    self.rollback.setEnabled(True)
                box.deleteLater()
            except (OSError, ValueError) as exc:
                self.fail(exc)
            return
        source, client = self.options(), self.client
        def verify():
            try:
                result = releases.check(client, source)
            except Exception:
                log_check(client, source, None)
                raise
            log_check(client, source, result)
            return result
        self.work(verify, lambda result: self.result_found(source, result))

    def finish(self, done, result):
        if not self.disposed:
            self.last_check.setText(last_check_text(self.client))
            if self.monitor and not self.installing:
                self.monitor.check_failed = isinstance(result, ValueError)
        super().finish(done, result)

    def result_found(self, source, result):
        if source != self.options():
            self.clear_result()
            return
        if result.release and result.data:
            self.change = result.data
            self.release_notes = result.notes
            self.notes.setVisible(bool(result.notes))
            self.status.setText(f"Verified version {result.release}. Restart now or choose when to pause.")
            self.quick.show()
            self.restart_btn.hide()
            if self.monitor:
                self.monitor.offer=(source,result)
            self.check_btn.setText("Update safely…")
        else:
            if self.monitor and self.monitor.offer and self.monitor.offer[0]==source:
                self.monitor.offer=None
            self.pending()
            self.status.setText(result.message)

    def revert(self):
        if message(self, "Return to the original download?", "This removes the staged update and disables "
                   "automatic updates. Your account and projects are kept.", "Use original"):
            try:
                if self.ws.active or self.ws.media or self.ws.side_request or self.ws.deleting:
                    raise ValueError("Finish active work before rolling back.")
                import recovery
                recovery.snapshot(self.ws, "Before returning to original version")
                with _guard:
                    self.client.revert()
                    recovery.marker(self.ws.file).unlink(missing_ok=True)
                log_update(self.client, "Return to original requested", version=BASE_VERSION)
                self.folder.clear()
                self.repository.clear()
                self.source.select("folder")
                self.channel.select("stable")
                self.auto.setChecked(False)
                self.clear_result()
                if self.monitor:
                    self.monitor.offer=None
                self.pending()
                self.rollback.setEnabled(False)
                self.status.setText("Quit and reopen to use the original installation.")
            except (OSError, ValueError) as exc:
                self.fail(exc)
