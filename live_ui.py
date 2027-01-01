"""Chat controls for a workspace-owned turn, with no extra reader or writer."""
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QApplication, QButtonGroup, QMenu, QPushButton, QRadioButton,
                               QProgressBar, QWidget, QSizePolicy)

from appearance import light, recolor
import chat_state
import live_control as live
from task_stats import elapsed
from ui_parts import (Combo, Dialog, button, clipped, col, label, message, panel,
                      row, scroller, text_area, update_output)


def _waiting(ws, run=None):
    with ws.lock:
        return [(r, q) for r in ws.runs if (not run or run is r) and getattr(r, "activity", None)
                and live.active(r) for q in r.activity.pending.values() if not q.answering]


class _Choice(QRadioButton):
    """The full option, including its wrapped explanation, is a touch target."""
    def __init__(self, title, description=""):
        super().__init__()
        self.setAccessibleName(title)
        self.setAccessibleDescription(description)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        css = """
        QRadioButton { background: #101720; border: 1px solid #304054; border-radius: 7px; }
        QRadioButton:checked { background: #203539; border-color: #68cfbd; }
        QRadioButton:focus, QRadioButton:hover { border-color: #77e6be; }
        QRadioButton::indicator { width: 14px; height: 14px; margin-left: 10px;
            border: 1px solid #96a8bc; border-radius: 8px; background: #0e161f; }
        QRadioButton::indicator:checked { background: #72e4c2; border-color: #77e6be; }
        """
        self.setStyleSheet(recolor(css) if light() else css)
        part = col(self, pad=(36, 8, 10, 8), gap=4)
        for text, style in ((title, "subhead"), (description, "muted")):
            if text:
                value = label(text, style, wrap=True)
                value.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                part.addWidget(value)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def sizeHint(self):
        return self.layout().sizeHint()

    def minimumSizeHint(self):
        return self.layout().minimumSize()


class Answer(Dialog):
    def __init__(self, home, run, request):
        super().__init__(home, "Question from Codex", 560, action="Send answer")
        self.run, self.request = run, request
        self.controls = {}
        self.hint(run.job["title"][:130] + "   ·   " +
                  ("Waiting for your answer" if request.blocking else "Work can continue while you decide"))
        self.hint("Only the answers you choose are sent. Keep passwords and keys out of your response.")
        view = QWidget()
        layout = col(view, pad=(0, 0, 12, 0))
        for key, q in request.questions.items():
            card, part = panel("card", pad=12, gap=7)
            layout.addWidget(card)
            if q["title"]:
                part.addWidget(label(q["title"], "positive", wrap=True))
            part.addWidget(label(q["prompt"], "subhead", wrap=True, selectable=True))
            group = QButtonGroup(self)
            for i, (option, detail) in enumerate(q["choices"].items()):
                radio = _Choice(option, detail)
                group.addButton(radio, i)
                part.addWidget(radio)
            custom = None
            if q["other"]:
                custom = text_area("Your own answer")
                custom.setMaximumHeight(90)
                if q["choices"]:
                    free = _Choice("Write a different answer")
                    group.addButton(free, len(q["choices"]))
                    part.addWidget(free)
                    free.toggled.connect(custom.setEnabled)
                    custom.setEnabled(False)
                part.addWidget(custom)
            self.controls[key] = group, custom
        layout.addStretch()
        self.body.addWidget(scroller(view), 1)
        self.cancel_btn.setText("Answer later")
        self.actions.insertWidget(0, button("Skip question", self.skip, "link"))
        self.resize(620, min(600, self.screen().availableGeometry().height()-55))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check)
        self.timer.start(350)
        self.check()

    def check(self):
        if (self.run, self.request) not in _waiting(self.run.ws):
            self.reject()

    def apply(self):
        replies = {}
        for key, (group, custom) in self.controls.items():
            idx = group.checkedId()
            choices = list(self.request.questions[key]["choices"])
            if 0 <= idx < len(choices):
                replies[key] = choices[idx]
            elif custom and custom.isEnabled() and custom.toPlainText().strip():
                replies[key] = custom.toPlainText()
            else:
                raise ValueError("Choose an answer for every question.")
        live.answer(self.run, self.request, replies)

    def skip(self):
        try:
            live.answer(self.run, self.request, None)
        except ValueError as exc:
            self.error.setText(str(exc))
            self.error.show()
        else:
            self.accept()


