"""Shared native model and effort selectors for included Codex work."""
from PySide6.QtWidgets import QWidget

from routing import FALLBACKS, PAID_RULES, checklist_billing, project_rule, task_payment
from settings_ui import confirm_task_api
from ui_parts import Combo, Dialog, label, layout, message


def effort_title(level):
    return {"xhigh":"Extra high", "max":"Maximum"}.get(level, level.capitalize())


class ModelPicker(QWidget):
    def __init__(self):
        super().__init__()
        self.profile, self.last = None, None
        self.models = {}
        self.model = Combo("Codex model")
        self.effort = Combo("Reasoning effort")
        self.model.currentIndexChanged.connect(self.choose_model)
        controls = layout(self, gap=6)
        controls.addWidget(label("Model", "subhead"))
        controls.addWidget(self.model, 3)
        controls.addWidget(label("Effort", "subhead"))
        controls.addWidget(self.effort, 2)

    def refresh(self, state, thread=None, initial=None):
        profile = state["settings"]["profile"]
        catalog = state["catalog"].get(profile, {})
        models = catalog.get("models", {})
        current = (thread or {}).get("model", "")
        key = (profile, models, current, bool(thread), state["scanning"])
        if key == self.last and initial is None:
            return
        self.last = key
        selected = initial or (self.value() if self.profile == profile else {})
        self.profile, self.models = profile, models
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

    def choose_model(self, *_):
        model = self.models.get(self.model.currentData(), {})
        self.fill_efforts(model.get("default", ""))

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
        return dict(model=self.model.currentData() or "", effort=self.effort.currentData() or "")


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
        self.parent().ws.change(dict(op="configure", id=self.job_id, payment=mode,
                                     expectedRule=self.fallback, **self.checks.value(), **self.picker.value(), **extra))
