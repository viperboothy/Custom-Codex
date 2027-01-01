"""Local file references, reviewed @ context, and the profile skill library."""
from dataclasses import dataclass
from pathlib import Path
import re

from PySide6.QtCore import QEvent, Qt, QTimer, QUrl, QStringListModel, QObject, Signal
from PySide6.QtGui import QDesktopServices, QPixmap, QTextCursor
from PySide6.QtWidgets import (QApplication, QCompleter, QFileDialog, QListWidget, QSplitter,
                               QStackedWidget, QWidget)
from attachments import Attachment, read_file
from chat_context import meta, note_values, project_scope
from chat_sync import transcript
from chat_tools_ui import TaskDialog
from codex_bridge import daemon
from locations import HOME
from message_tools import write_text
import local_context as local
from ui_parts import Combo, button, col, label, line, message, row, text_area


def can_attach(page, ident):
    ws = page.ws
    return (not (ws.closing or ws.account_changed or ws.deleting or ws.chat.busy or page.reading_files)
            and ident == ws.chat.ident and ws.chat.profile == ws.settings["profile"])


def attach(page, ident, value):
    if not value or not can_attach(page, ident):
        raise ValueError("The chat changed or is busy. Review the context again when the chat is ready.")
    page.add_files([value])
    page.home.note(f"Attached {value.name} · Review in Files before sending")
    page.prompt.setFocus()


class SourceView(QStackedWidget):
    def __init__(self):
        super().__init__()
        self.editor = text_area("Select an item to review", read=True)
        self.picture = label()
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setMinimumSize(50, 60)
        self.addWidget(self.editor)
        self.addWidget(self.picture)
        self.item = None

    def present(self, item=None):
        self.item = item
        self.picture.clear()
        self.editor.setPlainText(item.text if item else "")
        self.setCurrentIndex(1 if item and item.image else 0)
        if item and item.image:
            pix = QPixmap()
            if not pix.loadFromData(item.image, "PNG"):
                raise ValueError("Choose a valid image.")
            self.picture.setPixmap(pix.scaled(330, 230, Qt.AspectRatioMode.KeepAspectRatio,
                                                Qt.TransformationMode.SmoothTransformation))


class FileViewer(TaskDialog):
    def __init__(self, home, path, line_number):
        super().__init__(home, "Project file", 660, "Attach snapshot")
        self.folder = self.ws.chat.folder
        self.file = path
        self.line_number = line_number
        self.detail = self.hint("Checking this reference in your chat folder…")
        self.source = SourceView()
        self.body.addWidget(self.source, 1)
        self.copy = button("Copy path", self.copy_path)
        self.reveal = button("Show folder", self.show_folder)
        self.actions.insertWidget(0, self.copy)
        self.actions.insertWidget(1, self.reveal)
        self.save_btn.setEnabled(False)
        self.copy.setEnabled(False)
        self.reveal.setEnabled(False)
        self.resize(780, 480)
        self.work(lambda: local.line_excerpt(self.folder, path, line_number), self.loaded)

    def loaded(self, review):
        item, first, total = review
        self.source.present(item)
        self.save_btn.setEnabled(can_attach(self.home.chat, self.ident))
        self.copy.setEnabled(True)
        self.reveal.setEnabled(True)
        detail = self.file + "  ·  " + item.detail
        if item.text:
            editor = self.source.editor
            line_count = editor.document().blockCount()
            number = min(max(1, self.line_number - first + 1), line_count)
            cur = QTextCursor(editor.document().findBlockByNumber(number - 1))
            cur.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
            editor.setTextCursor(cur)
            editor.centerCursor()
            shown = first + number - 1
            detail += (f"  ·  Line {shown:,} of {total or line_count:,}" if shown == self.line_number
                       else f"  ·  No line {self.line_number:,}. Showing the end of this file.")
            if total:
                self.save_btn.setText("Attach visible excerpt")
                detail += f"  ·  Excerpt from line {first:,}"
        self.detail.setText(detail)

    def action_path(self):
        try:
            if self.ws.chat.ident != self.ident or self.ws.chat.folder != self.folder:
                raise ValueError("This chat changed. Reopen the file reference.")
            return local.resolve(self.folder, self.file)
        except (OSError, ValueError) as exc:
            self.fail(exc)

    def copy_path(self):
        if path := self.action_path():
            QApplication.clipboard().setText(str(path))

    def show_folder(self):
        path = self.action_path()
        if path and message(self, "Show this folder in the file manager?", str(path.parent), "Show folder"):
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent))):
                self.fail("Could not show this folder.")

    def apply(self):
        if self.folder != self.ws.chat.folder:
            raise ValueError("The folder changed. Reopen this file.")
        attach(self.home.chat, self.ident, self.source.item)


