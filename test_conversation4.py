"""Desktop 4.0 local chat, navigation, scheduling and timing regression coverage."""
import os
import time
import unittest
from unittest.mock import patch

import chat_state
import conversation
import task_stats
import test_chat_tools


class Times(unittest.TestCase):
    def test_history_uses_item_then_turn_time_and_never_guesses_missing_values(self):
        stamps = []
        turns = [dict(id="b", items=[dict(type="agentMessage", text="Two")]),
                 dict(id="a", startedAt=1000, completedAt=1005, items=[
                     dict(type="userMessage", content=[dict(type="text", text="Start")]),
                     dict(type="fileChange"), dict(type="agentMessage", completedAtMs=1004999, text="One")])]
        rows = conversation.history_rows(turns, stamps)
        self.assertEqual(rows, [("You","Start"), ("Codex","One"), ("Codex","Two")])
        self.assertEqual(stamps, [1000, 1004.999, None])

    def test_approval_and_complete_durations(self):
        job = dict(state="Running", runs=1, source="codex", startedAt=5000, waitingSince=5080,
                   approvalSeconds=10, activeSeconds=12, waitingSeconds=35)
        self.assertEqual(task_stats.durations(job, 5100), (82, 65))
        with patch('task_stats.time.time', return_value=5100):
            task_stats.stop(job, "Done", "OK")
        self.assertEqual(task_stats.timing(job, 5555)[0], "00:01:40")
        self.assertIn("Waiting 00:01:05", task_stats.timing(job)[1])
        self.assertEqual(task_stats.clock_text(361500), "100:25:00")

    def test_interruption_stops_at_observed_activity_excluding_downtime(self):
        job = dict(state="Review", runs=2, startedAt=1000, waitingSince=1012, heartbeat=1020, modified=1030)
        task_stats.interrupt(job)
        self.assertEqual(task_stats.durations(job,50000), (12,18))
        self.assertIn("Last seen", task_stats.timing(job,50000)[1])
        self.assertEqual(task_stats.timing(job,50000)[0],"00:00:30")
        task_stats.interrupt(job)
        self.assertEqual(len(job["turnHistory"]),1)

    def test_countdown_requires_fresh_readings_for_all_blocking_windows(self):
        state = dict(settings=dict(enabled=True, profile="a",reserve=10), checked=950,
                     limits=dict(windows=[dict(left=0, reset=1020), dict(left=7, reset=1210)]))
        job = dict(profile="a", state="Waiting", auto=True, waitReason="Waiting for allowance")
        self.assertIn("00:03:30", task_stats.waiting_details(job, state, 1000))
        state["limits"]["windows"][0]["reset"] = None
        self.assertNotIn("Recheck in", task_stats.waiting_details(job, state, 1000))
        state["limits"]["windows"][0]["reset"] = 1020
        state["checked"] = 25
        self.assertNotIn("Recheck in", task_stats.waiting_details(job, state, 1000))
        state["settings"]["enabled"] = False
        self.assertIn("Enable queue", task_stats.waiting_details(job, state, 1000))


