"""Shared native model, reasoning and speed controls for included Codex work."""
from PySide6.QtWidgets import QGridLayout, QWidget

from models import SPEED_NAMES
from routing import FALLBACKS, PAID_RULES, checklist_billing, project_rule, task_payment
from settings_ui import confirm_task_api
from ui_parts import Combo, Dialog, label, message


def effort_title(level):
    return {"xhigh":"Extra high", "max":"Maximum"}.get(level, level.capitalize())


class ModelPicker(QWidget):
    def __init__(self):
        super().__init__()
        self.profile, self.last = None, None
        self.models = {}
        self.defaults = {}
        self.auto_model = ""
        self.resuming = False
        self.model = Combo("Codex model")
        self.effort = Combo("Reasoning effort")
        self.speed = Combo("Codex speed")
        self.model.currentIndexChanged.connect(self.choose_model)
        self.speed.currentIndexChanged.connect(self.choose_speed)
        controls = QGridLayout(self)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setVerticalSpacing(3)
        controls.setHorizontalSpacing(8)
        for i, (name, picker, weight) in enumerate((
                ("Model", self.model, 8), ("Effort", self.effort, 5), ("Speed", self.speed, 5))):
            heading = label(name, "subhead")
            heading.setBuddy(picker)
            controls.addWidget(heading, 0, i)
            controls.addWidget(picker, 1, i)
            controls.setColumnStretch(i, weight)

    def refresh(self, state, thread=None, initial=None):
        profile = state["settings"]["profile"]
        catalog = state["catalog"].get(profile, {})
        models = catalog.get("models", {})
        defaults = catalog.get("modelDefaults", {})
        current = (thread or {}).get("model", "")
        key = (profile, models, current, bool(thread), state["scanning"], defaults)
        if key == self.last and initial is None:
            return
        self.last = key
        selected = initial or (self.value() if self.profile == profile else {})
        self.profile, self.models = profile, models
        self.defaults = defaults
        self.resuming = bool(thread)
        self.auto_model = current if thread else (defaults.get("model") or
                          next((k for k, v in models.items() if v.get("recommended")), ""))
        auto = "Use chat model" if thread else "Codex default"
        if current:
            auto = current + " · Auto"
        tip = ("Follow Codex settings. Select a model to choose reasoning effort."
               if models else "Refresh the project list to load model choices. Automatic mode still works.")
        if not models:
            auto = "Loading models…" if state["scanning"] else "Auto · Refresh for models"
        values = [("", auto, tip)]
        for ident, info in models.items():
            detail = ("Recommended · " if info["recommended"] else "") + info["description"]
            values.append((ident, info["name"], detail or ident))
        model = selected.get("model", "")
        if model and model not in models:
            values.append((model, "Unavailable · " + model, "Refresh or choose another model."))
        self.model.fill(values, model)
        self.fill_efforts(selected.get("effort", ""))
        self.fill_speeds(selected.get("speed", ""))

    def choose_model(self, *_):
        model = self.models.get(self.model.currentData(), {})
        self.fill_efforts(model.get("default", ""))
        self.fill_speeds((self.speed.currentData() or "") if self.model.currentData() else "")

    def fill_speeds(self, current):
        model = self.model.currentData() or self.auto_model
        info = self.models.get(model, {})
        available = info.get("speeds", {})
        profile = self.defaults.get("speed")
        title = "Auto"
        tip = "Follow the Codex profile setting."
        if self.resuming:
            tip = "Keep the speed remembered by this chat. Standard turns off faster modes."
        elif profile in available:
            title += " · " + SPEED_NAMES[profile]
            tip = "Use the profile setting. " + available[profile]
        if not available:
            tip = "Choose a supported model or refresh the project list."
        note = ("Selects " + info["name"] + ". " if available and not self.model.currentData() else "")
        values = [("", title, tip)]
        for speed, description in available.items():
            if speed in SPEED_NAMES and speed:
                values.append((speed, SPEED_NAMES[speed], note + description))
        if current and current not in available:
            values.append((current, "Unavailable", "Choose Auto or a speed offered for this model."))
        self.speed.fill(values, current)
        self.speed.setEnabled(bool(available or current))

    def choose_speed(self, *_):
        # Bind a non-default choice to the exact model whose capabilities we showed.
        # A speed choice alone must not silently change the reasoning level.
        if self.speed.currentData() and not self.model.currentData() and self.auto_model in self.models:
            blocked = self.model.blockSignals(True)
            self.model.select(self.auto_model)
            self.model.blockSignals(blocked)
            self.model.sync_tip()
            self.fill_efforts("")
        if self.speed.currentData() is not None:
            self.fill_speeds(self.speed.currentData())

    def fill_efforts(self, current):
        info = self.models.get(self.model.currentData(), {})
        values = [(level, effort_title(level), desc) for level, desc in info.get("efforts", {}).items()]
        if current and current not in info.get("efforts", {}):
            values.append((current, "Unavailable", "Refresh or choose a different effort."))
        if not values or not current:
            values.insert(0, ("", "Auto", "Follow Codex settings for this model."))
        self.effort.fill(values, current)
        self.effort.setEnabled(bool(info.get("efforts")))

    def value(self):
        choice = dict(model=self.model.currentData() or "", effort=self.effort.currentData() or "")
        if self.speed.currentData():
            choice["speed"] = self.speed.currentData()
        return choice


class TaskModel(Dialog):
    def __init__(self, home, job):
        super().__init__(home, "Task settings", 620)
        from task_panel import TaskPanel
        self.controls = TaskPanel(self, home, job, ModelPicker)

    def update_payment(self):
        mode = self.payment.currentData()
        only = "api_only" in (mode, self.fallback)
        self.picker.setEnabled(not only)
        if mode == "legacy":
            text = "This older checklist has no paid approval. Choose Follow folder rule to update it."
        elif mode == "api_only" and self.fallback not in PAID_RULES:
            text = "Allow paid use for this folder under Rules before choosing Paid API only."
        elif only:
            text = "Paid API only · " + self.api_model + ". Waits if paid access is unavailable."
        elif self.continuous and self.fallback in PAID_RULES:
            text = checklist_billing(self.fallback, self.reserve)
        else:
            text = "Current folder rule · " + FALLBACKS[self.fallback]
        self.billing.setText(text)

    def apply(self):
        mode = self.payment.currentData()
        if mode != self.original:
            if mode == "api_only":
                if self.fallback not in PAID_RULES:
                    raise ValueError("Choose a paid rule for this folder first.")
                if not confirm_task_api(self, self.folder, self.api_model):
                    return False
            elif not message(self, "Use the folder rule for this task?",
                             self.billing.text() + "\n\nFuture changes to this folder’s allowance also apply. "
                             "Eligible queued turns can spend automatically.\n\n" + self.folder, "Follow folder rule"):
                return False
        if self.original_web and not self.checks.verify.isChecked() and not message(
                self, "Remove required browser verification?", "This task can finish without a browser check.", "Remove check"):
            return False
        extra = self.controls.value()
        if not self.controls.confirm(extra):
            return False
        choice = {}
        if not self.controls.job.get("sharedChat"):
            choice = self.picker.value()
            choice.setdefault("speed", "")  # Returning to Auto clears even a staged override.
        self.parent().ws.change(dict(op="configure", id=self.job_id, payment=mode,
                                     expectedRule=self.fallback, **self.checks.value(), **choice, **extra))