@dataclass(frozen=True)
class Context:
    kind: str
    name: str
    value: object = None

    @property
    def title(self):
        return self.kind + "  ·  " + self.name

    def prepare(self, folder):
        if self.kind == "File":
            return local.attachment(folder, self.name)
        if self.kind == "Folder":
            return local.folder_listing(folder, self.name)
        if self.kind == "Skill":
            return local.load_skill(folder, self.value)
        return Attachment(self.kind + ".md", text=self.value[:80000])


def library_items(page):
    """Only already-synced, same-profile summaries. No new connection or turn."""
    ws = page.ws
    profile = ws.chat.profile
    items = []
    for p in page.project_rows.values():
        if p.get("profile") == profile:
            names = [t.get("title", "") for t in p.get("threads", []) if t.get("profile", profile) == profile]
            items.append(Context("Project", p["name"], "# " + p["name"] + "\n\nLocal chat titles\n" +
                                 "\n".join("- " + t for t in names[:60])))
    for t in page.rows:
        if t.get("profile", profile) != profile or t.get("archived"):
            continue
        info = meta(ws.settings, profile, t["id"])
        if info.get("archived"):
            continue
        name = info.get("title") or t.get("title") or "Saved chat"
        if t["id"] == ws.chat.thread:
            entries = list(ws.chat.messages[-12:])
        else:
            entries = [(k, v) for k, v in [("You", t.get("request")), ("Codex", t.get("reply"))] if v]
        excerpt = transcript(name, entries)
        items.append(Context("Chat", name, "# Local excerpt\n" + excerpt[:79000]))
    for j in page.home.state["jobs"]:
        if j["profile"] == profile:
            items.append(Context("Task", j["title"], f"# {j['title']}\n\n{j['state']}\n\n{j.get('prompt','')}"))
    scope = project_scope(ws.chat.project, ws.chat.folder, ws.scratch())
    for who, text in zip(("Personal", "Project"), note_values(ws.settings, profile, scope)):
        for note in text.splitlines():
            if note.strip():
                items.append(Context("Memory", who + " · " + note[:90], note))
    for s in local.saved_skills(ws.settings, profile):
        items.append(Context("Skill", s.name, s))
    return items


def folder_items(folder):
    try:
        names = local.project_items(folder)
    except (OSError, ValueError):
        return []
    skills = [Context("Skill", s.name + " · project", s) for s in local.discover(folder)]
    return skills + [Context("Folder" if d else "File", n) for n, d in names]


def token(prompt):
    cur = prompt.textCursor()
    if cur.hasSelection():
        return None
    before = QTextCursor(cur)
    before.movePosition(QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor)
    match = re.search(r"(?:^|\s)@([^@\s]{0,96})$", before.selectedText())
    if match:
        return cur.position(), match[1]


