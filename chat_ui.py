"""Interactive local Codex conversations. Only an explicit Send starts a turn."""
from html import escape
from pathlib import Path
import re

from PySide6.QtCore import QEvent, Qt, QSize, Signal, QRect, QTimer
from PySide6.QtGui import QTextCursor, QTextBlockFormat, QTextCharFormat, QDesktopServices, QFontMetrics
from PySide6.QtWidgets import (QApplication, QCheckBox, QFileDialog, QListWidget, QListWidgetItem,
                               QMenu, QStyle, QStyledItemDelegate, QTextBrowser, QWidget)

from inventory import assignment, folder_project, project_roots
from attachments import Attachment, FILE_TYPES, encode_image, read_file, validate
from chat_context import MODES, library, meta, note_values, organize, project_scope, web_url
from chat_tools_ui import ChatLabel, FileReview, Notebook, Prompt, export_chat
from codex_bridge import daemon
from locations import HOME
from media_ui import Images, Speaker, Voice
from model_ui import ModelPicker, effort_title
from models import SPEED_NAMES, task_selection
from routing import DIRECT_PAID, FOLDER_OPTIONS, chat_rule, project_rule
from settings_ui import Access, Billing, confirm_api
from ui_parts import Combo, Dialog, button, clipped, col, label, layout, line, message, now_text, panel, row

USER = Qt.ItemDataRole.UserRole
IN_PROGRESS = int(USER) + 1


class ChatRows(QStyledItemDelegate):
    """Keep a live conversation visible even when Qt selects or disables a different row."""
    def paint(self, painter, option, index):
        if not index.data(IN_PROGRESS):
            return super().paint(painter, option, index)
        from appearance import paint
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        rect = option.rect.adjusted(0, 1, 0, -1)
        title, _, detail = index.data().partition("\n")
        painter.save()
        painter.setClipRect(rect)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(paint("#22415e" if selected else "#1c344f" if hover else "#172a40"))
        painter.drawRoundedRect(rect, 7, 7)
        painter.fillRect(QRect(rect.left(), rect.top()+5, 4, rect.height()-10), paint("#9fc9ff"))
        for n, (text, color, size) in enumerate(((title, "#ebf4ff", 13), (detail, "#9fc9ff", 12))):
            font = option.font
            font.setBold(True)
            font.setPixelSize(size)
            painter.setFont(font)
            painter.setPen(paint(color))
            area = QRect(rect.left()+10, rect.top()+5+21*n, max(1, rect.width()-17), 21)
            painter.drawText(area, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, area.width()))
        painter.restore()


def draft_key(folder, project, origin=None):
    # Imported copies must never pick up a private draft or attachments that
    # happened to be open in the same folder. All keys live only in this window.
    if origin is not None:
        token = getattr(origin, "ident", None) or hash((origin.title, origin.rows))
        return ("copy", token, folder, project)
    return ("new", folder, project)


LINK = re.compile(r"\[([^\]\n]{1,220})\]\((https?://[^\s<>]+?)\)(?=$|[\s.,;:!?)\]])|(https?://[^\s<>]+)")


def inline(text):
    def markup(value):
        s = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", escape(value))
        return re.sub(r"\x60([^\x60]+)\x60", r'<span style="font-family:monospace;color:#90dec8">\1</span>', s)
    parts, pos = [], 0
    for m in LINK.finditer(text):
        url = m[2] or m[3].rstrip('.,;:!?)"]')
        if not web_url(url):
            continue
        parts.append(markup(text[pos:m.start()]))
        parts.append('<a style="color:#9fc9ff" href="' + escape(url) + '">' + escape(m[1] or url) + '</a>')
        pos = m.end() if m[2] else m.start() + len(url)
    return "".join(parts) + markup(text[pos:])


def render(role, text):
    """Never load embedded markup or images. Web links require an explicit click and confirmation."""
    color = {"You": "#a9caff", "Codex": "#79e4c1"}.get(role, "#efc68c")
    out = [f'<p style="margin:18px 0 5px;color:{color};font-weight:700">{escape(role)}</p>']
    code = False
    for raw in text.splitlines():
        if raw.lstrip().startswith(chr(96) * 3):
            code = not code
            continue
        s = escape(raw) if code or role != "Codex" else inline(raw)
        if code:
            out.append('<div style="white-space:pre-wrap;font-family:monospace;color:#b3d0e7;background-color:#0f1721">' +
                       (s or "<br>") + "</div>")
        else:
            if s.startswith(("# ", "## ", "### ")):
                s = "<b>" + s.lstrip("# ") + "</b>"
            out.append('<div style="margin:2px 0">' + s + '</div>' if s else '<div style="font-size:8px">&#160;</div>')
    return "".join(out)


class Transcript(QTextBrowser):
    def resizeEvent(self, event):
        bar = self.verticalScrollBar()
        follow = bar.maximum() - bar.value() <= 16
        super().resizeEvent(event)
        if follow:
            bar.setValue(bar.maximum())


class ChatRules(Dialog):
    """Explain no-project chat or edit the selected project's shared policy."""
    def __init__(self, home):
        chat = home.state["chat"]
        settings = home.state["settings"]
        scratch = home.ws.scratch()
        folder = chat["folder"] or scratch
        personal = folder == scratch and folder not in settings["projects"].get(settings["profile"], {})
        super().__init__(home, "General chat" if personal else "Chat and folder rules", 530,
                         action=None if personal else "Save")
        self.ws = home.ws
        self.profile, self.ident = home.state["settings"]["profile"], chat["id"]
        self.folder = folder
        if personal:
            self.hint("This conversation uses your personal scratch folder. "
                      "Choosing an allowance here leaves project permissions and the queue unchanged.")
        else:
            self.original = project_rule(settings, self.profile, self.folder)["fallback"]
            self.hint(self.folder)
            self.rule = self.field("Folder allowance", Combo("Folder allowance", FOLDER_OPTIONS, self.original))
            self.hint("This rule also applies to queued tasks and projects sharing this exact folder. "
                      "Saving a paid rule can make an enabled Queue task eligible.")
        self.body.addWidget(label("Choose an allowance in Chat", "subhead"))
        self.hint("Codex lets you use your personal reserve. Auto protects that reserve and offers the API "
                  + ("when Codex confirms 0% remaining." if personal else "according to the folder rule."))
        self.hint("Paid API requests one paid message. Paid API only stays selected for this conversation "
                  "and never switches to Codex. You can approve later messages in this chat on the first charge. "
                  "Manage your project key, model and budget on the API card.")

    def apply(self):
        value = self.rule.currentData()
        if value == self.original:
            return
        if not confirm_api(self, [self.folder], value, shared=True):
            return False
        with self.ws.lock:
            folder = self.ws.chat_folder(self.ident)
            rule = project_rule(self.ws.settings, self.profile, folder)
            if folder != self.folder or self.profile != self.ws.settings["profile"] or rule["fallback"] != self.original:
                raise ValueError("The selected folder or rule changed. Reopen Folder rules.")
            self.ws.change(dict(op="project", folder=folder, profile=self.profile,
                                priority=rule["priority"], fallback=value))


def chat_allowance(job, rule):
    from routing import task_payment
    choice = task_payment(job)
    if "api_only" in (choice, rule["fallback"]):
        return "api_only"
    return "codex" if choice == "legacy" else "auto"


def chat_tasks(state):
    chat = state["chat"]
    return [j for j in state["jobs"] if chat["thread"] and j["thread"] == chat["thread"]
            and j["profile"] == chat["profile"] and j["folder"] == chat["folder"]]


def linked_model_task(jobs, thread, preferred=None):
    """Follow one identifiable task. Never guess from project name or queue order."""
    chosen = next((j for j in jobs if j["id"] == preferred), None)
    if chosen and chosen["state"] != "Done":
        return chosen
    running = [j for j in jobs if j["state"] == "Running"]
    if running:
        return running[0] if len(running) == 1 else None
    pending = [j for j in jobs if j["state"] != "Done"]
    candidates = pending or jobs
    if pending:
        return pending[0] if len(pending) == 1 else None
    last = (thread or {}).get("lastTurn")
    if last:
        candidates = [j for j in candidates if j.get("lastTurn") == last]
    return candidates[0] if len(candidates) == 1 else None


