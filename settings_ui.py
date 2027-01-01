"""Account-scoped queue, billing and local desktop permission dialogs."""
from pathlib import Path
import re
from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QDoubleSpinBox, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
                                QFileDialog, QSlider, QSpinBox, QButtonGroup, QProgressBar, QStackedWidget, QWidget)

from api_usage import BILLING_URL, USAGE_URL, credit_amount
from codex_bridge import daemon
from credit_link import TAB_URL, export_extension
from inventory import checklist
from locations import BUILD_LABEL, HOME, MAC, WINDOWS, VERSION, STATE
from routing import FALLBACKS, FOLDER_OPTIONS, PAID_RULES, PRIORITIES, balance
from shortcuts import menu_entry, startup_file, set_startup
from secure_store import StorageError, STORE_NAME
from ui_parts import Combo, Dialog, button, col, label, line, message, now_text, panel, row, scroller, separator, text_area
from workspace import helper

UNCHECKED = Qt.CheckState.Unchecked
CHECKED = Qt.CheckState.Checked


def tick_item(view, text, checked):
    item = QListWidgetItem(text, view)
    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
    item.setCheckState(CHECKED if checked else UNCHECKED)
    item.setToolTip(text)
    return item


def checked_items(view):
    return [view.item(i).text() for i in range(view.count()) if view.item(i).checkState() == CHECKED]


def usd(value):
    return "$" + format(value, ",.2f")


def paid_folders(settings):
    rules = settings["projects"].get(settings["profile"], {})
    count = sum(rule.get("fallback") in PAID_RULES for rule in rules.values())
    if not count:
        return "No folders allow paid use"
    return "1 folder allows paid use" if count == 1 else f"{count} folders allow paid use"


def cost_text(report, budget):
    if report.get("awaitingLimit"):
        return "Paid work is on hold. Refresh to confirm the previously reported organization limit."
    if not report.get("connected"):
        return ("Paid tasks wait for a cost report while a budget is set." if budget else
                "Use an Admin key from the same organization to read costs and limits.")
    if report.get("error"):
        return report["error"]
    if report.get("stale"):
        return "The previous report expired. Refresh to check current costs."
    if "spent" not in report:
        return "Reading organization costs…"
    details = [f"{usd(report['spent'])} spent this month (UTC)"]
    if "orgLimit" in report:
        details.append(f"OpenAI limit {usd(report['orgLimit'])}")
    elif report.get("limitError"):
        details.append("OpenAI limit unavailable")
    else:
        details.append("No OpenAI limit reported")
    if budget:
        details.append("App budget " + usd(budget))
    status = "OpenAI limit enforced" if report.get("enforcing") else "Checked " + now_text(report.get("checked"))
    return "   ·   ".join(details) + "\n" + status


class Reserve(Dialog):
    def __init__(self, parent):
        super().__init__(parent, "Personal reserve", 455)
        self.ws = parent.ws
        self.left = balance(parent.state["limits"])
        self.hint("Queue and Chat Auto protect this percentage of every Codex window. Choose Codex in Chat to use it yourself.")
        previous = parent.state["settings"]["reserve"]
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setValue(previous)
        self.slider.setAccessibleName("Personal reserve")
        self.spin = QSpinBox()
        self.spin.setRange(0, 100)
        self.spin.setSuffix("%")
        self.spin.setValue(previous)
        self.spin.setMinimumWidth(90)
        self.slider.valueChanged.connect(self.spin.setValue)
        self.spin.valueChanged.connect(self.slider.setValue)
        self.body.addLayout(row((self.slider, 1), self.spin))
        self.caption = label("", "positive", wrap=True)
        self.body.addWidget(self.caption)
        self.spin.valueChanged.connect(self.update_caption)
        self.update_caption(previous)
        self.hint("Changes apply at the next usage check. A running turn can consume more before the pause is confirmed.")
        if any(rule["fallback"] == "reserve" for policy in parent.state["settings"]["projects"].values()
               for rule in policy.values()):
            self.hint("Some folders can switch to the paid API at this threshold, including continuous development.")

    def update_caption(self, value):
        self.caption.setText("Waiting for usage data" if self.left is None else
                 f"{max(0, self.left - value):g}% available to queued work right now")

    def apply(self):
        self.ws.change(dict(op="reserve", reserve=self.spin.value()))


KEY_STATUS = {
    "off": ("No key", "Add a project key for paid tasks."),
    "untested": ("Key added", "Key in memory. Select Test key to check model access."),
    "cleared": ("Key cleared", "The session key was cleared. Enter it again to use the API."),
    "verified": ("Model found", "OpenAI returned the model. This check does not verify credit or permission to run it."),
    "rejected": ("Key rejected", "OpenAI rejected the key. Check the project key and try again."),
    "restricted": ("Restricted", "Model lookup is restricted. Check the key’s read permissions."),
    "missing": ("Check model", "The selected model was not found for this key. Check the model ID."),
    "limited": ("Try later", "OpenAI limited the lookup. Wait and try again."),
    "unavailable": ("Check failed", "Unable to confirm model access. Check your connection and try again."),
    "expired": ("Key cleared", "The session changed. Reopen API settings to continue."),
}


class ApiModels(Dialog):
    loaded = Signal(object)

    def __init__(self, parent):
        super().__init__(parent, "Choose an API model", 490, "Use model")
        self.choices = []
        self.search = line("Find a model ID")
        self.list = QListWidget()
        self.list.setAccessibleName("Models listed for the OpenAI project key")
        self.list.setMinimumHeight(180)
        self.body.addWidget(self.search)
        self.body.addWidget(self.list)
        self.status = self.hint("Checking the list for this project key…")
        self.hint("Some listed models may not support Codex tasks. Prices vary by model. "
                  "This choice only applies to paid API work after you save it.")
        self.save_btn.setEnabled(False)
        self.loaded.connect(self.receive)
        self.search.textChanged.connect(self.filter)
        self.list.currentItemChanged.connect(lambda item, _: self.save_btn.setEnabled(item is not None))
        self.list.itemDoubleClicked.connect(lambda _: self.save())
        self.item_menu(self.list, self.save_btn)
        try:
            parent.ws.list_api_models(parent.read(parent.project), self.loaded.emit)
        except ValueError as exc:
            self.status.setText(str(exc))

    def receive(self, result):
        if not isinstance(result, list):
            self.status.setText(KEY_STATUS[result][1])
            return
        self.choices = [name for name in result if re.match(r"^(?:gpt-|o[0-9]|codex|ft:)", name)
                        and not re.search(r"(?:image|realtime|audio|tts|transcribe|embedding|moderation)", name)]
        self.filter()

    def filter(self, *_):
        term = self.search.text().strip().casefold()
        visible = [m for m in self.choices if term in m.casefold()]
        self.list.clear()
        self.list.addItems(visible)
        prev = self.parent().model.text().strip()
        if prev in visible:
            self.list.setCurrentRow(visible.index(prev))
        self.status.setText((str(len(visible)) + " matching model IDs") if visible else
                            "No matches. Try another search or enter an API model ID manually.")

    def apply(self):
        if not self.list.currentItem():
            return False
        parent = self.parent()
        if parent.ws.key_revision != parent.revision or parent.ws.account_changed or parent.ws.closing:
            raise ValueError("The session changed. Reopen API settings.")
        parent.model.setText(self.list.currentItem().text())


