"""Reviewable local actions on individual messages and conversation summaries."""
from datetime import datetime
import re

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QFileDialog, QListWidget, QMenu

from attachments import Attachment, validate
from chat_context import edit_library, library, note_values, project_scope, save_notes
from chat_tools_ui import save_bytes
from locations import HOME
from ui_parts import Combo, Dialog, button, message, row, text_area


def write_text(home, title, text, name="Message.md"):
    path, _ = QFileDialog.getSaveFileName(home, title, str(HOME / name),
                                          "Markdown (*.md);;Plain text (*.txt)")
    if not path:
        return False
    try:
        save_bytes(path, text.encode("utf8"))
    except (ValueError, OSError) as exc:
        message(home, "Could not save the file", exc)
        return False
    home.note("Saved locally")
    return True


def queue_draft(home, text, title=""):
    if not text.strip() or len(text) > 30000:
        home.note("Select up to 30,000 characters for a task draft.")
        return False
    page, composer = home.chat, home.queue.composer
    target = page.project_rows.get(home.ws.chat.project)
    if not composer.prepare(target):
        return False
    if home.ws.chat.folder and not target:
        composer.ensure_folder(home.ws.chat.folder)
    composer.auto.setChecked(False)
    composer.title.setText((title or text.strip().splitlines()[0])[:88])
    composer.prompt.setPlainText(text)
    home.queue.open_editor()
    return True


def make_handover(page):
    """No model call. Use bounded, attributed excerpts, never claim unverified work."""
    from live_control import last_activity
    chat = page.home.state["chat"]
    linked = [j for j in page.home.state["jobs"] if chat["thread"] and
              (j["thread"], j["profile"]) == (chat["thread"], chat["profile"])]
    prompts = [s for role, s in chat["messages"] if role.startswith("You")]
    answers = [s for role, s in chat["messages"] if role == "Codex"]
    goal = next(((t.get("goal") or {}).get("objective", "") for t in page.rows
                 if t["id"] == chat["thread"]), "")
    decisions = [line.strip() for request in prompts for line in request.splitlines()
                 if re.search(r"\b(agreed|approve[d]?|decided|chosen|i choose|let[’']?s|go with|we will|"
                              r"we should|we chose|keep|stick with|use|instead|i prefer)\b", line, re.I)]
    relevant = [s for s in prompts[1:] if re.search(
        r"\b(must|always|keep|instead|avoid|only|prefer|use|don't|do not|never|without)\b", s, re.I)]
    files = dict.fromkeys(str(path) for j in linked for path in [*j.get("changedFiles", {}), *j.get("turnFiles", {})])
    tests = [j["title"] + " — " + j.get("testResult", "Not recorded") for j in linked if j.get("testCommand")]
    tasks = [j["title"] + " — " + j["state"] for j in linked if j["state"] != "Done"]
    open_steps = [step["step"] for j in linked for step in (j.get("approved") or j.get("plan") or [])
                  if step.get("status") != "completed"]
    with page.ws.lock:
        activity = last_activity(page.ws)
        if activity:
            open_steps.extend(s["step"] for s in activity.plan if s["status"] != "completed")
            for entry in activity.timeline:
                if entry["title"] == "File changes" and entry.get("detail"):
                    files[entry["detail"]] = None
                elif "test" in entry["title"].lower() and entry.get("code"):
                    tests.append(entry["title"] + " — " + entry["code"])
    if chat["project"] in page.project_rows:
        item = page.project_rows[chat["project"]]
        open_steps.extend(s["step"] for s in item.get("manual", []) if s["status"] != "completed")
    sections = [("Goal and first loaded request", (goal[:1500] + "\n" if goal else "") +
                 (prompts[0][:2300] if prompts else "")),
                ("Decision excerpts to confirm", "\n".join(line[:480] for line in decisions[-5:])),
                ("Recent instructions and constraints to review", "\n\n".join(s[:900] for s in relevant[-5:])),
                ("Latest request", prompts[-1][:1800] if len(prompts) > 1 else ""),
                ("Latest reply excerpt", answers[-1][-4500:] if answers else ""),
                ("Reported files and edits", "\n".join(list(files)[:40])[:2000]),
                ("Recorded test results", "\n".join(tests)[-1600:]),
                ("Outstanding work", "\n".join(tasks + list(dict.fromkeys(open_steps)))[:3000])]
    top = "# Handover · " + chat["title"]
    if chat["older"]:
        top += "\n\nEarlier messages are not loaded. Check the original conversation for missing decisions."
    return top + "".join("\n\n## " + heading + "\n" + (value or "No entry in the loaded context.")
                         for heading, value in sections)


