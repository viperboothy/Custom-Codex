"""Project board and agent controls on an isolated Qt desktop, without a live model."""
import os
import unittest
from unittest.mock import patch

import roadmap
import test_project_setup as fixture


@unittest.skipUnless(os.getenv("CC_TEST_QT") == "1", "Needs a private Qt desktop")
class BoardWidgets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.ProjectWidgets.setUpClass()

    def setUp(self):
        import roadmap_ui
        self.ui = roadmap_ui
        self.case = case = fixture.ProjectWidgets()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.home, self.ws = case.home, case.ws
        self.project = case.dashboard.selection
        self.key = self.project["key"]
        self.board = self.show(roadmap_ui.Board(self.home, self.project))

    def show(self, box):
        box.show()
        self.case.pump()
        self.addCleanup(box.deleteLater)
        self.addCleanup(box.reject)
        return box

    def save_goal(self):
        ed = self.show(self.ui.Editor(self.board, self.project, goal=True))
        ed.title.setText("Chat improvements")
        ed.priority.select("High")
        ed.milestone.setText("4.0")
        ed.criteria.setPlainText("Test narrow windows\nInspect keyboard behaviour")
        ed.tabs.setCurrentIndex(1)
        ed.from_criteria()
        self.assertEqual(ed.steps.toPlainText(), ed.criteria.toPlainText())
        ed.restrictions.setPlainText("Local tests only")
        ed.tabs.setCurrentIndex(2)
        ed.chat.select("thread")
        ed.save_btn.click()
        self.assertTrue(ed.saved, ed.error.text())
        self.board.updated(ed.saved)
        self.assertEqual(self.board.item["status"], "Proposed")
        self.assertFalse(self.ws.jobs)
        with patch.object(self.ui, "message", return_value=True):
            self.board.primary.click()
        self.assertFalse(self.ws.jobs)
        self.assertEqual(self.board.item["status"], "Approved")
        return ed.saved

    def test_project_and_chat_entry_points_do_not_dispatch_or_change_selection(self):
        d = self.case.dashboard
        self.assertTrue(d.roadmap.isVisible())
        with patch.object(self.home, "dialog", return_value=True) as open_dialog:
            d.roadmap.click()
            open_dialog.assert_called_once_with(self.ui.Board, self.project)
            self.ui.open_board(self.home, text="Fix the timer", thread="thread")
            self.assertEqual(open_dialog.call_args.args[0], self.ui.Editor)
            self.assertEqual(open_dialog.call_args.args[1]["key"], self.key)
            editor = self.show(self.ui.Editor(self.home, *open_dialog.call_args.args[1:]))
            self.assertEqual(editor.title.text(), "Fix the timer")
            self.assertEqual(editor.chat.currentData(), "thread")
            editor.save_btn.click()
            self.assertTrue(editor.saved)
            self.board.updated(editor.saved)
            self.board.follow()
            self.assertEqual(self.ws.chat.thread, "thread")
        self.assertFalse(self.ws.jobs)

    def test_board_filters_status_and_independent_verification(self):
        self.save_goal()
        board = self.board
        board.search.setText("local tests")
        self.assertEqual(board.list.count(), 1)
        self.assertIn("Local tests only", board.details.toPlainText())
        board.filter.select("Bug")
        self.assertFalse(board.item or board.list.count())
        board.filter.select("Goal")
        board.milestone.select("4.0")
        self.assertEqual(board.item["priority"], "High")
        self.assertEqual(board.item["thread"], "thread")
        for status in ("Implemented", "Verified"):
            box = self.show(self.ui.Evidence(board, board.item))
            box.save_btn.click()
            self.assertTrue(box.error.isVisible())
            box.note.setPlainText("Tested in the local window")
            box.save_btn.click()
            board.updated()
            self.assertEqual(board.item["status"], status)
        self.assertIn("1 of 1", board.count.text())
        self.assertIn("1/1 verified", self.case.dashboard.roadmap.text())
        self.assertFalse(self.ws.jobs)

    def test_review_import_and_export_dialogs_with_disposable_file(self):
        self.save_goal()
        target = self.case.root / "test.md"
        box = self.show(self.ui.Export(self.board, target.name, self.ui.roadmap_files.markdown(
            self.project["name"], self.board.records), False))
        with patch.object(self.ui.QFileDialog, "getSaveFileName", return_value=(str(target),"")):
            box.save_btn.click()
        self.assertTrue(target.is_file())
        box = self.show(self.ui.ImportReview(self.board, self.ui.roadmap_files.read(target)))
        self.assertIn("Chat improvements", box.preview.toPlainText())
        box.save_btn.click()
        self.board.updated(box.saved[0])
        self.assertEqual(self.board.list.count(), 2)
        self.assertEqual(self.board.item["status"], "Proposed")
        self.assertFalse(self.board.item["thread"] or self.ws.jobs)

    def test_selective_import_requires_the_selected_items_prerequisites(self):
        rows = [dict(title="Skip"), dict(title="Needs setup", references=[2]), dict(title="Setup")]
        box = self.show(self.ui.ImportReview(self.board, rows))
        box.mark(False)
        self.assertFalse(box.save_btn.isEnabled())
        box.items.item(1).setCheckState(self.ui.CHECKED)
        box.items.setCurrentRow(1)
        self.assertIn("Requires 3", box.preview.toPlainText())
        box.save_btn.click()
        self.assertIn("requires item 3", box.error.text())
        self.assertFalse(box.saved or self.ws.jobs)
        box.items.item(2).setCheckState(self.ui.CHECKED)
        box.save_btn.click()
        rows = roadmap.board(self.ws.settings, self.key)
        self.assertEqual(len(rows), 2)
        first, second = box.saved
        self.assertEqual(rows[first]["dependencies"], [second])
        self.assertFalse(self.ws.jobs)

    def test_team_can_choose_no_limit_and_set_a_cap_in_activity(self):
        from roadmap_work import MoreTokens
        ident=self.save_goal()
        q=self.show(self.ui.QueueReview(self.home,self.project,self.board.item))
        self.assertFalse(q.no_limit.isVisible())
        q.team.click()
        self.assertTrue(q.no_limit.isVisible())
        self.assertFalse(q.save_btn.isEnabled())
        q.no_limit.click()
        self.assertTrue(q.save_btn.isEnabled())
        q.team.click()
        self.assertTrue(q.tokens.isEnabled())
        q.team.click()
        self.assertFalse(q.tokens.isEnabled())
        q.save_btn.click()
        self.assertEqual(len(q.ids),4,q.error.text())
        self.board.updated(ident)
        work=self.show(self.ui.Work(self.board,self.board.item))
        self.assertIn("No limit",work.summary.text())
        self.assertTrue(work.more.isVisible())
        limit=self.show(MoreTokens(work))
        self.assertTrue(limit.no_limit.isChecked())
        limit.no_limit.click()
        limit.tokens.setValue(16000)
        limit.save_btn.click()
        self.assertEqual([j["limitTokens"] for j in self.ws.jobs],[4000]*4, limit.error.text())

    def test_queue_review_role_assignments_and_stop_control(self):
        from roadmap_work import Checkpoint
        ident = self.save_goal()
        dialog = self.show(self.ui.QueueReview(self.home, self.project, self.board.item))
        self.assertFalse(dialog.team.isChecked() or dialog.auto.isChecked())
        dialog.team.click()
        self.assertFalse(dialog.save_btn.isEnabled())
        dialog.tabs.setCurrentIndex(1)
        self.assertEqual(len(dialog.workers), 2)
        dialog.workers[0][0].setText("Interface")
        dialog.workers[1][0].setText("Tester")
        dialog.tokens.setValue(20000)
        dialog.auto.click()
        dialog.save_btn.click()
        self.assertEqual(len(dialog.ids), 4, dialog.error.text())
        self.assertFalse(self.ws.runs or self.ws.settings["enabled"])
        self.barrier = roadmap.board(self.ws.settings, self.key)[ident]
        self.assertTrue(self.barrier["team"])
        self.board.updated(ident)
        work = self.show(self.ui.Work(self.board, self.board.item))
        self.assertEqual(work.list.count(), 4)
        self.assertIn("20,000", work.summary.text())
        job = self.ws.jobs[0]
        job.update(boardReply="1. Resize the window\n2. Check navigation", boardPending="Delegation",
                   boardConfirmed=True, state="Review", runs=1)
        self.home.refresh()
        work.refresh()
        self.assertIn("Review delegation", work.action.text())
        check = self.show(Checkpoint(work, job))
        self.assertEqual(check.assignments[1].toPlainText(), "Check navigation")
        check.assignments[1].setPlainText("Check tab order")
        check.note.setText("Reviewed assignments")
        check.save_btn.click()
        self.assertEqual(self.ws.jobs[2]["boardDelegation"], "Check tab order")
        self.ws.change(dict(op="enable"))
        self.ws.schedule(self.case.profile)
        active = self.ws.active
        self.assertEqual(active.job["boardRole"], "Interface")
        self.home.refresh()
        work.refresh()
        work.list.setCurrentRow(1)
        self.assertEqual(work.action.text(), "Stop agent")
        self.assertIn(":", work.list.item(1).text())
        self.home.state["settings"]["showTimers"] = False
        self.home.state["pendingQuestions"] = [(active.job["profile"], active.job["thread"])]
        work.refresh()
        self.assertNotIn(":", work.list.item(1).text())
        self.assertIn("Answer question", work.respond.text())
        with patch("live_ui.answer_question") as answer:
            work.respond.click()
            answer.assert_called_once_with(self.home, active)
        self.home.state["pendingQuestions"] = []
        request = dict(jobId=active.job["id"], title="Command")
        self.home.state["approvals"] = [request]
        work.refresh()
        self.assertIn("Review request", work.respond.text())
        with patch.object(self.home, "dialog") as show:
            work.respond.click()
            self.assertEqual(show.call_args.args[1], request)
        self.home.state["approvals"] = []
        work.action.click()
        self.assertTrue(active.cancelled)
        active.execute()
        self.assertEqual(active.job["state"], "Paused")
        self.home.refresh()
        work.refresh()
        self.assertEqual(work.action.text(), "Run once")
        self.assertIn("Check work", work.detail.toPlainText())
        with patch("roadmap_work.message", return_value=True):
            work.stop_batch()
        self.assertEqual(roadmap.board(self.ws.settings, self.key)[ident]["status"], "Proposed")
        self.assertFalse(self.ws.active)

    def test_select_approved_items_uses_current_filter_and_separate_start(self):
        first = self.save_goal()
        for title, needs in (("Chat tools", []), ("Chat after review", [first]), ("Other", []), ("Chat idea", [])):
            key = roadmap.save_item(self.ws, self.key, dict(title=title, dependencies=needs))
            if title != "Chat idea":
                roadmap.transition(self.ws, self.key, roadmap.board(self.ws.settings, self.key)[key], "Approved")
        self.board.updated()
        self.board.search.setText("chat")
        chosen = []
        def review(box):
            chosen.append(len(box.rows))
            self.assertEqual(box.items.count(), 3)
            self.assertFalse(box.save_btn.isEnabled())
            box.mark(True)
            self.assertEqual(len(box.items.checked_rows()), 2)
            self.assertFalse(box.start_btn.isEnabled())
            self.assertIn("3 tasks", box.count.text())
            box.tokens.setValue(1)
            self.assertFalse(box.save_btn.isEnabled())
            box.tokens.setValue(600)
            box.save_btn.click()
            return box.result()
        with patch.object(self.ui.QueueItems, "exec", review):
            self.board.select_approved.click()
        self.assertEqual(chosen, [3])
        self.assertEqual([j["state"] for j in self.ws.jobs], ["Staged"] * 3)
        self.assertFalse(any(j["once"] or j["auto"] for j in self.ws.jobs))
        self.home.change("enable")
        self.board.search.setText("Other")
        def start(box):
            box.mark(True)
            self.assertTrue(box.start_btn.isEnabled())
            box.start_btn.click()
            return box.result()
        with patch.object(self.ui.QueueItems, "exec", start):
            self.board.select_approved.click()
        self.ws.schedule(self.case.profile)
        self.assertEqual(len(self.ws.runs), 1)
        self.assertIn("Other", self.ws.active.job["title"])

    def test_scaled_dialogs_keep_actions_visible_with_both_themes(self):
        import appearance
        from PySide6.QtWidgets import QApplication, QPushButton
        app = QApplication.instance()
        self.addCleanup(appearance.apply, app, app.property("customTheme") or "dark")
        self.save_goal()
        q = self.show(self.ui.QueueReview(self.home, self.project, self.board.item))
        q.team.click()
        group = self.show(self.ui.QueueItems(self.board, [self.board.item]))
        group.mark(True)
        ed = self.show(self.ui.Editor(self.board, self.project, self.board.item))
        for mode in ("light", "dark"):
            appearance.apply(app, mode)
            for box in (q, ed, self.board, group):
                for width, height in ((916, 672), (770, 480)):
                    box.resize(width, height)
                    self.case.pump()
                    self.assertLessEqual(box.width(), width)
                    self.assertLessEqual(box.height(), height)
                    self.assertTrue(box.rect().contains(box.actions.geometry()))
                    for button in box.findChildren(QPushButton):
                        if button.isVisibleTo(box):
                            self.assertGreaterEqual(button.width()+3, button.sizeHint().width(), button.text())