@unittest.skipUnless(os.getenv("CC_TEST_QT")=="1", "Private Qt display required")
class ChatFlows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_chat_tools.ChatTools.setUpClass()

    def setUp(self):
        t = self.case = test_chat_tools.ChatTools()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.p, self.home, self.ws, self.pump = t.page, t.home, t.ws, t.pump
        self.c = self.ws.chat

    def refresh(self):
        self.home.refresh()
        self.pump()

    def add_project_chats(self, *ids):
        first = self.ws.threads[0]
        first["lastTurn"] = "baseline"
        for ident in ids:
            self.ws.threads.append(dict(first, id=ident, title="Check " + ident,
                                        updated=first["updated"] - len(self.ws.threads)))
        self.ws.catalog[self.case.profile]["threads"] = self.ws.threads
        self.ws.catalog_revision += 1
        self.refresh()

    def inbox_items(self):
        return [self.p.chats.item(i) for i in range(self.p.chats.count())]

    def press_inbox(self, key):
        from PySide6.QtCore import Qt, QEvent
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QApplication
        for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            QApplication.sendEvent(self.p.chats, QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier))
        self.pump()

    def test_two_project_chats_fold_and_open_by_touch_or_keyboard_without_dispatch(self):
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QApplication
        from chat_ui import USER
        self.add_project_chats("Verify")
        view = self.p.chats
        self.assertEqual(view.count(), 1)
        head = view.item(0)
        self.assertIsNone(head.data(USER))
        self.assertIn("My work", head.text())
        self.assertIn("2 chats", head.text())
        self.assertIn("2 chats", self.p.count.text())
        self.assertIn("Collapsed", head.data(Qt.ItemDataRole.AccessibleTextRole))
        self.assertGreaterEqual(view.visualItemRect(head).height(), 44)
        viewport, point = view.viewport(), view.visualItemRect(head).center()
        left = Qt.MouseButton.LeftButton
        for kind, held in ((QEvent.Type.MouseButtonPress, left),
                           (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
            QApplication.sendEvent(viewport, QMouseEvent(kind, QPointF(point), QPointF(viewport.mapToGlobal(point)),
                                                        left, held, Qt.KeyboardModifier.NoModifier))
        self.pump()
        self.assertEqual([item.data(USER) for item in self.inbox_items()], [None, "thread", "Verify"])
        self.ws.catalog_revision += 1
        self.refresh()
        self.assertIn("Expanded", view.item(0).data(Qt.ItemDataRole.AccessibleTextRole))
        self.assertEqual(view.currentRow(), 0)
        for key, size in ((Qt.Key.Key_Right, 3), (Qt.Key.Key_Left, 1), (Qt.Key.Key_Left, 1),
                          (Qt.Key.Key_Space, 3), (Qt.Key.Key_Return, 1), (Qt.Key.Key_Enter, 3)):
            self.press_inbox(key)
            self.assertEqual(view.count(), size)
            self.assertFalse(self.c.thread)
        self.press_inbox(Qt.Key.Key_Down)
        self.assertEqual(self.c.thread, "thread")
        self.press_inbox(Qt.Key.Key_Down)
        self.assertEqual(self.c.thread, "Verify")
        self.assertFalse(self.ws.jobs or self.ws.active)

    def test_project_header_is_never_a_chat_or_delete_target(self):
        from PySide6.QtCore import Qt
        from chat_ui import USER
        self.add_project_chats("Second", "Third")
        self.case.fixture()
        view = self.p.chats
        self.assertIsNone(view.item(0).data(USER))
        view.setCurrentRow(0)
        self.press_inbox(Qt.Key.Key_Right)
        view.setCurrentRow(1)
        self.assertTrue(self.p.delete_btn.isEnabled())
        view.setCurrentRow(0)
        self.press_inbox(Qt.Key.Key_Left)
        self.ws.catalog_revision += 1
        self.refresh()
        self.assertEqual(view.count(), 1)
        self.assertFalse(self.p.delete_btn.isEnabled() or self.p.organize.isEnabled())
        with patch.object(self.home, "delete_chat") as delete, patch.object(self.p, "chat_options") as options:
            self.press_inbox(Qt.Key.Key_Delete)
            self.p.delete_chat()
            self.p.show_menu()
            self.p.chat_menu(view.visualItemRect(view.item(0)).center())
            delete.assert_not_called()
            options.assert_not_called()
        self.assertEqual(self.c.thread, "thread")
        self.assertEqual(self.c.messages[-1], ("Codex", "Answer"))
        self.assertEqual(len(self.ws.threads), 3)

    def test_opening_a_grouped_chat_reveals_it_but_refresh_respects_manual_collapse(self):
        from PySide6.QtCore import Qt
        from chat_ui import USER
        self.add_project_chats("Third", *(str(i) for i in range(50)), "Second")
        self.home.open_chat(thread="Third")
        self.refresh()
        view = self.p.chats
        self.assertEqual(view.currentItem().data(USER), "Third")
        self.assertTrue(self.p.delete_btn.isEnabled())
        view.setCurrentRow(0)
        self.press_inbox(Qt.Key.Key_Left)
        self.ws.catalog_revision += 1
        self.refresh()
        self.assertEqual(view.count(), 1)
        self.assertEqual(self.c.thread, "Third")
        self.p.search.setText("Check Second")
        view.setCurrentRow(0)
        self.p.search.clear()
        self.pump()
        self.assertEqual(view.currentItem().data(USER), "Second")
        self.assertTrue(view.visualItemRect(view.currentItem()).intersects(view.viewport().rect()))
        self.assertEqual(self.c.thread, "Second")
        view.scrollToTop()
        self.ws.catalog_revision += 1
        self.refresh()
        self.assertEqual(view.verticalScrollBar().value(), 0)
        self.assertFalse(self.ws.jobs or self.ws.active)

    def test_folded_activity_search_filters_pins_and_drafts_keep_individual_chats(self):
        from PySide6.QtCore import Qt
        from chat_ui import USER
        self.add_project_chats("Live", "Build", "Pinned", "Draft")
        self.p.update_metadata("Pinned", pinned=True)
        self.p.drafts["Draft"] = "Private draft"
        self.ws.threads[1]["active"] = True
        self.ws.threads[2]["lastTurn"] = "new"
        self.ws.catalog_revision += 1
        self.refresh()
        items = self.inbox_items()
        self.assertEqual({i.data(USER) for i in items}, {None, "Pinned", "Draft"})
        head = items[0]
        self.assertIn("3 chats", head.text())
        self.assertIn("1 active", head.text())
        self.assertIn("1 unread", head.text())
        self.assertIn("1 unread", head.data(Qt.ItemDataRole.AccessibleTextRole))
        self.assertNotIn("Private", str([i.text() for i in items]))
        self.assertEqual(self.p.active_count.text(), "● 1")
        self.p.search.setText("Check Build")
        self.assertEqual([i.data(USER) for i in self.inbox_items()], ["Build"])
        self.p.search.setText("My work")
        self.assertEqual(len(self.inbox_items()), 5)
        self.p.search.clear()
        for choice, expected in (("running", "Live"), ("drafts", "Draft"), ("pinned", "Pinned")):
            self.p.filter.select(choice)
            self.assertEqual([i.data(USER) for i in self.inbox_items()], [expected])
        self.p.filter.select("all")
        self.assertEqual(len(self.inbox_items()), 3)
        self.p.chats.setCurrentItem(next(i for i in self.inbox_items() if i.data(USER) == "Pinned"))
        self.assertEqual(self.c.thread, "Pinned")
        self.assertEqual(len(self.inbox_items()), 3)
        self.p.update_metadata("Build", archived=True)
        self.assertIn("2 chats", self.p.chats.item(0).text())
        self.p.filter.select("archived")
        self.assertEqual([i.data(USER) for i in self.inbox_items()], ["Build"])
        self.assertEqual(self.p.drafts["Draft"], "Private draft")

    def test_project_inbox_separates_profiles_same_names_hidden_and_unlinked_chats(self):
        from PySide6.QtCore import Qt
        from chat_ui import USER
        import workspace as w
        self.add_project_chats("Second", "Unlinked")
        self.ws.settings["threadProjects"][self.case.profile] = {"Unlinked": ""}
        other = "Other profile"
        with patch.dict(w.PROFILES, {other: self.case.path / "other"}):
            self.ws.catalog[other] = dict(
                projects=[dict(id="a", name="My work", roots=[dict(path=self.case.folder)])],
                threads=[dict(t, profile=other) for t in self.ws.threads[:2]])
            self.ws.catalog_revision += 1
            self.refresh()
            items = self.inbox_items()
            self.assertEqual([item.data(USER) for item in items].count(None), 2)
            self.assertEqual([item.data(USER) for item in items if item.data(USER)], ["Unlinked"])
            remote = next(item for item in items if other in item.text())
            self.p.chats.setCurrentItem(remote)
            self.press_inbox(Qt.Key.Key_Right)
            self.assertEqual({i.data(USER) for i in self.inbox_items() if i.data(USER)},
                             {"Unlinked", "other/" + other + "/Second", "other/" + other + "/thread"})
            self.assertEqual(self.p.profile, self.case.profile)
            self.ws.settings["hiddenProjects"] = [self.case.profile + "/project/a"]
            self.ws.catalog_revision += 1
            self.refresh()
            self.assertEqual([i.data(USER) for i in self.inbox_items()].count(None), 1)
            self.assertIn("thread", [i.data(USER) for i in self.inbox_items()])
            with patch("home.message", return_value=False):
                self.p.chats.setCurrentItem(next(i for i in self.inbox_items()
                                                 if i.data(USER) == "other/" + other + "/Second"))
            self.assertEqual(self.p.profile, self.case.profile)
            self.assertFalse(self.c.thread or self.ws.active)

    def test_shared_chat_badge_and_links_prefer_running_then_latest_relevant_task(self):
        from chat_ui import QueueComparison
        self.ws.change(dict(op="add", folder=self.case.folder, thread="thread",
                            title="First", prompt="Verify", auto=False, pc=False))
        first = self.ws.jobs[0]
        first.update(state="Done", modified=10)
        second = dict(first, id="second", title="Next", state="Paused", modified=90)
        running = dict(first, id="third", title="Current", state="Running", modified=20,
                       waitingSince=time.time())
        self.ws.jobs += [second, running]
        self.case.fixture()
        def present():
            state = self.home.state
            state["jobs"] = [dict(j, taskStatus=(j["state"] if j["state"] != "Done" else
                                                  "Needs review" if j["id"] == "third" else "Finished"))
                             for j in (first, second, running)]
            self.p.refresh(state, self.home.dashboard.projects)
            return self.p.chats.item(0).text()
        self.assertIn("Approval needed", present())
        self.assertEqual(self.p.chats.count(), 1)
        with patch.object(self.home, "go"), patch.object(self.home.queue, "select_job") as show:
            self.p.queue_chat(self.p.rows[0])
            show.assert_called_once_with("third")
            running.update(state="Done", modified=110)
            running.pop("waitingSince")
            self.assertIn("Paused", present())
            self.p.queue_chat(self.p.rows[0])
            show.assert_called_with("second")
            second["state"] = "Done"
            self.assertIn("Needs review", present())
            self.assertEqual(self.p.chats.count(), 1)
            self.p.queue_chat(self.p.rows[0])
            show.assert_called_with("third")
            box = QueueComparison(self.home)
            self.addCleanup(box.reject)
            self.assertEqual(box.choice.currentData(), "third")
            self.assertIn("Needs review", box.choice.currentText())
            self.assertFalse(self.p.inherited)
            self.home.state["jobs"] = [dict(first)]
            self.p.refresh(self.home.state, self.home.dashboard.projects)
            self.assertIn("Turn finished", self.p.chats.item(0).text())

    def test_duplicate_saved_row_cannot_turn_a_single_shared_conversation_into_a_group(self):
        from chat_ui import USER
        self.ws.threads.append(dict(self.ws.threads[0]))
        self.ws.catalog[self.case.profile]["threads"] = self.ws.threads
        self.ws.catalog_revision += 1
        self.refresh()
        self.assertEqual([i.data(USER) for i in self.inbox_items()], ["thread"])
        self.assertIn("1 chat", self.p.count.text())
        self.assertEqual(len(self.ws.threads), 2)

    def test_same_name_projects_keep_independent_labels_and_keyboard_state(self):
        from PySide6.QtCore import Qt
        from chat_ui import USER
        self.add_project_chats("Second", "Build", "Verify")
        projects = self.ws.catalog[self.case.profile]["projects"]
        projects[1].update(name=projects[0]["name"], roots=[dict(path=str(self.case.path / "Second folder"))])
        self.ws.settings["threadProjects"][self.case.profile] = {"Build": "b", "Verify": "b"}
        self.ws.catalog_revision += 1
        self.refresh()
        first, second = self.inbox_items()
        self.assertNotEqual(first.data(Qt.ItemDataRole.AccessibleTextRole),
                            second.data(Qt.ItemDataRole.AccessibleTextRole))
        self.assertIn("Second folder", second.text())
        self.p.chats.setCurrentItem(second)
        self.press_inbox(Qt.Key.Key_Right)
        self.assertEqual([i.data(USER) for i in self.inbox_items()], [None, None, "Build", "Verify"])
        self.ws.threads[-1]["updated"] += 100
        self.ws.catalog_revision += 1
        self.refresh()
        self.assertEqual([i.data(USER) for i in self.inbox_items()], [None, "Verify", "Build", None])
        self.assertEqual(self.p.chats.currentRow(), 0)

    def test_delayed_history_resize_live_and_user_scroll(self):
        self.p.select(thread="thread")
        self.pump()
        self.assertTrue(self.c.loading)
        self.c.messages = [("Codex", f"{n} " + "A long message " * 12) for n in range(155)]
        self.c.loading = False
        self.home.refresh()
        self.case.win.resize(1040, 666)
        self.pump()
        scroll = self.p.log.verticalScrollBar()
        self.assertGreater(scroll.maximum(), 1000)
        self.assertEqual(scroll.value(), scroll.maximum())
        scroll.setValue(120)
        self.c.append_message("Codex", "An update")
        self.refresh()
        self.assertEqual(scroll.value(), 120)
        self.assertIn("New", self.p.log.jump.text())
        self.assertTrue(self.p.log.jump.isVisible())
        self.p.log.jump.click()
        self.pump()
        self.assertEqual(scroll.value(), scroll.maximum())
        self.assertFalse(self.p.log.jump.isVisible())
        self.c.append_message("Codex", "Another")
        self.refresh()
        self.assertEqual(scroll.value(), scroll.maximum())
        self.p.reload_chat()
        self.c.messages = [("Codex","Newest line")]*51
        self.c.loading = False
        self.refresh()
        self.assertEqual(scroll.value(), scroll.maximum())

    def test_theme_reflow_keeps_latest_and_respects_reader_position(self):
        import appearance
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        self.addCleanup(appearance.apply, app, app.property("customTheme") or "dark")
        self.case.fixture()
        self.c.messages = [("You", "Another question"), ("Codex", "**Heading**\nFirst\n\n• Task")] * 30
        self.refresh()
        bar = self.p.log.verticalScrollBar()
        for theme in ("light", "dark"):
            appearance.apply(app, theme)
            self.refresh()
            self.assertGreater(bar.maximum(), 500)
            self.assertEqual(bar.value(), bar.maximum())
            self.assertFalse(self.p.log.jump.isVisible())
        bar.setValue(80)
        appearance.apply(app, "light")
        self.refresh()
        self.assertEqual(bar.value(), 80)
        self.assertTrue(self.p.log.jump.isVisible())

    def test_older_messages_preserve_reader_and_search(self):
        self.case.fixture()
        self.c.cursor = "older"
        self.c.messages = [("You", "How can we find this?"),
                           ("Codex", "Try\n```\nfind file\n```")] * 30
        self.refresh()
        bar = self.p.log.verticalScrollBar()
        bar.setValue(60)
        distance = bar.maximum()-bar.value()
        self.p.more()
        self.c.messages.insert(0, ("Codex", "Find this before the first page"))
        self.c.cursor, self.c.older_page, self.c.loading = None, False, False
        self.refresh()
        self.assertAlmostEqual(bar.maximum()-bar.value(), distance, delta=3)
        f = self.p.find
        f.begin()
        f.query.setText("find")
        f.update_results()
        self.assertEqual(len(f.matches), 61)
        f.author.select("You")
        self.assertEqual(len(f.matches), 30)
        f.author.select("Codex")
        self.assertEqual(len(f.matches), 31)
        self.assertEqual(self.p.log.textCursor().selectedText(), "Find")
        f.next.click()
        self.assertEqual(self.p.log.textCursor().selectedText(), "find")
        f.finish()
        self.assertFalse(self.p.log.extraSelections())

    def test_search_stream_reuses_stable_history_and_handles_unicode(self):
        self.case.fixture()
        self.c.messages = [("You", "📁 file and file"), ("Codex", "Code\n```\n📄 file\n```")]
        self.p.reply_timer.stop()
        self.p.transcript(dict(self.c.view(),live="Third file"))
        finder = self.p.find
        finder.begin()
        finder.query.setText("file")
        finder.update_results()
        self.assertEqual(len(finder.matches),4)
        initial = finder.matches[:3]
        for _ in range(4):
            self.assertEqual(self.p.log.textCursor().selectedText(),"file")
            finder.next.click()
        self.p.transcript(dict(self.c.view(),live="📄 File one, file two"))
        self.assertEqual(finder.matches[:3],initial)
        self.assertEqual(len(finder.matches),5)
        self.assertEqual(len(self.p.log.boundaries()),3)
        finder.author.select("Codex")
        self.assertEqual(len(finder.matches),3)
        self.p.transcript(dict(self.c.view(),live="Finished"))
        self.assertEqual(len(finder.matches),1)
        self.assertEqual(self.p.log.textCursor().selectedText(),"file")

    def test_sidebar_restore_focus_and_profile_independent_text_only_drafts(self):
        self.case.fixture()
        before = self.p.log.width()
        self.p.toggle_list.click()
        self.pump()
        self.assertTrue(self.ws.settings["chatListHidden"])
        self.assertGreater(self.p.log.width(), before)
        self.p.focus.click()
        self.p.focus.click()
        self.assertFalse(self.p.side.isVisible())
        self.p.toggle_list.click()
        self.pump()
        self.assertTrue(self.p.side.isVisible())
        self.p.split.moveSplitter(320, 1)
        self.p.close_session()
        self.assertAlmostEqual(self.ws.settings["chatListWidth"],320,delta=4)
        self.p.prompt.setPlainText("private text")
        self.p.files = [test_chat_tools.Attachment("hello.txt", text="attachment contents")]
        self.p.flush_drafts()
        self.assertFalse(chat_state.account_file(self.ws, "drafts").exists())
        self.ws.settings["persistDrafts"] = True
        self.p.privacy_changed()
        path = chat_state.account_file(self.ws, "drafts")
        self.assertNotIn("attachment contents", path.read_text())
        self.assertEqual(chat_state.load_drafts(self.ws, self.p.profile), {"thread": "private text"})
        self.assertEqual(chat_state.load_drafts(self.ws, "unrelated"), {})
        self.p.discard_draft()
        self.assertFalse(path.exists())
        self.p.undo_action()
        self.assertEqual(self.p.prompt.toPlainText(), "private text")
        self.p.flush_drafts()
        self.ws.settings["persistDrafts"] = False
        self.p.privacy_changed()
        self.assertFalse(path.exists())

    def test_unsent_project_drafts_discoverable_without_a_thread_or_dispatch(self):
        self.ws.settings["persistDrafts"] = True
        self.p.select(self.case.folder, project="a")
        self.p.prompt.setPlainText("do not send this without review")
        self.p.flush_drafts()
        self.p.select(thread="thread")
        self.refresh()
        self.p.filter.select("drafts")
        self.assertEqual(self.p.chats.count(),1)
        item = self.p.chats.item(0)
        self.assertIn("New chat",item.text())
        self.assertNotIn("do not send",item.text())
        self.p.chats.setCurrentRow(0)
        self.refresh()
        self.assertEqual(self.p.prompt.toPlainText(),"do not send this without review")
        self.assertEqual(self.ws.chat.folder,self.case.folder)
        self.assertFalse(self.ws.chat.thread or self.ws.active)
        self.assertFalse(self.p.delete_btn.isEnabled())
        self.p.discard_draft()
        self.refresh()
        self.assertEqual(self.p.chats.count(),0)

    def test_undo_archive_assignment_and_removed_pending_task(self):
        self.case.fixture()
        self.p.update_metadata("thread", archived=True)
        self.assertFalse(self.p.chats.count())
        self.p.undo_action()
        self.assertEqual(self.p.chats.count(), 1)
        self.p.assign_thread_project("thread", "b")
        self.p.undo_action()
        self.assertEqual(self.c.project, "a")
        self.assertNotIn("thread",self.ws.settings["threadProjects"].get(self.p.profile,{}))
        for i in range(2):
            self.ws.change(dict(op="add", title=str(i), folder=self.case.folder, prompt="Review", pc=False, auto=True))
        a, b = self.ws.jobs
        self.p.undo.queue("up", b["id"])
        self.assertEqual(self.ws.jobs, [b,a])
        self.p.undo_action()
        self.assertEqual(self.ws.jobs, [a,b])
        self.p.undo.queue("remove", a["id"])
        self.assertEqual(self.ws.jobs, [b])
        self.p.undo_action()
        restored = self.ws.jobs[0]
        self.assertEqual(restored["id"], a["id"])
        self.assertEqual(restored["state"], "Paused")
        self.assertFalse(restored["auto"] or restored["once"] or restored["pc"])

    def test_unread_updates_and_time_modes(self):
        from task_stats import stamp
        t = self.ws.threads[0]
        t["lastTurn"] = "one"
        self.ws.catalog_revision += 1
        self.refresh()
        self.assertNotIn("Unread", self.p.chats.item(0).text())
        t["lastTurn"] = "two"
        self.ws.catalog_revision += 1
        self.refresh()
        self.assertIn("Unread", self.p.chats.item(0).text())
        self.case.fixture()
        self.c.times = [time.time()-120,time.time()-65]
        self.c.started_at, self.c.ended_at = self.c.times
        self.ws.settings.update(chatTimestamps="exact")
        self.refresh()
        self.assertIn(stamp(self.c.times[-1]), self.p.log.toPlainText())
        self.assertIn("00:00:55", self.p.timer_label.text())
        self.ws.settings.update(chatTimestamps="relative", showTimers=False)
        self.refresh()
        self.assertIn("1 min ago", self.p.log.toPlainText())
        self.assertFalse(self.p.timer_label.isVisible())
        self.ws.settings.update(chatTimestamps="off")
        self.refresh()
        self.assertNotIn("min ago", self.p.log.toPlainText())

    def test_plan_mode_only_uses_readonly_workflow(self):
        self.p.mode.select("plan")
        self.p.prompt.setPlainText("Plan a change")
        self.p.submit()
        self.assertEqual(self.ws.active.job["chatMode"], "plan")
        self.assertFalse(self.ws.active.job["pc"])
        self.ws.active = None
        self.c.busy = False
