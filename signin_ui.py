"""The welcome page delegates authentication to the official Codex login flow."""
from PySide6.QtCore import Qt, QUrl, QSize, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QCheckBox, QWidget

import accounts
from locations import PROFILES, VERSION
from ui_parts import Combo, button, col, icon, label, message, panel, row, separator


class Welcome(QWidget):
    changed = Signal(object, str, dict)

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.setObjectName("base")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.owner = None
        self.op = None
        self.link = ""
        self.auto_key = None
        self.other = False
        self.changed.connect(self.receive)
        content = col(self, gap=15, pad=18)
        content.addStretch(1)
        shell, body = panel(pad=27, gap=12)
        shell.setFixedWidth(453)
        content.addLayout(row(1, shell, 1))
        logo = label()
        logo.setPixmap(icon().pixmap(QSize(50, 50)))
        from appearance import menu
        self.theme = button("Theme", lambda: None, "compact")
        self.theme.setMenu(menu(self.theme))
        body.addLayout(row(logo, label("Custom Codex", "title"), 1, self.theme, gap=13))
        body.addWidget(label("Manage projects, pick up interrupted work and decide when Codex can use your computer.",
                             "muted", wrap=True))
        body.addWidget(separator())
        self.heading = label("Sign in", "heading")
        body.addWidget(self.heading)
        self.profiles = Combo("Local Codex profile", list(PROFILES))
        self.profiles.currentIndexChanged.connect(self.profile_changed)
        body.addWidget(self.profiles)
        self.profiles.setVisible(len(PROFILES) > 1)
        self.status = label("Checking local sign-in…", "body", wrap=True, selectable=True)
        body.addWidget(self.status)
        self.code = label("", "number", selectable=True)
        self.code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.addWidget(self.code)
        self.keep = QCheckBox("Remember this account for auto-resume")
        self.keep.setChecked(True)
        body.addWidget(self.keep)
        self.enter = button("Continue", self.enter_account, "primary")
        self.login = button("Sign in with ChatGPT", lambda: self.start("browser"), "primary")
        self.device = button("Use a device code", lambda: self.start("device"))
        self.launch = button("Open sign-in page", self.open, "primary")
        self.cancel = button("Cancel sign-in", self.cancel_login)
        self.signout = button("Sign out of this Codex profile", self.logout, "link")
        self.retry = button("Check again", lambda: self.start("check"), "link")
        for widget in (self.enter, self.login, self.device, self.launch, self.cancel, self.signout, self.retry):
            body.addWidget(widget)
        body.addWidget(separator())
        body.addWidget(label("Sign-in opens in your browser. Your account, local projects and queue stay on this computer. Codex receives the content of tasks you run.",
                             "muted", wrap=True))
        foot = label(f"Independent desktop client   ·   Version {VERSION}", "small")
        foot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        content.addWidget(foot)
        content.addStretch(1)
        self.display("busy")

    @property
    def profile(self):
        return self.profiles.currentData()

    def display(self, page):
        self.heading.setText({"known": "Welcome back", "waiting": "Finish in your browser",
                              "busy": "Connecting…", "error": "Connection issue"}.get(page, "Sign in"))
        self.profiles.setEnabled(page not in ("busy", "waiting"))
        self.enter.setVisible(page == "known")
        self.signout.setVisible(page == "known")
        self.login.setVisible(page == "new")
        self.device.setVisible(page == "new")
        self.retry.setVisible(page in ("new", "error", "known"))
        self.keep.setVisible(page in ("new", "known", "waiting"))
        self.cancel.setVisible(page == "waiting" or
                               (page == "busy" and self.op and self.op.action in ("device", "browser")) is True)
        self.launch.setVisible(page == "waiting")
        self.code.setVisible(page == "waiting" and bool(self.code.text()))

    def begin(self, auto=True, profile=None, note=None):
        choice, expected = accounts.previous()
        self.auto_key = expected if auto else None
        self.profiles.blockSignals(True)
        self.profiles.select(profile or choice)
        self.profiles.blockSignals(False)
        self.start("check", note=note)

    def profile_changed(self, *_):
        self.auto_key = None
        self.start("check")

    def clear_login(self):
        self.link = ""
        self.code.clear()
        self.status.clear()
        self.owner = None

    def start(self, action, note=None):
        if self.op:
            self.op.cancel()
        if action in ("browser", "device") and self.other:
            if not message(self, "Replace the current Codex login?",
                           "This profile uses a different sign-in method. Changing it also affects other Codex clients using this profile.",
                           "Continue"):
                return
        previous = self.owner
        self.clear_login()
        self.op = accounts.SignIn(self.profile, action, self.changed.emit, expected=previous)
        self.status.setText(note or {"check": "Checking the local Codex profile…",
                    "logout": "Signing out of this profile…"}.get(action, "Starting secure sign-in…"))
        self.display("busy")
        self.op.start()

    def open(self):
        if self.link and not QDesktopServices.openUrl(QUrl(self.link)):
            self.status.setText("Could not launch the default browser. Cancel and try device code sign-in.")

    def receive(self, task, event, data):
        if task is not self.op or task.cancelled.is_set():
            return
        if event == "authorize":
            self.link = data["url"]
            self.code.setText(data.get("code", ""))
            self.status.setText("Enter this code only on OpenAI’s sign-in page." if self.code.text() else
                                "Complete sign-in on the OpenAI page. This window will update automatically.")
            self.display("waiting")
            self.open()
            return
        self.op = None
        self.clear_login()
        if event == "error":
            self.status.setText(data["reason"])
            self.auto_key = None
            self.display("error")
            return
        self.owner = data["owner"]
        self.other = data["other"]
        if self.owner:
            self.status.setText("   ·   ".join(x for x in [self.owner.email or "ChatGPT", self.owner.workspace,
                                                        self.owner.plan.title()] if x))
            self.display("known")
            if self.owner.key == self.auto_key or task.action in ("browser", "device"):
                self.enter_account()
        else:
            self.status.setText("Use your own ChatGPT account for the Codex allowance and projects on this computer." if
                                not self.other else "This profile has another login method. Sign in with ChatGPT to see included Codex usage.")
            self.display("new")
        self.auto_key = None

    def enter_account(self):
        if self.owner:
            self.host.connect_account(self.profile, self.owner, self.keep.isChecked())

    def logout(self):
        if message(self, "Sign out of Codex?", "This also signs out other Codex clients sharing this profile on this computer.",
                   "Sign out", danger=True):
            self.auto_key = None
            accounts.remember(self.profile, None)
            self.start("logout")

    def cancel_login(self):
        self.auto_key = None
        if self.op:
            self.op.cancel()
            self.op = None
        self.start("check")
