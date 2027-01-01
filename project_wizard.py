"""New project, with a review step before writing anything or authorizing work."""

from pathlib import Path
from uuid import uuid4

from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QCheckBox, QFileDialog, QProgressBar, QSizePolicy, QStackedWidget, QWidget

from chat_tools_ui import TaskDialog
from locations import HOME
from model_ui import ModelPicker
from models import SPEED_NAMES
from task_panel import LimitChoice
import task_limits
from project_setup import ProjectPlan, create_project, destination, review_state, steps_from_text
from release_plan import TEMPLATES
from routing import FALLBACKS, FOLDER_OPTIONS, PRIORITIES, project_rule
from settings_ui import confirm_api
from ui_parts import Combo, button, clipped, col, label, line, panel, row, scroller, text_area

QUEUE = [
    ("none", "No queue task", "Create the project without starting work."),
    ("manual", "Queue for manual start", "Wait until you choose Run once in Queue."),
    ("auto", "Run and auto-resume", "Start when the queue and allowance permit."),
    ("continuous", "Continuous development", "Work through the unfinished checklist, one item per turn."),
]


class ProjectWizard(TaskDialog):
    def __init__(self, home):
        super().__init__(home, "New project", 615, "Next")
        self.plan = self.expected = self.request_id = None
        self.last_folder = None
        self.resize(650, min(596, self.screen().availableGeometry().height() - 58))
        self.step = label("", "tag")
        self.body.addLayout(row(self.step, 1, label("Codex  ·  " + self.profile, "muted")))
        self.progress = QProgressBar()
        self.progress.setRange(0, 4)
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName("Project setup progress")
        self.body.addWidget(self.progress)
        self.pages = QStackedWidget()
        self.body.addWidget(self.pages, 1)
        self.back = button("Back", lambda: self.show_page(self.pages.currentIndex() - 1))
        self.actions.insertWidget(0, self.back)
        self.folder_page()
        self.chat_page()
        self.queue_page()
        self.review_page()
        for editor in (self.draft, self.steps, self.prompt, self.review):
            editor.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.show_page(0)

    def page(self, heading, subtitle):
        box = QWidget()
        body = col(box, gap=9, pad=(1, 3, 12, 3))
        body.addWidget(label(heading, "brand"))
        body.addWidget(label(subtitle, "muted", wrap=True))
        self.pages.addWidget(scroller(box))
        return body

    def folder_page(self):
        body = self.page(
            "Where will you work?",
            "This project will use " + self.profile + ". To change profiles first, open Sync → Local apps.",
        )
        self.template = Combo("Project template", [("", "Blank project")] +
                              [(k,v[0],v[1]) for k,v in TEMPLATES.items()])
        self.apply_template = button("Apply template", self.use_template, "compact")
        body.addLayout(row((self.template,1), self.apply_template))
        self.template.currentIndexChanged.connect(self.reset_template_label)
        self.name = line("Project name")
        self.name.setMaxLength(90)
        body.addWidget(label("Project name", "subhead"))
        body.addWidget(self.name)
        self.folder_choice = Combo(
            "Folder setup", [("new", "Create a new folder"), ("existing", "Use existing folder")]
        )
        body.addWidget(self.folder_choice)
        self.location_label = label("", "subhead")
        body.addWidget(self.location_label)
        self.directory = line("Choose a folder location")
        documents = HOME / "Documents"
        self.directory.setText(str(documents if documents.is_dir() else HOME))
        body.addLayout(row((self.directory, 1), button("Browse…", self.browse)))
        card, content = panel("inset", pad=12)
        content.addWidget(label("WORKING FOLDER", "eyebrow"))
        self.path = label("", "positive", selectable=True)
        content.addWidget(self.path)
        body.addWidget(card)
        body.addWidget(
            label(
                "You can go back or cancel until the final review. Setup leaves existing files in place.",
                "muted",
                wrap=True,
            )
        )
        body.addStretch(1)
        self.folder_choice.currentIndexChanged.connect(self.location)
        self.directory.textChanged.connect(self.location)
        self.name.textChanged.connect(self.location)
        self.location()

    def use_template(self):
        from ui_parts import message
        key = self.template.currentData()
        if any(t.toPlainText().strip() for t in (self.draft,self.steps,self.prompt)):
            if not message(self,"Replace the setup drafts?", "This changes the message draft, task description "
                           "and checklist. Existing project files stay untouched.", "Replace drafts"):
                return
        _,intro,steps = TEMPLATES.get(key, ("","",""))
        self.draft.setPlainText(intro)
        self.steps.setPlainText("\n".join(steps))
        self.prompt.setPlainText("Inspect existing work and verify each change. Respect the project instructions."
                                 if key else "")
        self.checks.backup.setChecked(bool(key))
        self.checks.verify.setChecked(key=="web")
        if key=="repository":
            self.folder_choice.select("existing")
        self.apply_template.setText("Applied")

    def reset_template_label(self,*_):
        self.apply_template.setText("Apply template")

    def location(self, *_):
        new = self.folder_choice.currentData() == "new"
        self.location_label.setText("Create inside" if new else "Project folder")
        path = self.directory.text().strip()
        if new:
            path = str(Path(path) / (self.name.text().strip() or "Your project name"))
        clipped(self.path, path or "Choose the folder that contains your project")

    def browse(self):
        chosen = QFileDialog.getExistingDirectory(
            self, self.location_label.text(), self.directory.text() or str(HOME)
        )
        if chosen:
            self.directory.setText(chosen)
            if self.folder_choice.currentData() == "existing" and not self.name.text().strip():
                self.name.setText(Path(chosen).name)

    def chat_page(self):
        body = self.page(
            "Start a conversation",
            "The first message stays in Chat as an unsent draft. "
            "Send it when you’re ready to save the conversation in Codex.",
        )
        self.open_chat = QCheckBox("Open a new chat in this project")
        self.open_chat.setChecked(True)
        body.addWidget(self.open_chat)
        self.draft = text_area("Optional first message for Chat…")
        self.draft.setMinimumHeight(82)
        self.open_chat.toggled.connect(self.draft.setEnabled)
        body.addWidget(self.draft, 2)
        body.addWidget(label("Project checklist  ·  Optional", "subhead"))
        body.addWidget(
            label(
                "Enter one item per line. Continuous development uses the unfinished items.", "muted", wrap=True
            )
        )
        self.steps = text_area("Plan the first version\nBuild a prototype\nTest and review")
        self.steps.setMinimumHeight(97)
        body.addWidget(self.steps, 3)

    def queue_page(self):
        body = self.page(
            "How should work run?", "Queue tasks use a separate project chat. Desktop tools stay off."
        )
        self.priority = Combo("Project priority", PRIORITIES, "Normal")
        self.fallback = Combo("Folder allowance", FOLDER_OPTIONS, "never")
        body.addLayout(row((label("Priority", "subhead"), 2), (label("Folder allowance", "subhead"), 3)))
        body.addLayout(row((self.priority, 2), (self.fallback, 3)))
        self.billing = label("", "muted", wrap=True)
        body.addWidget(self.billing)
        body.addWidget(label("First queue task", "subhead"))
        self.queue = Combo("Queue behavior", QUEUE)
        self.limits = LimitChoice(self)
        body.addLayout(row((self.queue, 1), self.limits.button))
        self.how = label("", "muted", wrap=True)
        body.addWidget(self.how)
        self.prompt = text_area("What should the queue work on?")
        self.prompt.setMinimumHeight(73)
        body.addWidget(self.prompt, 1)
        from check_controls import CheckOptions
        self.checks = CheckOptions(lambda: self.choose_location()[1])
        body.addWidget(self.checks)
        self.models = ModelPicker()
        body.addWidget(self.models)
        self.queue.currentIndexChanged.connect(self.describe)
        self.fallback.currentIndexChanged.connect(self.describe)
        self.describe()

    def describe(self, *_):
        mode = self.queue.currentData()
        fallback = self.fallback.currentData()
        settings = self.home.state["settings"]
        rule = next(tip for key, _, tip in FOLDER_OPTIONS if key == fallback)
        self.billing.setText(
            f"Reserve {settings['reserve']}%   ·   "
            + rule
            + ("  API model · " + settings["apiModel"] if fallback != "never" else "")
        )
        info = next(tip for key, _, tip in QUEUE if key == mode)
        if mode != "none" and not settings["enabled"]:
            info += " The queue is off. Enable it in the main window when ready."
        self.how.setText(info)
        self.limits.button.setVisible(mode != "none")
        self.prompt.setVisible(mode != "none")
        self.checks.setVisible(mode != "none")
        self.models.setVisible(mode != "none" and fallback != "api_only")
        self.prompt.setPlaceholderText(
            "Optional instructions for every checklist item…"
            if mode == "continuous"
            else "What should the queue work on?"
        )

    def review_page(self):
        body = self.page("Review your project", "Check the folder, chat and queue before creating anything.")
        self.review = text_area("Project setup summary", read=True)
        self.review.setMinimumHeight(172)
        body.addWidget(self.review, 1)
        self.warning = label("", "notice", wrap=True)
        body.addWidget(self.warning)

    def show_page(self, index):
        self.error.hide()
        self.back.setVisible(index > 0)
        self.pages.setCurrentIndex(index)
        self.pages.currentWidget().verticalScrollBar().setValue(0)
        self.progress.setValue(index + 1)
        self.step.setText(
            f"Step {index + 1} of 4   ·   " + ("Folder", "Chat & checklist", "Queue", "Review")[index]
        )
        self.save_btn.setText(("Next", "Next", "Review", "Create project")[index])
        if index == 2:
            self.models.refresh(self.home.state)
            self.describe()
        if index == 3:
            self.save_btn.setText("Create && queue" if self.plan.queue != "none" else "Create project")
        (self.name, self.open_chat, self.queue, self.review)[index].setFocus()

    def choose_location(self):
        name = self.name.text().strip()
        new = self.folder_choice.currentData() == "new"
        folder = destination(name, self.directory.text(), new)
        with self.ws.lock:
            ProjectPlan(self.profile, name, folder, new, chat=False).validate(
                self.ws, review_state(self.ws, self.profile, folder)
            )
            rule = project_rule(self.ws.settings, self.profile, folder)
        if folder != self.last_folder:
            self.priority.select(rule["priority"])
            self.fallback.select(rule["fallback"])
            self.last_folder = folder
        return name, folder, new

    def summarize(self):
        name, folder, new = self.choose_location()
        mode = self.queue.currentData()
        prompt = self.prompt.toPlainText().strip() if mode != "none" else ""
        if mode == "continuous" and not prompt:
            prompt = "Complete and verify the assigned checklist item."
        chat = self.open_chat.isChecked()
        plan = ProjectPlan(
            self.profile,
            name,
            folder,
            new,
            self.priority.currentData(),
            self.fallback.currentData(),
            chat,
            self.draft.toPlainText().strip() if chat else "",
            self.steps.toPlainText(),
            mode,
            prompt,
            **(self.checks.value() if mode != "none" else {}),
            **(self.limits.values if mode != "none" else {}),
            **self.models.value(),
        )
        with self.ws.lock:
            self.expected = review_state(self.ws, self.profile, folder)
            steps = plan.validate(self.ws, self.expected)
        if self.plan != plan:
            self.request_id = str(uuid4())
        self.plan = plan
        _, _, reserve, enabled, model, budget, _ = self.expected
        auto = mode in ("auto", "continuous")
        lines = [
            name,
            ("Create folder" if new else "Use folder") + "   ·   " + folder,
            plan.priority + " priority   ·   " + FALLBACKS[plan.fallback] + f"   ·   {reserve}% reserve",
            "",
            "CHAT   ·   " + ("Open unsent draft" if plan.draft else "Open a new chat" if chat else "Later"),
        ]
        if plan.draft:
            lines.append(plan.draft)
        lines += ["", "QUEUE   ·   " + self.queue.currentText()]
        if mode != "none":
            lines += ["Queue stays " + ("on" if enabled else "off") + "   ·   Desktop tools off"]
            if caps := task_limits.summary(vars(plan)):
                lines.append("Task limits   ·   " + caps)
            if plan.checkpoint:
                lines.append("Save local source checkpoints before work.")
            if plan.webCheck:
                lines.append("Require browser checks in three sizes  ·  " + plan.webCheck)
                lines.append("Keep local screenshots and run saved tests. Failed checks pause work.")
            if plan.fallback != "api_only":
                lines.append(
                    "Codex   ·   " + (plan.model or "Default") + ("  /  " + plan.effort if plan.effort else "")
                    + "  /  " + SPEED_NAMES[plan.speed] + " speed"
                )
            lines.append(prompt)
        if plan.fallback != "never":
            lines += [
                "",
                "PAID API   ·   " + model,
                (
                    f"Monthly budget   ·   USD {budget:,.2f}"
                    if budget
                    else "No monthly spending cap in Custom Codex"
                ),
            ]
        if steps:
            lines += ["", "CHECKLIST   ·   " + str(len(steps)) + " items"]
            lines += [("[x] " if i["status"] == "completed" else "[ ] ") + i["step"] for i in steps]
        self.review.setPlainText("\n".join(lines))
        warning = (
            "The task may start as soon as you create the project."
            if auto and enabled
            else "The task can start once you enable the queue."
            if auto
            else "The task waits for Run once."
            if mode == "manual"
            else "No task will run."
        )
        if mode == "continuous":
            warning += " Approve one turn per unfinished item. A missing completion report pauses work."
        if plan.fallback != "never":
            warning += (
                " Eligible queue tasks can charge your API key without another prompt. Cost reports can lag."
            )
        self.warning.setText(warning)

    def set_busy(self, busy):
        for control in (self.pages, self.back, self.save_btn, self.cancel_btn):
            control.setEnabled(not busy)
        if busy:
            self.save_btn.setText("Creating…")
        else:
            self.show_page(3)

    def reject(self):
        if not self.working or self.ws.closing or self.ws.account_changed:
            super().reject()

    def apply(self):
        if self.working:
            return False
        index = self.pages.currentIndex()
        if index == 0:
            self.choose_location()
        elif index == 1:
            steps_from_text(self.steps.toPlainText())
            if self.open_chat.isChecked() and len(self.draft.toPlainText().strip()) > 30000:
                raise ValueError("Use up to 30,000 characters for the chat draft.")
        elif index == 2:
            self.summarize()
        else:
            plan, expected, request_id = self.plan, self.expected, self.request_id
            if plan.fallback != "never" and not confirm_api(self, [plan.folder], plan.fallback):
                return False
            self.work(lambda: create_project(self.ws, plan, expected, request_id), self.created)
            return False
        self.show_page(index + 1)
        return False

    def created(self, result):
        key, job = result
        plan, home = self.plan, self.home
        home.refresh()
        home.dashboard.open_project(key)
        if job:
            home.queue.select_job(job)
        if plan.chat:
            home.open_chat(folder=plan.folder, project=key.removeprefix(plan.profile + "/project/"))
            if plan.draft:
                home.chat.prompt.setPlainText(plan.draft)
                home.chat.prompt.moveCursor(QTextCursor.MoveOperation.End)
        else:
            home.go(1 if job else 0)
        home.note("Created " + plan.name + ("   ·   Task added to Queue" if job else ""))
        self.accept()
