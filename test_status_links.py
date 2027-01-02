"""Use real Qt tables and disposable jobs. Status links must never submit an action."""
from copy import deepcopy
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch


@unittest.skipUnless(os.getenv("CC_TEST_QT") == "1", "Requires a disposable desktop")
class StatusLinks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import test_batch_defaults
        test_batch_defaults.BatchWidgets.setUpClass()

    def setUp(self):
        import test_batch_defaults
        fixture = self.x = test_batch_defaults.BatchWidgets()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.home, self.ws, self.key = fixture.home, fixture.ws, fixture.key
        self.queue, self.dashboard = self.home.queue, self.home.dashboard
        self.a, self.b, self.c = self.ws.jobs
        self.a.update(state="Review", runs=3, approved=[dict(step="Review proposal", status="pending")],
                      outcome="Item completion was not confirmed.")
        self.reply = "Notes from the review 🔎\n" + "Verified step\n" * 48 + "### Outstanding decisions\nConfirm item 7"
        self.ws._add_event(self.a, "Codex", self.reply)
        self.ws._add_event(self.a, "Review", "Generic warning")
        self.ws._add_event(self.b, "Codex", "Unrelated response")
        self.home.refresh()
        self.queue.select_job(self.a["id"])
        self.x.x.pump()

    def test_native_click_and_keyboard_open_only_the_selected_review(self):
        from PySide6.QtCore import Qt, QEvent, QPointF
        from PySide6.QtGui import QKeyEvent, QMouseEvent
        from PySide6.QtWidgets import QApplication
        from status_ui import TaskDetail
        table = self.queue.table
        idx = table.records.index(table.currentIndex().row(), 1)
        self.assertEqual(table.current()["id"], self.a["id"])
        self.assertIn("Open", idx.data(Qt.ItemDataRole.ToolTipRole))
        before = deepcopy(self.ws.jobs)
        with patch.object(self.home, "dialog") as dialog:
            point, view = table.visualRect(idx).center(), table.viewport()
            left = Qt.MouseButton.LeftButton
            for kind, held in ((QEvent.Type.MouseButtonPress, left), (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
                QApplication.sendEvent(view, QMouseEvent(kind, QPointF(point), QPointF(view.mapToGlobal(point)),
                                                        left, held, Qt.KeyboardModifier.NoModifier))
            dialog.assert_called_once()
            self.assertIs(dialog.call_args.args[0], TaskDetail)
            self.assertEqual(dialog.call_args.args[1]["id"], self.a["id"])
            dialog.reset_mock()
            table.setCurrentIndex(idx)
            QApplication.sendEvent(table, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
            dialog.assert_called_once()
            detail = self.x.dialog(*dialog.call_args.args)
        self.assertIn("Review proposal", detail.context.text())
        self.assertEqual(detail.reply.toPlainText(), self.reply)
        self.assertEqual(detail.reply.textCursor().selectedText(), "### Outstanding decisions")
        self.assertGreater(detail.reply.verticalScrollBar().value(), 0)
        self.assertEqual(self.ws.jobs, before)
        self.assertFalse(self.ws.runs)

    def test_selection_mode_has_no_status_submission(self):
        self.queue.table.set_selecting(True)
        with patch.object(self.home, "dialog") as dialog:
            self.queue.table.hit(self.queue.table.records.index(self.queue.table.currentIndex().row(), 1))
            dialog.assert_not_called()
        self.assertFalse(self.ws.runs)

    def test_missing_reply_explains_the_hold_and_avoids_earlier_turns(self):
        import status_ui
        self.a.update(runs=4, testCommand="check", testResult="Failed", webFailed=True, webReport="Found a problem")
        self.home.refresh()
        with patch.object(self.home, "dialog") as dialog:
            status_ui.open_status(self.home, self.a["id"])
            box = self.x.dialog(*dialog.call_args.args)
        self.assertIn("Required test failed", box.context.text())
        self.assertIn("Found a problem", box.reply.toPlainText())
        self.assertNotIn("Confirm item 7", box.reply.toPlainText())
        self.assertNotIn("Unrelated", box.reply.toPlainText())

    def test_decision_heading_ignores_examples_and_preserves_plain_text(self):
        from status_ui import review_line
        self.assertEqual(review_line("~~~\n## Action required\n~~~\n**Needs your approval**\nSign off"), 3)
        self.assertEqual(review_line("Summary\n```md\n# Decisions\n```\n### Next decision"), 4)
        self.assertEqual(review_line("Summary\nAction required: choose a model"), 1)
        self.assertEqual(review_line("All checked\nEarlier decisions are recorded."), None)
        self.assertEqual(review_line("1\n### Review\n2\n### Outstanding decisions\n3"), 3)

    def test_status_follows_the_job_specific_approval_and_never_answers(self):
        from home import Approve
        import status_ui
        self.a["state"] = "Running"
        self.home.refresh()
        req = dict(id="ours", jobId=self.a["id"])
        other = dict(id="first", jobId=self.b["id"])
        self.home.state["approvals"] = [other, req]
        with patch.dict(self.ws.approvals, {r["id"]:dict(public=r) for r in (req, other)}), \
                patch.object(self.home, "dialog") as dialog, patch.object(self.home, "change") as change:
            status_ui.open_status(self.home, self.a["id"])
            dialog.assert_called_once_with(Approve, req)
            change.assert_not_called()

    def test_pending_question_uses_the_matching_run(self):
        import status_ui
        self.a["state"] = "Running"
        self.home.refresh()
        run = SimpleNamespace(job=self.a)
        with patch("live_ui._waiting", return_value=[(run, object())]), \
                patch("live_ui.answer_question") as ask:
            status_ui.open_status(self.home, self.a["id"])
            ask.assert_called_once_with(self.home, run)

    def test_project_review_opens_the_right_task_and_multiple_reviews_offer_a_choice(self):
        import status_ui
        self.home.go(0)
        self.home.refresh()
        with patch.object(self.home, "dialog") as dialog:
            self.dashboard.click(self.dashboard.selection, 1)
            self.assertIs(dialog.call_args.args[0], status_ui.TaskDetail)
            self.assertEqual(dialog.call_args.args[1]["id"], self.a["id"])
            self.b.update(state="Review", runs=1)
            self.home.refresh()
            self.dashboard.click(self.dashboard.selection, 1)
            self.assertIs(dialog.call_args.args[0], status_ui.ProjectTargets)
            picker = self.x.dialog(*dialog.call_args.args)
            self.assertEqual(picker.items.count(), 2)
            picker.items.setCurrentRow(1)
            selected = picker.items.currentItem().text()
            picker.save_btn.click()
            self.assertIs(dialog.call_args.args[0], status_ui.TaskDetail)
            self.assertIn(dialog.call_args.args[1]["title"], selected)

    def test_project_file_status_opens_verification_without_running_a_command(self):
        from status_ui import open_project_status
        self.home.go(0)
        project = self.dashboard.selection
        project.update(checklistStatus="Blocked", checklistDetail="A check is open", jobs=[])
        with patch("review_ui.open_project") as show, patch.object(self.home, "change") as change:
            open_project_status(self.home, project["key"])
            show.assert_called_once_with(self.home, project)
            change.assert_not_called()

    def test_running_task_reveals_output_without_starting_it_and_stale_target_stops(self):
        import status_ui
        self.a["state"] = "Running"
        self.home.refresh()
        self.queue.output.hide()
        self.home.go(0)
        with patch.object(self.home, "change") as change:
            status_ui.open_status(self.home, self.a["id"])
            self.assertEqual(self.home.pages.currentIndex(), 1)
            self.assertTrue(self.queue.output.isVisible())
            self.assertEqual(self.queue.selected["id"], self.a["id"])
            with patch.object(self.home, "note") as note:
                status_ui.open_status(self.home, "missing")
                note.assert_called_once()
            change.assert_not_called()

    def test_team_status_opens_review_only(self):
        import status_ui
        self.a.update(state="Staged", teamWorkers=3)
        self.home.refresh()
        with patch("queue_agents.open_team") as team:
            status_ui.open_status(self.home, self.a["id"])
            self.assertEqual(team.call_args.args[1]["id"], self.a["id"])
        self.assertFalse(self.ws.runs)

    def test_chat_status_target_keeps_the_draft_and_uses_the_current_job(self):
        from PySide6.QtCore import Qt, QEvent, QPointF
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QApplication
        from chat_ui import STATUS_TASK, status_area
        import chat_state
        saved = self.ws.catalog[self.a["profile"]]["threads"][0]
        self.a.update(thread=saved["id"])
        self.c.update(thread=saved["id"], ownerCompletion=[self.c["id"], 1])
        self.assertEqual(chat_state.thread_tasks([self.c, self.a])[self.a["profile"], saved["id"]]["id"], self.a["id"])
        self.ws.catalog_revision += 1
        self.home.go(3)
        chat = self.home.chat
        chat.prompt.setPlainText("Unsent draft")
        self.home.refresh()
        self.x.x.pump()
        items = [chat.chats.item(i) for i in range(chat.chats.count())]
        task = next(item for item in items if item.data(STATUS_TASK) == self.a["id"])
        chat.chats.scrollToItem(task)
        view = chat.chats.viewport()
        point = status_area(chat.chats.visualItemRect(task)).center()
        left = Qt.MouseButton.LeftButton
        with patch("status_ui.open_status") as show:
            for kind, held in ((QEvent.Type.MouseButtonPress, left), (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
                QApplication.sendEvent(view, QMouseEvent(kind, QPointF(point), QPointF(view.mapToGlobal(point)),
                                                        left, held, Qt.KeyboardModifier.NoModifier))
            show.assert_called_once_with(self.home, self.a["id"])
        self.assertEqual(chat.prompt.toPlainText(), "Unsent draft")
        self.assertFalse(self.ws.runs)

    def test_monitor_and_status_line_follow_selection_footer_never_enables_the_queue(self):
        from monitor_ui import Monitor
        with patch("status_ui.open_status") as show:
            self.queue.reason.action()
            show.assert_called_once_with(self.home, self.a["id"])
            show.reset_mock()
            box = self.x.dialog(Monitor, self.a["id"])
            box.summary[0].action()
            show.assert_called_once_with(self.home, self.a["id"])
        self.home.go(0)
        self.home.note("")
        self.home.status.action()
        self.assertEqual(self.home.pages.currentIndex(), 1)
        self.assertFalse(self.ws.settings["enabled"])
        self.home.note("Updated")
        self.assertIsNone(self.home.status.action)
