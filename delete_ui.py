"""One confirmation for the exact item selected. Network work stays off the UI thread."""
from PySide6.QtCore import Signal

from codex_bridge import daemon
from deletion import check, delete
from ui_parts import Dialog, label, now_text, panel


class ConfirmDelete(Dialog):
    result_ready = Signal(bool, str)

    def __init__(self, home, target):
        chat = target.kind == "chat"
        action = "Delete chat" if chat else "Delete project"
        super().__init__(home, action + "?", 500, action)
        self.target, self.ws = target, home.ws
        self.clears_chat = chat and self.ws.chat.thread == target.ident
        self.running = False
        self.save_btn.setObjectName("danger")
        self.cancel_btn.setDefault(True)
        self.cancel_btn.setFocus()
        self.result_ready.connect(self.complete)
        card, body = panel(gap=5, pad=12)
        self.body.addWidget(card)
        source = "Archived chat" if target.archived else "Chat" if chat else (
            "Codex project" if target.kind == "project" else "Added project")
        body.addWidget(label(target.profile + "   ·   " + source, "eyebrow"))
        body.addWidget(label(target.name, "subhead", wrap=True, selectable=True))
        if target.paths and target.paths[0]:
            path = target.paths[0]
            if len(target.paths) > 1:
                path += "   + " + str(len(target.paths) - 1) + " more"
            path_label = label(path, "muted", wrap=True, selectable=True)
            path_label.setToolTip("\n".join(target.paths))
            body.addWidget(path_label)
        if chat:
            body.addWidget(label("Updated " + now_text(target.updated), "small"))
        try:
            finished = check(self.ws, target)
            self.finished_jobs = finished
        except ValueError as exc:
            self.failed(str(exc))
            return
        if chat:
            self.body.addWidget(label("This permanently deletes the conversation from Codex, including "
                                      "any child chats it spawned and its unsent Chat draft.", wrap=True))
            if finished:
                self.hint(f"Also removes finished or failed tasks linked to this chat ({len(finished)}) "
                          "and their local activity.")
            self.hint("Project files, other independent chats and project settings stay in place.")
        else:
            self.body.addWidget(label("This deletes the saved project in Codex and removes it from this dashboard."
                if target.kind == "project" else "This removes the folder from your tracked projects in Custom Codex.",
                wrap=True))
            self.hint("Its local roadmap, checklist, priority and paid API rules are removed. "
                      "Folders shared with another project keep their rules.")
            self.body.addWidget(label("All files, folders and chats stay on this computer.", "subhead", wrap=True))
        self.status = label("This cannot be undone.", "error", wrap=True)
        self.body.addWidget(self.status)

    def failed(self, message):
        self.save_btn.hide()
        self.cancel_btn.setText("Close")
        self.error.setText(message)
        self.error.show()

    def save(self):
        if self.running or not self.save_btn.isVisible():
            return
        self.running = True
        self.cancel_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        self.status.setText("Checking Codex and deleting…")
        ws, target = self.ws, self.target

        def run():
            try:
                warning = delete(ws, target, self.finished_jobs)
            except ValueError as exc:
                self.result_ready.emit(False, str(exc))
            except Exception:
                self.result_ready.emit(False, "Could not confirm deletion. Refresh and check the list.")
            else:
                self.result_ready.emit(True, warning)
        daemon(run)

    def complete(self, ok, message):
        self.running = False
        self.cancel_btn.setEnabled(True)
        self.status.hide()
        if ok:
            self.parent().after_delete(self.target, self.clears_chat)
            if not message:
                self.accept()
                return
        self.failed(message)

    def reject(self):
        if not self.running or self.ws.closing:
            super().reject()