class ReviewText(Dialog):
    def __init__(self, home, kind, content):
        self.page, self.kind, self.ident = home.chat, kind, home.ws.chat.ident
        plan = kind == "plan"
        super().__init__(home, "Review plan" if plan else "Continue in a new chat", 650,
                         "Prepare development draft" if plan else "Prepare new chat")
        self.hint("Edit the plan or save a local copy. Preparing a draft starts no work. "
                  "Review it in Development mode and press Send separately." if plan else
                  "This summary uses only loaded messages and linked work. Edit it before continuing. "
                  "Your original thread stays intact and nothing is sent automatically.")
        self.editor = text_area("Review and edit")
        self.editor.setPlainText(content)
        self.body.addWidget(self.editor, 1)
        self.actions.insertWidget(0, button("Save locally…", self.export, "compact"))
        self.resize(710, min(600, self.screen().availableGeometry().height()-65))

    def export(self):
        write_text(self.page.home, "Save reviewed text", self.editor.toPlainText(),
                   "Plan.md" if self.kind == "plan" else "Handover.md")

    def apply(self):
        page, chat = self.page, self.page.ws.chat
        if self.ident != chat.ident or chat.busy or chat.loading or page.reading_files:
            raise ValueError("Wait for the current chat to finish and review the text again.")
        text = self.editor.toPlainText().strip()
        if not text or len(text) > 30000:
            raise ValueError("Use 1 to 30,000 characters.")
        if self.kind == "plan":
            prefix = "Implement this reviewed plan within the current permissions.\n\n"
            if len(prefix + text) > 30000:
                raise ValueError("Shorten the plan to leave room for the development request.")
            if page.prompt.toPlainText() or page.files:
                raise ValueError("Keep or discard the existing draft before preparing a development request.")
            page.mode.select("development")
            page.prompt.setPlainText(prefix + text)
        else:
            from chat_ui import draft_key
            project = chat.project
            folder = chat.folder
            if not chat.thread:
                raise ValueError("Save the current chat first, or export the summary locally.")
            dest = draft_key(folder, project)
            if dest in page.drafts or dest in page.file_drafts:
                raise ValueError("This folder already has a new-chat draft. Save it first.")
            page.select(folder=folder, project=project)
            if chat.ident == self.ident or chat.thread:
                raise ValueError("Could not open a new conversation.")
            page.add_files([Attachment("Handover.md", text=text)])
            page.prompt.setPlainText("Review the handover and confirm the next step before making any changes.")
            page.mode.select("assistant")
        page.prompt.setFocus()


PREFERENCE = re.compile(
    r"^(?:please\s+)?(?:from now on\b|remember (?:that|to)\b|i (?:always|prefer|never)\b|"
    r"(?:always|never)\s+|for this project[, :] +|(?:we|i)(?:['’]ve| have)? (?:decided|agreed)\b|"
    r"(?:decision|our decision|project decision)\s*[:\-])", re.I)
SENSITIVE = re.compile(r"\b(?:token|password|passphrase|secret|api[ _-]?key|authorization|sk-\w+)\b", re.I)


def suggestion(text):
    text = text.strip()
    if 8 <= len(text) <= 600 and PREFERENCE.match(text) and not SENSITIVE.search(text):
        return text
    return ""


