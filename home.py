"""Main native window content, usage, project dashboard and live approvals."""
from PySide6.QtCore import Qt, QTimer, QSize
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QMenu, QProgressBar, QSizePolicy,
                               QStackedWidget, QWidget)

from accounts import remember
from approval_ui import ApprovalCentre
from approval_policy import remaining
from ui_parts import Combo, StatusLink, line
from dashboard import Dashboard
from chat_ui import ChatPage
from delete_ui import ConfirmDelete
from deletion import Target
from live_ui import QuestionButton
from locations import BUILD_LABEL, VERSION
from notifications_ui import NoticeLog, NotificationCentre
from support_ui import Diagnostics, Report, WhatsNew
from routing import allowance, balance
from settings_ui import Credit, credit_usd, Access, Billing, KEY_STATUS, Preferences, Reserve, cost_text, paid_folders, usd
from sync_center import SyncCenter
from tasks_ui import Activity, QueuePage
from ui_parts import (Dialog, ReadDialog, button, clipped, col, duration, icon, label, layout, message,
                      now_text, panel, row, text_area)


class Metric(QWidget):
    def __init__(self, title, link, action, bar=False):
        super().__init__()
        self.setObjectName("metric")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        outer = col(self, gap=0)
        self.card = QWidget()
        outer.addWidget(self.card)
        self.shortcut = button(title, action, "link")
        self.shortcut.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.shortcut.hide()
        outer.addWidget(self.shortcut)
        content = col(self.card, gap=4, pad=(13, 9, 13, 11))
        self.headline = label(title, "eyebrow")
        self.manage = button(link, action, "link")
        content.addLayout(row(self.headline, 1, self.manage, gap=4))
        self.value = label("", "number")
        content.addWidget(self.value)
        self.caption = label("", "muted")
        content.addWidget(self.caption)
        self.bar = None
        if bar:
            self.bar = QProgressBar()
            self.bar.setAccessibleName(title)
            self.bar.setTextVisible(False)
            self.bar.setRange(0, 100)
            content.addWidget(self.bar)
        else:
            content.addSpacing(5)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def set(self, value, caption, tooltip="", progress=None):
        clipped(self.value, value, tooltip or value)
        clipped(self.caption, caption, tooltip or caption)
        self.setToolTip(tooltip)
        if self.bar:
            self.bar.setValue(round(progress or 0))
        self.short_text()

    def short_text(self):
        if self.shortcut.isHidden():
            return
        title = self.headline.text().title().replace("Api", "API") + "  " + self.value.text()
        self.shortcut.setText(self.shortcut.fontMetrics().elidedText(
            title, Qt.TextElideMode.ElideRight, max(1, self.width() - 16)))
        self.shortcut.setToolTip(title + "\n" + (self.toolTip() or self.caption.text()))
        self.shortcut.setAccessibleName(title + " · " + self.manage.text())

    def density(self, short, tiny):
        # Keep all five controls available as clickable readings on very short screens.
        self.shortcut.setVisible(tiny)
        self.card.setVisible(not tiny)
        self.caption.setVisible(not short)
        self.card.layout().setSpacing(2 if short else 4)
        self.card.layout().setContentsMargins(*((10, 4, 10, 5) if short else (13, 9, 13, 11)))
        self.layout().setContentsMargins(*((3, 2, 3, 2) if tiny else (0, 0, 0, 0)))
        self.short_text()