class Billing(Dialog):
    checked = Signal(int, str)
    saved = Signal(str)

    def __init__(self, parent):
        super().__init__(parent, "API access & allowance", 590)
        state = parent.state
        self.ws = parent.ws
        self.revision = self.ws.key_revision
        self.serial = 0
        self.pending = False
        self.saving = False
        self.remembered = set(state["savedKeys"])
        self.checked.connect(self.show_result)
        self.saved.connect(self.saved_result)
        self.result = None
        self.initial = state["modelCheck"]
        self.has_project = state["projectKey"]
        self.pages = QStackedWidget()
        self.tabs = QButtonGroup(self)
        controls = row()
        for i, text in enumerate(("Project key", "Allowance")):
            tab = button(text, lambda index=i: self.pages.setCurrentIndex(index), "nav")
            tab.setCheckable(True)
            self.tabs.addButton(tab, i)
            controls.addWidget(tab)
            self.pages.addWidget(QWidget())
        controls.addStretch(1)
        self.billing = button("OpenAI billing ↗", lambda: self.open_web(BILLING_URL), "link",
                              "See your exact prepaid balance on OpenAI’s billing page")
        controls.addWidget(self.billing)
        self.body.addLayout(controls)
        self.body.addWidget(separator())
        self.body.addWidget(self.pages, 1)
        keys, costs = [col(self.pages.widget(i), gap=9) for i in range(2)]
        self.tabs.button(1 if self.has_project and (state["api"]["connected"] or
                                                   state["settings"]["budget"]) else 0).click()
        self.test = button("Test key", self.test_key, "button")
        self.test.setToolTip("Send a read-only model lookup to OpenAI. No prompts, generation or purchases.")
        self.project = self.key_row(keys, "OpenAI project key", "project", self.has_project, self.test)
        self.remember_project = self.project[2]
        self.status = label("", "muted", wrap=True)
        keys.addWidget(self.status)
        keys.addWidget(label("API model", "subhead"))
        self.model = line("API model ID")
        self.model.setText(state["settings"]["apiModel"])
        self.browse_models = button("Browse models…", self.pick_model, "button",
                                    "List models using your OpenAI project key without sending a prompt")
        keys.addLayout(row((self.model, 1), self.browse_models))
        keys.addWidget(separator())
        keys.addWidget(label(paid_folders(state["settings"]) + " in this profile.", "subhead", wrap=True))
        keys.addWidget(label("Paid API only can remember approval for this chat. For project work, set permissions "
                             "in Projects → Paid API. Saving a key leaves those rules unchanged.", "muted", wrap=True))
        keys.addStretch(1)
        info, content = panel("card", gap=5, pad=12)
        self.available = label("", "number")
        self.refresh_costs = button("Refresh", self.refresh_report, "link")
        content.addLayout(row(self.available, 1, self.refresh_costs))
        self.usage_bar = QProgressBar()
        self.usage_bar.setTextVisible(False)
        self.usage_bar.setAccessibleName("Estimated API allowance remaining this month")
        content.addWidget(self.usage_bar)
        self.report = label("", "muted", wrap=True)
        content.addWidget(self.report)
        costs.addWidget(info)
        self.admin = self.key_row(costs, "Organization Admin key · optional", "admin",
                                  state["api"]["connected"])
        self.remember_admin = self.admin[2]
        self.amount = QDoubleSpinBox()
        self.amount.setAccessibleName("Monthly app budget in USD")
        self.amount.setDecimals(2)
        self.amount.setRange(0, 1e9)
        self.amount.setSpecialValueText("No budget set")
        self.amount.setPrefix("$ ")
        self.amount.setValue(state["settings"]["budget"])
        costs.addLayout(row(label("Monthly app budget (USD)", "subhead"), (self.amount, 1),
                            button("Usage ↗", lambda: self.open_web(USAGE_URL), "link")))
        costs.addWidget(label("Only enter an Admin key on a trusted device. The lower monthly limit applies to "
                              "organization costs, which can lag. See OpenAI billing for prepaid credit.",
                              "muted", wrap=True))
        costs.addStretch(1)
        self.notice = label("Remembered keys stay in " + STORE_NAME + " for this account and profile. "
                            "Stop all and quitting clear session-only keys.", "muted", wrap=True)
        self.body.addWidget(self.notice)
        self.amount.valueChanged.connect(self.update_report)
        self.admin[0].textChanged.connect(self.update_report)
        self.admin[1].toggled.connect(self.update_report)
        self.project[0].textChanged.connect(self.update_key)
        self.project[1].toggled.connect(self.update_key)
        self.model.textChanged.connect(self.update_key)
        self.update_key()
        self.update_report()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_report)
        self.timer.start(1000)
        if state["vaultStatus"]:
            self.pages.setEnabled(False)
            self.save_btn.hide()
            self.cancel_btn.setText("Close")
            self.notice.setObjectName("warning")
            if state["vaultStatus"] == "locked":
                self.notice.setText("Unlock " + STORE_NAME + " and retry. Forget removes this profile’s saved keys.")
                self.actions.insertWidget(0, button("Forget saved keys", self.forget_keys, "danger"))
                self.actions.addWidget(button("Retry", self.retry, "primary"))
            else:
                self.notice.setText("Opening " + STORE_NAME + "… Reopen Manage when it finishes.")
        self.finished.connect(self.erase)

    @staticmethod
    def open_web(target):
        if target in (BILLING_URL, USAGE_URL):
            if not QDesktopServices.openUrl(QUrl(target)):
                message(None, "Open this address in your browser", target)

    def key_row(self, box, title, kind, connected, action=None):
        saved = kind in self.remembered
        badge = "Saved securely" if saved and connected else "Session only" if connected else ""
        heading = label(badge, "positive" if saved else "muted")
        box.addLayout(row(label(title, "subhead"), 1, heading))
        field = line("Leave blank to keep the current key" if connected else "Paste your key")
        field.setEchoMode(QLineEdit.EchoMode.Password)
        field.setAccessibleName(title)
        field.setMaxLength(4096)
        disconnect = QCheckBox("Forget" if saved else "Disconnect")
        disconnect.setVisible(connected)
        disconnect.toggled.connect(field.setDisabled)
        controls = row((field, 1))
        if action:
            controls.addWidget(action)
        box.addLayout(controls)
        remember = QCheckBox("Remember project key on this device" if kind == "project" else
                             "Remember Admin key on this device")
        remember.setChecked(saved or (kind == "project" and not connected))
        remember.setToolTip("Uncheck and save to remove the stored copy and keep this key for this session only.")
        disconnect.toggled.connect(remember.setDisabled)
        box.addLayout(row(remember, 1, disconnect))
        return field, disconnect, remember

    @staticmethod
    def read(pair):
        return "" if pair[1].isChecked() else pair[0].text().strip() or None

    def update_report(self, *_):
        admin = self.read(self.admin)
        value = self.amount.value()
        report = {} if admin is not None else self.ws.api.snapshot(value)
        self.refresh_costs.setEnabled(bool(report.get("connected")) and not report.get("busy"))
        self.refresh_costs.setText("Checking…" if report.get("busy") else "Refresh")
        self.usage_bar.setVisible("left" in report)
        self.usage_bar.setValue(round(report.get("percent", 0)))
        if admin:
            title, text = "Ready to check", "Save to read the organization’s spending and monthly limit."
        else:
            text = cost_text(report, value)
            if "left" in report:
                title = f"{usd(report['left'])} left   ·   {report.get('percent', 0):.0f}%"
            elif "spent" in report:
                title = usd(report["spent"]) + " spent"
                text += "   ·   Set a budget to show what’s left."
            elif report.get("error"):
                title = "Report unavailable"
            elif report.get("connected"):
                title = "Refreshing…" if report.get("busy") else "Refresh needed"
            else:
                title = "Monthly allowance"
        self.available.setText(title)
        self.report.setText(text)

    def refresh_report(self):
        self.ws.api.refresh()
        self.update_report()

    def feedback(self, text, kind="muted"):
        self.status.setText(text)
        if self.status.objectName() != kind:
            self.status.setObjectName(kind)
            self.status.style().unpolish(self.status)
            self.status.style().polish(self.status)

    def update_key(self, *_):
        self.serial += 1
        self.result = None
        self.pending = False
        self.save_btn.setEnabled(True)
        self.test.setText("Test key")
        self.error.hide()
        draft = self.read(self.project)
        available = bool(draft or (draft is None and self.has_project))
        self.browse_models.setEnabled(available)
        self.test.setEnabled(available and bool(self.model.text().strip()))
        if draft == "":
            self.feedback("Save to remove the project key from this profile.", "warning")
        elif draft or (available and self.model.text().strip() != self.ws.settings["apiModel"]):
            self.feedback("Test key checks the model without sending a prompt. Save to apply changes.")
        elif self.initial == "off":
            self.feedback("Test key checks the model without sending a prompt. Paid access is set per folder.")
        elif self.initial == "untested" and "project" in self.remembered:
            self.feedback("Saved key loaded. Select Test key to check model access.")
        else:
            self.feedback(KEY_STATUS[self.initial][1], "positive" if self.initial == "verified" else "muted")

    def pick_model(self):
        picker = ApiModels(self)
        picker.exec()
        picker.deleteLater()

    def test_key(self):
        if self.pending:
            return
        self.error.hide()
        self.serial += 1
        number = self.serial
        self.pending = True
        self.test.setEnabled(False)
        self.save_btn.setEnabled(False)
        self.test.setText("Checking…")
        self.feedback("Checking model access with OpenAI…")
        try:
            self.ws.test_project_key(self.model.text(), self.read(self.project),
                                     lambda outcome: self.checked.emit(number, outcome))
        except ValueError as exc:
            self.update_key()
            self.feedback(str(exc), "error")

    def show_result(self, number, outcome):
        if number != self.serial:
            return
        self.pending = False
        self.test.setEnabled(True)
        self.test.setText("Test again")
        self.save_btn.setEnabled(outcome not in ("rejected", "expired"))
        self.result = outcome
        if outcome in ("rejected", "expired"):
            self.tabs.button(0).click()
        if outcome == "verified" and self.read(self.project):
            self.feedback("Model found. Select Save to use this key.", "positive")
        else:
            self.feedback(KEY_STATUS[outcome][1], "positive" if outcome == "verified" else "warning")

    def erase(self, *_):
        self.serial += 1
        self.timer.stop()
        self.project[0].blockSignals(True)
        self.admin[0].blockSignals(True)
        self.project[0].clear()
        self.admin[0].clear()

    def retry(self):
        self.ws.restore_keys()
        self.reject()

    def forget_keys(self):
        if self.saving or not message(self, "Forget both saved keys?",
                "This removes this profile’s saved API credentials on this device. "
                "You can still use your keys elsewhere.", "Forget", danger=True):
            return
        self.save_securely((self.ws.settings["apiModel"], self.ws.settings["budget"], "", "", None), set())

    def reject(self):
        if not self.saving or self.ws.closing or self.ws.account_changed:
            super().reject()

    def save_securely(self, args, remember):
        self.saving = True
        self.error.hide()
        self.pages.setEnabled(False)
        self.save_btn.setEnabled(False)
        self.cancel_btn.setEnabled(False)
        self.save_btn.setText("Saving…")
        self.notice.setText("Waiting for " + STORE_NAME + "…")
        revision = self.revision

        def write():
            try:
                self.ws.configure_api(*args, remember=remember, expected_revision=revision)
                error = ""
            except (ValueError, StorageError) as exc:
                error = str(exc)
            except Exception:
                error = "Could not save these settings. Check the credential store and try again."
            try:
                self.saved.emit(error)
            except RuntimeError:
                pass
        daemon(write)
        return False

    def saved_result(self, error):
        self.saving = False
        if self.ws.account_changed or self.ws.closing:
            self.reject()
            return
        if error:
            self.error.setText(error)
            self.error.show()
            self.pages.setEnabled(not self.ws.vault_status)
            self.save_btn.setEnabled(True)
            self.save_btn.setText("Save")
            self.cancel_btn.setEnabled(True)
            self.notice.setText("Secure storage requires access to " + STORE_NAME + ".")
            return
        self.confirm_save()
        self.accept()

    def apply(self):
        if self.ws.account_changed or self.ws.closing or self.ws.key_revision != self.revision:
            raise ValueError("The session changed. Reopen API settings to continue.")
        if self.pending or self.saving or self.result in ("rejected", "expired"):
            return False
        project, admin = self.read(self.project), self.read(self.admin)
        args = (self.model.text(), self.amount.value(), project, admin, self.result)
        self.ws.validate_project_key(self.model.text().strip(), project)
        self.ws.validate_admin_key(admin)
        remember = set()
        if self.remember_project.isChecked() and (project or (project is None and self.has_project)):
            remember.add("project")
        if self.remember_admin.isChecked() and (admin or (admin is None and self.ws.api.snapshot(0)["connected"])):
            remember.add("admin")
        if self.remembered or remember:
            return self.save_securely(args, remember)
        self.ws.configure_api(*args, remember=remember, expected_revision=self.revision)
        self.confirm_save()

    def confirm_save(self):
        self.parent().refresh()
        label_text = ("Key saved securely" if "project" in self.ws.saved_keys else
                      KEY_STATUS[self.ws.model_check][0])
        self.parent().note("API settings saved   ·   " + label_text + "   ·   " + paid_folders(self.ws.settings))


