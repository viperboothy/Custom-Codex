"""Modeless, temporary conversation alongside Chat, with explicit context transfer."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QCheckBox

from side_session import SideRequest
from ui_parts import Dialog, button, label, row, text_area, update_output


def selection(widget):
    return widget.textCursor().selectedText().replace("\u2029", "\n").strip()


def open_side(page):
    previous = getattr(page, "side_dialog", None)
    if previous and previous.current():
        previous.showNormal()
        previous.raise_()
        previous.activateWindow()
        return previous
    if previous:
        previous.reject()
    dialog = page.side_dialog = SideChat(page)
    dialog.show()
    dialog.question.setFocus()
    return dialog


class SideChat(Dialog):
    def __init__(self, page):
        super().__init__(page.home, "Side conversation", 490, action=None)
        self.page, self.ws = page, page.ws
        self.ident, self.profile = page.ident, page.profile
        self.request = None
        self.history = []
        self.tokens = 0
        self.missing_usage = False
        self.hint("A separate, read-only question uses additional Codex allowance. No paid API, tools or file access. "
                  "Closing this window clears the side conversation.")
        self.output = text_area("Replies stay here until you choose what to bring back.", read=True)
        self.output.setAccessibleName("Side conversation history")
        self.output.setStyleSheet("QPlainTextEdit#readout { min-height: 76px; }")
        self.body.addWidget(self.output, 1)
        self.append = button("Add reply to main draft", self.return_text, "link",
                             "Add the selected side text or latest answer. Review before sending.")
        self.append.setEnabled(False)
        self.include = QCheckBox("Include previous side replies")
        self.include.setChecked(True)
        self.include.setEnabled(False)
        self.body.addLayout(row(self.include, 1, self.append))
        self.actions_context = (button("Use selection", self.use_selection, "link"),
                                button("Last reply", self.last_reply, "link"),
                                button("Clear", self.clear_context, "link"))
        self.body.addLayout(row(label("Context for this question", "subhead"), 1, *self.actions_context))
        self.context = text_area("Optional text from the main conversation")
        self.context.setMaximumHeight(82)
        self.context.setPlainText(selection(page.log))
        self.body.addWidget(self.context)
        self.question = text_area("Ask a separate question…")
        self.question.setMaximumHeight(92)
        self.body.addWidget(self.question)
        self.status = label("", "muted", wrap=True)
        self.status.setText("Your main conversation continues independently.")
        self.body.addWidget(self.status)
        self.stop = button("Stop reply", self.stop_request, "danger")
        self.send = button("Ask Codex", self.ask, "primary")
        self.stop.hide()
        self.actions.addWidget(self.stop)
        self.actions.addWidget(self.send)
        self.resize(min(600, self.screen().availableGeometry().width()-30),
                    min(640, self.screen().availableGeometry().height()-55))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(200)
        self.finished.connect(self.close_side)

    def current(self):
        return (not self.ws.closing and not self.ws.account_changed
                and self.profile == self.ws.settings["profile"] == self.ws.chat.profile == self.page.profile
                and self.ident == self.ws.chat.ident == self.page.ident)

    def use_selection(self):
        value = selection(self.page.log)
        if value:
            self.context.setPlainText(value)
        else:
            self.status.setText("Select text in the main chat, then choose Use selection.")

    def last_reply(self):
        with self.ws.lock:
            latest = next((text for who, text in reversed(self.ws.chat.view()["messages"])
                           if who == "Codex" and text.strip()), "")
        if latest:
            self.context.setPlainText(latest)
        else:
            self.status.setText("No completed main reply available.")

    def clear_context(self):
        self.context.clear()

    def ask(self):
        if not self.current() or self.request:
            return
        question = self.question.toPlainText().strip()
        context = self.context.toPlainText().strip()
        prior = "\n\n".join(f"You\n{q}\n\nCodex\n{a}" for q, a in self.history)
        if prior and self.include.isChecked():
            if len(prior) + len(context) > 31900:
                self.status.setText("Shorten the context or turn off Include previous side replies.")
                return
            context = "Side conversation\n" + prior + "\n\nSelected text\n" + context
        try:
            req = SideRequest(self.ws, self.ident, question, context)
            req.start()
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.request = req
        self.refresh()

    def refresh(self):
        if not self.current():
            self.reject()
            return
        req = self.request
        if not req:
            return
        with self.ws.lock:
            done, success, note, reply, tokens = req.done, req.success, req.note, req.reply, req.tokens
        if done:
            self.request = None
            if success:
                self.history.append((req.question, reply))
                self.question.clear()
                self.context.clear()
            self.tokens += tokens or 0
            self.missing_usage |= bool(req.turn and tokens is None)
            if tokens is not None:
                note += f"  ·  {tokens:,} tokens"
            if self.missing_usage:
                note += "  ·  Usage incomplete"
            elif len(self.history) > 1:
                note += f"  ·  {self.tokens:,} total"
        messages = [f"You\n{q}\n\nCodex\n{a}" for q, a in self.history]
        if not done:
            messages.append("You\n" + req.question + "\n\nCodex\n" + reply)
        update_output(self.output, "\n\n".join(messages), end=True)
        self.status.setText(note)
        self.append.setEnabled(done and bool(self.history))
        self.include.setEnabled(done and bool(self.history))
        self.send.setVisible(done)
        self.stop.setVisible(not done)
        self.question.setReadOnly(not done)
        self.context.setReadOnly(not done)
        for action in self.actions_context:
            action.setEnabled(done)

    def return_text(self):
        if not self.current() or self.request or not self.history:
            return
        text = selection(self.output) or self.history[-1][1]
        previous = self.page.prompt.toPlainText()
        draft = ("\n\n" if previous else "") + "Reference from side conversation (for context only)\n" + text
        if len(previous) + len(draft) > 30000:
            self.status.setText("Select a shorter passage or shorten the main draft.")
            return
        self.page.prompt.appendPlainText(draft.lstrip() if not previous else draft[1:])
        self.status.setText("Added to your main draft. Review it there before sending.")

    def stop_request(self):
        if self.request:
            self.request.cancel()
        self.refresh()

    def close_side(self):
        self.timer.stop()
        if self.request:
            self.request.cancel()
        if getattr(self.page, "side_dialog", None) is self:
            self.page.side_dialog = None
        self.deleteLater()
