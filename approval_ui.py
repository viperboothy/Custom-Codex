"""Review pending prompts and manage the user's exact, revocable command grants."""
from pathlib import Path
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QInputDialog, QListWidget, QListWidgetItem, QStackedWidget, QWidget
from approval_policy import TIMEOUTS, remaining
from project_spend import key as folder_key
from ui_parts import (Combo, Dialog, button, clipped, col, label, message, now_text, panel, row,
                      text_area, update_output)

MODES = [("reviewed", "Use commands I reviewed"), ("ask", "Ask every time")]
TIMES = [(x, "Wait for me" if not x else f"{x} seconds" if x < 120 else f"{x // 60} minutes")
         for x in TIMEOUTS]


class ApprovalCentre(Dialog):
    def __init__(self, home, job=None, page="pending"):
        super().__init__(home, "Approvals", 705, action=None)
        self.home, self.ws = home, home.ws
        self.resize(745, min(620, self.screen().availableGeometry().height() - 50))
        self.tabs = Combo("Approvals view", [("pending", "Requests"), ("rules", "Saved commands"),
                          ("folder", "Folder preferences"), ("history", "Decision history")], page)
        self.summary = label("", "positive")
        self.body.addLayout(row((self.tabs, 2), (self.summary, 3)))
        self.pages = QStackedWidget()
        self.body.addWidget(self.pages, 1)
        self.tabs.currentIndexChanged.connect(self.pages.setCurrentIndex)
        self.last_rules = None
        self.last_log = None
        self.pending = QListWidget()
        self.pending.setAccessibleName("Requests waiting for a decision")
        self.preview = text_area("Select a request to review its details.", read=True)
        self.inspect = button("Review request", self.review, "primary")
        self.decline = button("Deny", self.deny, "compact")
        self.item_menu(self.pending, self.inspect)
        self.pending.currentRowChanged.connect(self.show_request)
        self.pending.itemDoubleClicked.connect(lambda _: self.review())
        body = self.section()
        body.addWidget(self.pending, 1)
        body.addWidget(self.preview, 2)
        body.addLayout(row(1, self.decline, self.inspect))
        body = self.section()
        body.addWidget(label("A saved command must match the exact command, requested access, profile and folder. "
                             "A script the command calls can still change. Only remember commands you trust.",
                             "muted", wrap=True))
        self.rules = QListWidget()
        self.rules.setAccessibleName("Command permissions")
        self.rules.currentRowChanged.connect(self.rule_selected)
        body.addWidget(self.rules, 1)
        self.info = label("No commands remembered.", "muted", wrap=True, selectable=True)
        body.addWidget(self.info)
        self.rename = button("Rename", lambda: self.modify("rename"), "compact")
        self.toggle = button("Disable", lambda: self.modify("toggle"), "compact")
        self.forget = button("Forget", lambda: self.modify("remove"), "compact")
        self.item_menu(self.rules, self.rename, self.toggle, self.forget)
        body.addLayout(row(button("Reset all…", self.clear_rules, "remove"), 1, self.rename, self.toggle, self.forget))
        state = home.state
        self.profile = profile = state["settings"]["profile"]
        paths = set(state["settings"]["projects"].get(profile, {}))
        paths.update(j["folder"] for j in state["jobs"] if j["profile"] == profile)
        paths.update(f for p in home.dashboard.projects if p["profile"] == profile for f in p["folders"])
        if state["chat"].get("folder"):
            paths.add(state["chat"]["folder"])
        if job and job["profile"] == profile:
            paths.add(job["folder"])
        body = self.section()
        body.addWidget(label("Defaults for new requests", "subhead"))
        self.folder = Combo("Folder for permission preferences", [(p, Path(p).name, p) for p in sorted(paths)],
                            job["folder"] if job else None)
        self.path_hint = label("", "muted", wrap=True)
        self.mode = Combo("Remembered commands", MODES)
        self.timeout = Combo("Request timeout", TIMES)
        self.store = button("Apply to folder", self.save_policy, "primary")
        body.addWidget(self.folder)
        body.addWidget(self.path_hint)
        body.addWidget(self.mode)
        body.addLayout(row(label("If unanswered", "subhead"), (self.timeout, 1)))
        body.addWidget(label("Wait for me keeps a request pending while this app and the requesting tool are "
                             "connected. Expired requests remain blocked. Task preferences take precedence. "
                             "Payments have their own 110-second limit. Changes outside this workspace and "
                             "desktop actions have separate permission checks.", "muted", wrap=True))
        body.addLayout(row(1, self.store))
        body.addStretch(1)
        self.folder.currentIndexChanged.connect(self.load_policy)
        self.load_policy()
        body = self.section()
        self.history = text_area("Approvals, expirations, cancellations and reuse appear here.", read=True)
        body.addWidget(self.history)
        body.addWidget(label("Last 300 decisions for this account, filtered to this profile. "
                             "Full command text is omitted.", "muted", wrap=True))
        self.pages.setCurrentIndex(self.tabs.currentIndex())
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(450)
        self.refresh()

    def section(self):
        view = QWidget()
        self.pages.addWidget(view)
        return col(view)

    def load_policy(self):
        path = self.folder.currentData()
        self.store.setEnabled(bool(path))
        self.path_hint.setText(path or "Add a project folder to manage its permissions.")
        if not path:
            return
        key = folder_key(dict(profile=self.profile, folder=path))
        values = self.ws.settings.get("permissionPolicy", {}).get(key, {})
        self.mode.select(values.get("mode", "reviewed"))
        self.timeout.select(values.get("timeout", 110))

    def do(self, **args):
        try:
            self.ws.change(dict(op="permissions", **args))
        except (ValueError, OSError) as exc:
            self.error.setText(str(exc))
            self.error.show()
            return False
        self.error.hide()
        self.refresh()
        return True

    def save_policy(self):
        if self.do(action="configure", profile=self.profile, folder=self.folder.currentData(),
                   mode=self.mode.currentData(), timeout=self.timeout.currentData()):
            self.path_hint.setText("Saved  ·  " + self.folder.currentData())

    def refresh(self):
        if self.ws.closing or self.ws.account_changed or self.ws.settings["profile"] != self.profile:
            self.reject()
            return
        with self.ws.lock:
            self.requests = [p["public"] for p in self.ws.approvals.values() if not p["ready"].is_set()]
            rules = list(self.ws.settings.get("commandPermissions", {}).values())
            for run in self.ws.runs:
                rules.extend(run.command_rules.values())
            rules = [dict(r) for r in rules if r["profile"] == self.profile]
            history = [v for v in self.ws.settings.get("approvalHistory", []) if v["profile"] == self.profile]
        self.summary.setText(f"{len(self.requests)} pending    ·    {len(rules)} remembered")
        before = self.pending.currentItem()
        selected = before.data(Qt.ItemDataRole.UserRole) if before else None
        ids = [p["id"] for p in self.requests]
        if ids != getattr(self, "identifiers", None):
            self.identifiers = ids
            self.pending.clear()
            for r in self.requests:
                item = QListWidgetItem("", self.pending)
                item.setData(Qt.ItemDataRole.UserRole, r["id"])
            self.pending.setCurrentRow(ids.index(selected) if selected in ids else 0)
            self.show_request()
        for i, r in enumerate(self.requests):
            self.pending.item(i).setText(f"{remaining(r)}   ·   {r['title']}   ·   {r['job']}")
        if self.last_rules != rules:
            selected = self.permission()
            self.last_rules = rules
            self.rules.clear()
            for r in rules:
                text = ("Enabled" if r["enabled"] else "Off") + "   ·   " + r["label"]
                text += "\n" + ("This run" if r["scope"] == "run" else "Project") + "   ·   " + r["cwd"]
                item = QListWidgetItem(text, self.rules)
                item.setData(Qt.ItemDataRole.UserRole, r["id"])
            self.rules.setCurrentRow(next((i for i, r in enumerate(rules) if r["id"] == selected), 0))
            self.rule_selected()
        if self.last_log != history:
            self.last_log = history
            update_output(self.history, "\n\n".join(
                now_text(h["time"]) + "   ·   " + h["outcome"] + "   ·   " + h["task"] +
                "\n" + h["action"] + ("   ·   " + h["scope"] + "  " + h["rule"] if h["rule"] else "")
                for h in reversed(history)))

    def request(self):
        row = self.pending.currentRow()
        return self.requests[row] if 0 <= row < len(self.requests) else None

    def show_request(self, *_):
        r = self.request()
        self.preview.setPlainText(r["detail"] if r else "No requests waiting for a decision.")
        self.inspect.setEnabled(bool(r))
        self.decline.setEnabled(bool(r))

    def review(self):
        from home import Approve
        if req := self.request():
            self.home.dialog(Approve, req)
            self.refresh()

    def deny(self):
        if req := self.request():
            self.home.change("answer", id=req["id"], allow=False)
            self.refresh()

    def permission(self):
        return self.rules.currentItem().data(Qt.ItemDataRole.UserRole) if self.rules.currentItem() else ""

    def rule_selected(self, *_):
        r = next((v for v in self.last_rules or [] if v["id"] == self.permission()), None)
        for w in (self.rename, self.toggle, self.forget):
            w.setEnabled(bool(r))
        self.toggle.setText("Disable" if not r or r["enabled"] else "Enable")
        self.info.setText((r["digest"][:10] + "    ·    Used " + str(r["uses"]) + " times    ·    Saved " +
                           now_text(r["created"]) + "\n" + r["cwd"]) if r else "No commands remembered.")

    def modify(self, action):
        ident = self.permission()
        text = ""
        if action == "rename":
            text, ok = QInputDialog.getText(self, "Rename permission", "Short description")
            if not ok:
                return
        if ident:
            self.do(action=action, id=ident, title=text)

    def clear_rules(self):
        if message(self, "Forget every saved command?", "This clears all command permissions for this account, "
                   "including the active run and other profiles. Folder preferences stay in place.",
                   "Forget commands", True):
            self.do(action="reset")