class Access(Dialog):
    discovered = Signal(list, str)

    def __init__(self, parent):
        super().__init__(parent, "Desktop access", 522)
        self.ws = parent.ws
        state = parent.state
        self.settings = state["settings"]
        self.hint("For tasks with desktop tools enabled. Choose the apps Codex can inspect. Each click, text insertion and screenshot requires your approval.")
        self.input = QCheckBox("Allow controls in selected windows" if WINDOWS else "Allow controls in selected apps")
        self.input.setChecked(state["access"]["input"])
        self.find = button("Find running apps", self.discover, "compact")
        self.body.addLayout(row(self.input, 1, self.find))
        self.apps = QListWidget()
        self.apps.setAccessibleName("Allowed apps")
        self.apps.setMaximumHeight(164)
        self.apps.setMinimumHeight(92)
        self.body.addWidget(self.apps)
        self.show_apps(self.settings["apps"], "")
        self.discovered.connect(self.show_apps)
        self.mode = Combo("Inspection mode", [("ask", "Ask before every inspection"),
            ("inspect", "Allow inspection of checked apps")], self.settings["mode"])
        self.body.addWidget(self.mode)
        self.screen = QCheckBox("Allow requests for a screenshot I select")
        self.screen.setChecked(state["access"]["screen"])
        self.body.addWidget(self.screen)
        self.hint("Access resets on Stop all, disconnect, profile switch or exit. Saved app names alone grant no access.")
        hint = ("Allow Accessibility, Automation and Screen Recording in System Settings as needed." if MAC else
                "Changing the title of an allowed window requires selecting it again." if WINDOWS else
                "Requires the desktop’s AT-SPI accessibility service. Screenshots use the desktop portal.")
        self.hint(hint)
        self.find.setEnabled(not self.ws.active)
        self.save_btn.setEnabled(not self.ws.active)
        if self.ws.active:
            self.hint("Pause the running task to change these permissions.")

    def show_apps(self, names, error):
        selected = set(checked_items(self.apps) if self.apps.count() else self.settings["apps"])
        self.apps.clear()
        for name in sorted(set(names) | selected, key=str.casefold):
            tick_item(self.apps, name, name in selected)
        self.find.setEnabled(True)
        self.find.setText("Find running apps")
        self.error.setText(error)
        self.error.setVisible(bool(error))

    def discover(self):
        self.find.setEnabled(False)
        self.find.setText("Looking…")
        def lookup():
            try:
                names, error = helper("list", {}), ""
                if not names:
                    error = "No accessible apps found. Open the target app and try again."
            except Exception as exc:
                names, error = [], str(exc)
            try:
                self.discovered.emit(names, error)
            except RuntimeError:
                pass
        daemon(lookup)

    def apply(self):
        apps = checked_items(self.apps)
        if self.input.isChecked() and not apps:
            raise ValueError("Select an app or turn off controls.")
        self.ws.change(dict(op="settings", profile=self.settings["profile"], apps=apps,
                            mode=self.mode.currentData(), notify=self.settings["notify"],
                            screen=self.screen.isChecked(), input=self.input.isChecked()))