class MentionCompletion(QObject):
    """Suggest names without reading file contents or altering the draft as the user types."""
    listed = Signal(object, object)

    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.popup = QCompleter(self)
        self.model = QStringListModel(self)
        self.popup.setModel(self.model)
        self.popup.setWidget(page.prompt)
        self.popup.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        self.popup.setMaxVisibleItems(7)
        self.popup.activated[str].connect(self.choose)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.suggest)
        page.prompt.textChanged.connect(self.schedule)
        self.listed.connect(self.finish)
        self.scope = None
        self.files = []
        self.lookup = {}
        self.dismissed = None
        self.popup.popup().installEventFilter(self)
        page.prompt.installEventFilter(self)

    def eventFilter(self, target, event):
        # QCompleter forwards Return to a multiline editor before emitting
        # activated. Keep completion separate from both newlines and Send.
        if event.type() == QEvent.Type.KeyPress and self.popup.popup().isVisible():
            key = event.key()
            if key in (Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab):
                current = self.popup.popup().currentIndex().data()
                self.dismissed = token(self.page.prompt)
                self.timer.stop()
                self.popup.popup().hide()
                if current and key != Qt.Key.Key_Escape and not event.isAutoRepeat():
                    self.choose(current)
                event.accept()
                return True
        return super().eventFilter(target, event)

    def schedule(self):
        self.dismissed = None
        if self.page.prompt.hasFocus() and token(self.page.prompt):
            self.timer.start(120)
        else:
            self.timer.stop()
            self.popup.popup().hide()

    def suggest(self):
        p = self.page
        data = token(p.prompt)
        if not data or self.dismissed == data or not p.prompt.hasFocus() or not can_attach(p, p.ident):
            self.popup.popup().hide()
            return
        scope = (p.ident, p.ws.chat.folder)
        if self.scope != scope:
            self.scope = scope
            self.files = []
            def run():
                values = folder_items(scope[1])
                try:
                    self.listed.emit(scope, values)
                except RuntimeError:
                    pass
            daemon(run)
        query = data[1].casefold()
        lookup = {}
        for item in library_items(p) + self.files:
            if query in item.title.casefold():
                title = item.title
                if title in lookup:
                    title += "  ·  " + str(len(lookup) + 1)
                lookup[title] = item
                if len(lookup) == 45:
                    break
        self.lookup = lookup
        self.model.setStringList(list(lookup))
        if lookup:
            self.popup.setCompletionPrefix("")
            rect = p.prompt.cursorRect()
            rect.setWidth(min(430, p.prompt.width()))
            self.popup.complete(rect)
        else:
            self.popup.popup().hide()

    def finish(self, scope, values):
        if scope == self.scope:
            self.files = values
            self.suggest()

    def choose(self, value):
        item = self.lookup.get(value)
        p = self.page
        scope = self.scope
        marker = token(p.prompt)
        if item and marker and scope == (p.ident, p.ws.chat.folder):
            self.dismissed = marker
            QTimer.singleShot(0, lambda: p.home.dialog(Mentions, item, marker)
                             if scope == (p.ident, p.ws.chat.folder) and marker == token(p.prompt)
                             and can_attach(p, p.ident) else None)


class Mentions(TaskDialog):
    def __init__(self, home, choice=None, marker=None):
        super().__init__(home, "Mention context", 660, "Attach reviewed context")
        self.folder = self.ws.chat.folder
        self.marker = marker
        self.query = line("Search by name or project path")
        self.kind = Combo("Context type", [("all", "All types")] +
                          [(k, k) for k in ("File", "Folder", "Project", "Chat", "Task", "Memory", "Skill")])
        self.body.addLayout(row((self.query, 1), self.kind))
        self.status = self.hint("Select a result to preview exactly what will be added to Files. Nothing is sent yet.")
        split = QSplitter(Qt.Orientation.Horizontal)
        self.results = QListWidget()
        self.results.setAccessibleName("Matching context")
        self.results.setMinimumWidth(145)
        self.source = SourceView()
        self.source.setMinimumWidth(200)
        split.addWidget(self.results)
        split.addWidget(self.source)
        split.setSizes([290, 438])
        self.body.addWidget(split, 1)
        self.actions.insertWidget(0, button("Skills…", home.chat.open_skills))
        self.save_btn.setEnabled(False)
        self.items = library_items(home.chat)
        self.visible_items = []
        self.results.currentRowChanged.connect(self.preview)
        self.item_menu(self.results, self.save_btn)
        self.query.textChanged.connect(self.search)
        self.kind.currentIndexChanged.connect(self.search)
        self.resize(780, 485)
        if choice:
            self.items = [choice]
            self.search()
            self.results.setCurrentRow(0)
            self.query.hide()
            self.kind.hide()
        else:
            self.search()
            self.query.setFocus()
            self.work(lambda: folder_items(self.folder), self.indexed)

    def indexed(self, values):
        self.items.extend(values)
        self.search()
        self.query.setFocus()

    def search(self, *_):
        value = self.query.text().casefold()
        kind = self.kind.currentData()
        self.results.clear()
        self.source.present()
        self.save_btn.setEnabled(False)
        matches = [item for item in self.items if (kind == "all" or item.kind == kind)
                   and value in item.title.casefold()]
        self.visible_items = matches[:350]
        self.results.addItems([i.title for i in self.visible_items])
        self.status.setText(("Showing up to 350 matches. " if len(matches) > 350 else f"{len(matches)} matches. ") +
                            "Select one to review. Folders include names only. Chats use local excerpts.")

    def set_busy(self, busy):
        for control in self.results, self.query, self.kind:
            control.setEnabled(not busy)

    def preview(self, index):
        self.save_btn.setEnabled(False)
        self.error.hide()
        self.source.present()
        if 0 <= index < len(self.visible_items):
            selection = self.visible_items[index]
            self.work(lambda: selection.prepare(self.folder), self.loaded)

    def loaded(self, item):
        self.source.present(item)
        self.status.setText(item.name + "  ·  " + item.detail + "  ·  This copy will only be sent with a message.")
        self.save_btn.setEnabled(True)

    def apply(self):
        if self.folder != self.ws.chat.folder:
            raise ValueError("The working folder changed. Search again.")
        page = self.home.chat
        attach(page, self.ident, self.source.item)
        if self.marker and token(page.prompt) == self.marker:
            cursor = page.prompt.textCursor()
            width = 1 + len(self.marker[1].encode("utf-16-le")) // 2
            cursor.setPosition(cursor.position() - width, QTextCursor.MoveMode.KeepAnchor)
            cursor.insertText("@" + self.source.item.name + " ")
            page.prompt.setTextCursor(cursor)


