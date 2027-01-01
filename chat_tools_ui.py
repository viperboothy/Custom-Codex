"""Dialogs and local controls for the Chat workspace."""
from pathlib import Path
from PySide6.QtCore import QIODevice, QSaveFile, Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QLineEdit, QListWidget,
                               QPlainTextEdit)
from chat_context import library, meta, note_values, organize, project_scope, save_notes
from chat_sync import transcript
from codex_bridge import daemon
from locations import HOME
from ui_parts import Combo, Dialog, button, label, line, message, now_text, row, text_area


def save_bytes(path, data):
    file = QSaveFile(str(path))
    if not file.open(QIODevice.OpenModeFlag.WriteOnly):
        raise ValueError("Choose a writable location.")
    if file.write(data) != len(data) or not file.commit():
        file.cancelWriting()
        raise ValueError("Could not save the file. Check the folder and free space.")


class TaskDialog(Dialog):
    received = Signal(object, object)

    def __init__(self, home, title, width=570, action=None):
        super().__init__(home, title, width, action)
        self.home = home
        self.ws = home.ws
        self.ident = self.ws.chat.ident
        self.profile = self.ws.chat.profile
        self.working = False
        self.disposed = False
        self.received.connect(self.finish)
        self.finished.connect(self.dispose)

    def dispose(self, *_):
        self.disposed = True

    def work(self, task, done):
        if self.working:
            return
        self.working = True
        self.error.hide()
        self.set_busy(True)
        def run():
            try:
                result = task()
            except ValueError as exc:
                result = exc
            except Exception:
                result = ValueError("The operation could not finish. Check your settings and try again.")
            try:
                self.received.emit(done, result)
            except RuntimeError:
                pass  # Dialog already closed
        daemon(run)

    def set_busy(self, busy):
        pass

    def fail(self, text):
        self.error.setText(str(text))
        self.error.show()

    def finish(self, done, result):
        self.working = False
        if self.disposed or self.ws.closing or self.ws.account_changed:
            return
        self.set_busy(False)
        if self.ws.chat.ident != self.ident or self.ws.chat.profile != self.profile:
            self.reject()
            return
        if isinstance(result, ValueError):
            self.fail(result)
        else:
            done(result)


class Prompt(QPlainTextEdit):
    dropped = Signal(object)

    def __init__(self):
        super().__init__()
        self.setTabChangesFocus(True)
        self.setPlaceholderText("Message…    Drop files here   ·   Enter to send   ·   Shift + Enter for a new line")

    @staticmethod
    def files(mime):
        return ((mime.hasUrls() and any(u.isLocalFile() for u in mime.urls())) or mime.hasImage())

    def canInsertFromMimeData(self, mime):
        return self.files(mime) or super().canInsertFromMimeData(mime)

    def insertFromMimeData(self, mime):
        if self.files(mime):
            self.dropped.emit(mime)
        else:
            super().insertFromMimeData(mime)


class FileReview(Dialog):
    def __init__(self, home):
        super().__init__(home, "Attachments", 540, action=None)
        self.page = home.chat
        self.hint("Review what the model will receive with your next message. Text is extracted locally. "
                  "Images are re-encoded as PNG. Sent content can remain in Codex history.")
        self.items = QListWidget()
        self.items.setAccessibleName("Files for next message")
        self.items.setMaximumHeight(145)
        self.items.currentRowChanged.connect(self.preview)
        self.body.addWidget(self.items)
        self.text = text_area("Extracted document text", read=True)
        self.image = label()
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.body.addWidget(self.text, 1)
        self.body.addWidget(self.image)
        self.actions.insertWidget(0, button("Add files…", self.add, "compact"))
        self.remove = button("Remove", self.discard, "remove")
        self.item_menu(self.items, self.remove)
        self.actions.insertWidget(1, self.remove)
        self.fill()
        self.resize(570, 495)

    def add(self):
        self.accept()
        self.page.pick_files()

    def discard(self):
        i = self.items.currentRow()
        if 0 <= i < len(self.page.files):
            self.page.files.pop(i)
            self.page.files_changed()
            self.fill()

    def fill(self):
        self.items.clear()
        self.items.addItems([a.name + "   ·   " + a.detail for a in self.page.files])
        self.items.setCurrentRow(0)
        self.preview(self.items.currentRow())

    def preview(self, i):
        item = self.page.files[i] if 0 <= i < len(self.page.files) else None
        self.remove.setEnabled(bool(item))
        self.image.setVisible(bool(item and item.image))
        self.text.setVisible(bool(item and item.text))
        if item and item.image:
            pixmap = QPixmap()
            pixmap.loadFromData(item.image)
            self.image.setPixmap(pixmap.scaled(480, 200, Qt.AspectRatioMode.KeepAspectRatio,
                                                Qt.TransformationMode.SmoothTransformation))
        else:
            self.text.setPlainText(item.text if item else "")


