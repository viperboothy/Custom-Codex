"""Reviewed local context, saved excerpts, skills and handoff regression coverage."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os
import unittest

import chat_context
import local_context as local
import test_chat_tools


class LocalReferences(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.inside = self.root / "work"
        self.inside.mkdir()
        self.outside = self.root / "other.txt"
        self.outside.write_text("private")
        (self.inside / "ok.md").write_text("Hello")

    def test_paths_are_inert_until_selected_and_resolved_in_project_only(self):
        refs = [("src/one.py:33", 33),("two.md#L1",1), ("src%20test/main.c#L18-L23", 18),
                ("main.c:2:12",2), ("src/foo.js",1)]
        with patch.object(Path, "stat", side_effect=AssertionError("rendering must not read")):
            for ref, number in refs:
                self.assertEqual(local.decode_link(local.file_link(ref))[1],number)
        self.assertIsNone(local.decode_link("cc-file://///a"))
        for bad in ("file:///project/file.py","../ok.md","%2e%2e/file.py","https://example.org/doc.pdf",
                    ".env", "src/.cache/test.py", "password.pem", "auth.json", "//other/share/a.py",
                    "javascript:whatever.js", "host:stream.py","src/__\n.md",r"\\host\share\a.md"):
            self.assertFalse(local.file_link(bad),bad)
        for name in (self.outside, "../other.txt", f"{self.inside}/../other.txt", "auth.json"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    local.attachment(self.inside, name)
        self.assertEqual(local.attachment(self.inside, "ok.md").text,"Hello")

    def test_long_file_keeps_line_and_only_exposes_reviewed_excerpt(self):
        value = "\r\n".join("Source line " + str(i) for i in range(1,12001))
        (self.inside/"large.py").write_bytes(value.encode())
        for index in (1,5800,11980,12000):
            item, first, total = local.line_excerpt(self.inside,"large.py",index)
            self.assertEqual(total,12000)
            self.assertLessEqual(len(item.text),80000)
            self.assertEqual(item.text.splitlines()[index-first],f"Source line {index}")

    def test_local_listing_and_link_refusal(self):
        for name in (".private","node_modules",".git","auth.json","data"):
            p = self.inside / name
            p.mkdir()
            (p / "leaf.dat").write_text("text")
        try:
            (self.inside / "escape.md").symlink_to(self.outside)
            (self.inside / "escape").symlink_to(self.root, target_is_directory=True)
        except OSError:
            self.skipTest("No symlink creation permission")
        for name in ("escape.md","escape/other.txt"):
            with self.assertRaises(ValueError):
                local.snapshot(self.inside, name)
        self.assertEqual({n for n, _ in local.project_items(self.inside)},
                         {"ok.md","data",str(Path("data/leaf.dat"))})
        item = local.folder_listing(self.inside,"data")
        self.assertIn("leaf.dat", item.text)
        self.assertNotIn("text",item.text)

    def test_discovery_and_choose_one_resource_never_execute_code(self):
        folder = self.inside / ".agents/skills/foo"
        (folder/"scripts").mkdir(parents=True)
        (folder/"SKILL.md").write_text("Run the local check only when authorised.")
        (folder/"scripts/check.py").write_text("raise SystemExit('This must never run!')")
        skill, = local.discover(self.inside)
        self.assertEqual(skill.name,"foo")
        self.assertIn("Run the local", local.load_skill(self.inside,skill).text)
        self.assertIn("raise SystemExit", local.load_skill(self.inside,skill,skill.resources[0]).text)
        with self.assertRaises(ValueError):
            local.load_skill(self.inside,skill,"../../escape.py")
        with self.assertRaises(ValueError):
            local.attachment(self.inside,skill.source)


@unittest.skipUnless(os.getenv("CC_TEST_QT")=="1", "Private Qt display required")
class Reviews(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_chat_tools.ChatTools.setUpClass()

    def setUp(self):
        t = self.t = test_chat_tools.ChatTools()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.p, self.home, self.ws, self.pump = t.page, t.home, t.ws, t.pump
        self.folder = Path(t.folder)
        self.box = t.box
        t.win.resize(980,620)
        t.fixture()
        self.c = self.ws.chat

    def test_chat_refs_close_without_attach_and_copy_snapshot_only(self):
        from context_ui import FileViewer
        from chat_ui import inline
        from PySide6.QtWidgets import QApplication
        path = self.folder / "sample file.txt"
        path.write_text("one\ntwo\nthree")
        for raw in ("[line](sample%20file.txt#L2)", "\x60sample file.txt:2\x60", "See foo.py:2."):
            self.assertIn('href="cc-file:/', inline(raw))
        self.assertNotIn("cc-file:", inline("[bad](file:///etc/x.txt)"))
        d = self.box(FileViewer,"sample file.txt",2)
        self.t.wait(lambda: not d.working)
        self.assertEqual(d.source.editor.textCursor().selectedText(),"two")
        self.assertFalse(self.p.files)
        d.copy_path()
        self.assertEqual(QApplication.clipboard().text(),str(path))
        path.write_text("different text")
        d.apply()
        self.assertEqual(self.p.files[0].text,"one\ntwo\nthree")
        d = self.box(FileViewer,"../private.txt",1)
        self.t.wait(lambda: not d.working)
        self.assertFalse(d.save_btn.isEnabled())
        self.assertTrue(d.error.text())

    def test_picker_search_only_shows_current_profile_and_attaches_after_review(self):
        from context_ui import Mentions, token, library_items
        (self.folder / "apple.py").write_text("print(42)")
        self.p.rows.append(dict(profile="other",title="secret",id="f",request="other profile"))
        self.home.state["jobs"].append({"profile":"other","title":"private task"})
        self.assertNotIn("secret",str(library_items(self.p)))
        self.assertNotIn("private task",str(library_items(self.p)))
        self.home.state["jobs"].pop()
        self.p.rows.pop()
        self.p.prompt.setPlainText("hello joe@site.com")
        self.p.prompt.moveCursor(self.p.prompt.textCursor().MoveOperation.End)
        self.assertIsNone(token(self.p.prompt))
        self.p.prompt.insertPlainText(" @app")
        mark = token(self.p.prompt)
        self.assertEqual(mark[1], "app")
        d = self.box(Mentions,None,mark)
        self.t.wait(lambda: not d.working)
        d.query.setText("apple")
        self.assertEqual(len(d.visible_items),1)
        self.assertFalse(d.save_btn.isEnabled())
        d.results.setCurrentRow(0)
        self.t.wait(lambda: not d.working)
        self.assertEqual(d.source.item.text,"print(42)")
        self.assertFalse(self.p.files)
        d.save_btn.click()
        self.assertEqual(self.p.files[0].name,"apple.py")
        self.assertTrue(self.p.prompt.toPlainText().endswith("@apple.py "))
        self.assertFalse(self.ws.active)

    def test_mention_keyboard_reviews_or_dismisses_without_sending_or_inserting_line(self):
        from context_ui import Mentions
        from PySide6.QtCore import Qt, QEvent
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QApplication
        (self.folder / "abcwidget.py").write_text("print(123)")
        p = self.p
        self.t.win.activateWindow()
        p.prompt.setFocus()
        self.pump()
        with patch.object(p, "submit") as submit, patch.object(p.home, "dialog") as review:
            for key in (Qt.Key.Key_Return, Qt.Key.Key_Escape, Qt.Key.Key_Tab, Qt.Key.Key_Enter):
                p.prompt.clear()
                p.prompt.insertPlainText("See @abcwid")
                pop = p.completion.popup.popup()
                self.t.wait(pop.isVisible, 3)
                event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
                QApplication.sendEvent(pop, event)
                self.pump()
                self.assertEqual(p.prompt.toPlainText(), "See @abcwid")
                self.assertFalse(pop.isVisible() or p.files)
                submit.assert_not_called()
                if key == Qt.Key.Key_Escape:
                    review.assert_not_called()
                    p.completion.suggest()
                    self.assertFalse(pop.isVisible())
                else:
                    self.assertEqual(review.call_count, 1)
                    self.assertIs(review.call_args.args[0], Mentions)
                    self.assertEqual(review.call_args.args[1].name, "abcwidget.py")
                    review.reset_mock()

    def test_skill_review_import_edit_use_and_delete_no_automatic_execution(self):
        from context_ui import Skills, SkillEditor
        path = self.folder / "instructions.md"
        path.write_text("Ask before updating dependencies.")
        d = self.box(Skills)
        self.t.wait(lambda: not d.working)
        editor = self.box(SkillEditor,None,"Local checks",path.read_text())
        editor.apply()
        editor.accept()
        self.assertEqual(local.saved_skills(self.ws.settings,"other"),[])
        skill, = local.saved_skills(self.ws.settings,self.p.profile)
        with self.assertRaises(ValueError):
            local.save_skill(self.ws,self.p.profile,skill.name,"new")
        d.populate()
        d.list.setCurrentRow(0)
        self.t.wait(lambda: not d.working)
        self.assertEqual(d.source.item.text,path.read_text())
        self.assertLessEqual(d.width(),980)
        d.apply()
        self.assertEqual(self.p.files[0].text,path.read_text())
        self.assertIn("Local checks",self.p.prompt.toPlainText())
        self.assertFalse(self.ws.active)
        with patch("context_ui.message", return_value=True):
            d.delete()
        self.assertFalse(local.saved_skills(self.ws.settings,self.p.profile))
        self.assertTrue(path.exists())

    def test_memory_confirmation_conflicts_and_stale_dialog_guard(self):
        from message_tools import Remember, suggestion
        self.assertEqual(suggestion("Never expose my password to others"), "")
        self.assertEqual(suggestion("We decided to use local tests"), "We decided to use local tests")
        self.assertEqual(suggestion("Decision: Keep the API key private"), "")
        value = "Always use local tests"
        self.assertEqual(suggestion(value),value)
        chat_context.save_notes(self.ws,self.p.profile,"project/a","Never use local tests","",True)
        d = self.box(Remember,value)
        self.assertIn("conflict", d.conflict.text())
        self.assertNotIn(value, str(self.ws.settings))
        d.note.setPlainText("Use tests for the local project")
        d.apply()
        data = chat_context.library(self.ws.settings,self.p.profile)
        self.assertTrue(data["queuePersonal"])
        self.assertEqual(data["projects"]["project/a"],"Use tests for the local project")
        with self.assertRaises(ValueError):
            d.apply()

    def test_handover_is_an_editable_new_draft_preserving_the_old_chat(self):
        from message_tools import ReviewText, make_handover
        from live_control import TurnActivity, chat_key
        self.c.last = "turn1"
        self.ws.recent_turns = {chat_key(self.c): TurnActivity(turn="turn1", timeline=[
            dict(title="File changes",detail="Edited app.py"), dict(title="Test command",code="Exit 0 · 4 passed")],
            plan=[dict(step="Check the new layout",status="pending")])}
        self.c.append_message("You","We decided to use local export.")
        self.home.refresh()
        self.p.prompt.setPlainText("unsent")
        d = self.box(ReviewText,"handover",make_handover(self.p))
        for detail in ("Example", "local export", "Edited app.py", "4 passed", "Check the new layout"):
            self.assertIn(detail,d.editor.toPlainText())
        d.editor.setPlainText("A summary I have reviewed.")
        d.apply()
        self.assertEqual(self.c.thread,"")
        self.assertEqual(self.p.drafts["thread"],"unsent")
        self.assertEqual(self.p.mode.currentData(),"assistant")
        self.assertEqual(self.p.files[0].text,"A summary I have reviewed.")
        self.assertFalse(self.ws.active)

    def test_plan_to_draft_and_message_specific_actions(self):
        from message_tools import ReviewText, bookmark, Bookmarks, message_at
        txt = self.p.log.document().find("Answer")
        self.assertEqual(message_at(self.p,txt.position()-1),("Codex","Answer"))
        bookmark(self.p,"Codex","Answer")
        b = self.box(Bookmarks)
        self.assertEqual(b.preview.toPlainText(),"Answer")
        b.remove()
        self.assertEqual(b.list.count(),0)
        b.reject()
        d = self.box(ReviewText,"plan","Read the selected folder")
        d.editor.setPlainText("Edit only the tests")
        d.apply()
        self.assertIn("Edit only the tests", self.p.prompt.toPlainText())
        self.assertFalse(self.ws.active or self.c.busy)
        self.assertEqual(self.p.mode.currentData(),"development")