def answer_question(home, run=None):
    requests = _waiting(home.ws, run)
    if len(requests) == 1:
        home.dialog(Answer, *requests[0])
    elif requests:
        menu = QMenu(home)
        for r, request in requests:
            heading = next(iter(request.questions.values()))["prompt"]
            title = r.job["title"][:35] + " · " + heading[:65]
            menu.addAction(title.replace("&", "&&"),
                           lambda _=False, target=r, q=request: home.dialog(Answer, target, q))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(home.mapToGlobal(home.rect().center()))
    else:
        home.note("That question has ended.")


class QuestionButton(QPushButton):
    """The same questions are accessible from any tab, including Projects."""
    def __init__(self, home):
        super().__init__(home)
        self.home = home
        self.keys = set()
        self.setAutoDefault(False)
        self.setObjectName("compact")
        self.setMaximumWidth(110)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Review questions from running conversations and queue tasks")
        self.clicked.connect(lambda: answer_question(home))
        self.hide()

    def refresh(self):
        requests = _waiting(self.home.ws)
        keys = {id(request) for _, request in requests}
        if keys - self.keys:
            QApplication.alert(self.home.host, 10000)
        self.keys = keys
        self.setText("Questions " + str(len(keys)))
        self.setVisible(bool(keys))


def usage_text(activity, short=False):
    if not activity or not activity.usage:
        return "" if short else "No context reading for this turn."
    count, capacity = activity.usage
    value = 100 * count // capacity
    if short:
        return ("High " if value >= 80 else "") + f"{value}%"
    name = "High context use" if value >= 80 else "Context"
    return f"{name} · {count:,} / {capacity:,} tokens ({value}%)"


def plan_text(steps):
    finished = sum(step["status"] == "completed" for step in steps)
    return f"{finished}/{len(steps)} steps complete" if steps else "No shared plan yet"


def timeline_text(rows, detail):
    lines = []
    now = time.time()
    for event in rows:
        start, end = event["start"], event["end"]
        duration = event["duration"]
        if duration is None and start:
            duration = max(0, (end or now) - start)
        clock = time.strftime("%H:%M:%S", time.localtime(start or end))
        timing = (elapsed(duration) if duration is not None and duration >= 1 else
                  f"{int(duration * 1000)} ms" if duration is not None else "")
        fields = [clock, event["title"], event["status"], timing, event["code"]]
        lines.append("   ·   ".join(part for part in fields if part))
        if detail and event["detail"]:
            lines.append(event["detail"])
        if detail:
            lines.append("")
    return "\n".join(lines).rstrip()


