"""Queue sections are a local display preference, independent of scheduling."""
from copy import deepcopy
import os
import unittest
from unittest.mock import patch

import test_queue_projects
import routing


@unittest.skipUnless(os.environ.get("CC_TEST_QT") == "1", "Requires an isolated Qt display")
class Blocks(test_queue_projects.DesktopCase):
    def setUp(self):
        super().setUp()
        self.home.go(1)
        self.table, self.model = self.q.table, self.q.table.records

    def populate(self):
        self.home.change("enable")
        for name, folder, key, level in (
                ("Prepare", self.case.folder, self.key, "Low"),
                ("Inspect", str(self.child), self.remote, "High"),
                ("Verify", self.case.folder, self.key, "High")):
            self.ws.change(dict(op="add", folder=folder, queueProject=key, title=name,
                                prompt="Do " + name, auto=True, pc=False))
            self.ws.jobs[-1]["taskPriority"] = level
        self.ws.save()
        self.refresh()
        return self.ws.jobs

    def head(self, key):
        from queue_blocks import view_key
        return next(n for n, h in self.model.headings.items() if h.key == view_key(key))

    def visible(self):
        return [j["title"] for i in range(self.model.rowCount()) if (j := self.model.record_at(i))]

    def manual(self):
        a, b, c = self.populate()
        for job in (a, b, c):
            job["auto"] = False
        self.refresh()
        self.q.filter_by["all"].click()
        return a, b, c

    def click_row(self, row, *, action=False, modifiers=None, column=0):
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QApplication
        index = self.model.index(row, column)
        self.table.scrollTo(index)
        self.case.pump()
        rect = self.table.visualRect(index)
        point = rect.center()
        if action:
            point.setX(rect.right() - 54)
        viewport = self.table.viewport()
        left = Qt.MouseButton.LeftButton
        for kind, held in ((QEvent.Type.MouseButtonPress, left), (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
            QApplication.sendEvent(viewport, QMouseEvent(kind, QPointF(point), QPointF(viewport.mapToGlobal(point)),
                                  left, held, modifiers or Qt.KeyboardModifier.NoModifier))
        self.case.pump()

    def test_touch_selection_survives_refresh_and_stage_then_start(self):
        from PySide6.QtCore import Qt, QTimer
        a, b, c = self.manual()
        self.q.select_tasks.click()
        self.assertFalse(self.q.start_selected.isEnabled())
        self.click_row(self.model.positions[a["id"]])
        self.click_row(self.model.positions[b["id"]], column=3)
        self.assertEqual(self.table.checked, {a["id"], b["id"]})
        self.assertIsNone(self.q.selected)
        self.assertFalse(self.q.run.isVisible())
        self.assertTrue(self.q.queue_selected.isEnabled())
        b.update(taskPriority="Low")
        self.refresh()
        self.table.set_grouped(False)
        self.assertEqual(self.table.checked, {a["id"], b["id"]})
        cell = self.model.index(self.model.positions[b["id"]], 0)
        self.assertEqual(cell.data(Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Checked)
        self.q.queue_selected.click()
        self.assertEqual([j["state"] for j in self.ws.jobs], ["Staged", "Staged", "Queued"])
        self.assertFalse(self.q.queue_selected.isEnabled())
        self.assertEqual(self.table.checked, {a["id"], b["id"]})
        self.ws.schedule(self.profile)
        self.assertFalse(self.ws.runs)
        self.q.filter_by["work"].click()
        self.assertEqual(set(self.visible()), {"Prepare", "Inspect"})
        QTimer.singleShot(0, lambda: self.home.active_dialog.reject())
        self.q.start_selected.click()
        self.assertFalse(any(j["once"] for j in self.ws.jobs))
        QTimer.singleShot(0, lambda: self.home.active_dialog.save_btn.click())
        self.q.start_selected.click()
        self.assertFalse(self.q.select_tasks.isChecked())
        self.assertEqual([j["once"] for j in self.ws.jobs], [True, True, False])
        self.assertTrue(self.q.run.isVisible())

    def test_multi_block_selection_drops_hidden_and_locked_tasks(self):
        a, b, c = self.manual()
        c.update(state="Paused", ownerHold=True)
        self.refresh()
        self.table.toggle(self.head(self.key))
        self.q.select_tasks.click()
        self.q.select_all.click()
        self.assertEqual(self.table.checked, {b["id"]})
        self.click_row(self.head(self.key), action=True)
        self.assertEqual(self.table.checked, {a["id"], b["id"]})
        self.click_row(self.head(self.key), action=True)
        self.assertEqual(self.table.checked, {b["id"]})
        self.q.select_all.click()
        self.click_row(self.head(self.remote))
        self.assertEqual(self.table.checked, {a["id"]})
        a.update(state="Running")
        self.refresh()
        self.assertFalse(self.table.checked)
        self.assertFalse(self.q.start_selected.isEnabled())
        self.assertFalse(self.q.queue_selected.isEnabled())
        self.q.select_job(b["id"])
        self.assertFalse(self.q.select_tasks.isChecked())
        self.assertEqual(self.q.selected["id"], b["id"])

    def test_start_block_from_collapsed_heading_only_requests_that_project(self):
        import tasks_ui
        a, b, c = self.manual()
        self.table.toggle(self.head(self.key))
        reviews = []
        def approve(box):
            reviews.append(box.save_btn.text())
            box.apply()
            return 1
        with patch.object(tasks_ui.StartReview, "exec", approve):
            self.click_row(self.head(self.key), action=True)
        self.assertEqual(reviews, ["Start 2 tasks"])
        self.assertTrue(self.model.headings[self.head(self.key)].collapsed)
        self.assertEqual([j["once"] for j in (a, b, c)], [True, False, True])
        self.ws.schedule(self.profile)
        self.assertEqual([r.job["id"] for r in self.ws.runs], [c["id"]])

    def test_projects_task_picker_selects_only_checked_jobs_and_can_open_one_in_queue(self):
        import tasks_ui
        a, b, c = self.manual()
        self.home.open_project(self.key)
        self.case.pump()
        self.assertEqual(self.dashboard.selection["key"], self.key)
        seen = []
        def choose(box):
            seen.append(box.items.count())
            self.assertFalse(box.save_btn.isEnabled() or box.queue_btn.isEnabled())
            pick = next(i for i in range(box.items.count()) if "Prepare" in box.items.item(i).text())
            box.items.item(pick).setCheckState(tasks_ui.Qt.CheckState.Checked)
            self.assertEqual(box.save_btn.text(), "Start 1 task")
            box.queue_btn.click()
            return box.result()
        with patch.object(tasks_ui.StartReview, "exec", choose):
            self.dashboard.queue_tasks.click()
        self.assertEqual(seen, [2])
        self.assertEqual([j["state"] for j in (a,b,c)], ["Staged", "Queued", "Queued"])
        self.assertFalse(self.ws.runs)
        def start(box):
            box.mark_all(True)
            self.assertEqual(box.save_btn.text(), "Start 2 tasks")
            box.items.item(0).setCheckState(tasks_ui.Qt.CheckState.Unchecked)
            box.save_btn.click()
            return box.result()
        with patch.object(tasks_ui.StartReview, "exec", start):
            self.dashboard.queue_tasks.click()
        self.assertEqual(sum(j["once"] for j in (a,b,c)), 1)
        self.assertFalse(b["once"])
        def open_one(box):
            box.items.setCurrentRow(next(i for i in range(box.items.count()) if "Verify" in box.items.item(i).text()))
            box.open_one.click()
            return box.result()
        with patch.object(tasks_ui.StartReview, "exec", open_one):
            self.dashboard.queue_tasks.click()
        self.assertEqual(self.home.pages.currentIndex(), 1)
        self.assertEqual(self.q.selected["id"], c["id"])

    def test_block_review_lists_skipped_and_paid_work_and_keeps_the_queue_paused(self):
        import tasks_ui
        a, b, c = self.manual()
        self.ws.change(dict(op="drain"))
        self.ws.set_project(self.profile, a["folder"], "Normal", "api_only")
        c.update(state="Review")
        self.refresh()
        box = tasks_ui.StartReview(self.home, [j for j in self.q.jobs if j["id"] != b["id"]], "Project")
        self.addCleanup(box.deleteLater)
        self.assertEqual(box.save_btn.text(), "Start 1 task")
        self.assertFalse(box.save_btn.isEnabled())
        self.assertIn("Paid API", box.details.toPlainText())
        self.assertIn("Review individually", box.details.toPlainText())
        self.assertFalse(self.ws.settings["enabled"])
        self.assertFalse(any(j["once"] for j in self.ws.jobs))

    def test_project_row_and_checkbox_toggle_once_and_unavailable_tasks_stay_clear(self):
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QApplication
        from queue_selection import StartReview
        a, b, c = self.manual()
        a.update(state="Paused", title="Verify project " * 7)
        c.update(state="Done")
        self.ws.set_project(self.profile, a["folder"], "Normal", "empty")
        self.refresh()
        box = StartReview(self.home, self.q.jobs, "Project with a long local name " * 9, False)
        self.addCleanup(box.deleteLater)
        self.addCleanup(box.reject)
        box.show()
        self.case.pump()
        def tap(job, checkbox=False):
            row = next(i for i,j in enumerate(box.jobs) if j["id"] == job["id"])
            entry, view = box.items.item(row), box.items.viewport()
            box.items.scrollToItem(entry)
            point = box.items.visualItemRect(entry).center()
            if checkbox:
                point.setX(21)
            left = Qt.MouseButton.LeftButton
            for kind, held in ((QEvent.Type.MouseButtonPress,left),(QEvent.Type.MouseButtonRelease,Qt.MouseButton.NoButton)):
                QApplication.sendEvent(view, QMouseEvent(kind, QPointF(point), QPointF(view.mapToGlobal(point)),
                                                          left, held, Qt.KeyboardModifier.NoModifier))
            self.case.pump()
        tap(a)
        self.assertEqual(len(box.items.checked_rows()), 1)
        self.assertTrue(box.warning.isVisible())
        self.assertIn("Paused", box.details.toPlainText())
        tap(a, checkbox=True)
        self.assertFalse(box.items.checked_rows())
        self.assertFalse(box.warning.isVisible())
        tap(c)
        self.assertFalse(box.items.checked_rows())
        tap(b)
        self.assertEqual(len(box.items.checked_rows()), 1)
        self.assertFalse(box.warning.isVisible())
        self.assertTrue(box.rect().contains(box.actions.geometry()))
        box.save_btn.click()
        self.assertEqual([j["once"] for j in (a, b, c)], [False, True, False])

    def test_filtered_block_review_calls_out_hidden_tasks_and_allows_opt_out(self):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QApplication
        from queue_selection import StartReview
        a, b, c = self.manual()
        a["state"] = "Staged"
        c["state"] = "Paused"
        self.refresh()
        self.q.filter_by["work"].click()
        self.assertNotIn(c["title"], self.visible())
        seen = []
        def review(box):
            from PySide6.QtWidgets import QLabel
            seen.extend(label.text() for label in box.findChildren(QLabel) if "hidden by" in label.text())
            self.assertEqual(len(box.jobs), 2)
            self.assertEqual(box.save_btn.text(), "Start 2 tasks")
            hidden = next(i for i in range(2) if box.jobs[i]["id"] == c["id"])
            self.assertIn("Outside filter", box.items.item(hidden).text())
            self.assertNotIn("Outside filter", box.items.item(1-hidden).text())
            box.items.item(hidden).setCheckState(Qt.CheckState.Unchecked)
            box.save_btn.click()
            return box.result()
        self.table.selectRow(self.head(self.key))
        with patch.object(StartReview, "exec", review):
            QApplication.sendEvent(self.table, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                                                        Qt.KeyboardModifier.ControlModifier))
        self.assertEqual(len(seen), 1)
        self.assertEqual([j["once"] for j in (a, b, c)], [True, False, False])

    def test_selection_shortcuts_and_range_do_not_activate_single_task_actions(self):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QApplication
        def keypress(key, mods=Qt.KeyboardModifier.NoModifier):
            QApplication.sendEvent(self.table, QKeyEvent(QEvent.Type.KeyPress, key, mods))
        a, b, c = self.manual()
        self.q.select_job(b["id"])
        self.click_row(self.model.positions[a["id"]], modifiers=Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(self.table.checked, {j["id"] for j in (a, b, c)})
        keypress(Qt.Key.Key_Space)
        self.assertEqual(self.table.checked, {b["id"], c["id"]})
        self.q.clear_tasks.click()
        self.assertFalse(self.table.checked)
        keypress(Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(len(self.table.checked), 3)
        keypress(Qt.Key.Key_Escape)
        self.assertFalse(self.table.checked or self.q.select_tasks.isChecked())
        self.q.select_job(b["id"])
        self.click_row(self.model.positions[c["id"]], modifiers=Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.table.checked, {b["id"], c["id"]})
        self.assertFalse(any(j["once"] for j in self.ws.jobs))

    def test_global_order_and_dispatch_are_independent_of_view(self):
        a, b, c = self.populate()
        self.assertEqual(len(self.model.headings), 2)
        self.assertEqual(self.visible(), ["Inspect", "Verify", "Prepare"])
        self.assertEqual(self.model.headings[self.head(self.key)].count, 2)
        self.assertEqual(self.q.upcoming_id, b["id"])
        before = deepcopy((self.ws.settings, self.ws.jobs))
        self.table.toggle(self.head(self.remote))
        self.assertEqual(self.visible(), ["Verify", "Prepare"])
        self.assertIsNone(self.q.selected)
        self.assertFalse(self.q.run.isEnabled())
        self.assertTrue(self.model.headings[self.head(self.remote)].upcoming)
        self.assertEqual((self.ws.settings, self.ws.jobs), before)
        self.ws.schedule(self.profile)
        self.assertEqual([run.job["id"] for run in self.ws.runs], [b["id"]])
        self.refresh()
        remote = self.model.headings[self.head(self.remote)]
        self.assertTrue(remote.collapsed)
        self.assertEqual(remote.running, 1)
        self.q.jump.click()
        self.assertEqual(self.q.selected["id"], b["id"])
        self.assertFalse(self.model.headings[self.head(self.remote)].collapsed)

    def test_interleaved_priorities_and_global_jump(self):
        a, b, c = self.populate()
        c.update(taskPriority="Normal")
        a.update(taskPriority="High")
        b.update(taskPriority="Normal")
        self.refresh()
        self.assertEqual(self.visible(), ["Prepare", "Verify", "Inspect"])
        self.table.fold_all(True)
        self.assertEqual(self.visible(), [])
        self.assertIsNone(self.q.selected)
        self.q.upcoming.click()
        self.assertEqual(self.q.selected["id"], a["id"])
        self.assertEqual(self.visible(), ["Prepare", "Verify"])
        self.table.set_grouped(False)
        self.assertEqual(self.visible(), ["Prepare", "Inspect", "Verify"])
        self.assertEqual(self.q.selected["id"], a["id"])
        self.table.set_grouped(True)
        self.assertEqual(self.visible(), ["Prepare", "Verify"])
        self.table.fold_all(False)
        self.assertEqual(self.visible(), ["Prepare", "Verify", "Inspect"])
        self.assertEqual([j["title"] for j in routing.ordered(self.ws.jobs, self.ws.settings)],
                         ["Prepare", "Inspect", "Verify"])

    def test_native_header_click_and_keyboard_do_not_run_jobs(self):
        from PySide6.QtCore import Qt
        from PySide6.QtCore import QEvent, QPointF
        from PySide6.QtGui import QKeyEvent, QMouseEvent
        from PySide6.QtWidgets import QApplication
        def press(key):
            for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                QApplication.sendEvent(self.table, QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier))
            self.case.pump()
        self.populate()
        self.table.setFocus()
        n = self.head(self.remote)
        index = self.model.index(n, 0)
        self.assertIn("Expanded", index.data(Qt.ItemDataRole.AccessibleTextRole))
        point = self.table.visualRect(index).center()
        viewport = self.table.viewport()
        left = Qt.MouseButton.LeftButton
        for kind, held in ((QEvent.Type.MouseButtonPress, left), (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
            QApplication.sendEvent(viewport, QMouseEvent(kind, QPointF(point), QPointF(viewport.mapToGlobal(point)),
                                                         left, held, Qt.KeyboardModifier.NoModifier))
        self.case.pump()
        self.assertIn("Collapsed", self.model.index(n, 0).data(Qt.ItemDataRole.AccessibleTextRole))
        self.assertIsNone(self.table.current())
        for key, collapsed in ((Qt.Key.Key_Right, False), (Qt.Key.Key_Right, False), (Qt.Key.Key_Left, True),
                               (Qt.Key.Key_Space, False), (Qt.Key.Key_Return, True), (Qt.Key.Key_Enter, False)):
            press(key)
            self.assertEqual(self.model.headings[n].collapsed, collapsed)
        press(Qt.Key.Key_Down)
        self.assertEqual(self.q.selected["title"], "Inspect")
        self.assertFalse(self.ws.runs)

    def test_same_name_hidden_projects_and_unassigned_are_distinct(self):
        from queue_blocks import project_groups
        jobs = [dict(linkedProject=k, projectName="Shop", projectProfile=p)
                for k, p in (("A/1", "A"), ("A/2", "A"), ("B/3", "B"))]
        jobs.extend([{"queueProject": "C/4"}, {"queueProject": "C/5"}, {"queueProject": ""}, {}])
        labels = project_groups(jobs)
        self.assertEqual(labels, project_groups(list(reversed(jobs))))
        self.assertEqual(len(set(v[0] for v in labels.values())), 6)
        self.assertEqual(len(set(v[1] for v in labels.values())), 6)
        self.assertEqual(labels[""][1], "No project")
        self.assertIn("Project unavailable", labels["C/4"][1])

    def test_hidden_inferred_owner_does_not_join_unassigned_block_and_membership_is_rechecked(self):
        import tasks_ui
        self.home.change("enable")
        for title, link in (("Inferred", {}), ("Unaffiliated", dict(queueProject=""))):
            self.ws.change(dict(op="add", folder=self.case.folder, title=title, prompt="Work", auto=False,
                                pc=False, **link))
        self.ws.settings["hiddenProjects"] = [self.key]
        self.refresh()
        inferred, unassigned = self.q.jobs
        self.assertFalse(inferred.get("linkedProject"))
        self.assertNotEqual(inferred["groupKey"], unassigned["groupKey"])
        self.assertEqual(unassigned["groupName"], "No project")
        self.ws.settings["hiddenProjects"] = []
        self.refresh()
        box = tasks_ui.StartReview(self.home, [self.q.jobs[0]], "My work")
        self.addCleanup(box.deleteLater)
        self.ws.catalog[self.profile]["projects"] = []
        self.ws.catalog_revision += 1
        with self.assertRaisesRegex(ValueError, "changed"):
            box.apply()
        self.assertFalse(any(j["once"] for j in self.ws.jobs))

    def test_review_rejects_limit_change_without_an_edit_version(self):
        import tasks_ui
        a, b, c = self.manual()
        a["limitTokens"] = 200
        self.refresh()
        box = tasks_ui.StartReview(self.home, self.q.jobs)
        self.addCleanup(box.deleteLater)
        a["limitTokens"] = 300
        with self.assertRaisesRegex(ValueError, "changed"):
            box.apply()
        self.assertFalse(any(j["once"] for j in self.ws.jobs))

    def test_assign_into_folded_project_and_unlink(self):
        from tasks_ui import AssignProject
        a, b, c = self.populate()
        self.table.toggle(self.head(self.remote))
        self.q.select_job(a["id"])
        for target in (self.remote, "", self.key):
            dialog = AssignProject(self.home, self.q.selected)
            dialog.project.select(target)
            dialog.apply()
            dialog.reject()
            self.refresh()
            self.assertEqual(self.q.selected["id"], a["id"])
            self.assertEqual(self.q.selected.get("linkedProject", ""), target)
            self.assertIn("Prepare", self.visible())
            self.assertFalse(self.model.headings[self.head(target)].collapsed)
            self.assertEqual(self.q.selected["folder"], self.case.folder)
            self.assertEqual(self.q.selected["taskPriority"], "Low")

    def test_filter_and_jump_to_held_task_after_refresh(self):
        a, b, c = self.populate()
        self.home.change("pause", id=a["id"])
        self.home.change("owner_hold", id=a["id"], value=True)
        self.refresh()
        self.q.filter_by["needs"].click()
        self.assertEqual(self.visible(), ["Prepare"])
        self.assertEqual(self.model.headings[self.head(self.key)].needs, 1)
        self.table.fold_all(True)
        self.refresh()
        self.assertFalse(self.q.run.isEnabled())
        self.q.filter_by["work"].click()
        self.assertEqual(self.visible(), ["Inspect"])
        self.q.select_job(a["id"])
        self.assertTrue(self.q.filter_by["all"].isChecked())
        self.assertEqual(self.q.selected["id"], a["id"])
        self.assertFalse(self.q.run.isEnabled() or self.q.auto.isEnabled())
        self.assertTrue(a["ownerHold"])

    def test_view_is_private_per_account_and_handles_unavailable_storage(self):
        from queue_blocks import QueueTable
        self.populate()
        self.table.toggle(self.head(self.remote))
        self.table.set_grouped(False)
        prefs = self.table.preferences
        self.assertNotIn(self.remote, prefs.read_text())
        self.assertNotIn(self.case.folder, prefs.read_text())
        other = QueueTable(self.ws.file.parent / "other.json")
        stored = QueueTable(self.ws.file)
        self.assertTrue(other.grouped and not other.folded)
        self.assertFalse(stored.grouped)
        self.assertEqual(stored.folded, self.table.folded)
        prefs.write_text("not-json")
        self.assertTrue(QueueTable(self.ws.file).grouped)
        with patch("queue_blocks.atomic_json", side_effect=OSError("read only")):
            self.table.set_grouped(True)
            self.assertEqual(self.visible(), ["Verify", "Prepare"])

    def test_empty_view_recovers_and_task_menu_targets_the_visible_job(self):
        from PySide6.QtWidgets import QMenu
        a, b, c = self.populate()
        self.q.filter_by["needs"].click()
        self.assertEqual(self.model.rowCount(), 0)
        self.assertIsNone(self.table.current())
        self.q.select_job(c["id"])
        self.assertEqual(self.q.selected["title"], "Verify")
        self.table.hit(self.model.index(self.table.currentIndex().row(), 3))
        menu = next(m for m in self.q.findChildren(QMenu) if m.isVisible())
        next(action for action in menu.actions() if action.data() == "Low").trigger()
        menu.hide()
        self.refresh()
        self.assertEqual(self.q.selected["id"], c["id"])
        self.assertEqual([j["taskPriority"] for j in self.ws.jobs], ["Low", "High", "Low"])

    def test_output_can_make_space_without_losing_selection_or_task_settings(self):
        a, b, c = self.populate()
        self.q.select_job(c["id"])
        before = deepcopy(self.ws.jobs)
        old_height = self.table.height()
        self.q.fold_output.click()
        self.case.pump()
        self.assertFalse(self.q.output.isVisible())
        self.assertGreater(self.table.height(), old_height)
        self.refresh()
        self.assertEqual(self.q.selected["id"], c["id"])
        self.q.fold_output.click()
        self.case.pump()
        self.assertTrue(self.q.output.isVisible())
        self.assertEqual(before, self.ws.jobs)

    def test_collapse_from_menu_and_expand_from_priority_view(self):
        from PySide6.QtWidgets import QMenu
        self.populate()
        def choose(text):
            self.q.view.click()
            self.case.pump()
            menu = next(m for m in self.q.findChildren(QMenu) if m.isVisible())
            action = next(a for a in menu.actions() if a.text() == text)
            self.assertTrue(action.isEnabled())
            action.trigger()
            menu.hide()
            self.case.pump()
        choose("Collapse all in this view")
        self.assertEqual(self.visible(), [])
        choose("Priority list")
        self.assertFalse(self.model.headings)
        choose("Project blocks")
        self.assertEqual(self.visible(), [])
        choose("Expand all in this view")
        self.assertEqual(len(self.visible()), 3)

    def test_many_manual_holds_collapse_and_reopen_exactly_once(self):
        a, b, c = self.populate()
        for i in range(26):
            self.ws.change(dict(op="add", folder=self.case.folder, queueProject=self.key, title=f"Review {i}",
                                prompt="Owner review", auto=False, pc=False))
            ident = self.ws.jobs[-1]["id"]
            self.ws.change(dict(op="pause", id=ident))
            self.ws.change(dict(op="owner_hold", id=ident, value=True))
        self.refresh()
        self.q.filter_by["all"].click()
        self.q.select_job(ident)
        self.assertEqual(self.q.selected["title"], "Review 25")
        self.table.fold_all(True)
        self.assertEqual(self.model.rowCount(), 2)
        self.assertEqual(self.model.headings[self.head(self.key)].needs, 26)
        self.refresh()
        self.assertIsNone(self.q.selected)
        self.table.fold_all(False)
        self.assertEqual(self.model.rowCount(), 31)
        self.assertEqual(len(set(self.visible())), 29)
        self.q.select_job(ident)
        self.assertEqual(self.q.selected["title"], "Review 25")
        self.assertFalse(self.q.auto.isEnabled() or self.q.run.isEnabled())
        self.assertTrue(all(j.get("ownerHold") and not j["runs"] for j in self.ws.jobs[3:]))

    def test_blocked_high_priority_does_not_hide_eligible_work(self):
        a, b, c = self.populate()
        b["dependsOn"] = [c["id"]]
        self.refresh()
        self.assertEqual(self.q.upcoming_id, c["id"])
        self.table.fold_all(True)
        self.ws.schedule(self.profile)
        self.assertEqual([r.job["id"] for r in self.ws.runs], [c["id"]])
        self.refresh()
        self.assertEqual(self.visible(), [])
        self.assertEqual(self.model.headings[self.head(self.key)].running, 1)
        self.assertEqual(self.model.headings[self.head(self.remote)].running, 0)
        self.assertEqual(b["dependsOn"], [c["id"]])
