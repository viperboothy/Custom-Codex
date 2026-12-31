"""Local profile sharing, reviewed ChatGPT file transfers and opt-in project briefs."""

from difflib import unified_diff
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QSizePolicy,
    QStackedWidget,
    QWidget,
)

from attachments import Attachment
from chat_context import edit_library, library, note_values
from chat_tools_ui import SyncDialog, TaskDialog, load_full, save_bytes
from handoff import Imported, conversation_text, read_export, scrub
from inventory import assignment, indexed_rows
from local_sync import enable_sharing, link_folder, linkable, pending_edits, publish_chat
from locations import HOME
import project_brief as brief
from ui_parts import (
    Combo,
    Dialog,
    button,
    clipped,
    col,
    label,
    line,
    message,
    now_text,
    row,
    scroller,
    text_area,
)

EXPORT_HELP = "https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data"


class ReviewEdits(Dialog):
    def __init__(self, parent, project, path):
        super().__init__(parent, "Review project changes", 635, "Apply reviewed changes")
        self.ws = parent.ws
        self.project, self.source = project, path
        self.profile, self.key = project["profile"], project["key"]
        self.text, self.digest = brief.read_file(path)
        notes, steps = brief.parse_brief(self.text)
        self.reviewed = brief.make_brief(project, self.ws.settings, True)
        old = note_values(self.ws.settings, self.profile, self.key.removeprefix(self.profile + "/"))[1]

        def detail(value, entries):
            return (
                (["Project notes", value] if notes is not None else [])
                + ["Checklist"]
                + [("[x] " if i["status"] == "completed" else "[ ] ") + i["step"] for i in entries]
            )

        before, after = detail(old, project["manual"]), detail(notes, steps)
        self.hint(project["name"] + "   ·   Review the lines marked − and + before applying.")
        text = text_area("Changes from the edited brief", read=True)
        diff = unified_diff(
            "\n".join(before).splitlines(),
            "\n".join(after).splitlines(),
            fromfile="Current project",
            tofile="Edited file",
            lineterm="",
        )
        text.setPlainText("\n".join(diff) or "Checklist and notes already match.")
        self.body.addWidget(text, 1)
        self.hint(
            "This replaces the checklist and any included project notes. Changed notes need fresh permission "
            "for queue use. A changed checklist pauses continuous development for review. "
            "Queue entries, spending rules and desktop access stay unchanged."
        )
        active = self.ws.settings.get("briefs", {}).get(self.key)
        self.backup = self.keep_link = None
        if active and active["path"] == str(path):
            self.keep_link = QCheckBox("Keep live updates on and save an edited copy beside the brief")
            self.body.addWidget(self.keep_link)
            self.hint(
                "If checked, the next update regenerates the brief after backing up your edits. "
                "Otherwise the file stays as edited and the live link is removed."
            )
            self.keep_link.toggled.connect(lambda checked: self.save_btn.setEnabled(checked or before != after))
        elif active:
            self.hint("These changes will also appear in the linked project brief on the next update.")
        self.cancel_btn.setDefault(True)
        self.save_btn.setEnabled(before != after)
        self.resize(655, min(546, self.screen().availableGeometry().height() - 62))

    def apply(self):
        self.backup = brief.import_edits(
            self.ws,
            self.profile,
            self.key,
            self.reviewed,
            self.text,
            self.source,
            self.digest,
            keep_link=bool(self.keep_link and self.keep_link.isChecked()),
        )


