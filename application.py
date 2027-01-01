"""Session lifecycle, tray integration and one local scheduler per OS user."""
import hashlib
import signal

import sys
if sys.platform.startswith("linux"):
    from linux_ui import system_keyboard
    _keyboard = system_keyboard()

from PySide6.QtCore import QDir, QLockFile, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QApplication, QDialog, QMainWindow, QMenu,
                                QStackedWidget, QSystemTrayIcon)

from accounts import remember
import recovery
from home import Home
from locations import APP_NAME, STATE, VERSION
from signin_ui import Welcome
from ui_parts import icon, message
from workspace import Workspace
from updates_ui import UpdateMonitor


class Instance:
    """An OS lock protects the queue. A user-only local endpoint can only show this window."""
    def __init__(self):
        STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.name = "custom-codex-" + hashlib.sha256(str(STATE.resolve()).encode()).hexdigest()[:24]
        # Qt expands relative local sockets under TMPDIR. A nested profile
        # can exceed the Unix socket path limit before the first window opens.
        if sys.platform != "win32" and len((QDir.tempPath() + "/" + self.name).encode()) >= 100:
            self.name = "/tmp/" + self.name
        self.lock = QLockFile(str(STATE / "instance.lock"))
        self.lock.setStaleLockTime(0)
        self.server = QLocalServer()
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)

    def acquire(self, background):
        if not self.lock.tryLock(0):
            for _ in range(12):
                sock = QLocalSocket()
                sock.connectToServer(self.name)
                if sock.waitForConnected(150):
                    sock.write(b"hide" if background else b"show")
                    sock.waitForBytesWritten(200)
                    sock.disconnectFromServer()
                    return False
                if self.lock.tryLock(80):
                    break
            if not self.lock.isLocked():
                raise OSError("Another Custom Codex instance is starting, or this account cannot open its data folder.")
        QLocalServer.removeServer(self.name)
        if not self.server.listen(self.name):
            self.lock.unlock()
            raise OSError("Unable to open the local desktop channel. " + self.server.errorString())
        return True

    def serve(self, host):
        def accept():
            while self.server.hasPendingConnections():
                peer = self.server.nextPendingConnection()
                def respond(p=peer):
                    if p.read(4) == b"show":
                        host.present()
                    p.disconnectFromServer()
                    p.deleteLater()
                if peer.bytesAvailable():
                    respond()
                else:
                    peer.readyRead.connect(respond)
                    QTimer.singleShot(2000, peer, peer.deleteLater)
        self.server.newConnection.connect(accept)

    def close(self):
        self.server.close()
        self.lock.unlock()