class ModelDefault(Dialog):
    """Default for new chats only. Linked tasks keep their own choices."""
    def __init__(self, home):
        from model_ui import ModelPicker
        super().__init__(home, "New chat defaults", 545)
        self.ws = home.ws
        self.profile = home.state["settings"]["profile"]
        settings = self.ws.settings.get("defaultChatModel", {})
        self.before = settings.get(self.profile)
        self.hint(f"New Codex chats in {self.profile} use this model, reasoning effort and speed. "
                  "Existing conversations, linked tasks and API choices are unchanged.")
        self.picker = ModelPicker()
        self.picker.refresh(home.state, initial=self.before)
        self.body.addWidget(self.picker)
        self.hint("Faster speeds can consume more allowance. Choose Auto to follow your profile.")
        self.actions.insertWidget(0, button("Use profile settings", lambda: self.picker.refresh(
            home.state, initial=dict(model="", effort="")), "link"))

    def apply(self):
        choice = self.picker.value()
        with self.ws.lock:
            settings = self.ws.settings
            before = settings.get("defaultChatModel", {})
            if (self.ws.closing or self.ws.account_changed or self.ws.deleting or self.ws.maintenance or
                    settings["profile"] != self.profile or before.get(self.profile) != self.before):
                raise ValueError("Settings changed. Reopen the current profile before saving.")
            self.ws.model_choice(**choice)
            changes = dict(before)
            if any(choice.values()):
                changes[self.profile] = choice
            else:
                changes.pop(self.profile, None)
            if changes != before:
                save_display(self.ws, {"defaultChatModel": changes})


def save_display(ws, changes):
    """Only persist controls that changed. An unrelated save must leave drafts and queue state untouched."""
    with ws.lock:
        if ws.closing or ws.account_changed or ws.deleting or ws.maintenance:
            raise ValueError("Reopen Settings when the current operation finishes.")
        original = {k: ws.settings[k] for k in changes if k in ws.settings}
        ws.settings.update(changes)
        try:
            ws.save()
        except Exception:
            for key in changes:
                ws.settings.pop(key, None)
            ws.settings.update(original)
            raise