def possible_conflicts(text, notes):
    def words(line):
        return set(re.findall(r"[\w.-]{3,}", line.casefold())) - {
            "always", "never", "avoid", "don't", "not", "and", "the", "this", "project", "use", "prefer"}
    def negative(line):
        return bool(re.search(r"\b(never|avoid|don't|not|disable|without)\b", line, re.I))
    return [line for line in notes.splitlines() if words(text) & words(line) and
            (negative(text) != negative(line) or (len(words(text) & words(line)) >= 2 and text != line))]


class Remember(Dialog):
    def __init__(self, home, value):
        super().__init__(home, "Review memory", 545, "Save memory")
        self.ws, self.ident = home.ws, home.ws.chat.ident
        c = self.ws.chat
        self.profile = c.profile
        self.scope = project_scope(c.project, c.folder, self.ws.scratch())
        self.existing = note_values(self.ws.settings, self.profile, self.scope)
        opts = [("personal", "Personal · all chats in this profile")]
        if self.scope:
            opts.insert(0, ("project", "This project or working folder"))
        self.where = self.field("Save to", Combo("Memory scope", opts, opts[0][0]))
        self.hint("Saved notes accompany future Chat requests in this scope. Keep secrets out. "
                  "Review or remove notes later under Memory.")
        self.prior = self.field("Existing notes", text_area("No saved notes", read=True))
        self.prior.setMaximumHeight(94)
        self.note = self.field("New note", text_area("Edit the proposed memory"))
        self.note.setPlainText(value)
        self.note.setMaximumHeight(125)
        self.conflict = self.hint("")
        self.where.currentIndexChanged.connect(self.refresh)
        self.note.textChanged.connect(self.refresh)
        self.refresh()

    def refresh(self, *_):
        old = self.existing[self.where.currentData() == "project"]
        self.prior.setPlainText(old)
        self.conflict.setText("Possible conflict with existing notes. Check both scopes before saving." if
            possible_conflicts(self.note.toPlainText(), "\n".join(self.existing))
            else "This note will be appended. Nothing is saved until you confirm.")

    def apply(self):
        value = self.note.toPlainText().strip()
        if not value or SENSITIVE.search(value):
            raise ValueError("Enter a note without credentials or secrets.")
        ws = self.ws
        with ws.lock:
            if self.ident != ws.chat.ident or self.existing != note_values(ws.settings, self.profile, self.scope):
                raise ValueError("The chat or saved notes changed. Reopen the suggestion.")
            index = int(self.where.currentData() == "project")
            updated = list(self.existing)
            if value in updated[index].splitlines():
                raise ValueError("This note is already saved.")
            updated[index] = (updated[index] + "\n" + value).strip()
            prefs = library(ws.settings, self.profile)
            save_notes(ws, self.profile, self.scope, *updated, prefs.get("queuePersonal", False),
                       prefs.get("queueProjects", {}).get(self.scope, False))


def bookmarks(page):
    return library(page.ws.settings, page.profile).get("bookmarks", [])


def bookmark(page, role, text):
    thread = page.ws.chat.thread
    if not thread:
        raise ValueError("Select a saved conversation to bookmark.")
    if not text or len(text) > 12000:
        raise ValueError("Select up to 12,000 characters to bookmark.")
    def add(data):
        items = data.setdefault("bookmarks", [])
        if len(items) >= 150:
            raise ValueError("Remove an older bookmark before adding another.")
        items.insert(0, dict(thread=thread, title=page.ws.chat.title, role=role, text=text,
                             date=datetime.now().isoformat(timespec="minutes")))
    edit_library(page.ws, page.profile, add)
    page.home.note("Saved locally · More → Bookmarks")