class Notebook(Dialog):
    def __init__(self, home, target=None):
        super().__init__(home, "Memory", 560, "Save memory")
        self.ws = home.ws
        self.profile = self.ws.chat.profile
        if target:
            self.profile = target["profile"]
            self.scope = target["key"].removeprefix(self.profile + "/")
            title = target["name"]
        else:
            chat = self.ws.chat
            self.scope = project_scope(chat.project, chat.folder, self.ws.scratch())
            title = home.chat.project.currentText() if chat.project else Path(chat.folder).name
        data = library(self.ws.settings, self.profile)
        personal, project = note_values(self.ws.settings, self.profile, self.scope)
        self.hint("Only notes you save here are added to future Chat messages, including paid turns. "
                  "Leave a field empty to forget it. Previous messages keep their history. Keep secrets out.")
        self.personal = self.field("Personal preferences  ·  All chats in this profile",
                                   text_area("Preferred language, reply length or coding conventions…"))
        self.personal.setPlainText(personal)
        self.personal.setMaximumHeight(107)
        self.use_personal = QCheckBox("Also use my preferences in queued tasks")
        self.use_personal.setChecked(data.get("queuePersonal", False))
        self.body.addWidget(self.use_personal)
        if self.scope:
            self.project = self.field("Project notes  ·  " + title[:45],
                                      text_area("Current build, decisions, tests and remaining work…"))
            self.project.setPlainText(project)
            self.project.setMinimumHeight(120)
            self.use_project = QCheckBox("Also use these notes in this project’s queue and continuous development")
            self.use_project.setChecked(data.get("queueProjects", {}).get(self.scope, False))
            self.body.addWidget(self.use_project)
        else:
            self.hint("Choose a project or working folder to save separate project notes.")
        self.hint("Stored on this computer. 4,000 characters for you and 12,000 per project.")
        self.resize(575, 535 if self.scope else 400)

    def apply(self):
        save_notes(self.ws, self.profile, self.scope, self.personal.toPlainText(),
                   self.project.toPlainText() if self.scope else "", self.use_personal.isChecked(),
                   self.use_project.isChecked() if self.scope else False)


class ChatLabel(Dialog):
    def __init__(self, home, item):
        super().__init__(home, "Organize chat", 480)
        self.home = home
        self.ws, self.profile, self.thread = home.ws, home.ws.chat.profile, item["id"]
        values = meta(self.ws.settings, self.profile, self.thread)
        self.name = self.field("Display name", line("Use the original Codex title"))
        self.name.setMaxLength(100)
        self.name.setText(values.get("title", item["title"][:100]))
        self.previous_name = self.name.text()
        self.name.selectAll()
        self.collection = self.field("Collection", line("Examples include work, ideas and personal"))
        self.collection.setMaxLength(40)
        self.collection.setText(values.get("collection", ""))
        if library(self.ws.settings, self.profile).get("shareEdits"):
            self.hint("New names are shared with Codex. Collections stay local. Clear the name to use the current Codex title.")
        else:
            self.hint("Changes the title and grouping in your local Chat list. Clear the name to use the original title.")

    def apply(self):
        changes = {"collection": self.collection.text()}
        name = " ".join(self.name.text().split())
        if name != " ".join(self.previous_name.split()):
            changes["title"] = name
        organize(self.ws, self.profile, self.thread, **changes)
        if changes.get("title"):
            self.home.chat.share_change(self.thread, "name")