class Preferences(Dialog):
    """A searchable directory of local preferences and the existing operational dialogs."""
    timestamp_choices = ("off", "relative", "exact")

    def __init__(self, parent, page="General"):
        super().__init__(parent, "Settings", 685, action="Save changes")
        self.home, self.ws = parent, parent.ws
        self.settings = settings = parent.state["settings"]
        self.profile = settings["profile"]
        screen = self.screen().availableGeometry()
        self.resize(min(840, screen.width() - 40), min(675, screen.height() - 58))
        left = col(gap=8)
        self.search = line("Find a setting")
        self.search.setMaximumWidth(210)
        self.sections = QListWidget()
        self.sections.setObjectName("packages")
        self.sections.setAccessibleName("Settings categories")
        self.sections.setMinimumWidth(192)
        self.sections.setMaximumWidth(210)
        self.sections.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sections.setUniformItemSizes(True)
        left.addWidget(self.search)
        left.addWidget(self.sections, 1)
        self.pages = QStackedWidget()
        self.body.addLayout(row(left, (self.pages, 1), gap=18), 1)
        self.pages_by_name = {}
        self.keys = []
        self.actions.insertWidget(0, label("Separate windows save their own changes.", "muted", wrap=True), 1)
        self.create_pages()
        empty = label("No settings match your search. Try another word or clear the search.", "muted", wrap=True)
        self.pages.addWidget(empty)
        self.sections.currentRowChanged.connect(self.show_section)
        import context_menus
        context_menus.bind(self.sections, lambda menu, index: context_menus.settings_menu(self, menu))
        self.search.textChanged.connect(self.filter)
        self.search.returnPressed.connect(self.sections.setFocus)
        self.sections.setCurrentRow(self.pages_by_name.get(page, 0))
        self.before = self.display_options()

    def page(self, title, keywords):
        self.pages_by_name[title] = len(self.keys)
        self.keys.append((title + " " + keywords).casefold())
        self.sections.addItem(title)
        widget, content = panel("card", pad=17, gap=12)
        content.addWidget(label(title, "brand"))
        content.addWidget(separator())
        self.pages.addWidget(scroller(widget))
        return content

    @staticmethod
    def option(body, control, info):
        body.addLayout(row(control, 1))
        body.addWidget(label(info, "muted", wrap=True))
        return control

    def checked(self, body, name, key, info, default=False):
        control = QCheckBox(name)
        control.setChecked(bool(self.settings.get(key, default)))
        return self.option(body, control, info)

    def launch(self, body, title, callback, info):
        return self.option(body, button(title + "…", callback, "compact"), info)

    def create_pages(self):
        import appearance
        from approval_ui import ApprovalCentre
        from queue_policy import MAX_RUNNING
        from queue_settings import Schedule
        from recovery_ui import RecoveryCopies
        from support_ui import Diagnostics, Report, WhatsNew

        home = self.home
        panel = self.page("General", "startup start launch background sign in login menu shortcut projects archived")
        self.start = self.option(panel, QCheckBox("Open in the background when I sign in"),
                                 "Automatic starts need a remembered account, an enabled queue and an awake computer.")
        self.start.setChecked(startup_file().is_file())
        if not MAC:
            self.launch(panel, "Add to application menu", self.create_link,
                        "Create a shortcut for this installation on this computer.")
        self.archived = self.checked(panel, "Include archived chats in Projects", "archived",
                                     "Also show archived conversations on the project dashboard.")
        panel.addStretch(1)

        panel = self.page("Appearance", "theme dark light system compact spacing density steam deck")
        self.theme = Combo("Theme", appearance.OPTIONS, appearance.preference())
        panel.addLayout(row(label("Theme", "subhead"), (self.theme, 1)))
        self.compact = self.checked(panel, "Compact mode", "compactMode",
                                     "Reduce spacing and hide secondary captions for more working space.")
        panel.addStretch(1)

        panel = self.page("Chat", "drafts timestamps exact relative time duration timers suggestions notes memory messages")
        panel.addWidget(label("Message timestamps", "subhead"))
        self.timestamps = QButtonGroup(self)
        strip = row(gap=4)
        for i, name in enumerate(("Off", "Relative", "Exact")):
            control = QPushButton(name)
            control.setObjectName("nav")
            control.setAutoDefault(False)
            control.setCursor(Qt.CursorShape.PointingHandCursor)
            control.setCheckable(True)
            self.timestamps.addButton(control, i)
            strip.addWidget(control)
        saved = self.settings.get("chatTimestamps")
        self.timestamps.button(self.timestamp_choices.index(saved) if saved in self.timestamp_choices else 0).setChecked(True)
        panel.addLayout(strip)
        self.timers = self.checked(panel, "Show live timers in Chat and Queue", "showTimers",
                                    "Show elapsed time beside a running reply or task.", True)
        self.drafts = self.checked(panel, "Save unsent text drafts on this computer", "persistDrafts",
                                    "Drafts are local plain text. Attachments stay in memory. "
                                    "Turning this off removes the saved drafts.")
        self.suggest = self.checked(panel, "Suggest memories", "suggestMemory",
                                     "Review suggested preferences before anything is saved.", True)
        panel.addStretch(1)

        panel = self.page("Queue", "time quiet working hours schedule daily limits maximum simultaneous tasks running parallel select multiple block shared chat blocked status")
        self.parallel = QSpinBox()
        self.parallel.setAccessibleName("Maximum simultaneous queue tasks")
        self.parallel.setRange(1, MAX_RUNNING)
        self.parallel.setValue(self.settings["maxRunning"])
        panel.addLayout(row(label("Maximum running tasks", "subhead"), 1, self.parallel))
        panel.addWidget(label("Raising this limit can start more eligible tasks. Lowering it lets active turns finish.",
                              "muted", wrap=True))
        self.launch(panel, "Schedule and limits", lambda: home.dialog(Schedule),
                    "Set quiet hours and daily limits for included Codex usage and paid work.")
        panel.addWidget(label("Choose tasks to run", "subhead"))
        panel.addWidget(label("In Queue, choose Select tasks. Tick individual rows or use Select block. "
                              "Queue selected holds them for later. Start selected opens a review. "
                              "In Projects, choose Select queue tasks for one project.",
                              "muted", wrap=True))
        panel.addWidget(label("Share a conversation", "subhead"))
        panel.addWidget(label("Choose two or more new Codex only tasks in the same project and folder. "
                              "In Start selected, or Review selected while paused, tick Use one shared chat. "
                              "Later tasks can see earlier messages. Each task keeps its own limits and approvals.",
                              "muted", wrap=True))
        panel.addWidget(label("Select a blocked task in Queue for the reason. "
                              "Open Projects to check the whole project and any release hold.", "muted", wrap=True))
        panel.addStretch(1)

        panel = self.page("Models", "default speed fast ultrafast auto reasoning effort API skills")
        self.launch(panel, "New chat defaults", lambda: home.dialog(ModelDefault),
                    "Choose the model, reasoning effort and speed for new conversations in this profile.")
        self.launch(panel, "Skills manager", lambda: home.chat.open_skills(),
                    "Review available skills and manage local instructions.")
        self.launch(panel, "API settings", lambda: home.dialog(Billing),
                    "Manage the paid API model separately from included Codex usage.")
        panel.addStretch(1)

        panel = self.page("Accounts", "profile sign in log out disconnect switch workspace")
        panel.addWidget(label(self.profile, "subhead", wrap=True))
        panel.addWidget(label("   ·   ".join(filter(None, (self.ws.owner.email, self.ws.owner.workspace,
                                                            self.ws.owner.plan))), "muted", wrap=True))
        self.launch(panel, "Manage profiles", self.manage_profiles,
                    "Select a local profile in Sync. Use Account on the toolbar to disconnect, sign out or quit.")
        panel.addStretch(1)

        panel = self.page("Usage & Billing", "codex left allowance reserve credit reader cost report access key budget spending api")
        self.launch(panel, "Codex allowance", home.usage_details, "View current usage windows and reset times.")
        self.launch(panel, "Personal reserve", lambda: home.dialog(Reserve),
                    "Keep a percentage of included Codex usage for yourself.")
        self.launch(panel, "API access", lambda: home.dialog(Billing), "Manage API keys, spending limits and cost reports.")
        self.launch(panel, "API credit", lambda: home.dialog(Credit), "Review the local balance and reader settings.")
        panel.addStretch(1)

        panel = self.page("Permissions", "saved commands folders approval history policy requests timeout")
        self.launch(panel, "Saved commands", lambda: home.dialog(ApprovalCentre, None, "rules"),
                    "Review, disable or forget saved command permissions.")
        self.launch(panel, "Folder preferences", lambda: home.dialog(ApprovalCentre, None, "folder"),
                    "Choose when to ask for approval and how long to wait.")
        self.launch(panel, "Decision history", lambda: home.dialog(ApprovalCentre, None, "history"),
                    "Review recent decisions for this profile.")
        panel.addStretch(1)

        panel = self.page("Notifications", "alerts timer threshold duration desktop missed warnings")
        self.notify = self.checked(panel, "Show desktop notifications", "notify",
                                    "Show task notices on this desktop. Local history remains available when off.", True)
        self.duration = QSpinBox()
        self.duration.setRange(0, 10080)
        self.duration.setSuffix(" min")
        self.duration.setSpecialValueText("Off")
        self.duration.setAccessibleName("Duration alert in minutes")
        self.duration.setValue(self.settings.get("durationAlert", 0))
        panel.addLayout(row(label("Duration alert", "subhead"), 1, self.duration))
        panel.addWidget(label("Remind me once when a task turn or direct reply has run this long, including waits.",
                              "muted", wrap=True))
        self.launch(panel, "Notification centre", self.open_notifications,
                    "Find missed alerts and open the relevant task or setting.")
        panel.addStretch(1)

        panel = self.page("Synchronisation", "sync local apps conversations projects brief files import")
        self.launch(panel, "Sync", self.manage_profiles,
                    "Choose how this app follows local Codex conversations. Manage profile and project brief links.")
        panel.addStretch(1)

        panel = self.page("Desktop Tools", "access screenshot application controls click permissions approval")
        self.launch(panel, "Desktop permissions", lambda: home.dialog(Access),
                    "Choose local apps and control access and screenshot sharing separately. "
                    "Actions still require approval.")
        panel.addStretch(1)

        panel = self.page("Keyboard", "shortcuts keys hotkey fullscreen focus sidebar collapse search")
        for action, shortcut in (("Projects, Queue, Activity, Chat", "Ctrl+1, 2, 3, 4"),
                                 ("New conversation or task", "Ctrl+N"), ("Refresh", "Ctrl+R"),
                                 ("Settings", "Ctrl+,"), ("Help and support", "F1"),
                                 ("Full screen", "F11"), ("Find in Chat", "Ctrl+F"),
                                 ("Select eligible tasks in Queue", "Ctrl+A"),
                                 ("Toggle a task in selection mode", "Space"),
                                 ("Review a project block in Queue", "Ctrl+Enter"),
                                 ("Leave task selection", "Esc"),
                                 ("Review context in Chat", "Ctrl+Space"),
                                 ("Show or hide chat list", "Ctrl+B"), ("Focus mode in Chat", "Ctrl+Shift+F"),
                                 ("Send message", "Enter"), ("New line", "Shift+Enter")):
            panel.addLayout(row(label(action), 1, label(shortcut, "positive")))
        if MAC:
            panel.addWidget(label("On macOS, use Command in place of Ctrl.", "muted", wrap=True))
        panel.addStretch(1)

        panel = self.page("Storage", "local data path files backups restore queue recovery copies")
        panel.addWidget(label("Account data", "subhead"))
        panel.addWidget(label(str(self.ws.file.parent), "muted", wrap=True, selectable=True))
        self.launch(panel, "Queue recovery", lambda: home.dialog(RecoveryCopies),
                    "Review or restore saved queue copies. Project files and chat history are separate.")
        panel.addStretch(1)

        self.update_page = self.page("Updates", "application check automatic release channel notes software installed programs version history")

        panel = self.page("Help & Support", "report bug feature suggestion feedback diagnostics health export local screenshot")
        self.launch(panel, "Report a bug", lambda: home.dialog(Report),
                    "Describe a problem and preview a local report. Nothing is submitted automatically.")
        self.launch(panel, "Suggest a feature", lambda: home.dialog(Report, True),
                    "Create an editable Markdown feature request on this computer.")
        self.launch(panel, "Run diagnostics", lambda: home.dialog(Diagnostics),
                    "Check the application and export a sanitised technical summary.")
        panel.addStretch(1)

        panel = self.page("About", "version build what’s new what's changed release notes")
        panel.addWidget(label(f"Custom Codex {VERSION}  ·  {BUILD_LABEL}", "subhead", wrap=True))
        panel.addWidget(label("Independent desktop client for local Codex projects.", "muted", wrap=True))
        self.launch(panel, "What’s new", lambda: home.dialog(WhatsNew),
                    "Read the release highlights and full local notes.")
        panel.addStretch(1)

    def show_section(self, index):
        self.pages.setCurrentIndex(index if index >= 0 else len(self.keys))
        if index != self.pages_by_name["Updates"]:
            return
        from updates_ui import show_history, updater
        if not hasattr(self, "update_status"):
            self.update_status = label("", "muted", wrap=True)
            self.update_page.addWidget(self.update_status)
            self.launch(self.update_page, "Application updates", self.app_updates,
                        "Check now, review release notes and configure automatic checks and release channels.")
            self.launch(self.update_page, "Installed programs", self.program_updates,
                        "Review and update individual installed programs with the system package manager.")
            self.launch(self.update_page, "Update history", lambda: show_history(self, updater(), self.ws.file),
                        "Review application checks, restart preparations and program updates for this account.")
            self.update_page.addStretch(1)
        self.describe_updates()

    def describe_updates(self):
        from software_ui import last_program_check
        from updates_ui import last_check_text, updater
        monitor = self.home.host.updates
        status = ("Ready to restart   " + monitor.prepared if monitor.prepared else
                  "Available   " + monitor.offer[1].release if monitor.offer else "No pending update")
        self.update_status.setText(f"Installed   {VERSION}   ·   {status}\n" + last_check_text(updater())
                                   + "\n" + last_program_check(self.ws.file))

    def program_updates(self):
        from software_ui import SoftwareUpdates
        self.home.dialog(SoftwareUpdates)
        self.describe_updates()

    def app_updates(self):
        from updates_ui import UpdateDialog
        self.home.dialog(UpdateDialog)
        self.describe_updates()

    def filter(self, query):
        terms = query.casefold().split()
        matches = []
        for index, key in enumerate(self.keys):
            show = all(term in key for term in terms)
            self.sections.item(index).setHidden(not show)
            if show:
                matches.append(index)
        if self.sections.currentRow() not in matches:
            self.sections.setCurrentRow(matches[0] if matches else -1)

    def open_notifications(self):
        from notifications_ui import NotificationCentre
        if self.changed() and not message(self, "Save settings first?",
                                          "Save changes before leaving Settings.", "Save and open"):
            return
        self.save()
        if self.result():
            self.home.refresh()
            self.home.dialog(NotificationCentre)

    def manage_profiles(self):
        if self.changed():
            self.error.setText("Save or cancel your changes before switching profiles.")
            self.error.show()
            return
        self.home.sync_apps()
        if self.profile != self.ws.settings["profile"]:
            self.reject()

    def display_options(self):
        return dict(chatTimestamps=self.timestamp_choices[self.timestamps.checkedId()],
                    persistDrafts=self.drafts.isChecked(), compactMode=self.compact.isChecked(),
                    suggestMemory=self.suggest.isChecked(), showTimers=self.timers.isChecked(),
                    durationAlert=self.duration.value())

    def changed(self):
        import appearance
        return (self.display_options() != self.before or self.parallel.value() != self.settings["maxRunning"]
                or self.theme.currentData() != appearance.preference() or self.start.isChecked() != startup_file().is_file()
                or self.notify.isChecked() != self.settings["notify"]
                or self.archived.isChecked() != self.settings.get("archived", False))

    def create_link(self):
        try:
            path = menu_entry()
        except Exception as exc:
            message(self, "Could not create shortcut", str(exc))
            return
        message(self, "Application shortcut created", str(path))

    def apply(self):
        settings = self.settings
        import appearance
        if self.profile != self.ws.settings["profile"]:
            raise ValueError("The profile changed. Reopen Settings before saving.")
        if self.parallel.value() != settings["maxRunning"]:
            if settings["maxRunning"] != self.ws.settings["maxRunning"]:
                raise ValueError("The queue limit changed. Reopen Settings before saving.")
            self.ws.change(dict(op="queue_policy", maxRunning=self.parallel.value()))
        if self.theme.currentData() != appearance.preference():
            appearance.set_mode(self.theme.currentData())
        if self.start.isChecked() != startup_file().is_file():
            try:
                set_startup(self.start.isChecked())
            except Exception as exc:
                raise ValueError("Could not change login launch. " + str(exc)) from None
        if self.notify.isChecked() != settings["notify"]:
            self.ws.change(dict(op="notifications", value=self.notify.isChecked()))
        if self.archived.isChecked() != settings.get("archived", False):
            self.ws.change(dict(op="archived", value=self.archived.isChecked()))
        options = self.display_options()
        changes = {key: value for key, value in options.items() if self.before[key] != value}
        if changes:
            save_display(self.ws, changes)
            if "persistDrafts" in changes:
                self.home.chat.privacy_changed()
            if "compactMode" in changes:
                self.home.apply_density()


