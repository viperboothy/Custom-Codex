"""Exercise local source selection, private retention, report export and queue handoff."""
import os
import unicodedata
import unittest
from unittest.mock import patch


def entry(title="Desktop support", result="Matches the project notes."):
    return dict(title=title, date="2026-12-30", finding=result, sources="Hardware notes, p. 4",
                conflicts="The earlier report lists another version.", compatibility="SteamOS 3",
                questions="Which runtime was used?")


@unittest.skipUnless(os.environ.get("CC_TEST_QT") == "1", "Requires a private Qt test display")
class Research(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_chat_tools import ChatTools
        ChatTools.setUpClass()

    def setUp(self):
        from test_chat_tools import ChatTools
        obj = self.case = ChatTools()
        self.addCleanup(obj.doCleanups)
        obj.setUp()
        obj.win.timer.stop()
        obj.fixture()
        self.home, self.ws, self.root, self.box = obj.home, obj.ws, obj.path, obj.box

    def test_local_source_review_and_extracted_line_references(self):
        from research_ui import Reports, Finding, Excerpt, read_source
        from PySide6.QtGui import QTextCursor
        from PySide6.QtWidgets import QDialog
        file = self.root / "Source.md"
        file.write_text("Private\n✓ Relevant\nOther\n", encoding="utf8")
        d = self.box(Reports)
        f = Finding(d)
        f.report_name.setText("Compatibility")
        f.title.setText("Supported versions")
        f.fields["finding"].setPlainText("Needs verification")
        f.fields["questions"].setPlainText("Does it work on a smaller screen?")
        f.show()
        def quote(dialog):
            self.assertIsInstance(dialog, Excerpt)
            cur = dialog.text.textCursor()
            cur.movePosition(QTextCursor.MoveOperation.NextBlock)
            cur.select(QTextCursor.SelectionType.LineUnderCursor)
            dialog.text.setTextCursor(cur)
            dialog.apply()
            return QDialog.DialogCode.Accepted
        with patch("research_ui.QFileDialog.getOpenFileName", return_value=(str(file), "")), \
             patch.object(Excerpt, "exec", quote):
            f.local.click()
            self.case.wait(lambda: not f.working)
        reference = f.fields["sources"].toPlainText()
        self.assertIn("Source.md · extracted line 2 · read ", reference)
        self.assertIn("✓ Relevant", reference)
        self.assertFalse(d.path.exists())
        f.save_btn.click()
        self.assertFalse(f.isVisible(), f.error.text())
        self.assertEqual(d.findings()[0]["sources"], reference)
        saved = d.path.read_text(encoding="utf8")
        self.assertNotIn(str(self.root), saved)
        self.assertNotIn("Private", saved)
        self.assertNotIn("Other", saved)
        file.write_text("Changed", encoding="utf8")
        self.assertEqual(self.box(Reports).findings()[0]["sources"], reference)
        self.assertRaises(ValueError, read_source, "https://invalid.example/path")
        self.assertRaises(ValueError, read_source, "//invalid/share/doc.txt")

    def test_context_selection_is_unsaved_and_editable(self):
        from research_ui import Reports, Finding
        d = self.box(Reports, "Chat selection")
        self.assertTrue(d.from_chat.isVisible())
        f = Finding(d, text=d.selection)
        self.assertEqual(f.fields["finding"].toPlainText(), "Chat selection")
        f.reject()
        d.reject()
        self.assertFalse(d.path.exists())
        d = self.box(Reports, "Chat selection")
        def save(f):
            f.report_name.setText("Release support")
            f.title.setText("Selected observation")
            f.fields["finding"].setPlainText("Edited selection")
            f.save_btn.click()
            return f.result()
        with patch.object(Finding, "exec", save):
            d.from_chat.click()
        self.assertEqual(d.items.count(), 1)
        self.assertTrue(d.from_chat.isHidden())
        self.assertEqual(d.findings()[0]["finding"], "Edited selection")
        self.assertNotIn("Chat selection", d.path.read_text(encoding="utf8"))
        self.assertFalse(self.ws.active or self.ws.jobs)

    def test_separate_projects_and_profiles_bad_storage_and_conflicts(self):
        from research_ui import Reports, report_path, load_reports
        d = self.box(Reports)
        d.save_finding(None, entry(), "Release")
        d2 = self.box(Reports)
        self.assertEqual(d.reports, d2.reports)
        d.name_report("Renamed", True)
        self.assertRaises(ValueError, d2.name_report, "Old copy", True)
        with patch.object(self.ws.chat, "project", "b"):
            self.assertFalse(self.box(Reports).reports)
            self.assertRaises(ValueError, d.name_report, "Wrong scope", True)
        with patch.object(self.ws.chat, "profile", "Different"):
            self.assertNotEqual(report_path(self.ws), d.path)
        with patch.object(self.ws, "file", self.root / "other.json"):
            self.assertNotEqual(report_path(self.ws), d.path)
        with patch("research_ui.atomic_json", side_effect=OSError("No space")):
            self.assertRaises(OSError, d.name_report, "Failed save", True)
        self.assertEqual(load_reports(d.path), d.reports)
        self.assertEqual(d.reports[0]["title"], "Renamed")
        d.path.write_text("{broken", encoding="utf8")
        self.assertRaises(ValueError, load_reports, d.path)
        self.assertRaises(ValueError, d.name_report, "Wrong save", True)
        self.assertEqual(d.path.read_text(), "{broken")

    def test_validation_search_and_confirmed_removal(self):
        from research_ui import Reports, load_reports
        from PySide6.QtCore import Qt
        d = self.box(Reports)
        for item in (dict(entry(), date="2027-02-31"), dict(entry(), sources=""),
                     dict(entry(), finding="sk-abcdefghijklmnop"), dict(entry(), conflicts="x"*4001)):
            self.assertRaises(ValueError, d.save_finding, None, item, "Report")
        self.assertFalse(d.path.exists())
        d.save_finding(None, entry(), "Report")
        self.assertRaises(ValueError, d.name_report, "REPORT", False)
        d.save_finding(None, dict(entry("Another"), sources="Local excerpt"))
        d.save_finding(0, entry("Edited"))
        d.items.item(0).setCheckState(Qt.CheckState.Checked)
        self.assertTrue(d.draft.isEnabled())
        d.search.setText("local excerpt")
        self.assertEqual(d.items.currentRow(), 1)
        self.assertFalse(d.draft.isEnabled())
        self.assertIn("Another", d.detail.toPlainText())
        d.search.setText("missing")
        self.assertFalse(d.remove_btn.isEnabled())
        d.search.clear()
        with patch("research_ui.message", return_value=False):
            d.remove_btn.click()
            d.delete.click()
        self.assertEqual(d.items.count(), 2)
        with patch("research_ui.message", return_value=True):
            d.remove_btn.click()
            self.assertEqual(d.items.count(), 1)
            d.name_report("Second", False)
            self.assertEqual(d.items.count(), 0)
            d.picker.select(0)
            self.assertEqual(d.items.count(), 1)
            d.delete.click()
        self.assertEqual(load_reports(d.path), [dict(title="Second", findings=[])])

    def test_local_markdown_and_pdf_all_sections_and_no_active_markup(self):
        import pypdf
        from research_ui import Reports
        d = self.box(Reports)
        d.save_finding(None, entry(result='<img src="file:///private">\n![ext](https://invalid.test/a)'), "Study")
        d.save_finding(None, entry("Further evidence", "Original line\n" * 125))
        md, pdf = self.root / "Report.md", self.root / "Report.pdf"
        with patch("research_ui.QFileDialog.getSaveFileName", side_effect=[(str(md), ""), (str(pdf), "")]):
            d.md.click()
            d.pdf_btn.click()
        self.assertTrue(md.is_file() and pdf.is_file(), d.error.text())
        markdown = md.read_text(encoding="utf8")
        self.assertNotIn("<img", markdown)
        self.assertNotIn("![", markdown)
        reader = pypdf.PdfReader(pdf)
        self.assertGreater(len(reader.pages), 1)
        text = unicodedata.normalize("NFKC", " ".join(" ".join(page.extract_text().split()) for page in reader.pages))
        for label in ("Study", "2026-12-30", "Further evidence", "Hardware notes", "Conflicting evidence",
                      "Which runtime", "SteamOS 3", "Open questions", "Compatibility"):
            self.assertIn(label, markdown)
            self.assertIn(label, text)
        self.assertIn("<img", text)
        self.assertNotIn(str(self.root), markdown + text)
        self.assertFalse(self.ws.jobs)

    def test_checked_findings_are_only_prepared_after_dialog_closes(self):
        from PySide6.QtCore import QTimer, Qt
        from research_ui import Reports
        from message_tools import queue_draft
        d = self.box(Reports)
        d.save_finding(None, entry("Selected finding"), "Study")
        d.save_finding(None, entry("Private finding"))
        d.accept()
        observed = []
        def choose():
            dialog = self.home.active_dialog
            try:
                dialog.items.item(0).setCheckState(Qt.CheckState.Checked)
                dialog.draft.click()
            finally:
                if dialog.isVisible():
                    dialog.reject()
        def draft(*args):
            observed.append(self.home.active_dialog)
            return queue_draft(*args)
        with patch("message_tools.queue_draft", side_effect=draft):
            QTimer.singleShot(0, choose)
            self.home.chat.open_reports()
        self.assertEqual(observed, [None])
        composer = self.home.queue.composer
        self.assertIn("Selected finding", composer.prompt.toPlainText())
        self.assertIn("Conflicting evidence", composer.prompt.toPlainText())
        self.assertNotIn("Private finding", composer.prompt.toPlainText())
        self.assertFalse(composer.auto.isChecked() or composer.api_only.isChecked())
        self.assertFalse(self.ws.jobs or self.ws.active)


if __name__ == "__main__":
    unittest.main()
