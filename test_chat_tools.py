"""Real Qt widgets, private test workspace, fixture credentials and local-only responses."""
from base64 import b64encode
import json
import os
import time
import unittest
from unittest.mock import Mock, patch

import test_native as native
from test_features import PNG, PASS
from attachments import Attachment
from chat_context import note_values
from speech import recording


@unittest.skipUnless(os.environ.get("CC_TEST_QT") == "1", "Requires disposable Qt display")
class ChatTools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        native.NativeTests.setUpClass()

    def setUp(self):
        obj = native.NativeTests()
        self.addCleanup(obj.doCleanups)
        obj.setUp()
        self.pump, self.win, self.home, self.ws = obj.pump, obj.win, obj.home, obj.ws
        self.path, self.profile, self.folder = obj.path, obj.profile, str(obj.folder)
        self.page = self.home.chat
        self.ws.settings["enabled"] = False
        self.home.go(3)
        self.home.refresh()
        self.pump()

    def wait(self, condition, seconds=12):
        until = time.monotonic() + seconds
        while not condition() and time.monotonic() < until:
            self.pump()
            time.sleep(.02)
        self.pump()
        self.assertTrue(condition())

    def fixture(self):
        self.ws.chat.reset(self.folder, "thread", "Saved chat", "a")
        self.ws.chat.messages = [("You", "Example"), ("Codex", "Answer")]
        self.home.refresh()
        self.pump()

    def box(self, cls, *args):
        d = cls(self.home, *args)
        self.addCleanup(d.deleteLater)
        self.addCleanup(d.reject)
        d.show()
        self.pump()
        return d

    def test_focus_and_modes_keep_controls_visible(self):
        p = self.page
        self.win.resize(980,620)
        self.pump()
        self.assertEqual(p.mode.currentData(), "assistant")
        before = p.log.height()
        p.focus.click()
        self.pump()
        self.assertFalse(self.home.metrics.isVisible() or p.folder.isVisible())
        self.assertGreater(p.log.height(), before+70)
        self.assertTrue(p.payment.isVisible())
        self.home.go(0)
        self.pump()
        self.assertTrue(self.home.metrics.isVisible())
        self.home.go(3)
        p.focus.click()
        p.project.select("a")
        self.assertEqual(p.mode.currentData(), "development")
        self.ws.access["input"] = True
        self.home.refresh()
        p.mode.select("desktop")
        self.assertTrue(p.pc.isChecked())
        p.mode.select("research")
        self.assertFalse(p.pc.isChecked())
        p.prompt.setPlainText("Research this")
        p.send.click()
        self.assertEqual(self.ws.active.job["chatMode"], "research")
        self.assertFalse(self.ws.active.job["pc"])
        self.assertFalse(self.ws.jobs)

    def test_desktop_one_turn_reverts(self):
        self.ws.access["screen"] = True
        self.home.refresh()
        p = self.page
        p.mode.select("desktop")
        p.prompt.setPlainText("Check the visible window")
        p.send.click()
        self.assertTrue(self.ws.active.job["pc"])
        self.assertFalse(p.pc.isChecked())
        self.assertEqual(p.mode.currentData(), "assistant")

    def test_paste_image_drop_file_review_remove_and_restore(self):
        from PySide6.QtCore import QMimeData, QUrl
        from PySide6.QtGui import QImage
        from chat_tools_ui import FileReview
        page = self.page
        sample = self.path / "sample.txt"
        sample.write_text("Initial content")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(sample))])
        page.prompt.insertFromMimeData(mime)
        self.wait(lambda: not page.reading_files)
        self.assertEqual(page.files[0].text,"Initial content")
        sample.write_text("Changed content")
        image = QMimeData()
        image.setImageData(QImage.fromData(PNG))
        page.prompt.insertFromMimeData(image)
        self.assertEqual(len(page.files), 2)
        d = self.box(FileReview)
        self.assertEqual(d.text.toPlainText(),"Initial content")
        d.items.setCurrentRow(1)
        self.assertTrue(d.image.isVisible())
        d.remove.click()
        self.assertEqual(len(page.files), 1)
        d.accept()
        page.prompt.setPlainText("Review")
        page.send.click()
        self.assertEqual(self.ws.active.job["attachments"][0].text, "Initial content")
        self.assertFalse(page.files)
        self.ws.stop_message()
        self.ws.active.execute()
        self.home.refresh()
        self.assertEqual(page.prompt.toPlainText(), "Review")
        self.assertEqual(page.files[0].name, "sample.txt")
        self.assertNotIn("Initial content", self.ws.file.read_text())

    def test_cancelled_file_reader_cannot_cross_chats(self):
        page = self.page
        previous = page.ident
        page.project.select("a")
        page.got_files(previous, [Attachment("private.txt", text="private")])
        self.assertFalse(page.files)
        page.add_files([Attachment("local.txt",text="local context")])
        page.select(thread="thread")
        self.assertFalse(page.files)
        page.select(self.folder)
        self.assertEqual(page.files[0].name, "local.txt")

    def test_memory_controls_in_both_views(self):
        from chat_tools_ui import Notebook
        p = self.page
        p.project.select("a")
        d = self.box(Notebook)
        d.personal.setPlainText("Brief")
        d.project.setPlainText("Build 10\nUpdate the guide.")
        d.use_project.setChecked(True)
        d.save_btn.click()
        self.home.refresh()
        self.assertIn("Project notes", p.memory.toolTip())
        self.assertEqual(note_values(self.ws.settings, self.profile, "project/a"), ("Brief", "Build 10\nUpdate the guide."))
        target = next(t for t in self.home.dashboard.projects if t.get("projectId") == "a")
        other = self.box(Notebook, target)
        self.assertTrue(other.use_project.isChecked())
        self.assertFalse(other.use_personal.isChecked())
        other.project.clear()
        other.save_btn.click()
        p.project.select("b")
        self.assertNotIn("Project notes", p.memory.toolTip())

    def test_inbox_filters_and_restore(self):
        from chat_tools_ui import ChatLabel
        self.fixture()
        p = self.page
        d = self.box(ChatLabel, p.rows[0])
        d.name.setText("QA label")
        d.collection.setText("New release")
        d.save_btn.click()
        p.update_metadata("thread", pinned=True)
        p.filter.select("pinned")
        self.assertTrue(p.chats.item(0).text().startswith("★  QA label"))
        p.filter.select("group/New release")
        self.assertEqual(p.chats.count(),1)
        p.update_metadata("thread", archived=True)
        self.assertEqual(p.chats.count(),0)
        p.filter.select("archived")
        self.assertEqual(p.chats.count(),1)
        p.update_metadata("thread", archived=False)
        p.filter.select("all")
        self.assertEqual(p.chats.count(),1)
        self.assertEqual(p.title.text(), "QA label")
        self.assertEqual(self.ws.threads[0]["title"], "Saved chat")

    def test_export_all_pages_json_and_markdown(self):
        from chat_tools_ui import export_chat
        self.fixture()
        c = self.ws.chat
        c.cursor = "more"
        def load(older=False):
            self.assertTrue(older)
            c.cursor = None
            c.messages.insert(0, ("You", "Oldest message"))
        for ext in ("json", "md"):
            path = self.path / ("chat." + ext)
            with patch("chat_tools_ui.QFileDialog.getSaveFileName", return_value=(str(path),ext)), \
                    patch.object(c, "select", side_effect=load):
                export_chat(self.home)
            data = path.read_text(encoding="utf8")
            self.assertIn("Oldest message", data)
            self.assertIn("Answer",data)
            self.assertNotIn(self.folder, data)
            if ext == "json":
                self.assertEqual(len(json.loads(data)["messages"]), 3)

    def test_click_links_never_automatically_opens_browser(self):
        from PySide6.QtCore import QUrl
        self.fixture()
        p = self.page
        with patch("chat_ui.QDesktopServices.openUrl",return_value=True) as visit, patch("chat_ui.message") as accept:
            self.ws.chat.messages.append(("Codex", "[Source](https://example.org/)"))
            self.home.refresh()
            p.visit(QUrl("file:///local"))
            visit.assert_not_called()
            accept.assert_not_called()
            accept.return_value = False
            p.log.anchorClicked.emit(QUrl("https://example.org/"))
            visit.assert_not_called()
            accept.return_value = True
            p.log.anchorClicked.emit(QUrl("https://example.org/"))
            visit.assert_called_once()

    def test_sync_dialog_encrypt_preview_resume_and_lock(self):
        from chat_tools_ui import SyncDialog
        self.fixture()
        folder = self.path / "shared"
        folder.mkdir()
        d = self.box(SyncDialog)
        d.path.setText(str(folder))
        d.password.setText(PASS)
        d.connect_btn.click()
        self.wait(lambda: not d.working)
        self.assertFalse(d.password.text())
        with patch("chat_tools_ui.message", return_value=True):
            d.publish.click()
            self.wait(lambda: not d.working)
            self.assertIn("Answer", d.text.toPlainText())
            self.assertTrue(d.continue_btn.isEnabled())
            d.continue_btn.click()
        self.assertIsNotNone(self.ws.chat.origin)
        self.assertIn("Answer", self.page.log.toPlainText())
        self.assertFalse(self.ws.jobs or self.ws.active or self.ws.chat.folder)
        self.assertEqual(self.page.payment.currentData(), "codex")
        self.home.toggle_queue("Stop all")
        self.assertFalse(self.ws.sync.vault)
        self.assertNotIn(PASS, self.ws.file.read_text())

    def test_image_review_decline_generate_edit_attach_and_save(self):
        from media_ui import Images
        self.ws._project_key = "sk-test-debit"
        d = self.box(Images)
        self.assertFalse(d.create.isEnabled())
        d.prompt.setPlainText("Create a sample image")
        saved = self.path / "output.png"
        with (patch("media_ui.message", return_value=False) as confirm,
              patch("media_api.Codex"), patch("media_api.matches", return_value=True),
              patch("media_api.HTTPSConnection") as conn, patch("media_api.verified_context"),
              patch("media_ui.QFileDialog.getSaveFileName", return_value=(str(saved), "PNG"))):
            d.create.click()
            confirm.assert_called_once()
            conn.assert_not_called()
            self.assertFalse(d.working or self.ws.media)
            confirm.return_value = True
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({"data":[{"b64_json":b64encode(PNG).decode()}]}).encode()
            d.create.click()
            self.wait(lambda: not d.working)
            self.assertTrue(d.result)
            d.download.click()
            self.assertEqual(saved.read_bytes(),d.result)
            d.edit.click()
            d.prompt.setPlainText("Edit the sample")
            d.create.click()
            self.wait(lambda: not d.working)
            self.assertEqual(conn.return_value.request.call_args.args[1], "/v1/images/edits")
            d.attach.click()
            self.assertEqual(self.page.files[0].image, saved.read_bytes())
            self.assertEqual(confirm.call_count, 3)
            self.assertFalse(self.ws.jobs or self.ws.chat.busy)

    def test_voice_transcription_stays_in_draft_and_readback(self):
        from media_ui import Voice
        self.ws._project_key = "sk-test-debit"
        d = self.box(Voice)
        d.auto.click()
        d.audio = recording(bytes(32000))
        d.update_controls()
        self.page.prompt.setPlainText("Already typed")
        with (patch("media_ui.message", return_value=True), patch("media_api.Codex"),
              patch("media_api.matches", return_value=True), patch("media_api.HTTPSConnection") as conn,
              patch("media_api.verified_context")):
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"text":"Voice draft"}'
            d.transcribe.click()
            self.wait(lambda: not d.working)
        self.assertEqual(self.page.prompt.toPlainText(), "Already typed\nVoice draft")
        self.assertFalse(self.ws.active or self.ws.media or self.ws.jobs)
        with patch.object(self.page.speaker, "start") as speaker:
            self.page.send.click()
            self.ws.chat.busy = False
            self.ws.chat.note = ""
            self.ws.chat.pending = ""
            self.ws.chat.messages = [("Codex","A reply")]
            self.ws.active = None
            self.home.refresh()
            self.home.refresh()
            speaker.assert_called_once_with("A reply")
            self.page.new.click()
            self.assertFalse(self.page.speaker.enabled)

    def test_voice_stops_recording_when_dialog_closes(self):
        from media_ui import Voice
        d = self.box(Voice)
        with patch("miniaudio.CaptureDevice", return_value=Mock(backend="virtual")) as dev:
            d.record_btn.click()
            self.assertIn("Microphone on", d.status.text())
            d.reject()
            dev.return_value.close.assert_called_once()
            self.assertFalse(d.recorder.device)

    def test_auto_update_can_install_on_next_open_without_touching_jobs(self):
        from nacl.signing import SigningKey
        from updates_ui import UpdateDialog
        import updates
        key = SigningKey.generate()
        pub = bytes(key.verify_key).hex()
        source = self.path / "updates"
        source.mkdir()
        client = updates.Updates(self.path / "private", "2.7.0")
        files = {name:b"# sample" for name in updates.REQUIRED}
        files["locations.py"] = b'VERSION = "2.7.1"'
        files["update_key.py"] = f'VERIFY_KEY = "{pub}"'.encode()
        (source/"Custom-Codex-2.7.1-Update.zip").write_bytes(updates.pack("2.7.1", files, key))
        with patch("updates_ui.updater", return_value=client), patch("updates.VERIFY_KEY",pub):
            d = self.box(UpdateDialog)
            self.assertFalse(d.auto.isChecked())
            d.source.select("folder")
            d.folder.setText(str(source))
            d.auto.click()
            d.save_btn.click()
            self.wait(lambda: not self.win.updates.running)
            self.assertEqual(client.activate()[0], "2.7.1")
            check = self.box(UpdateDialog)
            with patch("updates_ui.message",return_value=True):
                check.rollback.click()
            self.assertFalse(client.settings()[1])
            self.assertIsNone(client.activate())
            self.assertFalse(self.ws.settings["enabled"] or self.ws.jobs)