def confirm_api(parent, folders, fallback, shared=False):
    if fallback == "never":
        return True
    warning = "\n\nShared folders also affect other projects using the same path." if shared else ""
    only = fallback == "api_only"
    rule = ("Chat and queue tasks in these folders will use only the paid API, even with Codex available. "
            "New checklists are included. Tasks wait if the API is unavailable." if only else
            FALLBACKS[fallback] + " applies to queue tasks, continuous development and Chat Auto. "
            "Tasks individually set to Paid API only may charge immediately.")
    return message(parent, "Use Paid API only for these folders?" if only else "Allow paid API fallback?",
        rule + "\n\nEligible current and future queue tasks can spend automatically. "
        "Chat asks before the first charge. In Paid API only you can also approve later messages "
        "for that chat.\n\n" + "\n".join(folders) + warning, "Allow paid use")


def confirm_task_api(parent, folder, model):
    return message(parent, "Use Paid API only for this task?",
        "This task can charge your project key even when Codex is available. It will wait if paid use "
        "is unavailable. The folder must keep a paid rule. Other tasks keep their settings.\n\n"
        "API model   " + model + "\n" + folder + "\n\nAutomatic turns can spend without another prompt. "
        "Cost reports may lag.", "Use paid API only")


class Rules(Dialog):
    def __init__(self, parent, project, selected_folder=None):
        super().__init__(parent, "Folder rules", 565)
        self.project, self.ws = project, parent.ws
        self.hint(project["name"] + "  ·  " + project["profile"])
        self.hint("Choose which folders to update. Rules apply to all tasks using each exact path in this profile.")
        self.listing = QListWidget()
        self.listing.setAccessibleName("Folders to update")
        self.listing.setMaximumHeight(185)
        self.body.addWidget(self.listing, 1)
        for path, rule in project["rules"].items():
            info = rule["priority"] + " · " + FALLBACKS[rule["fallback"]]
            if path in project["shared"]:
                info += " · Shared"
            item = tick_item(self.listing, info + "\n" + path, not selected_folder or path == selected_folder)
            item.setData(Qt.ItemDataRole.UserRole, path)
        self.priority = self.field("Priority", Combo("Priority", [("", "Keep current"), *PRIORITIES]))
        self.fallback = self.field("Folder allowance", Combo("Folder allowance",
                                   [("", "Keep current", "Leave the selected rules unchanged."), *FOLDER_OPTIONS]))
        self.hint("Folders added later start with Codex only. Shared folders use the same rule across projects.")

    def apply(self):
        folders = [x.data(Qt.ItemDataRole.UserRole) for x in
                   (self.listing.item(i) for i in range(self.listing.count())) if x.checkState() == CHECKED]
        if not folders:
            raise ValueError("Choose at least one folder.")
        changes = {}
        if value := self.priority.currentData():
            changes["priority"] = value
        if value := self.fallback.currentData():
            if not confirm_api(self, folders, value, set(folders).intersection(self.project["shared"])):
                return False
            changes["fallback"] = value
        if changes:
            self.ws.change(dict(op="group", key=self.project["key"], profile=self.project["profile"],
                                folders=folders, **changes))


