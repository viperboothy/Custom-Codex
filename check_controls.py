"""Website and recovery controls shared by the task composer, wizard, chat and task settings."""

import json
import subprocess
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QInputDialog,
    QMenu,
    QSpinBox,
    QWidget,
)

from dev_server import origin
from locations import ROOT, child_options
from project_history import storage
from ui_parts import Combo, Dialog, button, col, line, message, row
from web_preview import (
    AUTO,
    HELP,
    browser_command,
    browser_env,
    check_choice,
    engine_available,
    root_path,
    server_url,
    start_page,
)

TIP = (
    "Render the page on desktop, tablet and phone. Run any saved interaction test. Keep local screenshots. "
    "Only a diagnostic summary goes to Codex. A failed check stops the task for review."
)
BACKUP = (
    "Save a local checkpoint of supported project source files before each turn. "
    "Hidden files, large files, dependencies and common secret files are excluded. "
    "Review and restore in Project health."
)


class PageChoice(Dialog):
    def __init__(self, parent, folder, choice=AUTO):
        super().__init__(parent, "Website to check", 510, "Select page")
        self.folder = folder
        self.choice = choice
        kind = "server" if server_url(choice) else "file" if choice not in (AUTO, "") else AUTO
        self.mode = self.field(
            "Start page",
            Combo(
                "Website source",
                [
                    (AUTO, "Find index.html"),
                    ("file", "Project HTML file"),
                    ("server", "Running local server"),
                ],
                kind,
            ),
        )
        self.detail = self.hint("")
        self.name = line("Relative path, such as pages/about.html")
        self.name.setText(choice if kind == "file" else "")
        self.browse = button("Browse…", self.pick)
        self.body.addLayout(row((self.name, 1), self.browse))
        self.port = QSpinBox()
        self.port.setRange(1024, 65535)
        self.port.setPrefix("http://127.0.0.1:")
        self.port.setValue(int(choice.split(":")[-1]) if kind == "server" else 5173)
        self.port.setAccessibleName("Local server port")
        self.body.addWidget(self.port)
        self.hint(TIP)
        self.mode.currentIndexChanged.connect(self.update_copy)
        self.update_copy()

    def update_copy(self, *_):
        mode = self.mode.currentData()
        self.name.setVisible(mode == "file")
        self.browse.setVisible(mode == "file")
        self.port.setVisible(mode == "server")
        self.detail.setText(
            {
                AUTO: "Looks for index.html, index.htm, then index.html under dist, build, out or public.",
                "file": "Use a relative HTML path in the selected project, including a page you plan to create.",
                "server": "Use only your own website on this port. Start it in Project health or your terminal. "
                "The browser runs the served code and saved test actions. No server starts automatically.",
            }[mode]
        )

    def pick(self):
        if not self.folder or not Path(self.folder).is_dir():
            message(self, "Choose a folder first", "You can also type a relative file path.")
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Select HTML start page", str(self.folder), "Web pages (*.html *.htm)"
        )
        if path:
            try:
                self.name.setText(Path(path).relative_to(self.folder).as_posix())
            except ValueError:
                message(self, "Outside project", "Choose a web page inside the project folder.")

    def apply(self):
        mode = self.mode.currentData()
        choice = (
            origin(self.port.value())
            if mode == "server"
            else self.name.text().strip()
            if mode == "file"
            else AUTO
        )
        if not choice or mode == "file" and (server_url(choice) or choice == AUTO):
            raise ValueError("Enter the path of an HTML file.")
        self.choice = check_choice(choice)


class CheckOptions(QWidget):
    def __init__(self, folder, job=None):
        super().__init__()
        self.folder = folder
        self.verify = QCheckBox("Browser check")
        self.verify.setToolTip(TIP)
        self.entry = button("Page…", self.choose, "link")
        self.backup = QCheckBox("Checkpoint")
        self.backup.setToolTip(BACKUP)
        box = col(self, gap=0)
        box.addLayout(row(self.verify, self.entry, 1, self.backup, gap=5))
        self.verify.toggled.connect(self.refresh)
        self.reset(job)

    def refresh(self, *_):
        self.entry.setEnabled(self.verify.isChecked())
        custom = self.choice != AUTO
        self.entry.setText("Page •" if custom else "Page…")
        self.entry.setToolTip(self.choice if custom else "Find index.html or select a specific page")

    def choose(self):
        try:
            folder = self.folder()
        except (OSError, ValueError):
            folder = ""
        popup = PageChoice(self, folder, self.choice)
        if popup.exec():
            self.choice = popup.choice
            self.refresh()

    def reset(self, job=None):
        job = job or {}
        self.choice = job.get("webCheck") or AUTO
        self.verify.setChecked(bool(job.get("webCheck")))
        self.backup.setChecked(bool(job.get("checkpoint")))
        self.refresh()

    def value(self):
        return dict(
            webCheck=self.choice if self.verify.isChecked() else "", checkpoint=self.backup.isChecked()
        )