class HistoryProgress(Dialog):
    def __init__(self, home):
        super().__init__(home, "Loading full conversation", 430, action=None)
        self.home = home
        self.ident = home.ws.chat.ident
        self.progress = self.hint("Reading older messages…")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(150)
        self.actions.itemAt(1).widget().setText("Cancel")
        self.complete = False

    def tick(self):
        chat = self.home.ws.chat
        if chat.ident != self.ident or chat.busy or self.home.ws.closing:
            self.reject()
        elif not chat.loading:
            if chat.failed or (chat.note and chat.cursor):
                self.progress.setText(chat.note or "Could not load every message. Reload the conversation.")
                self.timer.stop()
            elif not chat.cursor:
                self.complete = True
                self.accept()
            else:
                self.progress.setText(f"Read {len(chat.messages):,} messages. Loading more…")
                try:
                    chat.select(older=True)
                except ValueError as exc:
                    self.timer.stop()
                    self.progress.setText(str(exc))


def load_full(home):
    chat = home.ws.chat
    if chat.busy or chat.failed or chat.loading or chat.external_active or chat.queue_run():
        home.note("Wait for the current reply or history to finish before exporting.")
        return False
    if not chat.cursor:
        return True
    box = HistoryProgress(home)
    box.exec()
    ok = box.complete
    box.timer.stop()
    box.deleteLater()
    home.refresh()
    return ok


def export_chat(home):
    if not load_full(home):
        return
    ws = home.ws
    chat = ws.chat
    title = meta(ws.settings, chat.profile, chat.thread).get("title", chat.title)
    rows = list(chat.messages)
    if not rows:
        home.note("Select a conversation with messages first.")
        return
    path, selected = QFileDialog.getSaveFileName(home, "Export conversation text", str(HOME / "Conversation"),
                                               "Markdown (*.md);;JSON (*.json)")
    if not path:
        return
    suffix = Path(path).suffix.lower()
    if suffix not in (".md", ".json"):
        suffix = ".json" if "JSON" in selected else ".md"
        path += suffix
        if Path(path).exists() and not message(home, "Replace this file?", path, "Replace", True):
            return
    try:
        save_bytes(path, transcript(title, rows, suffix[1:]).encode("utf8"))
        home.note(f"Exported {len(rows):,} messages to {Path(path).name}")
    except (OSError, ValueError) as exc:
        message(home, "Export failed", str(exc))


