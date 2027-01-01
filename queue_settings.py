"""The queue's shared local schedule and daily limits."""
from PySide6.QtCore import QTime, QTimer
from PySide6.QtWidgets import QCheckBox, QDoubleSpinBox, QTimeEdit, QWidget

import queue_policy as policy
import task_limits
from task_panel import spin
from ui_parts import Dialog, button, col, label, message, panel, row, scroller


def time_field(name, minutes):
    editor = QTimeEdit(QTime(minutes // 60, minutes % 60))
    editor.setDisplayFormat("HH:mm")
    editor.setAccessibleName(name)
    editor.setMinimumWidth(96)
    return editor


def minutes(editor):
    return editor.time().hour() * 60 + editor.time().minute()


class Schedule(Dialog):
    def __init__(self, home):
        super().__init__(home, "Queue schedule & limits", 580, action="Save changes")
        self.ws = home.ws
        self.before = s = policy.options(self.ws.settings)
        self.resize(620, min(598, self.screen().availableGeometry().height() - 48))
        page = QWidget()
        body = col(page, gap=12, pad=(0, 0, 8, 0))
        from batch_ui import open_defaults
        self.defaults_btn = button("Set batch defaults…",lambda:open_defaults(home),"compact")
        body.addLayout(row(label("Project defaults","brand"),1,self.defaults_btn))
        body.addWidget(label("Choose the Codex model, speed and agents for a project. Batch changes save separately.",
                             "muted",wrap=True))
        body.addWidget(label("Quiet hours", "brand"))
        self.quiet = QCheckBox("Pause new starts daily")
        self.quiet.setChecked(s["quiet"])
        self.start = time_field("Quiet hours begin", s["quietStart"])
        self.end = time_field("Quiet hours end", s["quietEnd"])
        self.quiet.toggled.connect(self.toggle)
        self.toggle(s["quiet"])
        body.addLayout(row(self.quiet, 1, self.start, label("to", "muted"), self.end))
        body.addWidget(label("Uses this computer’s local time, including overnight. Running turns can finish. "
                             "Auto and Run once wait for the next available slot.", "muted", wrap=True))
        body.addWidget(label("Shared daily limits", "brand"))
        body.addWidget(label("Applies to this account’s queue across projects on this computer. Resets at local "
                             "midnight. Direct Chat and media are separate.", "muted", wrap=True))
        self.tokens = spin("Daily Codex token limit", 0, task_limits.TOKEN_MAX, s["dailyTokens"])
        self.percent = spin("Daily Codex percentage point limit", 0, 100, s["dailyPercent"], " pts")
        self.cost = QDoubleSpinBox()
        self.cost.setAccessibleName("Daily estimated API cost limit in US dollars")
        self.cost.setDecimals(2)
        self.cost.setRange(0, 1_000_000)
        self.cost.setPrefix("$")
        self.cost.setSingleStep(.10)
        self.cost.setValue(s["dailyUSD"])
        self.boxes = (self.percent, self.tokens, self.cost)
        self.readings = []
        card, fields = panel("card", gap=12, pad=14)
        for name, editor in zip(("Codex allowance", "Codex tokens", "Paid API  ·  USD"), self.boxes):
            editor.setMinimumWidth(184)
            editor.setSpecialValueText("No limit")
            editor.setGroupSeparatorShown(True)
            reading = label("", "muted", wrap=True)
            self.readings.append(reading)
            left = col(gap=2)
            left.addWidget(label(name, "subhead"))
            left.addWidget(reading)
            pair = row(left, editor)
            pair.setStretch(0, 1)
            fields.addLayout(pair)
            editor.valueChanged.connect(self.refresh)
        body.addWidget(card)
        self.warning = label("", "warning", wrap=True)
        body.addWidget(self.warning)
        body.addWidget(label("The queue asks affected turns to stop at the first reported limit. Usage can arrive "
                             "late and exceed a limit. Percentage readings can include other windows. API estimates "
                             "use Project health prices. A shared API cap runs paid turns one at a time.",
                             "muted", wrap=True))
        body.addStretch()
        self.body.addWidget(scroller(page), 1)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.finished.connect(self.timer.stop)
        self.refresh()

    def toggle(self, checked):
        self.start.setEnabled(checked)
        self.end.setEnabled(checked)

    def refresh(self, *_):
        with self.ws.lock:
            today = policy.usage(self.ws.settings)
            usage = task_limits.usage(today)
            missing = [name for key, name in (("missingAllowance", "percentage"), ("missingTokens", "tokens"),
                                              ("missingCost", "API cost")) if today.get(key)]
        formats = (lambda n: f"~{n:g} pts", lambda n: f"{n:,}", lambda n: f"~\u0024{n:,.4f}")
        for box, line, used, fmt in zip(self.boxes, self.readings, usage, formats):
            summary = fmt(used) + " today"
            if box.value():
                remaining = box.value() - used
                summary += "   ·   " + (fmt(remaining) + " left" if remaining > 0 else "Limit reached")
            line.setText(summary)
        self.warning.setVisible(bool(missing))
        self.warning.setText("Incomplete readings for " + ", ".join(missing) +
                             ". Affected limits block new work until midnight or until you turn them off.")

    def apply(self):
        changes = dict(quiet=self.quiet.isChecked(), quietStart=minutes(self.start), quietEnd=minutes(self.end),
                       dailyPercent=self.percent.value(), dailyTokens=self.tokens.value(), dailyUSD=self.cost.value())
        selected = policy.options(self.before, changes)
        if any(self.before[k] and (not selected[k] or selected[k] > self.before[k])
               for k in ("dailyPercent", "dailyTokens", "dailyUSD")):
            if not message(self, "Increase daily limits?", "Eligible tasks may resume immediately. "
                           "Existing folder permissions still apply to paid work.", "Change limits"):
                return False
        self.ws.change(dict(op="queue_policy", expected=self.before, **changes))