class BrowserSession:
    def __init__(self, home, profile, folder, choice, server=None):
        self.home, self.ws, self.server = home, home.ws, server
        if not engine_available():
            raise ValueError(HELP)
        if self.ws.closing or self.ws.account_changed:
            raise ValueError("Reconnect your account before opening a preview.")
        self.proc = subprocess.Popen(
            browser_command("preview"),
            cwd=ROOT,
            env=browser_env(),
            stdin=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            **child_options(),
        )
        self.timer = QTimer(home)
        self.timer.timeout.connect(self.poll)
        self.timer.start(500)
        self.closing = False
        with self.ws.lock:
            if not hasattr(self.ws, "previews"):
                self.ws.previews = set()
            self.ws.previews.add(self)
        try:
            self.proc.stdin.write(
                json.dumps([folder, choice, str(storage(self.ws, profile, folder))]).encode() + b"\n"
            )
            self.proc.stdin.flush()
        except OSError:
            self.close()
            raise

    def poll(self):
        if self.proc.poll() is not None:
            if not self.closing and self.proc.returncode:
                self.home.note(
                    "Could not open Browser preview. Check the full desktop download and Chromium sandbox."
                )
            self.close()
            self.timer.stop()
            self.timer.deleteLater()
            with self.ws.lock:
                self.ws.previews.discard(self)

    def close(self):
        if self.closing:
            return
        self.closing = True
        if self.server:
            self.server.close()
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        if self.proc.poll() is None:
            import threading

            def reap():
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait()

            threading.Thread(target=reap).start()


def choose_folder(parent, paths):
    if not paths:
        message(parent, "Choose a project folder", "Select a project with a local folder first.")
        return None
    if len(paths) == 1:
        return paths[0]
    folder, ok = QInputDialog.getItem(
        parent, "Project folder", "Choose a local folder", list(paths), 0, False
    )
    return folder if ok else None


def preview(home, profile, folder, choice=AUTO, server=None):
    try:
        if not folder or folder == home.ws.scratch():
            raise ValueError("Choose a project folder first.")
        root_path(folder)
        try:
            start_page(folder, choice or AUTO)
        except (OSError, ValueError):
            popup = PageChoice(home, folder, choice or AUTO)
            popup.mode.select("file")
            popup.detail.setText(
                "No start page found. Browse for an HTML file or select a running local server."
            )
            if not popup.exec():
                return
            choice = popup.choice
            start_page(folder, choice)
        return BrowserSession(home, profile, folder, choice or AUTO, server)
    except (OSError, ValueError) as exc:
        if server:
            server.close()
        message(home, "Preview unavailable", str(exc))


def project_tools(home, profile, paths, show_browser=False, choice=AUTO):
    folder = choose_folder(home, paths)
    if folder:
        if show_browser:
            return preview(home, profile, folder, choice)
        from project_health import Health

        home.dialog(Health, profile, folder, choice)


def chat_menu(chat):
    ws = chat.ws
    popup = QMenu(chat)
    profile, folder = ws.chat.profile, ws.chat.folder
    in_project = bool(folder and folder != ws.scratch())
    if not in_project:
        popup.addAction("Choose a project folder first").setEnabled(False)
    popup.addAction(
        "Browser preview…", lambda: preview(chat.home, profile, folder, chat.checks.choice)
    ).setEnabled(in_project)
    popup.addAction("Project health…", lambda: project_tools(chat.home, profile, [folder])).setEnabled(
        in_project
    )
    popup.addSeparator()
    for control, title, tip in [
        (chat.checks.verify, "Verify website on next send", TIP),
        (chat.checks.backup, "Checkpoint before next send", BACKUP),
    ]:
        action = popup.addAction(title)
        action.setToolTip(tip)
        action.setCheckable(True)
        action.setChecked(control.isChecked())
        action.setEnabled(in_project and not ws.chat.busy)

        def toggle(checked, control=control):
            if checked and chat.mode.currentData() != "desktop":
                chat.mode.select("development")
            control.setChecked(checked)

        action.triggered.connect(toggle)
    popup.setToolTipsVisible(True)
    popup.addAction("Choose page…", chat.checks.choose).setEnabled(in_project and not ws.chat.busy)
    popup.popup(chat.web.mapToGlobal(chat.web.rect().bottomLeft()))
    popup.aboutToHide.connect(popup.deleteLater)