class SyncCenter(TaskDialog):
    def __init__(self, home):
        super().__init__(home, "Sync", 675)
        self.resize(705, min(624, self.screen().availableGeometry().height() - 60))
        self.request_id = str(uuid4())
        self.imported = []
        self.tabs = QButtonGroup(self)
        self.pages = QStackedWidget()
        controls = row()
        for i, title in enumerate(("Local apps", "ChatGPT files", "Project brief", "Other computers")):
            tab = button(title, lambda n=i: self.show_tab(n), "nav")
            tab.setCheckable(True)
            self.tabs.addButton(tab, i)
            controls.addWidget(tab)
        controls.addStretch(1)
        self.body.addLayout(controls)
        self.project = Combo("Project to share")
        self.project.currentIndexChanged.connect(self.update_project)
        self.project_label = label("Project", "subhead")
        self.body.addLayout(row(self.project_label, (self.project, 1)))
        self.body.addWidget(self.pages, 1)
        self.status = label("", "positive")
        self.actions.insertWidget(0, self.status, 1)
        self.local_page()
        self.transfer_page()
        self.brief_page()
        body = self.page(
            "Encrypted conversation sync",
            "Choose a private folder that is already shared between your computers. "
            "Both copies of Custom Codex need the same account, workspace and your sync passphrase.",
        )
        body.addWidget(
            label(
                "Only the conversations you select share their titles and message text. "
                "Project files, API keys, spending approvals and running tasks stay on this computer.",
                "muted",
                wrap=True,
            )
        )
        body.addLayout(row(button("Open encrypted sync…", lambda: self.home.dialog(SyncDialog), "primary"), 1))
        body.addStretch(1)
        self.reload_projects()
        self.show_tab(0)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.sync_status)
        self.timer.start(850)
        self.sync_status()

    def page(self, heading, info):
        box = QWidget()
        body = col(box, gap=10, pad=(1, 4, 10, 3))
        body.addWidget(label(heading, "brand"))
        body.addWidget(label(info, "muted", wrap=True))
        self.pages.addWidget(scroller(box))
        return body

    def show_tab(self, index):
        self.tabs.button(index).setChecked(True)
        self.pages.setCurrentIndex(index)
        self.project.setVisible(index in (0, 2))
        self.project_label.setVisible(index in (0, 2))
        self.error.hide()
        self.notice("")
        self.update_project()
        if index == 1 and not self.visited_exports:
            self.visited_exports = True
            if self.remembered_export:
                self.load_file(self.remembered_export)

    def notice(self, text):
        clipped(self.status, text)

    def set_busy(self, busy):
        for target in (
            self.pages,
            self.project,
            *self.tabs.buttons(),
            self.actions.itemAt(self.actions.count() - 1).widget(),
        ):
            target.setEnabled(not busy)
        if busy:
            self.notice("Working…")
        else:
            self.notice("")

    def reject(self):
        if not self.working or self.ws.closing or self.ws.account_changed:
            super().reject()

    def reload_projects(self, selected=None):
        self.home.refresh()
        profiles = list(dict.fromkeys([self.profile, *self.home.state["catalog"]]))
        self.profiles.fill(
            [(p, p, "Active" if p == self.profile else "Same signed-in account") for p in profiles],
            self.profiles.currentData() or self.profile,
        )
        self.profile_selected()
        self.project_label.setText("Project   ·   " + self.profile if len(profiles) > 1 else "Project")
        # Sync uses native records from this profile. A dashboard-only link
        # must never export another profile's conversation or checklist.
        s = self.home.state
        visible = {p["key"] for p in self.home.dashboard.projects if p["profile"] == self.profile}
        self.projects = {p["key"]: p for p in indexed_rows(self.profile, s["catalog"].get(self.profile, {}),
                         s["settings"], s["jobs"]) if p["key"] in visible}
        if selected is None:
            if self.home.pages.currentIndex() == 3:
                selected = next(
                    (k for k, p in self.projects.items() if assignment(p) == self.ws.chat.project), None
                )
            elif self.home.dashboard.selection:
                selected = self.home.dashboard.selection["key"]
        rows = [(k, p["name"], p["roots"][0] if p["roots"] else "No folder") for k, p in self.projects.items()]
        self.project.fill(rows or [("", "No projects in this profile")], selected)
        self.update_project()

    def local_page(self):
        body = self.page(
            "ChatGPT desktop & Codex",
            "Choose the same local Codex profile in each app to share named projects and saved chats. "
            "Replies appear after each turn finishes. Use ChatGPT files for cloud conversations.",
        )
        self.profiles = Combo("Local profile")
        self.use_profile = button("Use profile", self.switch_profile, "compact")
        self.use_profile.setEnabled(False)
        self.profiles.currentIndexChanged.connect(self.profile_selected)
        self.now = button("Sync now", self.rescan, "compact")
        body.addLayout(row((self.profiles, 1), self.use_profile, self.now))
        self.live = QCheckBox("Follow the open chat and refresh projects automatically")
        self.live.setToolTip("Look for new saved replies every 1–3 seconds in Chat. Check projects about every 25 seconds.")
        self.live.setChecked(library(self.ws.settings, self.profile).get("liveLocal", True))
        self.live.clicked.connect(self.toggle_live)
        body.addWidget(self.live)
        self.share_edits = QCheckBox("Automatically share future chat renames and project moves with Codex")
        self.share_edits.setChecked(library(self.ws.settings, self.profile).get("shareEdits", False))
        self.share_edits.clicked.connect(self.toggle_sharing)
        body.addWidget(self.share_edits)
        self.activity = label("", "positive", wrap=True)
        body.addWidget(self.activity)
        self.link_info = label("", "muted", wrap=True)
        self.promote = button("Link folder to Codex…", self.link_project, "compact")
        body.addLayout(row((self.link_info, 1), self.promote))
        body.addWidget(label("Current chat", "subhead"))
        self.changes = label("", "muted", wrap=True)
        self.publish = button("Update in Codex…", self.push, "compact")
        body.addLayout(row((self.changes, 1), self.publish))
        body.addWidget(
            label(
                "Keys, spending approvals, desktop access and queue execution stay local. "
                "Use Project brief for notes, checklist and queue progress.",
                "muted",
                wrap=True,
            )
        )
        body.addStretch(1)

    def profile_selected(self, *_):
        active = self.profiles.currentData() == self.profile
        self.use_profile.setEnabled(not active)
        for control in (self.live, self.share_edits, self.promote, self.publish):
            control.setEnabled(active)
        self.now.setEnabled(active and not self.home.state["scanning"])

    def switch_profile(self):
        profile = self.profiles.currentData()
        if self.home.use_profile(profile, "View local projects and chats"):
            self.accept()
            self.home.note("Using " + profile + "   ·   Projects and chats refreshed")

    def sync_status(self):
        state = self.home.state
        profile = self.profile
        when = state.get("syncedAt", {}).get(profile)
        catalog = state["catalog"].get(profile, {})
        text = state.get("catalogErrors", {}).get(profile) or (
            "Checking for changes…"
            if state["scanning"]
            else "Updated " + now_text(when)
            if when
            else "Ready to check"
        )
        count = len(catalog.get("projects", []))
        chats = len(catalog.get("threads", []))
        self.activity.setText(
            profile
            + "   ·   "
            + text
            + f"   ·   {count} named project"
            + ("" if count == 1 else "s")
            + f"   ·   {chats} chat"
            + ("" if chats == 1 else "s")
        )
        if self.status.text() == "Checking local profiles…":
            if when != getattr(self, "prior_scan", None):
                self.notice("Local profiles checked")
            elif not state["scanning"] and state.get("catalogErrors", {}).get(profile):
                self.notice("Could not refresh this profile")
        self.now.setEnabled(not state["scanning"] and self.profiles.currentData() == self.profile)
        if (
            state["revision"] != getattr(self, "revision", None)
            and not self.working
            and not self.project.view().isVisible()
            and not self.profiles.view().isVisible()
        ):
            self.revision = state["revision"]
            self.reload_projects(self.project.currentData())

    def toggle_live(self, checked):
        try:
            edit_library(self.ws, self.profile, lambda d: d.update(liveLocal=checked))
            self.ws.scan.set()
            self.notice(
                "Quick updates enabled" if checked else "Quick updates off. Routine discovery still runs."
            )
        except (ValueError, OSError) as exc:
            self.live.setChecked(not checked)
            self.fail(exc)

    def toggle_sharing(self, checked):
        if checked and not message(
            self,
            "Share future chat changes?",
            "Renaming a saved chat, assigning it to a named project or unlinking it here will update "
            "the same chat in " + self.profile + ". Earlier labels, collections and pins remain local. "
            "If another app changes the chat first, review your local edit in Sync.",
            "Share changes",
        ):
            self.share_edits.setChecked(False)
            return
        try:
            enable_sharing(self.ws, self.profile, checked)
            self.error.hide()
            self.notice("Future edits will be shared" if checked else "New edits will stay local")
        except (ValueError, OSError) as exc:
            self.share_edits.setChecked(not checked)
            self.fail(exc)

    def rescan(self):
        self.prior_scan = self.home.state.get("syncedAt", {}).get(self.profile)
        self.ws.sync_now()
        self.now.setEnabled(False)
        self.notice("Checking local profiles…")
        self.error.hide()

    def update_project(self, *_):
        project = self.projects.get(self.project.currentData())
        if self.project.currentData() != getattr(self, "sharing_project", None):
            self.sharing_project = self.project.currentData()
            self.include_chat.setChecked(False)
            self.include_notes.setChecked(False)
        added = bool(project and project.get("tracked"))
        self.promote.setVisible(added)
        self.link_info.setText(
            "Link this added folder and its idle chats as a named project."
            if added
            else "This named project already uses the local Codex profile."
            if project
            else "Create a project to share a folder."
        )
        thread = self.ws.chat.thread
        changes = pending_edits(self.ws, self.profile, thread)
        self.publish.setVisible(bool(changes))
        self.changes.setText(
            (
                "A local name or project assignment is ready to review."
                if changes
                else "Saved messages already use the local thread. No pending name or project edits."
            )
            if thread
            else "Open a saved conversation in Chat to share local name or project edits."
        )
        if self.pages.currentIndex() == 2:
            self.display_brief()

    def link_project(self):
        project = self.projects.get(self.project.currentData())
        if not project or not project.get("tracked"):
            return
        info = (
            project["name"]
            + "\n"
            + project["roots"][0]
            + "\n\nCreate a named project in "
            + self.profile
            + f" and attach {len(linkable(project))} unassigned, idle chats. This keeps each original folder, "
            "checklist, notes, queue and allowance. Other clients using this profile will see the project."
        )
        if message(self, "Link this folder to Codex?", info, "Link project"):
            self.work(lambda: link_folder(self.ws, project, self.request_id), self.linked)

    def linked(self, key):
        self.request_id = str(uuid4())
        self.reload_projects(key)
        self.home.dashboard.open_project(key)
        self.notice("Project linked to " + self.profile)

    def push(self):
        thread = self.ws.chat.thread
        edits = pending_edits(self.ws, self.profile, thread)
        if not edits:
            return
        if edits.get("projectId", "").startswith("folder/"):
            self.fail("Use Link folder to Codex for this added folder before updating the chat.")
            return
        info = ["Chat   ·   " + self.ws.chat.title]
        if "name" in edits:
            info.append("New name   ·   " + edits["name"])
        if "projectId" in edits:
            name = next(
                (p["name"] for p in self.projects.values() if assignment(p) == edits["projectId"]), None
            )
            if edits["projectId"] and not name:
                self.fail("This project is hidden or missing. Restore it or review the chat assignment.")
                return
            info.append("Project   ·   " + (name or "Unlink from project"))
        info.append(
            "\nThis updates the same saved chat in "
            + self.profile
            + ". Its folder and allowance stay unchanged."
        )
        if message(self, "Update this chat in Codex?", "\n".join(info), "Update chat"):
            self.work(lambda: publish_chat(self.ws, self.profile, thread, edits), self.published)

    def published(self, _):
        self.reload_projects(self.project.currentData())
        self.notice("Saved chat updated in Codex")

    def transfer_page(self):
        body = self.page(
            "ChatGPT conversation files",
            "Open a ChatGPT export or paste a reply. Review the text, then attach it to your current draft "
            "or start a new chat. Your online history stays unchanged.",
        )
        self.choose_import = button("Open ZIP or JSON…", self.open_export, "compact")
        self.paste = button("Paste reply", self.paste_reply, "compact")
        body.addLayout(
            row(
                self.choose_import,
                self.paste,
                1,
                button("How to export", lambda: QDesktopServices.openUrl(QUrl(EXPORT_HELP)), "link"),
            )
        )
        self.visited_exports = False
        self.source_file = ""
        self.remembered_export = library(self.ws.settings, self.profile).get("exportFile", "")
        self.export_name = label("", "muted")
        self.reload_file = button(
            "Refresh file", lambda: self.load_file(self.remembered_export or self.source_file), "compact"
        )
        self.remember_file = button("Remember file…", self.remember_source, "compact")
        self.forget_file = button("Forget file", self.forget_source, "link")
        body.addLayout(row((self.export_name, 1), self.remember_file, self.reload_file, self.forget_file))
        self.file_controls()
        self.search = line("Find a conversation by title")
        self.search.textChanged.connect(self.filter_chats)
        self.conversations = Combo("Exported conversations")
        self.conversations.currentIndexChanged.connect(self.preview)
        body.addLayout(row((self.search, 2), (self.conversations, 3)))
        self.preview_text = text_area("Preview the text that will accompany your next message.", read=True)
        self.preview_text.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.preview_text.setMinimumHeight(98)
        body.addWidget(self.preview_text, 1)
        self.resume = button("Continue in new chat", self.continue_chat, "primary")
        self.attach_to_draft = button("Attach to current chat", self.attach_conversation, "compact")
        self.attach_to_draft.setEnabled(False)
        self.resume.setEnabled(False)
        body.addLayout(
            row(
                (label("Only the previewed text will be included.", "muted", wrap=True), 1),
                self.attach_to_draft,
                self.resume,
            )
        )
        body.addWidget(label("Back to ChatGPT", "subhead"))
        body.addLayout(
            row(
                button("Copy open chat", self.copy_current, "compact"),
                (
                    label(
                        "Paste it into ChatGPT, or use Project brief to save a file you can attach.",
                        "muted",
                        wrap=True,
                    ),
                    1,
                ),
            )
        )

    def open_export(self):
        filename, _ = QFileDialog.getOpenFileName(
            self, "Open ChatGPT conversation export", str(HOME), "Chat exports (*.zip *.json)"
        )
        if filename:
            self.load_file(filename)

    def load_file(self, filename):
        if not filename:
            return
        self.imported = []
        self.source_file = ""
        self.filter_chats()
        self.file_controls()
        self.work(lambda: read_export(filename), lambda result: self.loaded(result, filename))

    def file_controls(self):
        path = self.source_file or self.remembered_export
        saved = bool(self.remembered_export)
        same = path == self.remembered_export
        self.export_name.setVisible(bool(path))
        self.reload_file.setVisible(bool(path and (same or not saved)))
        self.remember_file.setVisible(bool(self.source_file and not same))
        self.remember_file.setText("Remember this instead…" if saved else "Remember file…")
        self.reload_file.setText("Reopen file" if self.imported and not self.source_file else "Refresh file")
        self.forget_file.setVisible(saved)
        self.forget_file.setToolTip("Forget the saved path for this profile\n" + self.remembered_export)
        if path:
            clipped(
                self.export_name, ("Remembered   ·   " if same else "Opened   ·   ") + Path(path).name, path
            )

    def remember_source(self):
        filename = self.source_file
        if not filename or not message(
            self,
            "Remember this export?",
            filename
            + "\n\nSave this file location for "
            + self.profile
            + ". Opening ChatGPT files will reread it. Replace the file with a newer export to "
            "see updated conversations. This leaves the original files and online history unchanged.",
            "Remember location",
        ):
            return
        try:
            edit_library(self.ws, self.profile, lambda data: data.update(exportFile=filename))
            self.remembered_export = filename
            self.file_controls()
            self.error.hide()
            self.notice("File location saved in this profile")
        except (ValueError, OSError) as exc:
            self.fail(exc)

    def forget_source(self):
        try:
            edit_library(self.ws, self.profile, lambda data: data.pop("exportFile", None))
            if self.source_file == self.remembered_export:
                self.imported = []
                self.source_file = ""
                self.filter_chats()
            self.remembered_export = ""
            self.file_controls()
            self.error.hide()
            self.notice("File location forgotten. The original file is unchanged.")
        except (ValueError, OSError) as exc:
            self.fail(exc)

    def paste_reply(self):
        raw = QApplication.clipboard().text().strip()
        if not raw or len(raw) > 4 * 1024 * 1024:
            self.fail("Copy a text reply of up to 4 MB first.")
            return
        self.error.hide()
        self.loaded(([Imported("Pasted reply", (("ChatGPT", scrub(raw)),))], 0))

    def loaded(self, result, filename=""):
        self.source_file = str(filename)
        self.imported, skipped = result
        self.file_controls()
        self.search.clear()
        self.filter_chats()
        self.notice(f"Loaded {len(self.imported)}   ·   Skipped {skipped}   ·   Nothing sent")

    def filter_chats(self, *_):
        query = self.search.text().strip().casefold()
        self.conversations.fill(
            [
                (i, item.title, f"{len(item.rows)} messages   ·   " + now_text(item.saved))
                for i, item in enumerate(self.imported)
                if query in item.title.casefold()
            ]
        )
        self.preview()

    def preview(self, *_):
        idx = self.conversations.currentData()
        self.resume.setEnabled(idx is not None)
        self.attach_to_draft.setEnabled(idx is not None)
        self.preview_text.setPlainText(self.imported[idx].excerpt() if idx is not None else "")

    def attach_conversation(self):
        idx = self.conversations.currentData()
        chat = self.ws.chat
        if (
            idx is None
            or chat.ident != self.ident
            or chat.busy
            or chat.loading
            or chat.failed
            or self.ws.media
            or self.home.chat.reading_files
            or self.ws.account_changed
        ):
            self.fail("Choose an available conversation and finish reading files before attaching.")
            return
        try:
            self.home.chat.add_files([Attachment("ChatGPT conversation.md", text=self.imported[idx].excerpt())])
        except ValueError as exc:
            self.fail(exc)
            return
        self.home.go(3)
        self.accept()
        self.home.chat.prompt.setFocus()
        self.home.note("Attached the preview as reference text. Review it under Files before sending.")

    def continue_chat(self):
        idx = self.conversations.currentData()
        if idx is None or self.ws.chat.busy or self.ws.chat.ident != self.ident or self.ws.media:
            self.fail("Wait for the current reply and reopen Sync.")
            return
        self.home.go(3)
        self.home.chat.continue_copy(self.imported[idx])
        self.accept()
        self.home.note("Review the imported conversation. Send only when ready.")

    def copy_current(self):
        if not load_full(self.home):
            self.fail("Load the full conversation before copying.")
            return
        try:
            text = conversation_text(self.ws.chat)
        except ValueError as exc:
            self.fail(exc)
            return
        if message(
            self,
            "Copy this conversation?",
            self.ws.chat.title
            + "\n\nMessage text can contain private information. Clipboard history may retain it. "
            "Paste it into the intended ChatGPT chat when ready.",
            "Copy text",
        ):
            QApplication.clipboard().setText(text)
            self.error.hide()
            self.notice("Conversation copied")

    def brief_page(self):
        body = self.page(
            "Share a project brief",
            "Save a Markdown file for ChatGPT, or keep a live copy in the project folder for local apps. "
            "Review edits before bringing checklists and notes back into Custom Codex.",
        )
        self.include_notes = QCheckBox("Include project notes")
        self.include_notes.clicked.connect(self.display_brief)
        self.include_chat = QCheckBox("Include open chat in saved copy")
        self.include_chat.clicked.connect(self.display_brief)
        body.addLayout(row(self.include_notes, self.include_chat, 1))
        self.brief = text_area("Select a project to preview the brief", read=True)
        self.brief.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.brief.setMinimumHeight(115)
        body.addWidget(self.brief, 1)
        self.link_state = label("", "muted", wrap=True)
        body.addWidget(self.link_state)
        self.save_copy = button("Save copy…", self.save_brief, "compact")
        self.edits = button("Review edits…", self.review_edits, "compact")
        self.live_brief = button("Link live brief…", self.toggle_link, "compact")
        self.resume_links = button("Resume briefs", self.unpause, "compact")
        body.addLayout(row(self.save_copy, self.edits, 1, self.resume_links, self.live_brief))

    def display_brief(self, *_):
        project = self.projects.get(self.project.currentData())
        key = project["key"] if project else ""
        active = self.ws.settings.get("briefs", {}).get(key)
        self.live_brief.setText("Unlink brief" if active else "Link live brief…")
        self.live_brief.setEnabled(
            bool(active or (project and project["roots"] and not self.include_chat.isChecked()))
        )
        self.resume_links.setVisible(bool(active and self.ws.briefs_paused))
        self.include_notes.setEnabled(bool(project and not active))
        if active:
            self.include_notes.setChecked(active["notes"])
        self.include_chat.setEnabled(bool(project and self.ws.chat.messages))
        self.edits.setEnabled(bool(project))
        self.save_copy.setEnabled(bool(project))
        if not project:
            self.brief.clear()
            self.link_state.setText("Choose a project in the active profile first.")
            return
        try:
            text = brief.make_brief(project, self.ws.settings, self.include_notes.isChecked())
            if self.include_chat.isChecked():
                if self.ws.chat.project != assignment(project):
                    raise ValueError("Choose the project that owns the open chat to include its messages.")
                text += "\n---\n\n" + conversation_text(self.ws.chat)
        except ValueError as exc:
            self.brief.clear()
            self.save_copy.setEnabled(False)
            self.live_brief.setEnabled(bool(active))
            self.link_state.setText(str(exc))
            return
        if self.brief.toPlainText() != text:
            self.brief.setPlainText(text)
        if active:
            state = self.ws.brief_errors.get(key) or (
                "Paused by Stop all"
                if self.ws.briefs_paused
                else "Live brief linked   ·   Excludes the chat transcript"
            )
            self.link_state.setText(state + "\n" + active["path"])
        else:
            self.link_state.setText(
                "The preview is plain text. Review it before sharing. Live briefs update "
                "on local scans and include chat titles only."
            )

    def save_brief(self):
        project = self.projects.get(self.project.currentData())
        if not project or not self.brief.toPlainText():
            return
        name, _ = QFileDialog.getSaveFileName(
            self, "Save a project brief", str(HOME / "Project brief.md"), "Markdown (*.md)"
        )
        if not name:
            return
        path = Path(name)
        if path.suffix.lower() != ".md":
            path = Path(name + ".md")
            if path.exists() and not message(self, "Replace this file?", str(path), "Replace", True):
                return
        try:
            if any(
                Path(item["path"]) == path.resolve() for item in self.ws.settings.get("briefs", {}).values()
            ):
                raise ValueError("Choose a different name for a copy of a live brief.")
            save_bytes(str(path), self.brief.toPlainText().encode("utf8"))
            self.error.hide()
            self.notice("Saved " + path.name + "   ·   Ready to attach in ChatGPT")
        except (ValueError, OSError) as exc:
            self.fail(exc)

    def review_edits(self):
        project = self.projects.get(self.project.currentData())
        if not project:
            return
        start = project["roots"][0] if project["roots"] else str(HOME)
        linked = self.ws.settings.get("briefs", {}).get(project["key"], {})
        name, _ = QFileDialog.getOpenFileName(
            self, "Review project edits", linked.get("path", start), "Markdown (*.md)"
        )
        if not name:
            return
        try:
            dialog = ReviewEdits(self, project, Path(name))
            if dialog.exec():
                self.reload_projects(project["key"])
                self.notice(
                    "Backed up to " + dialog.backup.name
                    if dialog.backup
                    else "Saved the reviewed project changes"
                )
            dialog.deleteLater()
        except (ValueError, OSError) as exc:
            self.fail(exc)

    def unpause(self):
        with self.ws.lock:
            self.ws.briefs_paused = False
            self.ws.scan.set()
        self.display_brief()

    def toggle_link(self):
        key = self.project.currentData()
        project = self.projects.get(key)
        if not project:
            return
        self.error.hide()
        try:
            if key in self.ws.settings.get("briefs", {}):
                brief.unlink(self.ws, self.profile, key)
                self.notice("Updates stopped. The file stays on disk.")
            else:
                folder = project["roots"][0]
                if self.include_chat.isChecked():
                    raise ValueError("Live briefs exclude chat transcripts.")
                if not message(
                    self,
                    "Keep a live project brief?",
                    str(Path(folder) / brief.NAME) + "\n\nCreate the preview in this folder as plain text. "
                    "Anyone with folder access may see it, including through Git or cloud sync. "
                    "It updates on local scans while this profile is active, including after reopening. "
                    "Edits outside Custom Codex pause updates. Unlink to stop.",
                    "Link live brief",
                ):
                    return
                brief.link(
                    self.ws, self.profile, key, folder, self.include_notes.isChecked(), self.brief.toPlainText()
                )
                self.notice("Linked " + brief.NAME)
            self.display_brief()
        except (ValueError, OSError) as exc:
            self.fail(exc)
