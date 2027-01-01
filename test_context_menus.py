"""Native context menus on an isolated desktop. No external work is submitted."""
from unittest.mock import patch
import os
import unittest

import test_queue_projects


@unittest.skipUnless(os.getenv("CC_TEST_QT") == "1", "Needs a private Qt desktop")
class Menus(test_queue_projects.DesktopCase):
    def setUp(self):
        super().setUp()
        self.case.win.resize(1080, 700)
        self.case.pump()

    def add_jobs(self):
        for title in ("First", "Second"):
            self.ws.change(dict(op="add", folder=self.case.folder, queueProject=self.key, auto=False,
                                pc=False, title=title, prompt="Check " + title))
        self.home.go(1)
        self.refresh()
        return self.q.table

    def popup(self, target, row=None, keyboard=False, point=None):
        from PySide6.QtCore import Qt, QEvent
        from PySide6.QtGui import QContextMenuEvent, QMouseEvent, QKeyEvent
        from PySide6.QtWidgets import QApplication, QMenu
        widget = target
        if row is not None:
            index = target.model().index(row, 0)
            target.scrollTo(index)
            self.case.pump()
            widget = target.viewport()
            point = target.visualRect(index).center()
        target.setFocus()
        if keyboard:
            QApplication.sendEvent(target, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F10,
                                                     Qt.KeyboardModifier.ShiftModifier))
        else:
            if point is None:
                point = widget.rect().center()
            for event, held in ((QEvent.Type.MouseButtonPress, Qt.MouseButton.RightButton),
                                (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
                QApplication.sendEvent(widget, QMouseEvent(event, point, widget.mapToGlobal(point),
                                       Qt.MouseButton.RightButton, held, Qt.KeyboardModifier.NoModifier))
            if QApplication.activePopupWidget() is None:
                QApplication.sendEvent(widget, QContextMenuEvent(QContextMenuEvent.Reason.Mouse,
                                       point, widget.mapToGlobal(point)))
        self.case.pump()
        menu = QApplication.activePopupWidget()
        self.assertIsInstance(menu, QMenu)
        self.assertTrue(menu.screen().availableGeometry().contains(menu.geometry().center()))
        self.addCleanup(self.dismiss)
        return menu

    @staticmethod
    def dismiss():
        from PySide6.QtWidgets import QApplication
        menu = QApplication.activePopupWidget()
        if menu:
            menu.close()

    def action(self, menu, name):
        for option in menu.actions():
            if option.text() == name:
                return option
        self.fail(f"Missing {name!r} in {[a.text() for a in menu.actions()]}")

    def test_right_click_uses_target_and_preserves_confirmations(self):
        table = self.add_jobs()
        job = self.ws.jobs[1]
        menu = self.popup(table, table.records.positions[job["id"]])
        self.assertEqual(self.q.selected["id"], job["id"])
        self.assertEqual(self.action(menu, "Run once").isEnabled(), self.q.run.isEnabled())
        with patch("queue_agents.open_team") as launch:
            self.action(menu, "Split into agents…").trigger()
            self.assertEqual(launch.call_args.args[1]["id"], job["id"])
        with patch("tasks_ui.message", return_value=False) as confirm:
            self.action(menu, "Remove…").trigger()
            confirm.assert_called_once()
        self.assertEqual(len(self.ws.jobs), 2)
        self.assertFalse(self.ws.runs)

    def test_changed_selection_or_disabled_control_never_runs_a_different_task(self):
        table = self.add_jobs()
        first, second = self.ws.jobs
        menu = self.popup(table, table.records.positions[first["id"]])
        with patch.object(self.q, "act") as run:
            self.q.run.setEnabled(False)
            self.action(menu, "Run once").trigger()
            self.q.select_job(second["id"])
            self.action(menu, "Run once").trigger()
            run.assert_not_called()

    def test_block_review_selection_and_keyboard(self):
        table = self.add_jobs()
        header = next(iter(table.records.headings))
        menu = self.popup(table, header)
        with patch.object(self.q, "start_block") as start:
            self.action(menu, "Start block…").trigger()
            start.assert_called_once()
        self.action(menu, "Select block").trigger()
        self.assertEqual(table.checked, {j["id"] for j in self.ws.jobs})
        self.dismiss()
        menu = self.popup(table, table.records.positions[self.ws.jobs[0]["id"]])
        self.assertEqual(len(table.checked), 2)
        self.action(menu, "Deselect task").trigger()
        self.assertEqual(table.checked, {self.ws.jobs[1]["id"]})
        self.dismiss()
        menu = self.popup(table, keyboard=True)
        self.action(menu, "Queue selected")
        self.assertFalse(self.ws.runs)

    def test_blank_space_has_no_old_row_actions_and_can_navigate(self):
        from PySide6.QtCore import QPoint
        table = self.add_jobs()
        bottom = QPoint(9,table.viewport().height()-6)
        if table.indexAt(bottom).isValid():
            table.fold_all(True)
            self.case.pump()
        self.assertFalse(table.indexAt(bottom).isValid())
        menu = self.popup(table.viewport(), point=bottom)
        self.assertNotIn("Run once", [a.text() for a in menu.actions()])
        self.action(menu,"New task")
        self.action(self.action(menu,"Go to").menu(), "Activity").trigger()
        self.assertEqual(self.home.pages.currentWidget(), self.home.activity)

    def test_project_controls_target_the_row_and_keep_deletion_review(self):
        d = self.dashboard
        row = next(i for i,item in enumerate(d.table.records.rows) if item["key"] == self.key)
        menu = self.popup(d.table, row)
        self.action(menu, "Roadmap and goals")
        self.action(menu, "Testing builds")
        with patch.object(self.home,"delete_project") as confirm:
            self.action(menu, "Delete project…").trigger()
            self.assertEqual(confirm.call_args.args[0]["key"], self.key)

    def test_task_picker_checks_only_on_request_and_respects_disabled_rows(self):
        from queue_selection import StartReview
        self.add_jobs()
        box = StartReview(self.home, [self.q.jobs[0],dict(self.q.jobs[1], state="Done")], "Demo", False)
        self.addCleanup(box.close)
        box.show()
        self.case.pump()
        menu = self.popup(box.items, 0)
        self.assertFalse(box.items.checked_rows())
        self.action(menu, "Select task").trigger()
        self.assertEqual(box.items.checked_rows(), [0])
        self.dismiss()
        menu = self.popup(box.items, 1)
        self.assertNotIn("Select task",[a.text() for a in menu.actions()])
        self.assertFalse(self.ws.runs)

    def test_settings_and_page_backgrounds(self):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QApplication
        from settings_ui import Preferences
        menu = self.popup(self.home.brand)
        self.action(menu,"Settings")
        self.dismiss()
        settings = Preferences(self.home)
        self.addCleanup(settings.close)
        settings.show()
        self.case.pump()
        menu = self.popup(settings.sections,1)
        menu.setActiveAction(self.action(menu, "Find a setting"))
        QApplication.sendEvent(menu, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                                               Qt.KeyboardModifier.NoModifier))
        self.case.pump()
        self.assertIsNone(QApplication.activePopupWidget())
        self.assertEqual(settings.sections.currentRow(),1)
        self.assertIs(settings.focusWidget(),settings.search)

    def test_grouped_chat_menu_never_opens_or_deletes_a_chat_on_press(self):
        from chat_ui import PROJECT_GROUP
        t = self.ws.threads[0]
        self.ws.threads.extend([dict(t,id="extra",title="Other"), dict(t,id="third",title="Last")])
        self.ws.catalog[self.profile]["threads"] = self.ws.threads
        self.home.go(3)
        self.refresh()
        page = self.page
        self.assertTrue(page.chats.item(0).data(PROJECT_GROUP))
        saved = self.ws.chat.ident
        group = page.chats.item(0).data(PROJECT_GROUP)
        was_open = group in page.expanded_groups
        menu = self.popup(page.chats, 0)
        self.assertEqual(group in page.expanded_groups, was_open)
        self.assertNotIn("Delete chat…", [a.text() for a in menu.actions()])
        self.action(menu,"Collapse group" if was_open else "Expand group").trigger()
        self.assertEqual(group in page.expanded_groups, not was_open)
        self.assertEqual(self.ws.chat.ident,saved)

    def test_right_click_on_another_profile_does_not_switch_until_chosen(self):
        from chat_ui import USER
        self.home.go(3)
        self.refresh()
        page = self.page
        key = "other/test"
        page.other_chats[key] = dict(profile=self.other, id="test",title="Other chat")
        page.chats.addItem("Another profile")
        row = page.chats.count()-1
        page.chats.item(row).setData(USER,key)
        with patch.object(page, "open_other_chat") as switch:
            menu = self.popup(page.chats, row)
            switch.assert_not_called()
            self.action(menu, "Open chat…").trigger()
            switch.assert_called_once_with(key)

    def test_special_drafts_remain_unsent_when_just_opening_a_menu(self):
        from chat_ui import USER
        self.home.go(3)
        self.refresh()
        page = self.page
        page.chats.addItem("New conversation")
        row = page.chats.count()-1
        page.chats.item(row).setData(USER, "draft/key")
        page.draft_rows["draft/key"] = ("", self.case.folder, "a")
        with patch.object(page, "select") as opened:
            menu = self.popup(page.chats,row)
            opened.assert_not_called()
            self.action(menu,"Open draft").trigger()
            opened.assert_called_once()
        self.assertFalse(self.ws.runs)

    def test_right_clicking_over_block_start_button_cannot_trigger_it(self):
        from queue_blocks import block_button
        table = self.add_jobs()
        header = next(iter(table.records.headings))
        rect = table.visualRect(table.model().index(header,0))
        with patch.object(self.home,"dialog") as start:
            menu = self.popup(table.viewport(), point=block_button(rect).center())
            self.action(menu, "Start block…")
            start.assert_not_called()
        self.assertFalse(table.checked or self.ws.runs)

    def test_batch_defaults_on_folded_block_and_project_use_the_same_owner(self):
        from batch_ui import BatchDefaults
        table=self.add_jobs()
        table.fold_all(True)
        row=next(iter(table.records.headings))
        self.assertTrue(table.records.headings[row].collapsed)
        menu=self.popup(table,row)
        with patch.object(self.home,"dialog") as opened:
            action=self.action(menu,"Set batch defaults…")
            self.assertTrue(action.isEnabled())
            action.trigger()
            self.assertEqual(opened.call_args.args[:2],(BatchDefaults,self.key))
        self.dismiss()
        self.home.go(0)
        self.refresh()
        self.dashboard.open_project(self.key)
        projects=self.dashboard.table
        menu=self.popup(projects,projects.currentIndex().row(),keyboard=True)
        with patch.object(self.home,"dialog") as opened:
            self.action(menu,"Set batch defaults…").trigger()
            self.assertEqual(opened.call_args.args[:2],(BatchDefaults,self.key))
        self.assertFalse(table.checked or self.ws.runs)

    def test_split_action_on_unchecked_row_never_uses_some_other_selection(self):
        from queue_selection import StartReview
        table = self.add_jobs()
        table.set_selecting(True)
        table.mark(self.q.jobs[0])
        menu = self.popup(table,table.records.positions[self.q.jobs[1]["id"]])
        self.assertNotIn("Split into agents…",[a.text() for a in menu.actions() if a.isEnabled()])
        self.dismiss()
        box = StartReview(self.home, self.q.jobs, "Demo", False)
        self.addCleanup(box.close)
        box.show()
        box.items.mark_all(True)
        from PySide6.QtCore import Qt
        box.items.item(1).setCheckState(Qt.CheckState.Unchecked)
        self.case.pump()
        menu = self.popup(box.items,1)
        self.assertNotIn("Split into agents…",[a.text() for a in menu.actions() if a.isEnabled()])
        self.assertEqual(box.items.checked_rows(),[0])
        self.dismiss()
        self.action(self.popup(box.items,0),"Split into agents…")

    def test_project_folder_menu_copies_only_after_choice(self):
        from PySide6.QtWidgets import QApplication
        clipboard = QApplication.clipboard()
        clipboard.setText("Unchanged")
        d = self.dashboard
        row = next(i for i,item in enumerate(d.table.records.rows) if item["key"] == self.key)
        menu = self.popup(d.table,row)
        self.assertEqual(clipboard.text(),"Unchanged")
        tools = self.action(menu,"Project tools").menu()
        self.action(tools,"Copy folder path").trigger()
        self.assertEqual(clipboard.text(),self.case.folder)

    def test_activity_and_task_output_keep_native_copy_with_navigation(self):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QApplication
        self.add_jobs()
        for n, output, option in ((1,self.q.output,"Full activity"), (2,self.home.activity.output,"Find in activity")):
            self.home.go(n)
            self.case.pump()
            output.setPlainText("Demo text")
            output.selectAll()
            output.setFocus()
            QApplication.sendEvent(output, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F10,
                                                     Qt.KeyboardModifier.ShiftModifier))
            self.case.pump()
            menu = QApplication.activePopupWidget()
            self.assertTrue(menu)
            self.addCleanup(self.dismiss)
            self.action(menu,option)
            self.assertTrue(any("Copy" in a.text().replace("&","") and a.isEnabled() for a in menu.actions()))
            self.assertEqual(output.textCursor().selectedText(),"Demo text")
            self.dismiss()