class MainWindow(QMainWindow):
    alert = Signal(str, str)

    def __init__(self, background=False):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(icon())
        self.hosted, self.ws = None, None
        self.background = background
        self.ending = False
        self.restart = False
        self.restore_copy = None
        available = self.screen().availableGeometry()
        self.resize(min(1330, available.width() - 40), min(865, available.height() - 70))
        self.stack = QStackedWidget()
        self.stack.setObjectName("base")
        self.setCentralWidget(self.stack)
        self.welcome = Welcome(self)
        self.stack.addWidget(self.welcome)
        self.alert.connect(self.show_alert)
        self.tray = QSystemTrayIcon(icon(), self)
        self.tray.setToolTip("Custom Codex")
        self.tray.activated.connect(self.tray_activate)
        self.tray.messageClicked.connect(self.present)
        self.tray_menu = QMenu(self)
        self.tray_menu.addAction("Open Custom Codex", self.present)
        self.tray_status = self.tray_menu.addAction("Sign in for task details")
        self.tray_status.setEnabled(False)
        self.monitor_action = self.tray_menu.addAction("Monitor…", lambda:self.tray_page("monitor"))
        self.approval_action = self.tray_menu.addAction("Approvals…", lambda:self.tray_page("approvals"))
        self.pause_action = self.tray_menu.addAction("Pause after this turn", self.tray_pause)
        for item in (self.monitor_action, self.approval_action, self.pause_action):
            item.setEnabled(False)
        self.tray_target = ""
        self.queue_action = self.tray_menu.addAction("Stop all", self.toggle)
        self.queue_action.setEnabled(False)
        self.tray_menu.addSeparator()
        self.tray_menu.addAction("Quit Custom Codex", self.quit_requested)
        self.tray.setContextMenu(self.tray_menu)
        self.tray.show()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(500)
        self.updates = UpdateMonitor(self)

    def launch(self):
        self.welcome.begin()
        if not self.background:
            self.present()

    def tick(self):
        if self.hosted and not self.ending:
            self.hosted.refresh()
            if self.ws:
                self.ws.credit_link.tick(lambda url: QDesktopServices.openUrl(QUrl(url)))
                enabled = self.ws.settings["enabled"] or self.ws.chat.busy or bool(
                    self.ws.media or self.ws.runs or self.ws.side_request)
                self.queue_action.setText("Stop all" if enabled else "Enable queue")
                active = self.ws.active
                note = ("Paid media request" if self.ws.media else "Chat in progress" if self.ws.chat.busy else "Task running" if active else
                        "Queue enabled" if enabled else "Queue stopped")
                if len(self.ws.runs) > 1:
                    note = f"{len(self.ws.runs)} tasks running"
                if self.ws.approvals:
                    note = "Approval needed"
                from routing import balance
                remaining = balance(self.ws.limits)
                left = f"{remaining:g}% left" if remaining is not None else "Checking allowance"
                count = len(self.hosted.state["approvals"])
                job = active.job if active and not active.job.get("direct") else None
                line = note + " · " + left
                if job:
                    line += " · " + job["title"][:45]
                self.tray.setToolTip("Custom Codex · " + line)
                self.tray_status.setText(line.replace("&","&&"))
                self.monitor_action.setEnabled(True)
                self.approval_action.setEnabled(True)
                self.approval_action.setText(f"Approvals · {count} pending")
                if not self.tray_menu.isVisible():
                    self.tray_target = job["id"] if job and len(self.ws.runs) == 1 else ""
                    self.pause_action.setText("Pause individually in Monitor" if len(self.ws.runs) > 1
                                              else "Cancel pause after turn" if job and job.get("pauseAfter")
                                              else "Pause after this turn")
                self.pause_action.setEnabled(bool(job and self.tray_target == job["id"] and len(self.ws.runs) == 1))

    def tray_pause(self):
        if self.hosted and self.tray_target:
            self.hosted.change("pause_after",id=self.tray_target)

    def tray_page(self, target):
        self.present()
        if not self.hosted or QApplication.activeModalWidget():
            return
        if target=="approvals":
            from approval_ui import ApprovalCentre
            self.hosted.dialog(ApprovalCentre)
        else:
            self.hosted.monitor()

    def show_alert(self, title, text):
        if self.tray.isVisible() and self.tray.supportsMessages() and self.ws:
            self.tray.showMessage(title, text, QSystemTrayIcon.MessageIcon.Information, 4500)
        elif self.ws and title == "Approval needed":
            self.present()

    def toggle(self):
        if self.hosted:
            self.hosted.toggle_queue(self.queue_action.text())

    def tray_activate(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.present()

    def present(self):
        self.background = False
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def connect_account(self, profile, owner, keep):
        if self.ws or self.ending:
            return
        try:
            try:
                self.ws = Workspace(owner=owner, profile=profile, notifier=self.alert.emit)
            except recovery.DamagedQueue:
                # The login already verified this owner. Do not offer copies from any other account.
                from workspace import STATE as account_root
                file = account_root / "accounts" / (owner.key + ".json")
                point = next(recovery.points(file), None)
                if not point:
                    raise
                path, info = point
                from ui_parts import now_text
                if not message(self, "Recover unreadable queue?",
                        f"Restore the last verified local copy from {now_text(info['created'])} "
                        f"with {info['tasks']} tasks? The damaged file will be kept separately. "
                        "All unfinished tasks will wait for review. Connections and permissions are reset.",
                        "Restore local copy", danger=True):
                    raise
                recovery.recover(file, path)
                self.ws = Workspace(owner=owner, profile=profile, notifier=self.alert.emit)
            remember(profile, owner if keep else None)
            self.hosted = Home(self, self.ws, keep)
        except Exception as exc:
            self.finish_session()
            self.welcome.status.setText("Could not load your workspace. " + str(exc))
            self.welcome.display("error")
            return
        self.stack.addWidget(self.hosted)
        self.stack.setCurrentWidget(self.hosted)
        self.queue_action.setEnabled(True)
        self.welcome.clear_login()
        if self.ws.recovery_notice:
            self.hosted.recovery_button.setToolTip(self.ws.recovery_notice)
            self.present()
            self.hosted.go(1)
            self.hosted.note(self.ws.recovery_notice)
            self.alert.emit("Update recovery", self.ws.recovery_notice)
        elif any(j.get("recovered") for j in self.ws.jobs):
            self.hosted.go(1)
            self.hosted.note("Interrupted tasks need review. Open Monitor to inspect the last recorded work.")
        if self.background and not self.tray.isSystemTrayAvailable():
            self.showMinimized()

    def disconnect_account(self, logout):
        if not self.ws:
            return
        chatting = self.ws.chat.busy
        consequence = "The current reply will stop." if chatting else "Any running task will be paused."
        if logout and not message(self, "Sign out of Codex?",
                "This signs out the selected profile in other Codex clients on this computer too. "
                + consequence, "Sign out", danger=True):
            return
        if not logout and self.ws.active and not message(self,
                "Disconnect and stop the reply?" if chatting else "Disconnect and pause running tasks?",
                "Reconnect this account to use its queue again.", "Disconnect", danger=True):
            return
        owner = self.ws.owner
        profile = self.ws.settings["profile"]
        remember(profile, None)
        self.finish_session()
        self.welcome.profiles.blockSignals(True)
        self.welcome.profiles.select(profile)
        self.welcome.profiles.blockSignals(False)
        self.welcome.auto_key = None
        self.welcome.owner = owner
        self.welcome.start("logout" if logout else "check")

    def lost_account(self):
        if self.ws:
            self.stack.setCurrentWidget(self.welcome)
            for dialog in self.findChildren(QDialog):
                if dialog.isVisible():
                    dialog.reject()
            QTimer.singleShot(0, self, self.reset_account)

    def reset_account(self):
        if self.ws and self.ws.account_changed:
            profile = self.ws.settings["profile"]
            remember(profile, None)
            self.finish_session()
            self.welcome.begin(False, profile, "The Codex account changed. Rechecking…")

    def finish_session(self):
        self.tray_target = ""
        self.tray_status.setText("Sign in for task details")
        self.approval_action.setText("Approvals…")
        for item in (self.monitor_action, self.approval_action, self.pause_action):
            item.setEnabled(False)
        self.queue_action.setEnabled(False)
        self.stack.setCurrentWidget(self.welcome)
        if self.hosted:
            self.hosted.chat.close_session()
        if self.ws:
            self.ws.shutdown()
            self.ws = None
        if self.hosted:
            self.hosted.chat.speaker.stop()
            self.stack.removeWidget(self.hosted)
            self.hosted.deleteLater()
            self.hosted = None
        self.tray.setToolTip("Custom Codex · Sign in")

    def closeEvent(self, event):
        if self.ending:
            event.accept()
        elif not self.hosted:
            event.ignore()
            self.quit_requested()
        elif self.tray.isSystemTrayAvailable():
            event.ignore()
            self.hide()
        else:
            event.ignore()
            self.showMinimized()

    def quit_requested(self):
        if self.ws and (self.ws.deleting or self.ws.maintenance):
            self.present()
            return
        if self.ws and self.ws.media:
            self.present()
            if not message(self, "Stop the media request and quit?", "A request already sent to the API may still "
                           "be billed. Your result will be lost.", "Stop and quit", danger=True):
                return
        if self.ws and self.ws.active:
            self.present()
            if self.ws.chat.busy:
                if not message(self, "Stop the reply and quit?", "This reply will stop. Reopen the chat to "
                               "check partial work before continuing.", "Stop and quit", danger=True):
                    return
            elif not message(self, "Pause running tasks and quit?", "All running tasks will be paused. "
                           "No further tasks start until Custom Codex is open again.", "Pause and quit", danger=True):
                return
        self.exit_application()

    def exit_application(self):
        # A normal window Close hides to the tray. An explicit quit or approved
        # restart must not be vetoed by that same close event on a signed-in window.
        self.ending = True
        QApplication.exit(0)

    def shutdown(self):
        self.ending = True
        if self.hosted:
            self.hosted.chat.speaker.stop()
        self.timer.stop()
        self.tray.hide()
        if self.welcome.op:
            self.welcome.op.cancel()
            self.welcome.op.thread.join(1)
        self.finish_session()


def style(app):
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName("CustomCodex")
    app.setApplicationVersion(VERSION)
    app.setDesktopFileName("custom-codex")
    app.setWindowIcon(icon())
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)
    from appearance import initialise
    initialise(app)

def run(argv):
    app = QApplication([argv[0]])
    style(app)
    background = "--background" in argv[1:]
    try:
        instance = Instance()
        if not instance.acquire(background):
            return 0
    except OSError as exc:
        message(None, "Custom Codex could not start", str(exc))
        return 1
    try:
        main = MainWindow(background)
        instance.serve(main)
        app.aboutToQuit.connect(main.shutdown)
        for name in (signal.SIGTERM, signal.SIGINT):
            signal.signal(name, lambda *_: main.exit_application())
        main.launch()
        result = app.exec()
        if main.restore_copy:
            from recovery import recover
            try:
                recover(*main.restore_copy)
            except (ValueError, OSError) as exc:
                message(None,"Recovery did not finish", str(exc))
                main.restart=False
    finally:
        instance.close()
    if main.restart:
        import subprocess, sys
        from locations import BUNDLE, ROOT, child_options
        entry = (BUNDLE / "app" if BUNDLE else ROOT) / "app.py"
        try:
            subprocess.Popen([sys.executable, "-E", "-s", "-B", "-X", "utf8", str(entry)],
                             cwd=entry.parent, **child_options())
        except OSError:
            message(None,"Restart manually","Your queue is saved. Open Custom Codex again.")
    return result