class SkillEditor(TaskDialog):
    def __init__(self, home, previous=None, name="", content=""):
        super().__init__(home, "Edit local skill" if previous else "Create local skill", 580, "Save to profile")
        self.previous = previous
        self.name = line("Skill name")
        self.name.setMaxLength(90)
        self.name.setText(previous.name if previous else name)
        self.body.addWidget(self.name)
        self.hint("Describe when to use the skill and include checks and examples. Review pasted scripts and "
                  "references before saving. Nothing runs or changes outside this profile.")
        self.editor = text_area("Instructions, tests and local reference material")
        self.editor.setPlainText(previous.content if previous else content)
        self.body.addWidget(self.editor, 1)
        self.include = button("Insert reference or script…", self.choose)
        self.actions.insertWidget(0, self.include)
        self.resize(650, 470)

    def set_busy(self, busy):
        for control in self.include, self.save_btn:
            control.setEnabled(not busy)

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose a text reference or script", str(HOME))
        if path:
            self.work(lambda: read_file(path), self.insert)

    def insert(self, item):
        if not item.text or len(self.editor.toPlainText()) + len(item.text) + len(item.name) + 10 > 40000:
            self.fail("Choose a shorter reference in text format.")
            return
        self.editor.appendPlainText("\n## " + item.name + "\n\n" + item.text)

    def apply(self):
        local.save_skill(self.ws, self.profile, self.name.text(), self.editor.toPlainText(), previous=self.previous)