class Checklist(Dialog):
    def __init__(self, parent, project):
        super().__init__(parent, "My checklist", 530)
        self.project, self.ws = project, parent.ws
        self.hint(project["name"] + "  ·  Saved on this computer")
        self.hint("One item per line. Prefix completed items with [x]. You can also tick them from Projects. Queue Continuous development to run unfinished items.")
        self.editor = text_area("Review the latest build\n[x] Prepare the test project")
        self.editor.setPlainText("\n".join(("[x] " if x["status"] == "completed" else "[ ] ") + x["step"]
                                           for x in project["manual"]))
        self.editor.setMinimumHeight(190)
        self.body.addWidget(self.editor, 1)
        self.import_btn = button("Import Markdown…", self.choose_file, "compact")
        self.actions.insertWidget(0, self.import_btn)

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import a Markdown checklist",
                     (self.project["folders"] or [str(HOME)])[0], "Markdown or text (*.md *.markdown *.txt)")
        if not path:
            return
        try:
            self.load_checklist(Path(path))
        except (OSError, ValueError) as exc:
            self.error.setText(str(exc))
            self.error.show()

    def load_checklist(self, path):
        if not path.is_file():
            raise ValueError("Choose a local Markdown file.")
        with path.open("rb") as document:
            data = document.read(2_000_001)
        if len(data) > 2_000_000:
            raise ValueError("Choose a checklist smaller than 2 MB.")
        steps = checklist(data.decode("utf-8-sig"))
        if not steps:
            raise ValueError("No task boxes found. Use lines such as - [ ] Review changes.")
        existing = self.editor.toPlainText().strip()
        if len(existing.splitlines()) + len(steps) > 200:
            raise ValueError("This import would exceed the 200 item limit.")
        added = [("[x] " if s["status"] == "completed" else "[ ] ") + s["step"] for s in steps]
        self.editor.setPlainText("\n".join(([existing] if existing else []) + added))
        self.error.hide()

    def apply(self):
        items = []
        for raw in self.editor.toPlainText().splitlines():
            text = raw.strip()
            if not text:
                continue
            match = re.match(r"^(?:[-*]\s+)?\[([ xX])\]\s*(.*)$", text)
            done = match and match[1].lower() == "x"
            items.append({"step": match[2] if match else text, "status": "completed" if done else "pending"})
        self.ws.change(dict(op="checklist", key=self.project["key"], profile=self.project["profile"], items=items))


def credit_usd(cents):
    return ("−" if cents < 0 else "") + usd(abs(cents) / 100)