class Approve(Dialog):
    def __init__(self, home, request):
        payment = request.get("payment")
        super().__init__(home, "Confirm API charge" if payment else "Approval required", 560,
                         "Send with paid API" if payment else "Allow once")
        self.ws, self.req = home.ws, request
        self.save_btn.setAutoDefault(False)
        self.cancel_btn.setText("Keep draft" if payment else "Deny")
        self.cancel_btn.setDefault(True)
        self.hint(request["job"])
        self.body.addWidget(label(request["title"], "subhead", wrap=True))
        detail = text_area("Requested action", read=True)
        detail.setPlainText(request["detail"])
        detail.setMinimumHeight(135 if request.get("canSaveCommand") else 195)
        self.body.addWidget(detail)
        if payment:
            self.resize(560, min(530, self.screen().availableGeometry().height() - 65))
        self.remember = self.scope = None
        self.clock = self.hint(remaining(request))
        if request.get("canSaveCommand") and not payment:
            self.scope = Combo("Approve this exact command", [("once", "Allow once"),
                ("run", "Remember for this run"), ("project", "Remember for this project")])
            self.body.addWidget(self.scope)
            self.rule_title = line("Optional name, for example Unit tests")
            self.rule_title.setAccessibleName("Optional command permission name")
            self.rule_title.setMaxLength(70)
            self.body.addWidget(self.rule_title)
            self.rule_title.hide()
            self.hint("Only this exact command and access in this folder. Scripts can change. "
                      "Manage saved commands in Approvals. Stop all disables them.  ·  " + request["identity"])
            self.scope.currentIndexChanged.connect(self.scope_changed)
            self.resize(600, min(600, self.screen().availableGeometry().height() - 55))
        elif payment and request.get("canRemember"):
            self.remember = QCheckBox("Don’t ask again for Paid API only in this chat")
            self.body.addWidget(self.remember)
            self.hint("After a successful reply, each message you send here can charge your key, including "
                      "tool and web search costs. Choose Ask each time to undo. Switching chats or allowance, "
                      "changing billing settings, Stop all or quitting clears this choice.")
        else:
            self.hint("Approval covers this message only. Closing keeps your draft and sends nothing." if payment else
                      "Check the target and the exact requested action. Closing this prompt denies the request.")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check)
        self.timer.start(300)

    def scope_changed(self, *_):
        save = self.scope.currentData() != "once"
        self.rule_title.setVisible(save)
        self.save_btn.setText("Allow and remember" if save else "Allow once")

    def check(self):
        self.clock.setText(remaining(self.req))
        if self.req["id"] not in self.ws.approvals or self.ws.closing:
            self.reject()

    def apply(self):
        self.ws.change(dict(op="answer", id=self.req["id"], allow=True,
                            scope=self.scope.currentData() if self.scope else "once",
                            title=self.rule_title.text() if self.scope else "",
                            remember=bool(self.remember and self.remember.isChecked())))

    def reject(self):
        try:
            self.ws.change(dict(op="answer", id=self.req["id"], allow=False))
        except ValueError:
            pass
        super().reject()