def model_title(model, catalogue):
    return catalogue.get(model, {}).get("name") or model or "Codex default"


def model_summary(job, catalogue):
    speed = job.get("confirmedSpeed") or job.get("speed", "")
    return " · ".join((model_title(job.get("selectedModel") or job.get("codexModel"), catalogue),
                       effort_title(job.get("effort") or "auto"), SPEED_NAMES.get(speed, "Unavailable")))


class QueueComparison(Dialog):
    """Compare only work attached to this conversation and explicitly copy message options."""
    def __init__(self, home):
        super().__init__(home, "Queue and Chat", 655, "Copy to next message")
        self.home = home
        self.page = home.chat
        self.rows = {j["id"]: j for j in chat_tasks(home.state)}
        preferred = self.page.inherited or self.page.model_tasks.get(self.page.model_key)
        active = linked_model_task(list(self.rows.values()), None, preferred)
        self.choice = Combo("Linked task", [(k, j["title"] + "   ·   " + j["state"])
                                           for k, j in self.rows.items()],
                            active["id"] if active else preferred)
        self.body.addWidget(self.choice)
        self.folder = label("", "muted")
        self.body.addWidget(self.folder)
        self.values = []
        from PySide6.QtWidgets import QGridLayout
        table = QGridLayout()
        table.setHorizontalSpacing(12)
        table.setVerticalSpacing(10)
        self.body.addLayout(table, 1)
        for i, name in enumerate(("Setting", "Queue task", "Next message")):
            table.addWidget(label(name, "subhead"), 0, i)
        for i, name in enumerate(("Codex model", "Effort", "Speed", "Allowance", "Browser check", "Checkpoint", "Desktop tools"), 1):
            table.addWidget(label(name, "muted"), i, 0)
            for column in (1, 2):
                cell = label("")
                self.values.append(cell)
                table.addWidget(cell, i, column)
        for i in (1, 2):
            table.setColumnStretch(i, 1)
        self.note = self.hint("")
        self.hint("Task priority, dependencies, unattended work, spending limits for the task, required tests "
                  "and checklists stay in Queue. The folder budget still applies. Paid messages need their own "
                  "approval. Copying leaves your draft unsent and never grants desktop access.")
        self.choice.currentIndexChanged.connect(self.compare)
        self.compare()

    def compare(self, *_):
        from routing import FALLBACKS
        original = self.rows.get(self.choice.currentData())
        self.save_btn.setEnabled(bool(original))
        if not original:
            return
        job = dict(original, **original.get("nextSettings", {}))
        page = self.page
        rule = project_rule(self.home.state["settings"], job["profile"], job["folder"])
        mode = chat_allowance(job, rule)
        selection = page.picker.value()
        checks = page.checks.value()
        def option(check):
            return "On" if check else "Off"
        label_map = {s[0]:s[1] for s in page.payment_options}
        names = [model_title(job.get("selectedModel"), page.picker.models),
                 model_title(selection["model"], page.picker.models),
                 effort_title(job.get("effort") or "auto"), effort_title(selection["effort"] or "auto"),
                 SPEED_NAMES.get(job.get("speed", ""), "Unavailable"),
                 SPEED_NAMES.get(selection.get("speed", ""), "Unavailable"),
                 label_map[mode], page.payment.currentText(), job.get("webCheck") or "Off",
                 checks["webCheck"] or "Off", option(job.get("checkpoint")), option(checks["checkpoint"]),
                 option(job["pc"]), option(page.pc.isChecked())]
        for label_widget, name in zip(self.values, names):
            clipped(label_widget, name)
        path = self.folder.fontMetrics().elidedText(job["folder"], Qt.TextElideMode.ElideMiddle, 420)
        clipped(self.folder, job["profile"] + "   ·   " + path, job["folder"])
        self.note.setText(("Pending next-turn settings. " if original.get("nextSettings") else "") +
                          "Folder rule  ·  " + FALLBACKS[rule["fallback"]] + "   ·   Paid model  ·  " +
                          self.home.state["settings"]["apiModel"])

    def apply(self):
        old = self.rows.get(self.choice.currentData())
        state = self.home.ws.view()
        current = next((j for j in chat_tasks(state) if j["id"] == self.choice.currentData()), None)
        if not old or not current or state["chat"]["busy"] or any(old.get(k) != current.get(k) for k in
                ("runs","editVersion","nextSettings","payment","selectedModel","effort","speed","rule","webCheck",
                 "checkpoint","pc","thread","profile","folder")):
            raise ValueError("The task or conversation changed. Reopen the comparison.")
        self.home.refresh()
        self.page.queue_options(current)