class Details(Dialog):
    """Inspect a changing turn without exposing hidden model reasoning or raw tool payloads."""
    def __init__(self, home, target):
        super().__init__(home, "Turn details", 570, action=None)
        self.home, self.key = home, target
        self.context = label("", "muted", wrap=True)
        self.body.addWidget(self.context)
        self.meter = QProgressBar()
        self.meter.setTextVisible(False)
        self.meter.setRange(0, 100)
        self.meter.setAccessibleName("Latest model context usage")
        self.body.addWidget(self.meter)
        self.hint("Context estimates use tokens from the last request and reply. Account allowance is measured separately.")
        self.plan_header = button("", self.toggle_plan, "compact")
        self.body.addWidget(self.plan_header)
        self.plan = text_area("Development steps", read=True)
        self.plan.setStyleSheet("QPlainTextEdit#readout { min-height: 42px; }")
        self.plan.setMaximumHeight(155)
        self.body.addWidget(self.plan)
        self.expanded = True
        self.detail = Combo("Activity detail", [(False, "Summary"), (True, "Commands and files")], True)
        self.detail.setFixedWidth(215)
        self.body.addLayout(row(label("Observed activity", "subhead"), 1, self.detail))
        self.activity = text_area("No tool activity reported for this turn", read=True)
        self.activity.setStyleSheet("QPlainTextEdit#readout { min-height: 76px; }")
        self.body.addWidget(self.activity, 1)
        self.resize(680, min(570, self.screen().availableGeometry().height()-48))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(500)
        self.refresh()

    def refresh(self):
        ws = self.home.ws
        with ws.lock:
            data = live.last_activity(ws)
            if (not data or data is not self.key or ws.closing or ws.account_changed):
                self.reject()
                return
            steps = list(data.plan)
            reading, compacted, done = data.usage, data.compacted, data.done
            usage = usage_text(data)
            rows = [dict(e) for e in data.timeline]
        self.context.setText(usage + ("   ·   Context compacted" if compacted else ""))
        self.context.setObjectName("warning" if reading and 100*reading[0] >= 80*reading[1] else "muted")
        self.meter.setVisible(bool(reading))
        if reading:
            self.meter.setValue(min(100, 100 * reading[0] // reading[1]))
        self.plan_header.setVisible(bool(steps))
        self.plan_header.setText(("Hide" if self.expanded else "Show") + " plan  ·  " + plan_text(steps))
        self.plan.setVisible(bool(steps) and self.expanded)
        names = {"completed": "Complete", "inProgress": "Last active" if done else "Working", "pending":"Pending"}
        update_output(self.plan, "\n".join(f"{i}.  {names[s['status']]}   ·   {s['step']}"
                                          for i,s in enumerate(steps, 1)))
        update_output(self.activity, timeline_text(rows, self.detail.currentData()), end=True)

    def toggle_plan(self):
        self.expanded = not self.expanded
        self.refresh()


class FollowUp(Dialog):
    def __init__(self, home, run):
        super().__init__(home, "Pending follow-up", 480, action="Save changes")
        self.run = run
        with run.lock:
            self.ident, self.turn = home.ws.chat.ident, run.turn
            self.expected = live.pending_text(run)
            self.draft_only = bool(run.activity.staged)
        self.edit = self.field("Message", text_area("Edit your follow-up"))
        self.edit.setPlainText(self.expected)
        self.hint("Held in memory for review. Nothing will be sent automatically." if self.draft_only else
                  "The message can still be sent while this window is open. Save before the current reply finishes.")
        self.actions.insertWidget(0, button("Cancel message", self.discard, "remove"))
        self.resize(530, 340)

    def discard(self):
        self.edit.clear()
        self.save()

    def apply(self):
        live.defer(self.run.ws, self.run, self.ident, self.turn, self.edit.toPlainText(), self.expected,
                   draft_only=self.draft_only)


class LiveTools:
    """Use a separate action for deferred sends. Never turn a stale Send now into a new turn."""
    def __init__(self, page):
        self.page, self.home, self.ws = page, page.home, page.ws
        self.button = button("Turn ▾", self.menu, "link", "Turn details, questions, context and follow-ups")
        self.button.hide()
        self.run = self.turn = self.ident = self.delivery = None
        self.timer = QTimer(page)
        self.timer.timeout.connect(self.check_delivery)
        self.timer.setInterval(100)

    def menu(self):
        menu = QMenu(self.page)
        self.populate(menu)
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.button.mapToGlobal(self.button.rect().bottomLeft()))

    def populate(self, menu):
        with self.ws.lock:
            run, activity = live.current_run(self.ws), live.last_activity(self.ws)
            held = live.held_draft(self.ws)
            pending = run and live.pending_text(run)
            may_send = run and live.can_defer(run)
            can_compact = (not self.ws.active and self.ws.chat.ready and self.ws.chat.thread
                           and not self.ws.chat.held() and not self.ws.chat.loading and not self.ws.chat.failed)
        if run and _waiting(self.ws, run):
            menu.addAction("Answer questions…", lambda: answer_question(self.home, run))
        if pending:
            menu.addAction("Edit or cancel follow-up…", lambda: self.home.dialog(FollowUp, run))
        elif may_send and not held:
            menu.addAction("Send after this reply…" if run.job.get("direct") else "Save for next queue turn…",
                           self.queue_after)
        elif not held and live.active(run) and not run.job.get("compact") and not run.activity.sending:
            menu.addAction("Hold draft for review…", lambda: self.queue_after(draft_only=True))
        if held:
            menu.addAction("Restore held follow-up", lambda: self.restore(held))
        if activity:
            menu.addAction("Plan, activity and context…", lambda: self.home.dialog(Details, activity))
        if can_compact:
            menu.addAction("Compact conversation…", self.compact)

    def compact(self):
        chat = self.home.state["chat"]
        if message(self.page, "Compact this conversation?",
                   "Codex will condense earlier context in this chat. Details can be lost. "
                   "This uses included Codex allowance and never switches to paid API.", "Compact"):
            try:
                live.compact(self.ws, chat["id"], chat["thread"])
            except (OSError, ValueError) as exc:
                self.home.note(str(exc))
            self.home.refresh()

    def restore(self, held):
        if self.page.prompt.toPlainText() or self.page.files or self.page.reading_files:
            self.home.note("Save or clear the current draft and attachments first.")
            return
        with self.ws.lock:
            if (not held or live.held_draft(self.ws) is not held or self.page.ident != self.ws.chat.ident
                    or self.page.profile != self.ws.chat.profile or self.page.last_draft != self.ws.chat.thread):
                return
            self.ws.held_followups.pop(live.chat_key(self.ws.chat))
        self.page.prompt.setPlainText(held.text)
        self.page.prompt.setFocus()
        self.home.refresh()

    def queue_after(self, *, draft_only=False):
        run, ident, turn = self.run, self.ident, self.turn
        if not run:
            return
        if self.page.files or self.page.reading_files:
            self.home.note("Save or remove attachments first. Follow-ups are text only.")
            return
        text = self.page.prompt.toPlainText()
        if not text.strip():
            self.home.note("Type a follow-up first, then choose this action again.")
            return
        if draft_only:
            detail = ("This task cannot automatically send a follow-up using included Codex only. "
                      "After this turn, choose Restore held follow-up in this chat to review and send it "
                      "yourself. The held draft stays in memory until restored or the app closes.")
        elif run.job.get("direct"):
            detail = ("Send this text once after successful completion, using included Codex only. "
                      "Use the same chat mode and model without repeating attachments or checks. "
                      "The pending message is held in memory until the current turn ends.")
        else:
            detail = ("Save as Next turn only in Queue. The task keeps its permissions and limits. "
                      "For completed tasks, choose Run once to start the follow-up.")
        if not message(self.page, "Save this follow-up?", detail, "Save follow-up"):
            return
        try:
            live.defer(self.ws, run, ident, turn, text, "", draft_only=draft_only)
            if self.page.ident == ident and self.page.prompt.toPlainText() == text:
                self.page.prompt.clear()
                self.page.flush_drafts()
            self.home.note(("Draft held." if draft_only else "Follow-up saved.") +
                           " Open the turn menu to edit or cancel it.")
        except (ValueError, OSError) as exc:
            self.home.note(str(exc))
        self.home.refresh()

    def submit(self):
        run, ident, turn = self.run, self.ident, self.turn
        if self.delivery:
            return True
        if not run:
            return False
        text = self.page.prompt.toPlainText()
        if self.page.files or self.page.reading_files:
            self.home.note("Live instructions are text only. Your draft was kept.")
            return True
        paid = run.source == "api"
        if paid and not message(self.page, "Send to the active paid API turn?",
                                "This instruction may increase costs. It will use the active task's settings "
                                "and permissions. No new turn will start.", "Send to paid turn"):
            return True
        try:
            delivery = live.steer(self.ws, run, ident, turn, text, paid_confirmed=paid)
        except (ValueError, OSError) as exc:
            self.home.note(str(exc))
            return True
        self.delivery = (run, ident, text, delivery)
        self.page.send.setEnabled(False)
        self.timer.start()
        self.check_delivery()
        return True

    def check_delivery(self):
        if not self.delivery:
            return
        run, ident, text, delivery = self.delivery
        with self.ws.lock:
            if not delivery.finished and delivery.timed_out():
                run.activity.fail_delivery("Delivery unknown. Review after this reply.", uncertain=True)
            if not delivery.finished:
                return
        self.delivery = None
        self.timer.stop()
        if self.ws.closing or self.ws.account_changed:
            return
        if delivery.accepted:
            self.clear_accepted(run.job["profile"], run.job["thread"], text)
        if (self.page.ident == ident and self.ws.chat.ident == ident
                or self.page.profile == run.job["profile"] and self.page.last_draft == run.job["thread"]):
            self.home.note(delivery.state)
        self.home.refresh()

    def clear_accepted(self, profile, thread, text):
        """A queue chat can be switched or reloaded before the steering acknowledgement arrives."""
        page = self.page
        if page.profile == profile:
            if page.last_draft == thread and page.prompt.toPlainText() == text:
                page.prompt.clear()
            if page.drafts.get(thread) == text:
                page.drafts.pop(thread)
                page.draft_changed()
            # Commit any newer edit too, so a restart cannot revive the submitted text.
            page.flush_drafts()
            return
        # A finished task may allow a profile change before the delivery timer fires.
        previous = page.profile_drafts.get(profile)
        if previous and previous[0].get(thread) == text:
            previous[0].pop(thread)
        if self.ws.settings.get("persistDrafts") and not self.ws.deleting:
            saved = chat_state.load_drafts(self.ws, profile)
            if saved.get(thread) == text:
                saved.pop(thread)
                try:
                    chat_state.write_drafts(self.ws, profile, saved)
                except (ValueError, OSError):
                    self.home.note("Message accepted. Could not update the saved draft.")

    def stop_reply(self):
        if not self.run:
            return False
        with self.ws.lock:
            if live.current_run(self.ws) is not self.run or self.page.ident != self.ident:
                return True
            if self.run.job.get("direct"):
                self.ws.stop_message()
            else:
                self.run.cancel()
        self.home.refresh()
        return True

    def enable_send(self):
        if self.delivery:
            self.page.send.setEnabled(False)
        elif self.run:
            enabled = (bool(self.page.prompt.toPlainText().strip()) and not self.page.files
                       and not self.page.reading_files and not self.ws.chat.failed
                       and live.can_steer(self.run) and self.run.turn == self.turn
                       and self.page.ident == self.ident)
            self.page.send.setEnabled(enabled)

    def refresh(self, state):
        page = self.page
        chat = state["chat"]
        self.ident = page.ident
        with self.ws.lock:
            self.run = run = live.current_run(self.ws)
            self.turn = run.turn if run else None
            data = live.last_activity(self.ws)
            held = live.held_draft(self.ws)
            waiting = data and data.sending and data.sending.approval_started is not None
            brief = usage_text(data, True)
            plan = plan_text(data.plan) if data and data.plan else ""
            summary = " · ".join(x for x in [plan, brief] if x)
            title = ("Questions" if data and data.pending else "Held draft" if held else
                     "Follow-up" if run and live.pending_text(run) else
                     summary or ("Compacted" if data and data.compacted else "Turn"))
            if brief.startswith("High") and brief not in title:
                title += " · " + brief
            self.button.setText(title + " ▾")
            self.button.setVisible(bool(data or held or (chat["thread"] and not self.ws.active
                                                        and self.ws.chat.ready and not chat["blocked"]
                                                        and not chat["failed"])))
        if run and not run.job.get("compact"):
            page.send.setVisible(True)
            page.send.setText("Sending…" if self.delivery else "Send now")
            page.send.setToolTip("Send a text instruction to this running turn. Use the turn menu to defer.")
            page.stop.setVisible(True)
            if run.activity.uncertain:
                clipped(page.status, "Delivery unknown. Draft kept. Review after this reply.")
            elif waiting:
                clipped(page.status, "Sending…  ·  Waiting for an approval decision")
            elif live.can_steer(run):
                suffix = " · Paid API" if run.source == "api" else ""
                note = ("Live from Queue" if not run.job.get("direct") else "Working") + suffix
                if data.pending:
                    note += "  ·  Question waiting"
                elif data.staged or held:
                    note += "  ·  Draft held for review"
                elif live.pending_text(run):
                    note += "  ·  Follow-up pending"
                else:
                    note += "  ·  Send now to steer"
                clipped(page.status, note)
        else:
            page.send.setToolTip("")
        page.enable_send()