class Credit(Dialog):
    def __init__(self, parent):
        super().__init__(parent, "API credit balance", 550, "Save balance")
        self.ws = parent.ws
        self.profile = parent.state["settings"]["profile"]
        self.revision = self.ws.key_revision
        self.cancel_btn.setText("Close")
        self.clear = button("Clear", self.clear_balance, "quiet")
        self.actions.insertWidget(0, self.clear)
        card, body = panel("card", gap=5, pad=12)
        self.body.addWidget(card)
        body.addLayout(row(label("PREPAID CREDIT", "eyebrow"), 1,
                           button("OpenAI billing ↗", lambda: Billing.open_web(BILLING_URL), "link")))
        self.value = label("", "number")
        self.caption = label("", "muted", wrap=True)
        body.addWidget(self.value)
        body.addWidget(self.caption)
        self.body.addWidget(label("Automatic updates", "subhead"))
        self.sync_note = self.hint("")
        self.connect_btn = button("Set up reader ↗", self.connect, "primary")
        self.folder_btn = button("Extension folder", self.extension, "link",
                                 "Open the unpacked extension folder for Chrome or Edge")
        self.install_btn = button("Firefox installer ↗", self.install, "link",
                                  "Open the local reader directly in Firefox with Violentmonkey installed")
        self.shortcuts = QWidget()
        shortcuts = col(self.shortcuts, gap=4)
        self.upgrade = label("", "muted", wrap=True)
        shortcuts.addWidget(self.upgrade)
        shortcuts.addLayout(row(self.install_btn, self.folder_btn, 1))
        self.sync_tab = button("Open sync tab ↗", self.open_tab, "primary")
        self.check = button("Refresh", self.request)
        self.disconnect_btn = button("Disconnect", self.disconnect, "quiet")
        self.body.addLayout(row(self.connect_btn, self.sync_tab, self.check, 1, self.disconnect_btn))
        self.modes = QWidget()
        modes = col(self.modes, gap=6)
        modes.addWidget(separator())
        self.estimate = QCheckBox("Estimate from costs with the browser closed")
        self.estimate.clicked.connect(lambda on: self.configure("estimate", on))
        self.cost_hint = label("", "muted", wrap=True)
        modes.addWidget(self.estimate)
        modes.addWidget(self.cost_hint)
        self.auto = QCheckBox("Check Billing in a temporary tab every 15 minutes")
        self.auto.clicked.connect(lambda on: self.configure("auto", on))
        self.auto_hint = label("", "muted", wrap=True)
        modes.addWidget(self.auto)
        modes.addWidget(self.auto_hint)
        self.body.addWidget(self.modes)
        self.body.addWidget(self.shortcuts)
        self.manual = QWidget()
        manual = col(self.manual, gap=6)
        manual.addWidget(separator())
        manual.addWidget(label("Enter a balance manually (USD)", "subhead"))
        self.amount = line("e.g. $12.50")
        self.amount.setAccessibleName("Credit balance in USD")
        manual.addWidget(self.amount)
        self.amount.setMaxLength(256)
        self.amount.returnPressed.connect(self.save)
        manual.addWidget(label("Paste a balance from Billing. With cost reporting, later spending can be deducted as an estimate.",
                               "muted", wrap=True))
        self.body.addWidget(self.manual)
        self.hint("This figure is for display only. Changing API keys clears the balance and disconnects sync.")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_credit)
        self.timer.start(650)
        self.finished.connect(self.timer.stop)
        self.sync_state = None
        self.update_credit()

    def update_credit(self):
        with self.ws.lock:
            if self.ws.closing or self.ws.account_changed or self.ws.settings["profile"] != self.profile:
                self.reject()
                return
            entry = self.ws.settings.get("credits", {}).get(self.profile)
            link = self.ws.credit_link.snapshot()
            report = self.parent().state["api"]
        paired, setup = link["paired"], link["setup"]
        if entry:
            estimate = report.get("estimate") if entry == report.get("credit") else None
            self.value.setText(("≈ " + credit_usd(estimate)) if estimate is not None else credit_usd(entry["cents"]))
            date = now_text(entry["saved"])
            if estimate is not None:
                kind = "Last Billing reading" if entry.get("source") == "billing" else "Saved"
                caption = ("Estimated from costs through " + now_text(report["checked"]) + ".\n" +
                           kind + " " + credit_usd(entry["cents"]) + " on " + date)
            elif entry.get("source") == "billing":
                caption = ("Read from OpenAI Billing · " if link["live"] else "Last Billing reading · ") + date
            else:
                caption = "Manually saved · " + date
        else:
            self.value.setText("Waiting for Billing" if paired else "No balance saved")
            caption = "Your prepaid credit is separate from the monthly budget."
        self.caption.setText(caption)
        self.sync_note.setText(link["message"] or
            "Connect Firefox, Chrome or Edge for the amount shown on Billing. Optional temporary checks "
            "work without an open Billing tab or an Admin key.")
        self.connect_btn.setText("Reopen setup ↗" if setup else "Set up reader ↗")
        self.connect_btn.setVisible(not paired)
        reader = link["reader"]
        self.modes.setVisible(paired)
        self.auto.setChecked(link["auto"] or link["pendingAuto"])
        self.auto.setEnabled(paired)
        self.auto_hint.setText({
            "chromium": "Keep Chrome or Edge running. The reader opens an inactive tab and closes it after a successful check.",
            "firefox": "Set Firefox as your default browser. It can briefly come to the front. The reader closes its own tab after a successful check."
        }.get(reader, ("Untick to cancel setup. " if link["pendingAuto"] else
                       "Select this to start after one sync with a current reader. ") +
                      "Firefox may open briefly. Keep Chrome or Edge running if paired there."))
        self.estimate.setChecked(link["estimate"])
        self.estimate.setEnabled(bool(report.get("connected") or link["estimate"]))
        if not report.get("connected"):
            costs = "Connect cost reporting under API → Manage → Allowance to estimate credit without opening Billing."
        elif not link["estimate"]:
            costs = "Only enable this if Billing and cost reporting use the same organization."
        elif report.get("error") or report.get("stale"):
            costs = "Waiting for a current cost report. Check API → Manage → Allowance."
        elif "spent" not in report:
            costs = "Waiting for the first cost report."
        elif not report.get("creditBase"):
            costs = "Open the sync tab once for a new starting balance, then close it. Future cost reports update the estimate."
        elif link["auto"]:
            costs = "If checks stop, reported spending can estimate credit (≈). Top-ups, expiry and refunds may be missing."
        else:
            costs = "You can close your browser. Costs update the estimate (≈). Check Billing after top-ups, expiry or refunds."
        self.cost_hint.setText(costs)
        self.shortcuts.setVisible((setup and not link.get("detected")) or (paired and not reader))
        self.install_btn.setText("Update Firefox reader ↗" if paired else "Firefox installer ↗")
        self.upgrade.setText("Older reader? Update in Violentmonkey, or choose Extension folder and reload in Chrome or Edge. Then choose Open sync tab."
                             if paired else "Already have Violentmonkey in Firefox? Use the installer here. "
                             "Chrome and Edge use the extension folder.")
        self.manual.setVisible(not paired and not setup)
        self.sync_tab.setVisible(paired)
        self.sync_tab.setEnabled(not link["checking"])
        self.check.setVisible(paired)
        self.check.setEnabled(not link["checking"])
        self.check.setText("Retry check" if link["paused"] else "Check now" if link["auto"] else "Refresh")
        self.disconnect_btn.setVisible(paired or setup)
        self.disconnect_btn.setText("Cancel setup" if setup else "Disconnect")
        self.save_btn.setVisible(not paired and not setup)
        self.clear.setVisible(bool(entry) and not paired and not setup)
        state = paired, setup, link.get("detected"), reader, costs, caption, link["paused"], link["pendingAuto"]
        if state != self.sync_state:
            self.sync_state = state
            if self.isVisible():
                self.layout().activate()
                self.resize(self.width(), self.layout().totalHeightForWidth(self.width()) + 5)

    def run_action(self, action):
        self.error.hide()
        try:
            action()
        except (ValueError, OSError) as exc:
            self.error.setText(str(exc))
            self.error.show()
        self.update_credit()

    def connect(self):
        def open_setup():
            url = self.ws.credit_link.begin()
            if not QDesktopServices.openUrl(QUrl(url)):
                raise ValueError("Could not open setup. Set a desktop browser and try again.")
        self.run_action(open_setup)

    def install(self):
        def launch():
            url = self.ws.credit_link.installer()
            if not QDesktopServices.openUrl(QUrl(url)):
                raise ValueError("Reopen setup and choose Install reader in Firefox.")
        self.run_action(launch)

    def extension(self):
        def open_folder():
            path = export_extension(STATE / "browser")
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                raise ValueError("Choose this extension folder in Chrome or Edge — " + str(path))
        self.run_action(open_folder)

    def open_tab(self):
        def launch():
            if not QDesktopServices.openUrl(QUrl(TAB_URL)):
                raise ValueError("Open the paired browser at " + TAB_URL)
        self.run_action(launch)

    def request(self):
        def refresh():
            self.ws.credit_link.request(retry=True)
            if self.estimate.isChecked():
                self.ws.api.refresh()
        self.run_action(refresh)

    def configure(self, option, enabled):
        def change():
            self.ws.credit_link.configure(option, enabled)
            self.parent().refresh()
        self.run_action(change)

    def disconnect(self):
        self.run_action(self.ws.credit_link.disconnect)

    def clear_balance(self):
        try:
            self.ws.change(dict(op="credit", profile=self.profile, revision=self.revision, cents=None))
        except (ValueError, OSError) as exc:
            self.error.setText(str(exc))
            self.error.show()
            return
        self.accept()

    def apply(self):
        self.ws.change(dict(op="credit", profile=self.profile, revision=self.revision,
                            cents=credit_amount(self.amount.text())))