class Skills(TaskDialog):
    """Project bundles are inspected read-only. Saved copies belong only to this profile."""
    def __init__(self, home):
        super().__init__(home, "Skills manager", 665, "Use in draft")
        self.folder = self.ws.chat.folder
        self.hint("Review local instructions, checks, scripts and references. Project files stay read-only. "
                  "Using a skill attaches only the reviewed text or resource, with no new permissions.")
        self.search = line("Find a local skill")
        self.new = button("Create…", self.create)
        self.load = button("Import…", self.import_file)
        self.rescan = button("Refresh", self.scan)
        self.body.addLayout(row((self.search, 1), self.new, self.load, self.rescan))
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.list = QListWidget()
        self.list.setAccessibleName("Profile and project skills")
        self.splitter.addWidget(self.list)
        right = QWidget()
        details = col(right)
        self.files = Combo("Skill instructions or resource", [])
        self.source = SourceView()
        self.source.setMinimumWidth(220)
        details.addWidget(self.files)
        details.addWidget(self.source, 1)
        self.splitter.addWidget(right)
        self.splitter.setSizes([240, 500])
        self.body.addWidget(self.splitter, 1)
        self.status = self.hint("Looking for local skills…")
        self.edit = button("Edit…", self.modify)
        self.remove = button("Delete", self.delete, "danger")
        self.export = button("Export…", self.write)
        for i, control in enumerate((self.edit, self.remove, self.export)):
            self.actions.insertWidget(i, control)
        self.list.currentRowChanged.connect(self.select)
        self.item_menu(self.list, self.edit, self.export, self.rescan, self.remove)
        self.files.currentIndexChanged.connect(self.resource)
        self.search.textChanged.connect(self.populate)
        self.records = []
        self.selected = None
        self.resize(780, 495)
        self.cancel_btn.setText("Close")
        self.scan()

    def set_busy(self, busy):
        for control in self.new, self.load, self.rescan, self.list, self.files, self.search:
            control.setEnabled(not busy)
        if busy:
            self.availability(False)

    def availability(self, ready):
        editable = ready and bool(self.source.item and self.source.item.text)
        self.edit.setEnabled(editable)
        self.remove.setEnabled(bool(ready and self.selected and not self.selected.source))
        self.export.setEnabled(editable)
        self.save_btn.setEnabled(bool(ready and can_attach(self.home.chat, self.ident)))

    def scan(self):
        self.source.present()
        self.work(lambda: local.discover(self.folder), self.found)

    def found(self, records):
        self.records = records
        self.populate()

    def populate(self, *_):
        self.list.clear()
        keys = local.saved_skills(self.ws.settings, self.profile) + self.records
        self.shown = [s for s in keys if self.search.text().casefold() in s.name.casefold()]
        self.list.addItems([s.name + ("  ·  " + s.source.split("/")[0] if s.source else "  ·  profile")
                            for s in self.shown])
        self.status.setText("Select a skill. Project discovery checks .agents/skills and .codex/skills for SKILL.md."
                            if self.shown else "No matches. Create or import a skill, or choose a project with local skills.")
        self.select(-1)

    def select(self, index):
        self.source.present()
        self.availability(False)
        self.selected = self.shown[index] if 0 <= index < len(self.shown) else None
        self.files.blockSignals(True)
        self.files.fill([("", "Instructions")] + [(name, name) for name in
                         (self.selected.resources if self.selected else ())], "")
        self.files.blockSignals(False)
        self.files.setVisible(bool(self.selected and self.selected.resources))
        if self.selected:
            self.edit.setText("Save a copy…" if self.selected.source else "Edit…")
            self.resource()

    def resource(self, *_):
        skill = self.selected
        choice = self.files.currentData() or ""
        self.source.present()
        self.availability(False)
        if skill:
            self.work(lambda: local.load_skill(self.folder, skill, choice), self.review)

    def review(self, item):
        self.source.present(item)
        self.availability(True)
        self.status.setText((self.selected.source or "This profile") + "   ·   " + item.name + "   ·   " + item.detail)

    def create(self, previous=None, name="", content=""):
        if self.home.dialog(SkillEditor, previous, name, content):
            self.search.clear()
            self.populate()
            self.status.setText("Saved in this profile. Select the skill to review or use it.")

    def import_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import a local skill", str(HOME),
                                              "Instructions (*.md *.txt);;All files (*)")
        if path:
            name = Path(path).parent.name if Path(path).name.lower() == "skill.md" else Path(path).stem
            self.work(lambda: read_file(path), lambda item: self.imported(name, item))

    def imported(self, name, item):
        self.availability(bool(self.source.item))
        if not item.text:
            self.fail("Import a text or Markdown file.")
        else:
            self.create(None, name, item.text)

    def modify(self):
        if self.selected.source:
            self.create(None, self.selected.name, self.source.item.text)
        else:
            self.create(self.selected)

    def write(self):
        write_text(self, "Export reviewed instructions", self.source.item.text, "SKILL.md")

    def delete(self):
        if message(self, "Remove this saved skill?", self.selected.name + " will be removed from this profile. "
                   "Project files and existing messages stay unchanged.", "Delete", danger=True):
            try:
                local.save_skill(self.ws, self.profile, self.selected.name, "", previous=self.selected, delete=True)
                self.populate()
            except (ValueError, OSError) as exc:
                self.fail(exc)

    def apply(self):
        if self.ws.chat.folder != self.folder or not self.selected:
            raise ValueError("This project changed. Review the instructions again.")
        page = self.home.chat
        attach(page, self.ident, self.source.item)
        caption = "Use the reviewed " + self.selected.name + " reference within the current permissions."
        page.prompt.appendPlainText(caption)
        self.home.go(3)
        page.prompt.setFocus()
