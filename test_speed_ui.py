"""Exercise the real native selectors in a disposable project and account."""
import os
import unittest
from copy import deepcopy
from unittest.mock import patch

import test_release
from models import task_selection
from test_speed import catalogue


@unittest.skipUnless(os.environ.get("CC_TEST_QT") == "1", "Isolated desktop required")
class LinkedChat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_release.Windows.setUpClass()

    def setUp(self):
        ui = self.ui = test_release.Windows()
        self.addCleanup(ui.doCleanups)
        ui.setUp()
        self.home, self.ws, self.chat = ui.home, ui.ws, ui.chat
        self.pump, self.win = ui.f.pump, ui.f.win
        self.profile = ui.profile
        self.catalog = self.ws.catalog[self.profile]
        self.catalog.update(models=catalogue(), modelDefaults=dict(model="example-one", speed="priority"))
        self.ws.threads[0].update(model="example-one", effort="low", turn="completed", lastTurn="previous",
                                  project="a")
        self.ws.catalog_revision += 1
        self.home.refresh()
        self.picker = self.chat.picker

    def start(self):
        self.j = self.ui.queue(auto=True, model="example-one", effort="low", speed="default")
        self.ws.settings["enabled"] = True
        self.ws.schedule(self.profile)
        self.assertEqual(self.j["state"], "Running")
        self.j["codexModel"] = self.j["selectedModel"]
        self.ws.active.turn = "current-turn"
        self.home.refresh()
        self.pump()
        return self.j

    def check_live(self):
        self.home.refresh()
        self.pump()
        self.assertEqual(self.picker.value(), task_selection(self.j))
        self.assertEqual(self.picker.speed.currentText(), "Standard")
        self.assertEqual(self.chat.inherited, self.j["id"])
        self.assertFalse(self.chat.send.isEnabled() or self.chat.pc.isChecked() or self.ws.chat.paid_approval)
        self.assertEqual(self.j["runs"], 1)

    def test_sidebar_follows_active_task_with_same_thread_history(self):
        from chat_ui import USER
        self.start()
        self.home.go(3)
        target = next(self.chat.chats.item(i) for i in range(self.chat.chats.count())
                      if self.chat.chats.item(i).data(USER) == "thread")
        self.chat.chats.setCurrentItem(target)
        self.check_live()
        self.assertEqual(self.chat.payment.currentData(), "codex")

    def test_project_follows_queue_changes_without_copying_permissions(self):
        job = self.start()
        self.home.open_chat(thread="thread")
        self.check_live()
        self.ws.change(dict(op="configure", id=job["id"], effort="high", speed="priority", checkpoint=True))
        self.home.refresh()
        self.assertEqual(self.picker.value(), dict(model="example-one", effort="high", speed="priority"))
        self.assertEqual((job["effort"], job["speed"]), ("low", "default"))
        self.assertIn("Running", self.chat.model_note.text())
        self.assertIn("Standard", self.chat.model_note.text())
        self.assertFalse(self.chat.checks.backup.isChecked() or self.chat.pc.isChecked())
        self.ws.change(dict(op="clear_changes", id=job["id"]))
        self.check_live()

    def test_confirmed_speed_is_live_only_and_auto_does_not_promise_the_profile_default(self):
        from types import SimpleNamespace
        job = self.start()
        job.pop("speed")
        self.home.open_chat(thread="thread")
        self.assertEqual(self.picker.speed.currentText(), "Auto")
        self.assertIn("remembered", self.picker.speed.toolTip())
        with patch.object(self.ws.active, "client", SimpleNamespace(run_speed="default")):
            self.home.refresh()
            self.assertIn("Standard", self.chat.model_note.text())
            self.assertEqual(self.home.state["jobs"][0]["confirmedSpeed"], "default")
        self.assertFalse(self.ws.view()["jobs"][0]["confirmedSpeed"])
        self.assertNotIn("confirmedSpeed", job)
        self.assertNotIn("confirmedSpeed", self.ws.file.read_text())

    def test_queue_and_comparison_use_the_same_settings(self):
        from chat_ui import QueueComparison
        self.start()
        self.home.queue.open_chat.click()
        self.check_live()
        dlg = QueueComparison(self.home)
        self.addCleanup(dlg.reject)
        self.assertEqual([x.text() for x in dlg.values[:6]],
                         ["Example One"] * 2 + ["Low"] * 2 + ["Standard"] * 2)
        self.picker.speed.select("priority")
        self.chat.prompt.setPlainText("Keep this message")
        self.home.refresh()
        self.assertIsNone(self.chat.inherited)
        dlg.save_btn.click()
        self.check_live()
        self.assertEqual(self.chat.prompt.toPlainText(), "Keep this message")

    def test_model_effort_and_speed_edited_in_chat_never_change_queue(self):
        self.start()
        self.home.queue.open_chat.click()
        self.check_live()
        expected = task_selection(self.j)
        self.picker.model.select("example-two")
        self.picker.speed.select("ultrafast")
        self.chat.prompt.setPlainText("Private draft")
        self.home.go(1)
        self.home.queue.open_chat.click()
        self.home.refresh()
        self.assertEqual(self.picker.value(), dict(model="example-two", effort="", speed="ultrafast"))
        self.assertEqual(task_selection(self.j), expected)
        self.assertEqual(self.chat.prompt.toPlainText(), "Private draft")
        self.assertIsNone(self.chat.inherited)
        self.assertFalse(self.chat.send.isEnabled() or self.ws.active.cancelled)

    def test_distinct_conversation_does_not_inherit_and_manual_choice_survives(self):
        self.ws.threads.append(dict(self.ws.threads[0], id="second"))
        self.ws.catalog_revision += 1
        self.start()
        self.home.open_chat(thread="thread")
        self.check_live()
        self.picker.effort.select("high")
        self.picker.speed.select("priority")
        self.home.open_chat(thread="second")
        self.assertEqual(self.picker.value(), dict(model="", effort=""))
        self.home.open_chat(thread="thread")
        self.assertEqual(self.picker.value(), dict(model="example-one", effort="high", speed="priority"))
        self.assertFalse(self.chat.inherited)

    def test_speed_can_be_chosen_from_auto_without_changing_effort(self):
        self.home.go(3)
        self.assertIn("Fast", self.picker.speed.currentText())
        self.assertEqual(self.picker.value(), dict(model="", effort=""))
        self.assertTrue(self.picker.speed.isEnabled())
        self.picker.speed.select("default")
        self.home.refresh()
        self.assertEqual(self.picker.value(), dict(model="example-one", effort="", speed="default"))
        self.picker.model.select("")
        self.assertEqual(self.picker.value(), dict(model="", effort=""))
        self.assertEqual(self.catalog["modelDefaults"]["speed"], "priority")

    def test_click_and_keyboard_selection_from_visible_lists(self):
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QKeyEvent, QMouseEvent
        from PySide6.QtWidgets import QApplication
        self.home.go(3)
        field = self.picker.speed
        for speed in ("priority", "default"):
            field.showPopup()
            self.pump()
            view = field.view()
            index = view.model().index(field.findData(speed), 0)
            self.assertTrue(view.isVisible() and index.isValid())
            point, viewport = view.visualRect(index).center(), view.viewport()
            left = Qt.MouseButton.LeftButton
            for kind, held in ((QEvent.Type.MouseButtonPress, left),
                               (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
                QApplication.sendEvent(viewport, QMouseEvent(
                    kind, QPointF(point), QPointF(viewport.mapToGlobal(point)),
                    left, held, Qt.KeyboardModifier.NoModifier))
            self.pump()
            self.assertFalse(view.isVisible())
            self.assertEqual(field.currentData(), speed)
        field.showPopup()
        self.pump()
        for key in (Qt.Key.Key_Home, Qt.Key.Key_Return):
            for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                QApplication.sendEvent(field.view(), QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier))
        self.pump()
        self.assertEqual(self.picker.value(), dict(model="example-one", effort=""))
        self.assertFalse(self.ws.active)

    def test_speed_capabilities_are_refreshed_in_place(self):
        self.home.go(3)
        self.picker.model.select("example-one")
        self.picker.speed.select("priority")
        self.catalog["models"] = {}
        self.ws.catalog_revision += 1
        self.home.refresh()
        self.assertEqual(self.picker.speed.currentText(), "Unavailable")
        self.catalog["models"] = catalogue()
        self.ws.catalog_revision += 1
        self.home.refresh()
        self.assertEqual(self.picker.speed.currentText(), "Fast")
        self.picker.speed.select("")
        self.assertNotIn("speed", self.picker.value())

    def test_draft_follows_only_its_own_profile(self):
        self.home.go(3)
        self.picker.speed.select("priority")
        snapshot = self.home.state
        second = dict(snapshot, settings=dict(snapshot["settings"], profile="second"),
                      chat=dict(snapshot["chat"], profile="second"), jobs=[],
                      catalog={"second": dict(models=catalogue(), threads=[], projects=[])})
        self.chat.refresh_model(second, None, True)
        self.assertEqual(self.picker.value(), dict(model="", effort=""))
        self.picker.model.select("example-two")
        self.picker.speed.select("ultrafast")
        self.chat.refresh_model(snapshot, None, True)
        self.assertEqual(self.picker.value()["speed"], "priority")

    def test_choices_follow_capabilities_and_lost_support_never_upgrades_silently(self):
        self.home.go(3)
        speed = self.picker.speed
        self.picker.model.select("example-one")
        self.assertEqual(speed.findData("ultrafast"), -1)
        self.picker.model.select("example-two")
        speed.select("ultrafast")
        self.assertIn("allowance", speed.toolTip())
        self.catalog["models"] = deepcopy(self.catalog["models"])
        del self.catalog["models"]["example-two"]["speeds"]["ultrafast"]
        self.ws.catalog_revision += 1
        self.home.refresh()
        self.assertEqual(speed.currentText(), "Unavailable")
        self.assertEqual(speed.currentData(), "ultrafast")
        speed.select("")
        self.assertNotIn("speed", self.picker.value())

    def test_paid_chat_hides_codex_speed_and_restores_unsent_choice(self):
        self.home.go(3)
        self.picker.speed.select("default")
        self.chat.payment.select("api")
        self.home.refresh()
        self.assertFalse(self.picker.isVisible())
        self.assertTrue(self.chat.api_model.isVisible())
        self.chat.payment.select("codex")
        self.home.refresh()
        self.assertTrue(self.picker.speed.isVisible())
        self.assertEqual(self.picker.value()["speed"], "default")
        self.assertFalse(self.ws.active or self.ws.chat.paid_approval)

    def test_task_settings_stage_for_the_next_turn_and_reset_to_auto(self):
        from model_ui import TaskModel
        job = self.start()
        for choice in ("priority", ""):
            dlg = TaskModel(self.home, self.home.queue.selected)
            self.addCleanup(dlg.reject)
            dlg.picker.speed.select(choice)
            with patch("task_panel.message", return_value=True):
                dlg.save()
            self.assertFalse(dlg.error.text(), dlg.error.text())
            self.assertEqual(job["nextSettings"]["speed"], choice)
            self.assertEqual(job["speed"], "default")
            self.home.refresh()
        self.ws.active.cancel()
        self.ws.active.execute()
        self.assertNotIn("speed", job)
        self.assertEqual(job["state"], "Paused")

    def test_new_queue_form_saves_speed_and_legacy_dialog_can_clear_it(self):
        from model_ui import TaskModel
        self.home.dashboard.start_task()
        form = self.home.queue.composer
        form.picker.model.select("example-two")
        form.picker.speed.select("ultrafast")
        form.auto.setChecked(False)
        form.prompt.setPlainText("Local check")
        form.send.click()
        self.pump()
        job, = self.ws.jobs
        self.assertEqual(job["speed"], "ultrafast")
        self.assertNotIn("speed", form.picker.value())
        dlg = TaskModel(self.home, job)
        self.addCleanup(dlg.reject)
        self.assertEqual(dlg.picker.value(), task_selection(job))
        dlg.picker.speed.select("")
        dlg.save()
        self.assertNotIn("speed", job)
        self.assertFalse(job["auto"] or self.ws.settings["enabled"])

    def test_comparison_detects_speed_change_even_if_model_stays_the_same(self):
        from chat_ui import QueueComparison
        job = self.ui.queue(model="example-one", effort="low", speed="priority")
        self.home.open_chat(thread="thread")
        self.chat.prompt.setPlainText("An unsent message")
        box = QueueComparison(self.home)
        self.addCleanup(box.reject)
        job["speed"] = "default"
        box.save_btn.click()
        self.assertIn("changed", box.error.text())
        self.assertEqual(self.chat.prompt.toPlainText(), "An unsent message")
        self.assertFalse(self.ws.active or self.ws.chat.paid_approval)

    def test_missing_capability_leaves_an_older_task_on_auto(self):
        self.catalog["models"] = {k: dict(v, speeds={}) for k, v in catalogue().items()}
        job = self.ui.queue(model="example-one", effort="high")
        self.home.open_chat(thread="thread")
        self.pump()
        self.assertFalse(self.picker.speed.isEnabled())
        self.assertEqual(self.picker.value(), task_selection(job))
        self.assertNotIn("speed", self.picker.value())

    def test_unrelated_profile_folder_or_ambiguous_jobs_are_not_auto_selected(self):
        from chat_ui import chat_tasks, linked_model_task
        j = self.ui.queue(model="example-one", effort="high", speed="priority")
        self.home.open_chat(thread="thread")
        other = dict(j, id="other", speed="default")
        state = dict(self.home.state, jobs=[j, other, dict(j, profile="elsewhere"), dict(j, folder="/elsewhere")])
        links = chat_tasks(state)
        self.assertEqual(links, [j, other])
        self.assertIsNone(linked_model_task(links, None))
        self.assertIs(linked_model_task(links, None, "other"), other)
        j["state"] = "Running"
        self.assertIs(linked_model_task(links, None), j)
        j["state"], other["state"] = "Done", "Done"
        other["lastTurn"] = "latest"
        self.assertIs(linked_model_task(links, {"lastTurn": "latest"}), other)
        self.assertIsNone(linked_model_task(links, {"lastTurn": "different"}))

    def test_older_completed_task_needs_deliberate_copy_and_keeps_existing_text(self):
        from chat_ui import QueueComparison
        job = self.ui.queue(model="example-one", effort="low", speed="default")
        job.update(state="Done", lastTurn="long-ago")
        self.home.open_chat(thread="thread")
        self.chat.prompt.setPlainText("Leave this unsent")
        self.home.refresh()
        self.assertEqual(self.picker.value(), dict(model="", effort=""))
        self.assertIn("earlier task", self.chat.model_note.text())
        box = QueueComparison(self.home)
        self.addCleanup(box.reject)
        box.save_btn.click()
        self.home.refresh()
        self.assertEqual(self.picker.value(), task_selection(job))
        self.assertEqual(self.chat.prompt.toPlainText(), "Leave this unsent")
        self.assertFalse(self.ws.active or self.ws.chat.paid_approval)

    def test_queue_settings_dont_follow_the_same_id_into_a_changed_directory(self):
        self.start()
        self.home.open_chat(thread="thread")
        self.picker.speed.select("priority")
        state = self.home.state
        other = dict(state, chat=dict(state["chat"], folder=self.ui.folder + "-another"))
        self.chat.refresh_model(other, None, False)
        self.assertEqual(self.picker.value(), dict(model="", effort=""))
        self.assertIsNone(self.chat.inherited)
        self.chat.refresh_model(state, None, False)
        self.assertEqual(self.picker.value()["speed"], "priority")