class SyncDialog(TaskDialog):
    def __init__(self, home):
        super().__init__(home, "Conversation sync", 585)
        self.sync = self.ws.sync
        self.hint("Choose the same private, synced folder and ChatGPT workspace on both computers. "
                  "Only titles and message text are encrypted and shared. Replies can contain sensitive details.")
        self.path = line("Private synced folder")
        self.path.setText(library(self.ws.settings, self.profile).get("sync", {}).get("folder", ""))
        self.browse = button("Browse…", self.choose, "compact")
        self.body.addLayout(row((self.path, 1), self.browse))
        self.password = line("Separate sync passphrase  ·  12 or more characters")
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.connect_btn = button("Unlock", self.unlock, "primary")
        self.body.addLayout(row((self.password, 1), self.connect_btn))
        self.explain = self.hint("New folder? This sets your passphrase. Keep a copy somewhere safe. "
                                 "It cannot be recovered here. Wait for your folder to sync before using another PC.")
        self.publish = button("Sync this chat", self.push, "primary")
        self.pause = button("Pause chat", self.pause_chat, "compact")
        self.refresh_btn = button("Refresh", self.refresh, "compact")
        self.lock_btn = button("Lock", self.lock_sync, "compact")
        self.body.addLayout(row(self.publish, self.pause, self.refresh_btn, self.lock_btn, 1))
        self.saved = self.field("Synced conversations", Combo("Available conversations"))
        self.saved.currentIndexChanged.connect(self.preview)
        self.text = text_area("Choose a synced conversation to preview", read=True)
        self.text.setMaximumHeight(140)
        self.body.addWidget(self.text)
        self.status = self.hint("")
        self.forget_btn = button("Forget folder", self.forget, "remove")
        self.continue_btn = button("Continue in Chat", self.resume, "primary")
        self.actions.insertWidget(0, self.forget_btn)
        self.actions.addWidget(self.continue_btn)
        self.current = None
        self.update_controls()
        if self.sync.vault:
            self.refresh()

    def choose(self):
        path = QFileDialog.getExistingDirectory(self, "Private sync folder", self.path.text() or str(HOME))
        if path:
            self.path.setText(path)

    def set_busy(self, busy):
        self.update_controls()

    def update_controls(self):
        ready = bool(self.sync.vault)
        for btn in (self.path, self.password, self.browse, self.connect_btn):
            btn.setEnabled(not self.working and not ready)
        for btn in (self.saved, self.lock_btn, self.refresh_btn, self.publish):
            btn.setEnabled(ready and not self.working)
        self.forget_btn.setEnabled(not self.working and bool(self.path.text()))
        chat = self.ws.chat
        self.pause.setVisible(chat.thread in self.sync.active)
        self.pause.setEnabled(not self.working)
        self.publish.setText("Sync now" if chat.thread in self.sync.active else "Sync this chat")
        self.publish.setEnabled(ready and not self.working and bool(chat.thread and chat.messages)
                                and not chat.busy and not chat.loading and not chat.failed and not chat.held())
        self.continue_btn.setEnabled(ready and not self.working and self.current is not None and not chat.busy)
        self.explain.setVisible(not ready)
        self.status.setText("Working…" if self.working else self.sync.status or "Locked · No background sharing")

    def unlock(self):
        folder = self.path.text().strip()
        password = self.password.text()
        self.password.clear()
        session = self.sync.session
        self.work(lambda: self.sync.unlock(folder, password, self.profile, session), lambda _: self.refresh())

    def pause_chat(self):
        self.sync.pause(self.ws.chat.thread)
        self.update_controls()

    def refresh(self):
        vault = self.sync.vault
        if vault:
            self.work(vault.index, self.display)

    def display(self, result):
        entries, skipped = result
        counts = {}
        for *_, channel in entries:
            counts[channel] = counts.get(channel, 0) + 1
        choices = [(uid, title, now_text(saved) + f"  ·  {n} messages" +
                    ("  ·  Parallel copy" if counts[channel] > 1 else ""))
                    for saved, uid, title, n, channel in entries]
        self.saved.fill(choices, self.saved.currentData())
        self.preview()
        if skipped:
            self.fail(f"{skipped} unreadable revisions skipped. Check your synced folder.")

    def preview(self, *_):
        self.current = None
        self.text.clear()
        vault = self.sync.vault
        uid = self.saved.currentData()
        self.update_controls()
        if uid and vault:
            self.work(lambda: vault.read(uid), self.loaded)

    def loaded(self, snapshot):
        self.current = snapshot
        self.text.setPlainText(snapshot.excerpt())
        self.update_controls()

    def push(self):
        if not load_full(self.home):
            return
        if not message(self, "Sync this conversation?", "This shares its title and full message text, including "
                "new replies in this chat until you lock sync or quit. Other chats stay private. "
                "This does not transfer project files or settings.", "Sync chat"):
            return
        self.work(lambda: self.sync.push(self.ident), lambda _: self.refresh())

    def resume(self):
        if self.current and message(self, "Continue a private copy?", "The preview will be the context for "
                "your next message in a new General chat. Long histories use the most recent 80,000 characters. "
                "Review the content first. Nothing is sent until you press Send.", "Continue"):
            self.home.chat.continue_copy(self.current)
            self.accept()

    def lock_sync(self):
        with self.ws.lock:
            self.sync.lock()
        self.display(([], 0))

    def forget(self):
        if message(self, "Forget this folder?", "Sharing stops on this computer. Encrypted files in the synced "
                   "folder are kept so your other computers can still use them.", "Forget"):
            self.sync.forget()
            self.path.clear()
            self.display(([], 0))