class Home(QWidget):
    def __init__(self, host, ws, remembered=True):
        super().__init__()
        self.host = host
        self.setObjectName("base")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.ws = ws
        self.remembered = remembered
        self.state = ws.view()
        self.toast = ""
        self.working = False
        self.active_dialog = None
        self.last_approval = None
        self.was_maximised = False
        self.toast_timer = QTimer(self)
        self.toast_timer.setSingleShot(True)
        self.toast_timer.timeout.connect(lambda: self.note(""))
        shell = col(self, gap=0)
        top, bar = panel("bar", gap=6, pad=(18, 12, 18, 12), vertical=False)
        self.toolbar = bar
        logo = self.logo = label()
        logo.setPixmap(icon().pixmap(QSize(33, 33)))
        bar.addWidget(logo)
        self.brand = label("Custom Codex", "brand")
        self.build = label(BUILD_LABEL, "small")
        self.build.setToolTip(f"Custom Codex {VERSION} · {BUILD_LABEL}")
        branding = col(gap=0)
        branding.addWidget(self.brand)
        branding.addWidget(self.build)
        bar.addLayout(branding)
        bar.addSpacing(16)
        self.nav = QButtonGroup(self)
        for i, title in [(0, "Projects"), (3, "Chat"), (1, "Queue"), (2, "Activity")]:
            btn = button(title, lambda n=i: self.go(n), "nav")
            btn.setCheckable(True)
            self.nav.addButton(btn, i)
            bar.addWidget(btn)
        bar.addStretch(1)
        self.refresh_btn = button("Refresh", lambda: self.change("refresh"), "quiet")
        self.sync_button = button("Sync", self.sync_apps, "quiet")
        self.stop = button("Stop all", self.toggle_queue, "danger")
        self.prefs = button("Settings", self.open_preferences, "quiet")
        self.account = button("Account", self.account_menu)
        for widget in (self.sync_button, self.refresh_btn, self.prefs, self.stop, self.account):
            bar.addWidget(widget)
        shell.addWidget(top)
        content = col(gap=13, pad=(18, 14, 18, 10))
        shell.addLayout(content, 1)
        self.metrics = QWidget()
        strip = layout(self.metrics, gap=12)
        self.outer_content = content
        self.news = None
        self.offer_news(getattr(ws, "previous_version", ""))
        self.codex = Metric("CODEX LEFT", "Details", self.usage_details, True)
        self.reserve = Metric("RESERVE", "Edit", lambda: self.dialog(Reserve), True)
        self.api = Metric("API ACCESS", "Manage", lambda: self.dialog(Billing), True)
        self.credit = Metric("API CREDIT", "Set", lambda: self.dialog(Credit))
        self.pc = Metric("DESKTOP", "Configure", lambda: self.dialog(Access))
        for metric in (self.codex, self.reserve, self.api, self.credit, self.pc):
            strip.addWidget(metric, 1)
        content.addWidget(self.metrics)
        self.banner, banner = panel("approval", pad=(14, 9, 14, 9), vertical=False)
        self.approval_text = label("", "warning")
        self.approval_text.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        banner.addWidget(self.approval_text, 1)
        banner.addWidget(button("Deny", self.decline, "compact"))
        banner.addWidget(button("Review request", self.review, "primary"))
        self.banner.hide()
        content.addWidget(self.banner)
        self.pages = QStackedWidget()
        self.dashboard = Dashboard(self)
        self.queue = QueuePage(self)
        self.activity = Activity(self)
        self.tool_sections = {}
        self.alerts = NoticeLog(ws.file)
        self.chat = ChatPage(self)
        self.add_tool("Skills manager…", lambda: self.chat.open_skills())
        self.add_tool("Research reports…", lambda: self.chat.open_reports())
        self.add_tool("Preview local file…", lambda: self.chat.open_output())
        self.add_tool("Undo last action", lambda: self.chat.undo_action(), "Edit")
        self.add_tool("Report a bug…", lambda: self.dialog(Report), "Help && support")
        self.add_tool("Suggest a feature…", lambda: self.dialog(Report, True), "Help && support")
        self.add_tool("Run diagnostics…", lambda: self.dialog(Diagnostics), "Help && support")
        self.add_tool("What’s new…", lambda: self.dialog(WhatsNew), "Help && support")
        for page in (self.dashboard, self.queue, self.activity, self.chat):
            self.pages.addWidget(page)
        content.addWidget(self.pages, 1)
        self.status = StatusLink("positive")
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.time = label("", "muted")
        self.approval_btn = button("Approvals", lambda: self.dialog(ApprovalCentre), "link")
        self.tools = button("Tools ▴", self.open_tools, "link", "Project tools, undo, help and support")
        self.update_btn = self.tool_sections["Help && support"].addAction("Updates", self.open_updates)
        self.update_btn.setVisible(False)
        self.notifications = button("Notifications", lambda: self.dialog(NotificationCentre), "link")
        self.questions = QuestionButton(self)
        self.monitor_btn = button("Monitor", self.monitor, "link")
        from recovery_ui import RestartReview
        self.recovery_button = button("Review saved work", lambda: self.dialog(RestartReview), "link")
        self.recovery_button.setVisible(bool(ws.recovery_notice or any(j.get("recovered") for j in ws.jobs)))
        content.addLayout(row((self.status, 1), self.recovery_button, self.questions, self.tools,
                              self.notifications, self.monitor_btn, self.approval_btn, self.time))
        self.apply_density()
        import context_menus
        context_menus.bind(self, lambda menu, target: context_menus.page_menu(self, menu, target))
        self.go(0)
        self.refresh()
        for key, target in (("Ctrl+1", lambda: self.go(0)), ("Ctrl+2", lambda: self.go(1)),
                            ("Ctrl+3", lambda: self.go(2)), ("Ctrl+4", lambda: self.go(3)),
                            ("Ctrl+N", lambda: self.chat.new_chat() if self.pages.currentIndex() == 3 else self.compose(None)),
                            ("Ctrl+R", lambda: self.change("refresh")), ("F11", self.fullscreen),
                            ("Ctrl+,", lambda: self.dialog(Preferences)),
                            ("F1", lambda: self.dialog(Preferences, "Help & Support"))):
            QShortcut(QKeySequence(key), self, activated=target)

    def offer_news(self, previous):
        from updates import version
        from updates_ui import log_update, updater
        try:
            if not previous or version(previous) >= version(VERSION):
                return
        except ValueError:
            return
        log_update(updater(), "Version opened", version=VERSION)
        self.news, strip = panel("toast", pad=(10, 4, 10, 4), vertical=False)
        title = label("", "positive")
        clipped(title, f"New in {VERSION}   ·   Reopen chats at the latest reply, collapse Chats and track elapsed time.")
        strip.addWidget(title, 1)
        strip.addWidget(button("What’s new", lambda: self.dialog(WhatsNew), "link"))
        strip.addWidget(button("Dismiss", self.dismiss_news, "compact"))
        self.outer_content.addWidget(self.news)

    def dismiss_news(self):
        if self.news:
            self.news.hide()
            self.news.deleteLater()
            self.news = None

    def add_tool(self, title, action, section="Project tools"):
        if section not in self.tool_sections:
            self.tool_sections[section] = QMenu(section, self)
        return self.tool_sections[section].addAction(title, action)

    def open_tools(self):
        menu = QMenu(self)
        for section in self.tool_sections.values():
            menu.addMenu(section)
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.tools.mapToGlobal(self.tools.rect().topLeft()))

    def fullscreen(self):
        if self.host.isFullScreen():
            if self.was_maximised:
                self.host.showMaximized()
            else:
                self.host.showNormal()
        else:
            self.was_maximised = self.host.isMaximized()
            self.host.showFullScreen()

    def open_updates(self):
        self.dialog(Preferences, "Updates")

    def open_preferences(self):
        if self.update_btn.isVisible():
            self.open_updates()
        else:
            self.dialog(Preferences)

    def monitor(self):
        from monitor_ui import Monitor
        self.dialog(Monitor)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.apply_density()

    def apply_density(self):
        compact = self.ws.settings.get("compactMode", False)
        screen = self.screen().availableGeometry()
        tiny = self.height() < 550 or screen.height() < 600
        narrow = self.width() < 945 or screen.width() < 945
        short = self.height() < 674 or compact or tiny
        self.logo.setVisible(not compact and self.width() >= 1050 and not narrow)
        self.toolbar.setContentsMargins(*((8, 4, 8, 4) if narrow or tiny else (12, 5, 12, 5) if compact else
                                          (14, 7, 14, 7) if short else (18, 10, 18, 10)))
        self.toolbar.setSpacing(1 if narrow else 3 if compact else 6)
        self.time.setVisible(self.width() >= 970 and not compact)
        detail=self.dashboard.detail_content
        dense=self.height()<760 or compact
        detail.setSpacing(4 if dense else 9)
        detail.setContentsMargins(*((10,8,10,8) if dense else (14,14,14,14)))
        self.outer_content.setSpacing(4 if tiny else 8 if short else 13)
        self.outer_content.setContentsMargins(*((9, 4, 9, 4) if tiny else
                                                (14, 8, 14, 6) if short else (18, 14, 18, 10)))
        self.banner.layout().setContentsMargins(*((9, 2, 9, 2) if tiny else (14, 9, 14, 9)))
        for metric in (self.codex, self.reserve, self.api, self.credit, self.pc):
            metric.density(short, tiny)

    def go(self, index):
        self.nav.button(index).setChecked(True)
        self.pages.setCurrentIndex(index)
        if self.news:
            self.news.setVisible(not self.state["approvals"] and index in (0, 1))
        self.metrics.setVisible(index != 3 or not self.chat.focus.isChecked())
        if index != 3:
            self.chat.speaker.stop(False)
        if index == 2:
            self.activity.refresh(self.state)

        if index == 3:
            self.chat.refresh(self.state, self.dashboard.projects)
            self.chat.prompt.setFocus()

    def open_chat(self, folder=None, thread=None, project=None):
        self.go(3)
        self.chat.activate(folder, thread, project)

    def open_project(self, key):
        if not any(p["key"] == key for p in self.dashboard.projects):
            self.note("Project unavailable. Refresh projects and try again.")
            return
        self.go(0)
        self.dashboard.open_project(key)

    def delete_project(self, project):
        if project:
            self.dialog(ConfirmDelete, Target.project(project))

    def delete_chat(self, thread):
        if thread and thread.get("profile") and "updated" in thread:
            self.dialog(ConfirmDelete, Target.chat(thread))
        else:
            self.ws.scan.set()
            self.note("Refreshing saved chats. Select this chat again when it appears.")

    def after_delete(self, target, clears_chat):
        if target.kind == "chat":
            from chat_state import key_id
            ids = getattr(self.ws, "deleted_chat_ids", None) or {target.ident}
            self.ws.deleted_chat_ids = frozenset()
            clears_chat = clears_chat or self.chat.last_draft in ids
            for ident in ids:
                self.alerts.forget_thread(target.profile, ident)
                self.chat.drafts.pop(ident, None)
                self.chat.file_drafts.pop(ident, None)
                self.chat.read_state.seen.pop(key_id(target.profile, ident), None)
                self.chat.read_state.unread.discard((target.profile, ident))
            # An undo entry can contain both thread text and attachment bytes.
            self.chat.undo.forget(target.profile, ids)
            if clears_chat and not self.ws.chat.thread:
                self.chat.files.clear()
                self.chat.files_changed()
                self.chat.prompt.clear()
                self.chat.pc.setChecked(False)
                self.chat.failed_draft = None
            self.queue.composer.forget_chat(target.ident, target.name)
            self.chat.index_key = self.chat.last = self.activity.last_log = None
        self.refresh()
        self.chat.refresh(self.state, self.dashboard.projects)
        self.activity.refresh(self.state)
        self.note("Chat deleted" if target.kind == "chat" else "Project removed. Files and chats kept.")

    def compose(self, project, thread=None, browse=False):
        if (project is None and not thread and not browse) or self.queue.composer.prepare(project, thread, browse):
            self.queue.open_editor()

    def change(self, op, **kwargs):
        if op=="refresh":
            self.dashboard.reviews.signature=None
        try:
            self.ws.change(dict(op=op, **kwargs))
        except (ValueError, OSError) as exc:
            message(self, "Could not complete the action", str(exc))
            return False
        self.refresh()
        if op == "refresh":
            self.note("Refreshing projects and allowance…")
        return True

    def dialog(self, cls, *args):
        box = cls(self, *args)
        previous = self.active_dialog
        self.active_dialog = box
        result = box.exec()
        box.deleteLater()
        self.active_dialog = previous
        if not self.ws.closing:
            self.refresh()
        return result

    def sync_apps(self):
        self.dialog(SyncCenter)

    def account_menu(self):
        owner = self.ws.owner
        menu = QMenu(self)
        profile = self.state["settings"]["profile"]
        lines = [owner.email or "ChatGPT account", "  ·  ".join(dict.fromkeys(
                 text for text in (owner.workspace, owner.plan.title()) if text))]
        for txt in dict.fromkeys(lines):
            if txt:
                menu.addAction(txt.replace("&", "&&")).setEnabled(False)
        menu.addSeparator()
        menu.addAction("Profile  ·  " + profile.replace("&", "&&") + "…", self.sync_apps)
        menu.addSeparator()
        menu.addAction("Disconnect this app", lambda: self.host.disconnect_account(False))
        menu.addAction("Sign out of Codex on this PC…", lambda: self.host.disconnect_account(True))
        menu.addSeparator()
        menu.addAction("Quit Custom Codex", self.host.quit_requested)
        menu.popup(self.account.mapToGlobal(self.account.rect().bottomLeft()))
        menu.aboutToHide.connect(menu.deleteLater)

    def switch_profile(self, profile):
        s = self.state["settings"]
        self.ws.change(dict(op="settings", profile=profile, mode=s["mode"], notify=s["notify"],
                            apps=[], screen=False, input=False))
        remember(profile, self.ws.owner if self.remembered else None)
        self.refresh()

    def use_profile(self, profile, action="Continue", carry=False):
        if profile == self.ws.settings["profile"]:
            return True
        if not self.ws.owner or profile not in self.ws.catalog:
            self.note("Refresh and connect the matching account for this profile.")
            return False
        if self.ws.active or self.ws.media or self.ws.side_request or self.chat.reading_files:
            self.note("Finish the active task, file import or message before switching profiles.")
            return False
        detail = ("Your draft, attachments and any imported conversation will move into the new chat. " if carry else "")
        if not message(self, "Use " + profile + "?", action + " in the " + profile + " profile. " + detail +
                "Only this profile’s queue tasks can run while it is selected. Desktop permissions and "
                "session keys will be cleared. Saved keys load separately for this profile.", "Switch profile"):
            return False
        try:
            self.switch_profile(profile)
        except (OSError, ValueError) as exc:
            self.note(str(exc))
            return False
        return True

    def toggle_queue(self, action=None):
        # An in-flight reply finishing between paint and click must never turn
        # a visible Stop all action into permission to enable background work.
        stopping = (action or self.stop.text()) == "Stop all"
        if stopping:
            self.chat.speaker.stop()
            from media_ui import MediaDialog
            if isinstance(self.active_dialog, MediaDialog):
                self.active_dialog.reject()
        if not stopping and (self.ws.chat.busy or self.ws.media or self.ws.side_request or self.ws.settings["enabled"]):
            self.refresh()
            return
        cleared = self.state["projectKey"] or self.state["api"].get("connected")
        if self.change("stop" if stopping else "enable") and stopping and cleared:
            self.note("Queue stopped   ·   Saved keys kept   ·   Desktop permissions cleared" if
                      self.state["savedKeys"] else "Queue stopped   ·   Session keys and desktop permissions cleared")

    def note(self, value):
        self.toast = value
        if value:
            self.toast_timer.start(3400)
        self.update_status()

    def decline(self):
        if self.state["approvals"]:
            self.change("answer", id=self.state["approvals"][0]["id"], allow=False)

    def review(self):
        if self.state["approvals"]:
            self.dialog(Approve, self.state["approvals"][0])

    def review_payment(self, ident):
        if (self.pages.currentIndex() == 3 and self.isVisible() and self.window().isActiveWindow()
                and not self.active_dialog and not QApplication.activeModalWidget()
                and ident in self.ws.approvals and self.state["approvals"]
                and self.state["approvals"][0]["id"] == ident):
            self.review()


    def usage_lines(self):
        s = self.state
        if not s["limits"]:
            return [s["error"] or "Reading current Codex usage…"]
        return [f"{duration(w['minutes'])}   ·   {w['left']:g}% left   ·   " +
                ("Resets " + now_text(w["reset"]) if w.get("reset") else "Reset unknown")
                for w in s["limits"]["windows"]]

    def usage_details(self):
        s = self.state
        header = self.ws.owner.plan.title() + "   ·   " + s["settings"]["profile"]
        copy = "\n\n".join([header, *self.usage_lines(),
            "Last successful check   " + now_text(s["checked"]),
            "The lowest reported window governs this queue. After a reset, Codex must confirm that "
            "included usage is available before work resumes.",
            "Edit your personal reserve to keep some allowance available for yourself."])
        self.dialog(ReadDialog, "Codex allowance", copy)

    def show_metrics(self):
        s = self.state
        settings, report = s["settings"], s["api"]
        limits = s["limits"]
        left = balance(limits)
        reserve = settings["reserve"]
        if left is None:
            self.codex.set("Unavailable" if s["error"] else "Checking…", "Select Details for usage",
                           "\n".join(self.usage_lines()))
        else:
            caption = "   ·   ".join(f"{duration(w['minutes'])} {w['left']:g}%" for w in limits["windows"])
            self.codex.set(f"{left:g}%", caption, "\n".join(self.usage_lines()), left)
        self.reserve.set(f"{reserve}%", f"{max(0, left - reserve):g}% for the queue" if left is not None else
                         "Of every usage window", progress=reserve)
        amount = settings["budget"]
        key_label, info = KEY_STATUS[s["modelCheck"]]
        saved = "project" in s["savedKeys"] and s["projectKey"]
        if saved and s["modelCheck"] == "untested":
            key_label, info = "Key saved", "Saved project key loaded. Test it in Manage."
        self.api.headline.setText("API ACCESS")
        self.api.bar.setVisible("left" in report and not s["vaultStatus"])
        if s["vaultStatus"]:
            display = "Unlock keys" if s["vaultStatus"] == "locked" else "Opening…"
            caption = "Retry in Manage" if s["vaultStatus"] == "locked" else "Reading saved keys"
        elif report.get("error"):
            display = "Report failed"
            caption = "See Allowance in Manage"
        elif "left" in report:
            self.api.headline.setText("API LEFT")
            display = usd(report["left"]) + "  ·  " + str(round(report.get("percent", 0))) + "%"
            basis = "Org limit" if report.get("basis") == "organization" else "Budget"
            caption = basis + " " + usd(report.get("cap", amount)) + "   ·   " + key_label
        elif "spent" in report:
            self.api.headline.setText("API SPENT")
            display = usd(report["spent"])
            caption = "This month   ·   " + key_label
        elif report.get("connected"):
            display = "Reading…" if report.get("busy") else "Refresh needed"
            caption = key_label
        else:
            display = key_label
            if amount:
                caption = "Cost report needed"
            elif s["modelCheck"] == "untested":
                caption = "Allowance in Manage" if saved else "Test key in Manage"
            elif s["modelCheck"] in ("cleared", "off"):
                caption = "Add a key in Manage"
            elif s["modelCheck"] == "verified":
                caption = paid_folders(settings)
            else:
                caption = "See Manage for details"
        self.api.set(display, caption, info + "\n" + paid_folders(settings) + " in this profile.\n" +
                     cost_text(report, amount), report.get("percent"))
        entry, estimate = report.get("credit"), report.get("estimate")
        link = report.get("link", {})
        paired = link.get("paired")
        self.credit.manage.setText("Reader" if paired or link.get("setup") else "Update" if entry else "Set")
        self.credit.headline.setText("API CREDIT")
        if entry:
            saved_at = now_text(entry["saved"])
            saved = credit_usd(entry["cents"])
            detail = "Saved " + saved + " on " + saved_at + "."
            if estimate is not None:
                if entry.get("source") == "billing":
                    detail = "Last Billing reading " + saved + " on " + saved_at + "."
                self.credit.set("≈ " + credit_usd(estimate), "Est. from reported costs",
                                detail + " Estimate through " + now_text(report["checked"]) + ".")
            elif entry.get("source") == "billing":
                active = link.get("live")
                self.credit.set(saved, ("Billing · " if active else "Last read · ") + saved_at,
                                "OpenAI Billing · " + saved_at + "\n" + link.get("message", ""))
                if not active:
                    self.credit.headline.setText("LAST CREDIT")
            else:
                self.credit.set(saved, "Saved " + saved_at, detail + " Update from OpenAI billing.")
                if self.height() < 674:
                    self.credit.headline.setText("SAVED CREDIT")
        elif paired or link.get("setup"):
            self.credit.set("Waiting", "Open Reader for details", link["message"])
        else:
            self.credit.set("—", "Set up credit reader", "Sync the displayed balance from OpenAI Billing or enter it manually.")
        apps = s["access"]["input"]
        screen = s["access"]["screen"]
        detail = ("Controls + screen" if apps and screen else "App controls" if apps else
                  "Screenshots" if screen else "Off")
        self.pc.set(detail, (str(len(settings["apps"])) + " selected   ·   " if apps else "") +
                    ("Ask first" if apps or screen else "Approval required"))
        can_stop = settings["enabled"] or s["chat"]["busy"] or bool(self.ws.media or self.ws.runs or self.ws.side_request)
        label = "Stop all" if can_stop else "Enable queue"
        self.stop.setToolTip("Stop tasks and clear desktop access and session-only keys. Saved keys stay." if can_stop
                             else "Enable dispatch. Manual tasks wait for Run once.")
        if self.stop.text() != label:
            self.stop.setText(label)
            self.stop.setObjectName("danger" if can_stop else "primary")
            self.stop.style().unpolish(self.stop)
            self.stop.style().polish(self.stop)

    def open_status(self):
        from status_ui import open_status
        state = self.state
        if self.toast:
            return
        if state["chat"]["busy"] or self.ws.media or self.ws.side_request:
            self.go(3)
            return
        running = [j for j in state["jobs"] if j["state"] == "Running"]
        if len(running) == 1:
            open_status(self, running[0]["id"])
        elif running:
            self.go(1)
            self.queue.show_running()
        elif state["settings"]["enabled"] and not state.get("quiet") and (state["error"] or
                allowance(state["limits"], state["settings"]["reserve"]) != "available"):
            self.usage_details()
        else:
            self.go(1)

    def update_status(self):
        s = self.state
        settings = s["settings"]
        queue_state = allowance(s["limits"], settings["reserve"])
        active = next((j for j in s["jobs"] if j["state"] == "Running"), None)
        if self.ws.media:
            text = "Paid media request in progress"
        elif s["chat"]["busy"]:
            text = "Direct chat running   ·   " + ("Queue enabled" if settings["enabled"] else "Queue stopped")
        elif self.ws.side_request:
            text = "Side conversation running"
        elif not settings["enabled"]:
            text = "Finishing current turns · new starts paused" if active else "Queue stopped"
        elif len(s.get("streams", {})) > 1:
            text = f"{len(s['streams'])} tasks running"
        elif s.get("quiet") and not active:
            text = s["quiet"]
        elif active:
            text = ("Paid API running" if active.get("source") == "api" else "Running") + "   ·   " + active["title"]
        elif s["error"]:
            text = "Codex allowance unavailable   ·   Open Details to check the connection"
        else:
            text = {"unknown": "Checking allowance", "reserved": "Reserve reached", "empty": "Codex exhausted",
                    "blocked": "Waiting for Codex", "available": "Queue enabled"}[queue_state]
        role = "positive" if self.toast or (settings["enabled"] and not s["error"]) else "warning"
        if self.status.objectName() != role:
            self.status.setObjectName(role)
            self.status.style().unpolish(self.status)
            self.status.style().polish(self.status)
        self.status.set_action(None if self.toast else self.open_status)
        clipped(self.status, self.toast or ("●   " + text), self.toast or text + "\nOpen status")
        self.time.setText(settings["profile"] + "    ·    " + (
            "Usage checked " + now_text(s["checked"])[-5:] if s["checked"] else "Connecting…"))

    def refresh(self):
        if self.working or self.ws.closing:
            return
        self.working = True
        try:
            self.state = s = self.ws.view()
            if s["accountChanged"]:
                self.host.lost_account()
                return
            self.show_metrics()
            self.alerts.observe(self)
            count = self.alerts.unread(s["settings"])
            self.notifications.setText("Notifications" + (f" · {count}" if count else ""))
            self.notifications.setToolTip(self.alerts.error or "Queue, approvals, allowance, spending and system alerts")
            self.questions.refresh()
            sharing = s["chat"]["thread"] in self.ws.sync.active
            self.sync_button.setText("Sync •" if sharing else "Sync")
            self.sync_button.setToolTip(("Sharing new replies until locked or paused.\n" if sharing else "") +
                                        (self.ws.sync.status or "Sync with local Codex, ChatGPT and other computers"))
            self.dashboard.refresh(s)
            self.queue.refresh(s, self.dashboard.projects)
            if self.pages.currentIndex() == 2:
                self.activity.refresh(s)
            if self.pages.currentIndex() == 3 or self.chat.profile != s["settings"]["profile"]:
                self.chat.refresh(s, self.dashboard.projects)
            if s["approvals"]:
                request = s["approvals"][0]
                clipped(self.approval_text, request["job"] + "   ·   " + request["title"] + "   ·   " + remaining(request))
                if self.last_approval != request["id"]:
                    self.last_approval = request["id"]
                    QApplication.alert(self.host, 10000)
                    if request.get("payment"):
                        QTimer.singleShot(0, self, lambda: self.review_payment(request["id"]))
            self.approval_btn.setText("Approvals" + ("  ·  " + str(len(s["approvals"])) if s["approvals"] else ""))
            monitor = getattr(self.host,"updates",None)
            badge = ("Restart to update" if monitor and monitor.prepared else
                     "Update available" if monitor and monitor.offer else "Updates")
            if self.update_btn.text()!=badge:
                self.update_btn.setText(badge)
                self.update_btn.setVisible(badge != "Updates")
                self.prefs.setText("Settings" if badge == "Updates" else "Settings •")
                self.prefs.setToolTip("Settings → Updates" if badge == "Updates" else badge + " · Settings → Updates")
            if self.news:
                # A normal verified upgrade also sets recovery_notice. The separate
                # Review saved work link stays available alongside these highlights.
                self.news.setVisible(not s["approvals"] and self.pages.currentIndex() in (0, 1))
            self.banner.setVisible(bool(s["approvals"]))
            self.update_status()
        finally:
            self.working = False