class Bookmarks(Dialog):
    def __init__(self, home):
        super().__init__(home, "Bookmarks", 540, action=None)
        self.page = home.chat
        self.profile = self.page.profile
        self.list = QListWidget()
        self.list.setAccessibleName("Bookmarked messages")
        self.body.addWidget(self.list)
        self.preview = text_area("Right-click a message and select Bookmark", read=True)
        self.body.addWidget(self.preview)
        self.list.currentRowChanged.connect(self.display)
        controls = [button("Open chat", self.open_chat, "compact"), button("Copy message", self.copy, "compact"),
                    button("Remove", self.remove, "compact")]
        for control in controls:
            self.actions.insertWidget(self.actions.count()-1, control)
        self.item_menu(self.list, *controls)
        self.reload()

    def reload(self):
        self.items = list(bookmarks(self.page))
        self.list.clear()
        for item in self.items:
            self.list.addItem(item["title"][:65] + "  ·  " + item["date"].replace("T"," "))
        self.list.setCurrentRow(0)

    def display(self, i):
        self.preview.setPlainText(self.items[i]["text"] if 0 <= i < len(self.items) else "")

    def copy(self):
        if self.preview.toPlainText():
            QApplication.clipboard().setText(self.preview.toPlainText())

    def open_chat(self):
        i = self.list.currentRow()
        if i >= 0 and not self.page.ws.chat.busy:
            self.page.select(thread=self.items[i]["thread"])
            self.accept()

    def remove(self):
        i = self.list.currentRow()
        if i < 0:
            return
        def delete(data):
            if data.get("bookmarks") != self.items:
                raise ValueError("The bookmarks changed. Reopen the list.")
            data["bookmarks"].pop(i)
        try:
            edit_library(self.page.ws, self.profile, delete)
            self.reload()
        except (ValueError, OSError) as exc:
            self.error.setText(str(exc))
            self.error.show()


def message_at(page, pos):
    cur = page.log.textCursor()
    if cur.hasSelection() and cur.selectionStart() <= pos <= cur.selectionEnd():
        return "Selection", cur.selectedText().replace("\u2029", "\n")
    i = page.log.message_index(pos)
    rows = page.last[1] if page.last else []
    if 0 <= i < len(rows):
        return rows[i]
    if page.last and page.last[2] and i == len(rows):
        return "Codex", page.last[2]
    return "", ""


def message_menu(page, point):
    home = page.home
    pos = page.log.cursorForPosition(point).position()
    role, text = message_at(page, pos)
    if not text:
        from context_menus import Menu, page_menu
        menu = Menu(page)
        page_menu(home, menu, page.log)
        menu.open_at(page.log.viewport().mapToGlobal(point))
        return
    menu = QMenu(page)
    def quote():
        cur = page.prompt.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        cur.insertText(("\n" if page.prompt.toPlainText() else "") +
                       "\n".join("> " + s for s in text.splitlines()) + "\n\n")
        page.prompt.setTextCursor(cur)
        page.prompt.setFocus()
    def to_board():
        from roadmap_ui import open_board
        open_board(home, text=text, thread=page.ws.chat.thread, folder=page.ws.chat.folder)
    def preview():
        from outputs_ui import preview_text
        preview_text(page, text)
    actions = [
        ("Copy " + ("selection" if role == "Selection" else "message"), lambda: QApplication.clipboard().setText(text)),
        ("Quote in reply", quote), ("Bookmark", lambda: bookmark(page, role, text)),
        ("Read aloud", lambda: page.speaker.start(text)),
        ("Preview beside chat", preview),
        ("Export text…", lambda: write_text(home, "Export message", text)),
        ("Review as plan…", lambda: home.dialog(ReviewText, "plan", text)),
        ("Suggest as memory…", lambda: home.dialog(Remember, text)),
        ("Add to roadmap…", to_board),
        ("Prepare queue task…", lambda: queue_draft(home, text)),
        ("Use in research report…", lambda: page.open_reports(text))]
    lookup = {menu.addAction(title): fn for title, fn in actions}
    menu.addSeparator()
    lookup[menu.addAction("Select all")] = page.log.selectAll
    ident = page.ident
    chosen = menu.exec(page.log.viewport().mapToGlobal(point))
    menu.deleteLater()
    if chosen in lookup and ident == page.ws.chat.ident:
        try:
            lookup[chosen]()
        except (OSError, ValueError) as exc:
            home.note(str(exc))