class ChatPage(QWidget):
    prepared = Signal(str, object)
    project_shared = Signal(str, str)

    def __init__(self, home):
        super().__init__()
        self.home, self.ws = home, home.ws
        self.speaker = Speaker(self)
        self.profile = ""
        self.last = self.index_key = self.ident = self.failed_draft = None
        self.paid_once = False
        self.drafts = {}
        self.profile_drafts = {}
        self.files, self.file_drafts, self.submitted = [], {}, None
        self.reading_files = False
        self.prepared.connect(self.got_files)
        self.project_shared.connect(self.share_result)
        self.setAcceptDrops(True)
        self.rows = []
        self.running_threads = set()
        self.starting = []
        self.thread_models = {}
        self.model_tasks = {}
        self.model_key = None
        self.track_choices = {}
        self.inherited = None
        self.project_rows = {}
        self.project_roots = {}
        self.other_projects = {}
        self.other_chats = {}
        body = layout(self, gap=14)
        self.side, left = panel(gap=10, pad=12)
        self.side.setMinimumWidth(228)
        self.side.setMaximumWidth(310)
        body.addWidget(self.side, 1)
        self.new = button("+  New chat", self.new_chat, "primary")
        self.active_count = button("", self.show_active, "link", "Show conversations in progress")
        self.active_count.hide()
        left.addLayout(row(label("Chats", "brand"), self.active_count, 1, self.new, gap=5))
        self.search = line("Search local chats")
        self.search.setToolTip("Search by chat title, project or working folder")
        self.search.textChanged.connect(self.populate)
        left.addWidget(self.search)
        self.filter = Combo("Chat list", [("all", "Inbox"), ("pinned", "Pinned"), ("archived", "Archived")])
        self.filter.currentIndexChanged.connect(self.populate)
        self.organize = button("Manage", self.show_menu, "compact", "Rename, pin, archive, export or organize")
        left.addLayout(row((self.filter, 1), self.organize))
        self.chats = QListWidget()
        self.chats.setObjectName("chatList")
        self.chats.setAccessibleName("Chats in connected profiles")
        self.chats.setItemDelegate(ChatRows(self.chats))
        self.chats.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.chats.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.chats.currentItemChanged.connect(self.pick_thread)
        self.chats.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.chats.customContextMenuRequested.connect(self.chat_menu)
        left.addWidget(self.chats, 1)
        self.count = label("", "small")
        self.delete_btn = button("Delete chat…", self.delete_chat, "remove",
                                 "Permanently delete the selected chat")
        left.addLayout(row((self.count, 1), self.delete_btn, gap=5))
        right = col(gap=7)
        body.addLayout(right, 3)
        self.title = label("", "brand")
        self.current_activity = label("●  In progress", "activeChat")
        self.current_activity.hide()
        self.project_tag = button("Project: General chat", self.open_project, "link")
        self.older = button("Older messages", self.more, "link")
        self.copy_reply = button("Copy reply", self.copy_latest, "link", "Copy the latest completed Codex message")
        self.reload = button("Reload chat", self.reload_chat, "link")
        self.rules = button("Folder rules", lambda: self.home.dialog(ChatRules), "link",
                            "View chat billing options and change paid access for this folder")
        self.focus = button("Focus", self.toggle_focus, "link", "Expand the conversation or restore project controls")
        self.focus.setCheckable(True)
        right.addLayout(row(self.current_activity, (self.title, 1), self.project_tag, self.older, self.copy_reply, self.reload, self.focus))
        self.project = Combo("Project")
        self.project.currentIndexChanged.connect(self.choose_project)
        self.project_label = label("Project", "subhead")
        from check_controls import CheckOptions, chat_menu
        self.checks = CheckOptions(lambda: self.ws.chat.folder)
        self.checks.setParent(self)
        self.checks.hide()
        self.web = button("Website", lambda: chat_menu(self), "compact",
                          "Open Browser preview or include checks and a checkpoint on your next message")
        def update_web_label(*_):
            self.web.setText("Website •" if self.checks.verify.isChecked() or self.checks.backup.isChecked() else "Website")
        self.checks.verify.toggled.connect(update_web_label)
        self.checks.backup.toggled.connect(update_web_label)
        right.addLayout(row(self.project_label, (self.project, 1), self.web, self.rules))
        self.folder = Combo("Chat working folder")
        self.folder.currentIndexChanged.connect(self.choose_folder)
        self.browse = button("Browse…", self.pick_folder, "compact")
        self.payment_options = [
            ("codex", "Codex", "Included allowance, including your reserve"),
            ("auto", "Auto", "Follow the folder rule, or offer API at 0% in general chat"),
            ("api", "Paid API", "Use the API once, with your approval"),
            ("api_only", "Paid API only", "Stay on the API. Optionally approve later messages in this chat.")]
        self.payment = Combo("Chat allowance", self.payment_options)
        self.payment.setFixedWidth(151)
        self.folder_label = label("Folder", "subhead")
        right.addLayout(row(self.folder_label, (self.folder, 1), self.browse,
                            label("Allowance", "subhead"), self.payment))
        self.log = Transcript()
        self.log.setObjectName("transcript")
        self.log.setOpenLinks(False)
        self.log.setOpenExternalLinks(False)
        self.log.setAcceptDrops(False)
        self.log.anchorClicked.connect(self.visit)
        self.log.setAccessibleName("Conversation with Codex")
        self.log.setMinimumHeight(75)
        self.log.document().setDocumentMargin(14)
        right.addWidget(self.log, 1)
        self.status = label("", "muted")
        self.restore = button("Restore draft", self.restore_draft, "link")
        self.revoke = button("Ask each time", self.forget_payment, "link",
                             "Require a separate confirmation for future paid messages in this chat")
        self.queue_link = button("Queue settings", lambda: self.home.dialog(QueueComparison), "link",
                                 "Compare with a linked task and copy its options to this message")
        self.queue_link.hide()
        right.addLayout(row((self.status, 1), self.queue_link, self.revoke, self.restore))
        self.mode = Combo("Chat mode", MODES, "assistant")
        self.mode.setMinimumWidth(153)
        self.mode.setMaximumWidth(202)
        self.attach = button("+ Attach", self.review_files, "compact", "Attach files, documents or screenshots")
        self.memory = button("Memory", lambda: home.dialog(Notebook), "compact")
        self.images = button("Images", self.image_dialog, "compact", "Create or edit an image with the paid API")
        self.voice = button("Voice", self.voice_dialog, "compact", "Record, transcribe and listen to replies")
        self.silence = button("Stop audio", lambda: self.speaker.stop(False), "link")
        right.addLayout(row((self.mode, 1), self.attach, self.memory, self.images, self.voice, self.silence, 1, gap=6))
        self.prompt = Prompt()
        self.prompt.dropped.connect(self.drop_files)
        self.prompt.setAccessibleName("Direct message to Codex")
        self.prompt.setMaximumHeight(112)
        self.prompt.setMinimumHeight(66)
        self.prompt.installEventFilter(self)
        self.chats.installEventFilter(self)
        self.prompt.textChanged.connect(self.enable_send)
        right.addWidget(self.prompt)
        self.model_note = label("", "muted")
        self.model_note.hide()
        right.addWidget(self.model_note)
        self.pc = QCheckBox("Desktop tools")
        self.pc.toggled.connect(self.desktop_toggle)
        self.mode.currentIndexChanged.connect(self.choose_mode)
        self.pc.setToolTip("For this message only. Use Desktop → Configure to select apps.\n"
                           "Approve each click, text entry and screenshot. File edits usually work with this off.")
        self.stop = button("Stop reply", self.stop_reply, "danger")
        self.send = button("Send", self.submit, "primary")
        self.picker = ModelPicker()
        self.picker.setMaximumWidth(640)
        for picker in (self.picker.model, self.picker.effort, self.picker.speed):
            picker.currentIndexChanged.connect(self.remember_model)
        self.api_model = label("", "subhead")
        self.manage = button("Manage API", lambda: self.home.dialog(Billing), "link")
        right.addLayout(row((self.picker, 6), (self.api_model, 4), self.manage, self.pc, self.stop, self.send))
        self.payment.currentIndexChanged.connect(self.choose_payment)
        self.reply_timer = QTimer(self)
        self.reply_timer.setInterval(125)
        self.reply_timer.timeout.connect(self.follow_reply)

    def showEvent(self, event):
        super().showEvent(event)
        self.reply_timer.start()

    def hideEvent(self, event):
        self.reply_timer.stop()
        with self.ws.lock:
            self.ws.chat.stop_following()
        super().hideEvent(event)

    def follow_reply(self):
        if not self.isVisible() or self.window().isMinimized() or self.ws.closing:
            return
        # Leave the expensive dashboard and editor refresh at its normal rate.
        # The timer only paints a changed transcript for this conversation.
        with self.ws.lock:
            if self.ident != self.ws.chat.ident or self.ws.account_changed:
                return
            self.ws.chat.pulse()
            chat = self.ws.chat.view()
        self.transcript(chat)

    def visit(self, url):
        value = url.toString()
        if web_url(value) and url.isValid() and message(self, "Open this source in your browser?", value, "Open link"):
            if not QDesktopServices.openUrl(url):
                self.home.note("Could not open the link in your browser.")

    def image_dialog(self):
        self.home.dialog(Images)

    def voice_dialog(self):
        self.home.dialog(Voice)

    def toggle_focus(self):
        focused = self.focus.isChecked()
        self.focus.setText("Show details" if focused else "Focus")
        for widget in (self.home.metrics, self.project_label, self.project, self.folder_label,
                       self.folder, self.browse, self.rules,self.web):
            widget.setVisible(not focused)
        self.prompt.setFocus()

    def default_mode(self):
        chat = self.ws.chat
        return "development" if chat.folder and chat.folder != self.ws.scratch() else "assistant"

    def choose_mode(self, *_):
        if self.mode.currentData() == "desktop" and not any(self.ws.access.values()):
            self.home.dialog(Access)
            if not any(self.ws.access.values()):
                self.mode.select(self.default_mode())
                return
        self.pc.setChecked(self.mode.currentData() == "desktop")

    def desktop_toggle(self, checked):
        if checked:
            self.mode.select("desktop")
        elif self.mode.currentData() == "desktop":
            self.mode.select(self.default_mode())

    def dragEnterEvent(self, event):
        if Prompt.files(event.mimeData()) and self.attach.isEnabled():
            event.acceptProposedAction()

    def dropEvent(self, event):
        if Prompt.files(event.mimeData()) and self.attach.isEnabled():
            self.drop_files(event.mimeData())
            event.acceptProposedAction()

    def drop_files(self, mime):
        if not self.attach.isEnabled():
            self.home.note("Wait for the current message or attachment to finish.")
        elif mime.hasUrls() and any(u.isLocalFile() for u in mime.urls()):
            self.add_paths([u.toLocalFile() for u in mime.urls() if u.isLocalFile()])
        elif mime.hasImage():
            try:
                image = mime.imageData()
                if hasattr(image, "toImage"):
                    image = image.toImage()
                self.add_files([Attachment("Pasted image.png", image=encode_image(image))])
            except (AttributeError, ValueError) as exc:
                self.home.note(str(exc))

    def review_files(self):
        if self.files:
            self.home.dialog(FileReview)
        else:
            self.pick_files()

    def pick_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Attach documents or images", str(HOME), FILE_TYPES)
        if paths:
            self.add_paths(paths)

    def add_paths(self, paths):
        if not paths or self.reading_files or self.ws.chat.busy:
            return
        if len(paths) + len(self.files) > 8:
            self.home.note("Attach up to eight files per message.")
            return
        ident = self.ident
        self.reading_files = True
        self.files_changed()
        def run():
            try:
                result = [read_file(p) for p in paths]
            except ValueError as exc:
                result = str(exc)
            except Exception:
                result = "Could not read a selected file. Check its location and try again."
            try:
                self.prepared.emit(ident, result)
            except RuntimeError:
                pass
        daemon(run)

    def got_files(self, ident, result):
        self.reading_files = False
        self.files_changed()
        if ident != self.ws.chat.ident or self.ws.closing or self.ws.account_changed:
            return
        if isinstance(result, str):
            self.home.note(result)
        else:
            try:
                self.add_files(result)
                self.home.note("Attached " + ", ".join(a.name for a in result) + " · Select Files to review or remove")
                self.prompt.setFocus()
            except ValueError as exc:
                self.home.note(str(exc))

    def add_files(self, files):
        self.files = list(validate(self.files + list(files)))
        self.files_changed()

    def files_changed(self):
        self.attach.setText("Reading…" if self.reading_files else f"Files ({len(self.files)})" if self.files else "+ Attach")
        self.attach.setToolTip("\n".join(a.name + "  ·  " + a.detail for a in self.files) or
                               "Attach documents and images, drop files or paste a screenshot")
        self.attach.setEnabled(not self.ws.chat.busy and not self.reading_files)
        self.enable_send()

    def continue_copy(self, snapshot):
        if self.ws.chat.busy:
            return
        self.reveal_project()
        self.select(project="", origin=snapshot)

    def eventFilter(self, target, event):
        if (target is self.chats and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Delete and not event.modifiers()):
            if not event.isAutoRepeat() and self.delete_btn.isEnabled():
                self.delete_chat()
            return True
        if target is self.prompt and event.type() == QEvent.Type.KeyPress and event.key() in (
                Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            if not event.isAutoRepeat() and self.send.isEnabled():
                self.submit()
            return True
        return super().eventFilter(target, event)

    def activate(self, folder=None, thread=None, project=None):
        if thread or folder is not None or project is not None:
            if not thread:
                self.reveal_project()
            self.select(folder or "", thread or "", project=project)
        self.prompt.setFocus()

    def select(self, folder="", thread="", keep_text=False, project=None, origin=None):
        old = self.home.state["chat"]
        prev = self.prompt.toPlainText()
        key = self.last_draft
        if project is None:
            if thread:
                project = next((t.get("project") for t in self.rows if t["id"] == thread), "")
            else:
                project = assignment(folder_project(folder, self.project_roots))
        # A dashboard link never becomes a project ID in the chat's native profile.
        if project and project.startswith("other/"):
            project = ""
        if keep_text and not thread and not old["thread"]:
            origin = self.ws.chat.origin
        destination = thread or draft_key(folder, project, origin)
        if (keep_text and (prev or self.files) and key != destination
                and (destination in self.drafts or destination in self.file_drafts)):
            self.index_key = None
            self.home.refresh()
            self.home.note("That project already has a draft. Open it from Projects to review it first.")
            return
        try:
            if origin is not None:
                self.ws.chat.continue_copy(origin, folder, project)
            else:
                self.ws.chat.select(folder, thread, project=project)
        except ValueError as exc:
            self.home.note(str(exc))
            self.populate()
            return
        if not keep_text:
            if prev:
                self.drafts[key] = prev
            if self.files:
                self.file_drafts[key] = self.files
        self.pc.setChecked(False)
        if not keep_text or not (prev or self.files):
            self.files = self.file_drafts.pop(destination, [])
            self.prompt.setPlainText(self.drafts.pop(destination, ""))
        self.prompt.moveCursor(QTextCursor.MoveOperation.End)
        self.index_key = self.last = None
        self.home.refresh()
        self.prompt.setFocus()

    def reveal_project(self):
        if self.focus.isChecked():
            self.focus.click()
        self.search.clear()
        self.filter.select("all")

    def new_chat(self):
        chat = self.home.state["chat"]
        if chat["busy"]:
            return
        self.reveal_project()
        project = self.project.currentData()
        if project in self.other_projects:
            self.select("", project="")
            return
        target = self.project_rows.get(project)
        folder = self.project_folder(target) if target else chat["folder"]
        if not target and chat["thread"] and folder_project(folder, self.project_roots):
            folder = ""
        self.select(folder, project=project)

    def project_folder(self, target):
        roots = target["roots"] if target else []
        current = self.folder.currentData() or ""
        if current in roots:
            return current
        return next((p for p in roots if Path(p).is_dir()), roots[0] if roots else "")

    def delete_chat(self):
        selected = self.chats.currentItem()
        if selected and selected.data(USER) == self.home.state["chat"]["thread"]:
            self.home.delete_chat(next((t for t in self.rows if t["id"] == selected.data(USER)), None))

    def pick_thread(self, item, previous):
        if not item:
            return
        key = item.data(USER)
        if not key:
            return
        if key in self.other_chats:
            self.open_other_chat(key)
        elif key != self.home.state["chat"]["thread"]:
            self.select(thread=key)

    def open_other_chat(self, key):
        thread = self.other_chats[key]
        if self.home.use_profile(thread["profile"], "Open this conversation"):
            self.select(thread=thread["id"])
        else:
            self.populate()

    def more(self):
        try:
            self.ws.chat.select(older=True)
            self.home.refresh()
        except ValueError as exc:
            self.home.note(str(exc))

    def reload_chat(self):
        thread = self.home.state["chat"]["thread"]
        if thread:
            self.select(thread=thread)

    def copy_latest(self):
        for role, text in reversed(self.home.state["chat"]["messages"]):
            if role == "Codex":
                QApplication.clipboard().setText(text)
                self.home.note("Copied the latest reply")
                break

    def displayed_project(self, key):
        return self.project_rows.get(key) or self.other_projects.get(key)

    def open_project(self):
        target = self.displayed_project(self.project.currentData())
        if target:
            self.home.open_project(target["key"])

    def choose_folder(self, *_):
        if self.folder.isEnabled():
            self.select(self.folder.currentData() or "", keep_text=True)

    def choose_project(self, *_):
        project_id = self.project.currentData() or ""
        chat = self.home.state["chat"]
        if chat["thread"]:
            if project_id in self.other_projects:
                return
            if project_id in self.track_choices:
                folder, source, name = self.track_choices[project_id]
                self.index_key = None
                if message(self, "Assign to " + name + "?",
                        "Track this folder in " + self.profile + " and organise the saved chat here. "
                        "Its original working folder and billing rule stay unchanged. Only the local "
                        "folder link is added. Other profiles, messages and permissions stay separate.\n\n"
                        + folder, "Track and assign"):
                    self.home.change("track_chat_folder", thread=chat["thread"], chatId=chat["id"],
                                     folder=folder, source=source)
                self.home.refresh()
                return
            # Relabel in place so history, the draft and the chat's real folder stay intact.
            self.assign_thread_project(chat["thread"], project_id)
            return
        if project_id in self.other_projects:
            target = self.other_projects[project_id]
            text, files = self.prompt.toPlainText(), self.files
            key = self.last_draft
            origin = self.ws.chat.origin
            folder = self.project_folder(target)
            destination = draft_key(folder, assignment(target), origin)
            saved = self.profile_drafts.get(target["profile"], ({}, {}))
            if (text or files) and (destination in saved[0] or destination in saved[1]):
                self.index_key = None
                self.home.refresh()
                self.home.note("That project already has a draft. Open it from Projects to review it first.")
                return
            if not self.home.use_profile(target["profile"], "Start a chat in " + target["name"],
                                         carry=bool(text or files or origin)):
                self.index_key = None
                self.home.refresh()
                return
            previous = self.profile_drafts.get(chat["profile"], ({}, {}))
            project_id = assignment(target)
            self.select(folder, project=project_id, origin=origin)
            if text or files:
                previous[0].pop(key, None)
                previous[1].pop(key, None)
                if text:
                    self.prompt.setPlainText(text)
                    self.prompt.moveCursor(QTextCursor.MoveOperation.End)
                self.files = files
                self.files_changed()
            return
        folder = self.project_folder(self.project_rows.get(project_id))
        self.select(folder, keep_text=True, project=project_id)

    def remember_model(self, *_):
        # Combo.fill blocks signals. Only an intentional edit should stop following Queue.
        if self.model_key is not None:
            self.thread_models[self.model_key] = self.picker.value()
            self.inherited = None

    def refresh_model(self, state, current, new_chat):
        chat = state["chat"]
        key = (chat["profile"], self.last_draft, chat["folder"] if chat["thread"] else "")
        changed = self.model_key != key
        if (changed and not new_chat and chat["thread"] and self.model_key
                and isinstance(self.model_key[1], tuple)
                and self.model_key[0] == key[0] and self.model_key in self.thread_models):
            # First send promotes the draft to a new thread without changing the chat ID.
            self.thread_models.setdefault(key, self.thread_models.pop(self.model_key))
        self.model_key = key
        linked = chat_tasks(state)
        job = linked_model_task(linked, current, self.model_tasks.get(key))
        effective = dict(job, **job.get("nextSettings", {})) if job else {}
        rule = project_rule(state["settings"], chat["profile"], chat["folder"]) if job else None
        follows = bool(job and chat_allowance(effective, rule) != "api_only")
        custom = self.thread_models.get(key)
        choice = custom or (task_selection(effective) if follows else dict(model="", effort=""))
        initial = choice if changed or choice != self.picker.value() else None
        self.picker.refresh(state, current, initial)
        self.inherited = job["id"] if follows and not custom else None
        self.queue_link.setVisible(bool(linked) and not chat["busy"])
        self.queue_link.setText("Queue settings •" if self.inherited else "Queue settings")
        note = ""
        running = next((j for j in linked if j["state"] == "Running"), None)
        if len(linked) > 1 and not job:
            note = "Several tasks use this chat. Choose a task in Queue settings."
        elif linked and not job:
            note = "The chat has moved on. Use Queue settings to copy the earlier task’s choices."
        elif running and running.get("source") == "api":
            note = "Running on paid API · " + state["settings"]["apiModel"] + "  /  Your next message is separate."
        elif running and (task_selection(running) != choice or running.get("confirmedSpeed")):
            scope = "Draft settings below" if custom or running is not job else "Next turn below"
            if task_selection(running) == choice:
                scope = "Editing this draft keeps task settings unchanged."
            note = "Running · " + model_summary(running, self.picker.models) + "    /    " + scope
        elif follows and custom and choice != task_selection(effective):
            note = "Queue · " + model_summary(effective, self.picker.models) + "  /  This draft has its own settings."
        elif self.inherited:
            note = "Following Queue · Editing this draft keeps task settings unchanged."
        clipped(self.model_note, note)
        self.model_note.setVisible(bool(note) and not chat["busy"] and self.payment.currentData() not in DIRECT_PAID)

    def queue_options(self, job, *, opening=False):
        """Copy selections only. Never copy automatic work or payment approval."""
        chat = self.home.state["chat"]
        if not (chat["thread"] and chat["thread"] == job["thread"] and chat["profile"] == job["profile"]
                and chat["folder"] == job["folder"] and not chat["busy"]):
            self.home.note("The conversation or folder changed. Select the task again.")
            return
        if opening and (self.model_key in self.thread_models or self.prompt.toPlainText() or self.files):
            self.home.note("Kept your draft. Use Queue settings to copy the task options.")
            return
        job = dict(job, **job.get("nextSettings", {}))
        rule = project_rule(self.home.state["settings"], job["profile"], job["folder"])
        with self.ws.lock:
            self.ws.chat.forget_payment()
        self.payment.select(chat_allowance(job,rule))
        selected = task_selection(job)
        item = next((t for t in self.rows if t["id"] == job["thread"]), None)
        self.picker.refresh(self.home.state, item, selected)
        self.thread_models.pop(self.model_key, None)
        self.model_tasks[self.model_key] = job["id"]
        linked = linked_model_task(chat_tasks(self.home.state), item, job["id"])
        if not linked or linked["id"] != job["id"]:
            # Explicitly copying an older, completed task is a draft choice.
            self.thread_models[self.model_key] = selected
        self.checks.reset(job)
        self.inherited = job["id"] if self.model_key not in self.thread_models else None
        desktop = job["pc"] and any(self.home.state["access"].values())
        self.mode.select("desktop" if desktop else "development")
        self.home.note("Queue settings copied for the next message" +
                       ("  ·  Desktop access needs permission" if job["pc"] and not desktop else ""))
        self.show_payment()

    def assign_thread_project(self, thread, project_id):
        try:
            self.ws.change(dict(op="thread_project", thread=thread, profile=self.profile, project=project_id))
        except (ValueError, OSError) as exc:
            self.index_key = None
            self.home.refresh()
            self.home.note(str(exc))
            return False
        self.home.refresh()
        if not self.share_change(thread, "projectId"):
            self.home.note("Chat assignment saved in Custom Codex. Folder and allowance unchanged.")
        return True

    def share_change(self, thread, field):
        from local_sync import share_edit
        return share_edit(self.ws, self.profile, thread, field, self.project_shared.emit)

    def share_result(self, profile, status):
        if not self.ws.closing and not self.ws.account_changed and profile == self.profile:
            self.home.refresh()
            self.home.note(status)

    def show_menu(self):
        thread = self.ws.chat.thread
        self.chat_options(thread, self.organize.mapToGlobal(self.organize.rect().bottomLeft()))

    def chat_menu(self, pos):
        item = self.chats.itemAt(pos)
        if item:
            if item.data(USER) in self.other_chats:
                self.open_other_chat(item.data(USER))
                return
            self.chat_options(item.data(USER), self.chats.viewport().mapToGlobal(pos))

    def update_metadata(self, thread, **values):
        try:
            organize(self.ws, self.profile, thread, **values)
            self.home.refresh()
        except (OSError, ValueError) as exc:
            self.home.note(str(exc))

    def queue_chat(self, item):
        existing = next((j for j in self.home.state["jobs"] if j["profile"] == self.profile and
                         j["thread"] == item["id"] and j["state"] not in ("Done", "Failed")), None)
        if existing:
            self.home.go(1)
            self.home.queue.select_job(existing["id"])
        else:
            self.home.compose(self.project_rows.get(item.get("project")), item)

    def chat_options(self, thread, pos):
        current = next((t for t in self.rows if t["id"] == thread), None)
        if not current:
            return
        item = meta(self.ws.settings, self.profile, thread)
        menu = QMenu(self)
        menu.addAction("Open chat", lambda: self.select(thread=thread))
        queued = any(j["profile"] == self.profile and j["thread"] == thread and
                     j["state"] not in ("Done", "Failed") for j in self.home.state["jobs"])
        task = menu.addAction("Open in queue" if queued else "Queue a task…", lambda: self.queue_chat(current))
        task.setEnabled(queued or bool(current.get("cwd") and not current.get("archived") and
                                     not (self.ws.chat.busy and self.ws.chat.thread == thread)))
        menu.addAction("Rename or organize…", lambda: self.home.dialog(ChatLabel, current))
        menu.addAction("Unpin" if item.get("pinned") else "Pin",
                       lambda: self.update_metadata(thread, pinned=not item.get("pinned")))
        menu.addAction("Restore to inbox" if item.get("archived") else "Archive in Custom Codex",
                       lambda: self.update_metadata(thread, archived=not item.get("archived")))
        export = menu.addAction("Export conversation…", lambda: export_chat(self.home))
        export.setEnabled(thread == self.ws.chat.thread and not self.ws.chat.busy and not self.ws.chat.loading)
        menu.addSeparator()
        project_menu = menu.addMenu("Assign project")
        if not current.get("project"):
            project_menu.addAction("General chat").setEnabled(False)
        for pid, project in sorted(self.project_rows.items(), key=lambda item: item[1]["name"].casefold()):
            action = project_menu.addAction(project["name"].replace("&", "&&"))
            action.triggered.connect(lambda checked=False, p=pid: self.assign_thread_project(thread, p))
        if current.get("project"):
            menu.addSeparator()
            menu.addAction("Unlink from project", lambda: self.assign_thread_project(thread, ""))
        menu.exec(pos)
        menu.deleteLater()

    def pick_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Choose a working folder", self.folder.currentData() or str(HOME))
        if path:
            self.select(str(Path(path).resolve()), keep_text=True)

    def show_active(self):
        self.search.clear()
        self.filter.select("all" if self.filter.currentData() == "running" else "running")
        self.chats.scrollToTop()

    def populate(self, *_):
        needle = self.search.text().strip().casefold()
        chat = self.home.state["chat"]
        pos = self.chats.verticalScrollBar().value()
        self.chats.blockSignals(True)
        self.chats.clear()
        scratch = self.ws.scratch()
        prefs = library(self.ws.settings, self.profile).get("chats", {})
        group = self.filter.currentData()
        all_chats = [*self.rows, *self.other_chats.values(), *self.starting]
        def live(t):
            return t.get("starting") or (t.get("profile", self.profile), t["id"]) in self.running_threads

        def sort_key(t):
            info = meta(self.ws.settings, t.get("profile", self.profile), t["id"])
            return not live(t), not info.get("pinned"), -t.get("updated", 0)

        running = sum(bool(live(t)) for t in all_chats)
        self.active_count.setText("All chats" if group == "running" else "● " + str(running))
        self.active_count.setVisible(bool(running) or group == "running")
        self.active_count.setAccessibleName("Show inbox" if group == "running" else
                                           f"Show {running} chats in progress")
        self.active_count.setToolTip("Return to inbox" if group == "running" else
                                     f"Show all {running} conversations in progress")
        for t in sorted(all_chats, key=sort_key):
            other = t.get("otherKey")
            info = meta(self.ws.settings, t["profile"], t["id"]) if other else prefs.get(t["id"], {})
            collection = info.get("collection", "")
            active = bool(live(t))
            if group == "running":
                if not active:
                    continue
            elif (bool(info.get("archived")) != (group == "archived") or
                    (group == "pinned" and not info.get("pinned")) or
                    (group and group.startswith("group/") and collection != group[6:])):
                continue
            path = t.get("cwd") or ""
            project = self.displayed_project(t.get("project"))
            project_name = project["name"] if project else "General chat"
            title = info.get("title", t["title"])
            if needle and needle not in " ".join([title, t["title"], project_name, collection, path,
                                                   t.get("profile", self.profile)]).casefold():
                continue
            desc = ("Personal scratch folder" if path == scratch else Path(path).name or "Local folder")
            if desc != project_name:
                desc = project_name + "   ·   " + desc
            desc = (collection + "  ·  " if collection else "") + desc
            if other:
                desc = t["profile"] + "  ·  " + desc
            if active:
                desc = "●  In progress   ·   " + (t.get("starting") or desc)
            entry = QListWidgetItem(("★  " if info.get("pinned") else "") + title + "\n" + desc)
            if active:
                font = entry.font()
                font.setBold(True)
                entry.setFont(font)
            entry.setData(IN_PROGRESS, active)
            entry.setData(Qt.ItemDataRole.AccessibleTextRole, title + " · " + desc)
            if t.get("starting"):
                entry.setFlags(Qt.ItemFlag.NoItemFlags)
            else:
                entry.setData(USER, other or t["id"])
            entry.setSizeHint(QSize(1, 55))
            entry.setToolTip("\n".join(x for x in [title, "In progress" if active else "", collection,
                             t.get("starting") or project_name, path, now_text(t.get("updated"))] if x))
            self.chats.addItem(entry)
            if not t.get("starting") and not other and t["id"] == chat["thread"]:
                self.chats.setCurrentItem(entry)
        self.chats.verticalScrollBar().setValue(0 if group == "running" else pos)
        self.chats.blockSignals(False)
        count = self.chats.count()
        clipped(self.count, str(count) + (" chat" if count == 1 else " chats"), self.profile)
        self.delete_btn.setEnabled(bool(self.chats.currentItem()) and not chat["busy"])

    def enable_send(self):
        chat = self.home.state["chat"]
        enabled = (not (chat["busy"] or chat["loading"] or chat["failed"] or chat["blocked"])
                   and bool(self.prompt.toPlainText().strip()) and not self.ws.active and not self.reading_files
                   and not self.ws.media)
        self.send.setEnabled(enabled)

    def forget_payment(self):
        with self.ws.lock:
            self.ws.chat.forget_payment()
        self.home.refresh()
        self.home.note("Paid messages will ask for approval again")

    def choose_payment(self, *_):
        if self.payment.currentData() != "api_only" and self.ws.chat.paid_approval:
            self.forget_payment()
        self.show_payment()

    def show_payment(self, *_):
        state = self.home.state
        chat = state["chat"]
        settings = state["settings"]
        mode = self.payment.currentData()
        scratch = self.ws.scratch()
        folder = chat["folder"] or scratch
        rule = chat_rule(settings, settings["profile"], folder, scratch)
        personal = folder == scratch and folder not in settings["projects"].get(settings["profile"], {})
        self.rules.setText("Chat options" if personal else "Folder rules")
        self.rules.setToolTip("How general chat uses your allowances" if personal else
                              "View chat billing options and change paid access for this folder")
        paid = mode in DIRECT_PAID or (mode == "auto" and rule == "api_only")
        show_api = paid or (chat["busy"] and chat["source"] == "api")
        self.picker.setVisible(not show_api)
        self.api_model.setVisible(show_api)
        self.manage.setVisible(show_api and not chat["busy"])
        clipped(self.api_model, "API model   ·   " + settings["apiModel"])
        approved = mode == "api_only" and chat["paidApproved"]
        self.revoke.setVisible(approved)
        self.send.setText("Send · Paid API" if approved else "Review API…" if paid else "Send")
        if mode == "codex":
            info = "Included Codex usage   ·   Can use your reserve   ·   Queue unchanged"
        elif rule == "never":
            info = "Codex only for this folder. Choose Folder rules to allow paid API use."
        elif not state["projectKey"]:
            info = "Add a project key under API → Manage to use the paid API."
        elif approved:
            info = "Paid API only   ·   Approved for this chat   ·   Each send can cost money"
        elif rule == "api_only":
            info = "Paid API only   ·   Set by Folder rules   ·   Review before sending"
        elif mode == "api":
            info = "One paid message, even if Codex is available. Confirm before sending."
        elif paid:
            info = "Paid API only   ·   Review before sending   ·   No Codex usage"
        else:
            threshold = "0%" if rule == "empty" else str(settings["reserve"]) + "%"
            info = ("Auto   ·   Codex above reserve   ·   Confirm paid " + settings["apiModel"] +
                    " at " + threshold)
        note = chat["blocked"] or chat["note"] or ("A queue task is running. Send when it finishes."
                if self.ws.active else info)
        if chat["unsent"] and chat["note"] and not chat["blocked"] and not chat["busy"]:
            note += "   ·   " + info
        if chat["busy"] and chat["source"] == "api":
            note = "Paid API   ·   " + note
        clipped(self.status, note)

    def submit(self):
        text = self.prompt.toPlainText().strip()
        if not text:
            return
        try:
            self.ws.send_message(self.ident, text, self.pc.isChecked(), payment=self.payment.currentData(),
                                 mode=self.mode.currentData(), attachments=self.files, **self.checks.value(),
                                 **self.picker.value())
        except (ValueError, OSError) as exc:
            self.home.note(str(exc))
            return
        self.checks.reset()
        self.paid_once = self.payment.currentData() == "api"
        self.submitted = self.ident, self.files
        self.files = []
        self.files_changed()
        self.prompt.clear()
        self.pc.setChecked(False)
        self.drafts.pop(self.last_draft, None)
        self.failed_draft = None
        self.home.refresh()
        self.prompt.setFocus()

    def restore_draft(self):
        unsent = self.home.state["chat"]["unsent"]
        if unsent and (not self.prompt.toPlainText().strip() or message(self, "Replace this draft?",
                "Restore the unsent message.", "Restore")):
            self.prompt.setPlainText(unsent)
            self.prompt.moveCursor(QTextCursor.MoveOperation.End)
            self.prompt.setFocus()

    def stop_reply(self):
        self.ws.stop_message()
        self.home.refresh()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.prompt.setMaximumHeight(76 if event.size().height() < 475 else 100)

    def transcript(self, chat):
        from appearance import light, markup
        snapshot = (chat["id"], chat["messages"], chat["live"], chat["busy"], chat["loading"], light(), chat.get("olderPage"))
        if snapshot == self.last:
            return
        scroll = self.log.verticalScrollBar()
        distance = scroll.maximum() - scroll.value()
        follow = not self.last or self.last[0] != chat["id"] or distance < 16
        old = self.log.textCursor()
        selected = old.anchor(), old.position()
        keep_selection = old.hasSelection() and self.last and self.last[0] == chat["id"]
        before = scroll.value()
        prepending = self.last and self.last[0] == chat["id"] and self.last[6] and not chat["loading"]
        # Keep the existing document when only the live tail changed. Rebuilding
        # all loaded pages on every text chunk makes long chats lag and jump.
        streaming = bool(self.last and chat["live"] and self.last[2] and self.last[:2] == snapshot[:2]
                         and self.last[5] == snapshot[5] and self.live_anchor is not None)
        self.last = snapshot
        parts = [] if streaming else [render(role, text) for role, text in chat["messages"]]
        if not parts and not chat["live"]:
            if chat["loading"] or chat["busy"]:
                parts.append('<p style="color:#a4b8cb">Connecting to Codex…</p>')
            elif not chat["thread"]:
                parts.append('<p style="font-size:20px;font-weight:600;color:#f7faff">What would you like to work on?</p>'
                             '<p style="color:#acbfd2">Choose a project above or leave it on General chat. '
                             'Your first message saves this conversation.</p>'
                             '<p style="color:#80e7ca">Paid API covers one message. With Paid API only, '
                             'you can also approve later messages in this chat.</p>')
            else:
                parts.append('<p>No messages to display. Try reloading this conversation.</p>')
        if not streaming:
            self.log.setHtml(markup("".join(parts)))
            self.live_anchor = self.log.document().characterCount() - 1 if chat["live"] else None
        if chat["live"]:
            cursor = QTextCursor(self.log.document())
            cursor.beginEditBlock()
            cursor.setPosition(self.live_anchor)
            cursor.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
            cursor.removeSelectedText()
            if self.live_anchor:
                separator = QTextBlockFormat()
                separator.setTopMargin(18)
                separator.setBottomMargin(5)
                cursor.insertBlock(separator, QTextCharFormat())
            cursor.insertHtml(markup(render("Codex", chat["live"])))
            cursor.endEditBlock()
        if keep_selection and not prepending:
            cur = self.log.textCursor()
            end = self.log.document().characterCount() - 1
            cur.setPosition(min(selected[0], end))
            cur.setPosition(min(selected[1], end), QTextCursor.MoveMode.KeepAnchor)
            self.log.setTextCursor(cur)
        scroll.setValue(scroll.maximum() if follow else scroll.maximum() - distance if prepending else before)

    def refresh(self, state, projects):
        chat = state["chat"]
        profile = state["settings"]["profile"]
        if self.profile != profile:
            if self.profile and self.profile in state["catalog"]:
                previous = self.last_draft
                if self.prompt.toPlainText():
                    self.drafts[previous] = self.prompt.toPlainText()
                if self.files:
                    self.file_drafts[previous] = self.files
                self.profile_drafts[self.profile] = self.drafts, self.file_drafts
            self.profile = profile
            self.drafts, self.file_drafts = self.profile_drafts.pop(profile, ({}, {}))
            current = chat["thread"] or draft_key(chat["folder"], chat["project"], self.ws.chat.origin)
            self.files, self.submitted = self.file_drafts.pop(current, []), None
            self.prompt.setPlainText(self.drafts.pop(current, ""))
            self.pc.setChecked(False)
            self.search.clear()
            self.last = self.failed_draft = None
        self.last_draft = chat["thread"] or draft_key(chat["folder"], chat["project"], self.ws.chat.origin)
        rule = project_rule(state["settings"], profile, chat["folder"] or self.ws.scratch())
        only = rule["fallback"] == "api_only"
        new_chat = self.ident != chat["id"]
        if new_chat:
            self.inherited = None
            self.checks.reset()
            self.speaker.stop()
            self.mode.fill(MODES, self.default_mode())
            self.pc.setChecked(False)
            self.submitted = None
            self.files_changed()
        changed_rule = only != (self.payment.count() == 1)
        if new_chat or (self.paid_once and not chat["busy"]) or (changed_rule and not chat["busy"]):
            self.paid_once = False
            self.payment.fill(self.payment_options[-1:] if only else self.payment_options,
                              "api_only" if only else "codex")
        self.ident = chat["id"]
        scratch = self.ws.scratch()
        # A new turn can start before it first appears in the saved thread index.
        # Key live status by both profile and thread. A queued task, paused goal
        # or another profile with the same thread ID is not an executing turn.
        live_jobs = [j for j in state["jobs"] if j["state"] == "Running" and j["profile"] in state["catalog"]]
        self.running_threads = {(j["profile"], j["thread"]) for j in live_jobs if j.get("thread")}
        self.running_threads.update((profile, t["id"]) for t in state["threads"]
                                    if t.get("active") and not t.get("archived"))
        if self.ws.owner:
            self.running_threads.update((other, t["id"]) for other, data in state["catalog"].items()
                                        if other != profile for t in data.get("threads", [])
                                        if t.get("active") and not t.get("archived"))
        if (chat["busy"] or chat.get("following")) and chat["thread"]:
            self.running_threads.add((profile, chat["thread"]))
        key = (profile, state["revision"], chat["id"], chat["thread"], chat["folder"], chat.get("project"),
               chat["busy"], tuple((j["id"], j.get("thread"), j["title"]) for j in live_jobs),
               frozenset(self.running_threads), tuple((j["profile"], j["folder"]) for j in state["jobs"]),
               tuple((p["key"], p["name"], tuple(p["folders"])) for p in projects))
        if key != self.index_key:
            self.index_key = key
            self.project_rows = {assignment(p): p for p in projects if p["profile"] == profile and assignment(p)}
            self.project_roots = project_roots(self.project_rows.values())
            self.other_projects = {"other/" + p["key"]: p for p in projects
                                   if p["profile"] != profile and p["profile"] in state["catalog"] and self.ws.owner}
            members = {(t.get("profile", p["profile"]), t["id"]): k
                       for k, p in [*self.project_rows.items(), *self.other_projects.items()] for t in p["threads"]}
            self.other_chats = {}
            for other, catalog in state["catalog"].items():
                if other == profile or not self.ws.owner:
                    continue
                for t in catalog["threads"]:
                    if t.get("cwd") and not t.get("archived"):
                        other_key = "other/" + other + "/" + t["id"]
                        self.other_chats[other_key] = dict(t, profile=other, otherKey=other_key,
                                                           project=members.get((other, t["id"])))
            # Use the same explicit assignments, unlinks and unique roots as Projects.
            membership = {tid: pid for (owner, tid), pid in members.items() if owner == profile}
            self.rows = [dict(t, project=membership.get(t["id"], "")) for t in state["threads"]
                         if t.get("cwd") and not t.get("archived")]
            if chat["thread"] and all(t["id"] != chat["thread"] for t in self.rows):
                self.rows.insert(0, dict(id=chat["thread"], cwd=chat["folder"], title=chat["title"],
                                         profile=profile, project=chat.get("project", "")))
            visible = {(t.get("profile", profile), t["id"]) for t in [*self.rows, *self.other_chats.values()]}
            self.starting = [dict(id="@task/" + j["id"], title=j["title"], profile=j["profile"],
                                  cwd=j["folder"], starting="Queue · " + j["profile"]) for j in live_jobs
                             if (j["profile"], j.get("thread")) not in visible]
            if chat["busy"] and not chat["thread"]:
                self.starting.append(dict(id="@draft", title=chat["title"] or "New chat",
                                          profile=profile, cwd=chat["folder"], starting="Sending"))
            prefs = library(state["settings"], profile).get("chats", {})
            groups = sorted({d["collection"] for d in prefs.values() if d.get("collection")}, key=str.casefold)
            self.filter.fill([("all", "Inbox"), ("running", "In progress"),
                              ("pinned", "Pinned"), ("archived", "Archived"),
                              *(("group/" + g, g) for g in groups)], self.filter.currentData())
            current_project = membership.get(chat["thread"], chat.get("project") or "")
            detail = ("Unlink in Custom Codex. The working folder stays the same." if chat["thread"]
                      else "Personal scratch folder   ·   " + scratch)
            cross = [] if chat["thread"] else [
                (pid, p["name"] + "   ·   " + p["profile"], "Switch profile   ·   " +
                 (p["roots"][0] if p["roots"] else "Personal scratch folder"))
                for pid, p in sorted(self.other_projects.items(), key=lambda item: item[1]["name"].casefold())]
            self.track_choices = {}
            if chat["thread"]:
                if target := self.other_projects.get(current_project):
                    cross.append((current_project, target["name"] + "   ·   " + target["profile"],
                                  "Linked locally from Queue. This chat stays in " + profile + "."))
                roots = {p for r in self.project_rows.values() for p in r["roots"]}
                candidates = [chat["folder"], *(j["folder"] for j in state["jobs"] if j["profile"] == profile)]
                for folder in dict.fromkeys(candidates):
                    if folder and folder not in roots and folder != scratch:
                        name = Path(folder).name
                        key_id = "track/" + folder
                        self.track_choices[key_id] = (folder, "", name)
                        cross.append((key_id, name + "   ·   Track here", folder))
                for target in sorted(self.other_projects.values(), key=lambda p:p["name"].casefold()):
                    if "other/" + target["key"] == current_project:
                        continue
                    for folder in target["roots"]:
                        if folder in roots or folder == scratch:
                            continue
                        key_id = "track/" + target["key"] + "/" + folder
                        self.track_choices[key_id] = (folder, target["key"], target["name"])
                        cross.append((key_id, target["name"] + "   ·   " + target["profile"],
                                      "Track locally   ·   " + folder))
            self.project.fill(
                [("", "No project   ·   General chat", detail),
                 *[(pid, row["name"], (row["roots"][0] if row["roots"] else "Uses your personal scratch folder") +
                    ("   ·   " + str(len(row["roots"])) + " folders" if len(row["roots"]) > 1 else ""))
                   for pid, row in sorted(self.project_rows.items(), key=lambda item: item[1]["name"].casefold())],
                 *cross],
                current_project)
            if chat["thread"]:
                self.project.setToolTip("Organize this chat in Custom Codex. The folder and its allowance stay the same.")
            else:
                self.project.setToolTip(self.project.toolTip() + "\nThis chat is saved when you send the first message.")
            self.populate()
            paths = {path for p in projects if p["profile"] == profile for path in p["folders"]}
            if chat["folder"]:
                paths.add(chat["folder"])
            paths.discard(scratch)
            folders = {path: (folder_project(path, self.project_roots) or {}).get("name", Path(path).name)
                       for path in paths}
            choices = [(path, path if chat["thread"] else title + "   ·   " + path, path)
                       for path, title in sorted(folders.items(), key=lambda i: (i[1].casefold(), i[0]))]
            default_folder = "Personal scratch folder" if current_project or chat["thread"] else "No project   ·   General chat"
            self.folder.fill([("", default_folder, scratch)] + choices, "" if chat["folder"] == scratch else chat["folder"])
        current = next((t for t in self.rows if t["id"] == chat["thread"]), None)
        busy = chat["busy"]
        self.mode.setEnabled(not busy)
        self.attach.setEnabled(not busy and not self.reading_files)
        self.images.setEnabled(not busy and not self.ws.media)
        self.voice.setEnabled(not busy and not self.ws.media)
        self.organize.setEnabled(bool(current) and not busy)
        self.memory.setEnabled(not busy)
        scope = project_scope(chat["project"], chat["folder"], scratch)
        notes = note_values(state["settings"], profile, scope)
        from release_plan import data as release_plan
        guide = release_plan(state["settings"],dict(profile=profile, folder=chat["folder"] or scratch)).get("instructions")
        self.memory.setText("Memory •" if any(notes) or guide else "Memory")
        used = [name for name, text in zip(("Personal preferences", "Project notes"), notes) if text]
        if guide:
            used.append("Project instructions · Project health → Milestones")
        self.memory.setToolTip("Included with this message\n" + "\n".join(used) if used else
                               "Save personal preferences and project notes")
        if not busy and self.submitted:
            if chat["unsent"] and self.ident == self.submitted[0]:
                self.files = self.submitted[1]
                self.files_changed()
            elif (self.speaker.enabled and not chat["note"] and chat["messages"]
                  and chat["messages"][-1][0] == "Codex" and self.isVisible()):
                self.speaker.start(chat["messages"][-1][1])
            self.submitted = None
        self.silence.setVisible(bool(self.speaker.stopper))
        self.voice.setText("Voice •" if self.speaker.enabled else "Voice")
        self.refresh_model(state, current, new_chat)
        self.picker.setEnabled(not busy)
        self.payment.setEnabled(not busy)
        self.rules.setEnabled(not busy and not chat["loading"])
        self.new.setEnabled(not busy)
        self.chats.setEnabled(not busy)
        self.delete_btn.setEnabled(bool(self.chats.currentItem()) and not busy)
        self.project.setEnabled(not busy)
        self.folder.setEnabled(not chat["thread"] and not busy)
        self.browse.setEnabled(self.folder.isEnabled())
        self.reload.setVisible(bool(chat["thread"]) and not busy)
        self.reload.setEnabled(not chat["loading"])
        self.older.setVisible(bool(chat["older"]) and not busy)
        self.older.setEnabled(not chat["loading"])
        self.copy_reply.setVisible(not busy and any(role == "Codex" for role, _ in chat["messages"]))
        self.stop.setVisible(busy)
        self.send.setVisible(not busy)
        self.pc.setEnabled(not busy)
        if not any(state["access"].values()):
            self.pc.setChecked(False)
            self.pc.setEnabled(False)
        if chat["unsent"] and self.failed_draft != (chat["id"], chat["unsent"]):
            self.failed_draft = chat["id"], chat["unsent"]
            if not self.prompt.toPlainText():
                self.restore_draft()
        self.restore.setVisible(bool(chat["unsent"] and self.prompt.toPlainText() != chat["unsent"]))
        info = meta(state["settings"], profile, chat["thread"])
        self.current_activity.setVisible(busy or (profile, chat["thread"]) in self.running_threads)
        clipped(self.title, ("Archived · " if info.get("archived") else "") + info.get("title", chat["title"]))
        target = self.displayed_project(self.project.currentData())
        name = target["name"] if target else "General chat"
        text = "Project: " + name
        short = self.project_tag.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, 205)
        self.project_tag.setText(short.replace("&", "&&"))
        self.project_tag.setToolTip("Open " + name if target else "No project is assigned to this chat")
        self.project_tag.setAccessibleName(text)
        self.project_tag.setEnabled(bool(target))
        self.transcript(chat)
        self.show_payment()
        self.enable_send()
