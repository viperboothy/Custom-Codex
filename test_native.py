"""Qt workflows exercised with disposable, account-specific workspaces."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import accounts
import secure_store
import workspace
from locations import PROFILES


@unittest.skipUnless(os.environ.get("CC_TEST_QT") == "1", "Requires a private Qt test display")
class NativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from application import QApplication, MainWindow, style
        cls.app = QApplication.instance() or QApplication([])
        style(cls.app)
        cls.host = MainWindow

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.folder = self.path / "Work"
        self.folder.mkdir()
        for p in (patch.object(workspace, "STATE", self.path / "state"),
                  patch.object(accounts, "STATE", self.path / "state"),
                  patch.dict(os.environ, {"CUSTOM_CODEX_API_KEY": "", "OPENAI_ADMIN_KEY": ""}),
                  patch.object(secure_store, "_access", side_effect=AssertionError("Unexpected wallet operation")),
                  patch("conversation.daemon", return_value=None),
                  patch.object(workspace, "daemon", return_value=None)):
            p.start()
            self.addCleanup(p.stop)
        self.owner = accounts.Identity("fixture", "user@example.invalid", "plus", "Private")
        self.profile = next(iter(PROFILES))
        self.win = self.host()
        self.win.resize(1230, 720)
        self.win.show()
        self.win.connect_account(self.profile, self.owner, True)
        self.addCleanup(self.cleanup_window)
        self.ws, self.home = self.win.ws, self.win.hosted
        self.ws.scanning = False
        self.ws.settings.update(notify=False)
        self.ws.limits = dict(allowed=True, exhausted=False, windows=[
            dict(minutes=300, left=76, reset=time.time()+180), dict(minutes=10080, left=50, reset=None)])
        self.ws.checked = time.time()
        thread = dict(title="Saved chat", id="thread", active=False, updated=time.time(), cwd=str(self.folder),
                      turn="interrupted", archived=False, profile=self.profile, reply="Last reply")
        self.ws.threads = [thread]
        self.ws.catalog = {self.profile: dict(projects=[dict(id="a", name="My work", roots=[dict(path=str(self.folder))]),
                                                       dict(id="b", name="Empty", roots=[])],
                                             threads=[thread], warning="", loading=False)}
        self.ws.catalog_revision += 1
        self.home.refresh()
        self.dash = self.home.dashboard
        self.pump()

    def cleanup_window(self):
        from PySide6.QtCore import QEvent
        self.win.shutdown()
        self.win.close()
        self.win.deleteLater()
        # Tests pump events without entering QApplication.exec(). Flush queued
        # deletions so theme switches do not repaint windows from earlier tests.
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.pump()

    def pump(self):
        for _ in range(4):
            self.app.processEvents()

    def test_delete_buttons_and_cancel_default(self):
        from delete_ui import ConfirmDelete
        from PySide6.QtCore import Qt, QEvent, QTimer
        from PySide6.QtGui import QKeyEvent
        seen = []
        def cancel():
            dialog = self.home.active_dialog
            seen.append((isinstance(dialog,ConfirmDelete), dialog.target.kind, dialog.cancel_btn.isDefault()))
            self.app.sendEvent(dialog, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                                                 Qt.KeyboardModifier.NoModifier, "\r"))
            if dialog.isVisible():
                seen.append("still open")
                dialog.reject()
        with patch("deletion.Codex") as remote:
            for button in (self.dash.delete_project, self.dash.delete_chat):
                self.assertTrue(button.isVisible())
                QTimer.singleShot(0,cancel)
                button.click()
            self.ws.chat.reset(str(self.folder),"thread","Saved chat")
            self.home.refresh()
            self.home.go(3)
            self.pump()
            self.home.chat.prompt.setPlainText("Keep this draft")
            QTimer.singleShot(0,cancel)
            self.home.chat.delete_btn.click()
            self.assertEqual(self.home.chat.prompt.toPlainText(),"Keep this draft")
            remote.assert_not_called()
        self.assertEqual(seen, [(True,"project",True),(True,"chat",True),(True,"chat",True)])
        self.assertEqual(len(self.ws.threads),1)

    def test_chat_delete_success_clears_only_the_selected_draft(self):
        from PySide6.QtCore import QTimer
        self.ws.chat.reset(str(self.folder),"thread","Saved chat")
        self.ws.chat.messages = [("You","My message")]
        self.home.refresh()
        self.home.go(3)
        self.pump()
        page = self.home.chat
        page.prompt.setPlainText("Another message")
        page.drafts["unrelated"] = "Keep me"
        self.assertIn("My message",page.log.toPlainText())
        def confirm():
            dialog = self.home.active_dialog
            dialog.save_btn.click()
            if dialog.isVisible():
                dialog.reject()
        with patch("deletion.Codex") as factory, patch("deletion.matches",return_value=True), \
                patch("delete_ui.daemon",side_effect=lambda fn:fn()):
            c = factory.return_value
            c.pages.side_effect = [[dict(id="thread")], [], []]
            c.call.side_effect = [dict(thread=dict(id="thread", cwd=str(self.folder), preview="Saved chat",
                   updatedAt=self.ws.threads[0]["updated"], status=dict(type="idle"))),
                   dict(data=[dict(id="turn",status="completed")]), dict(data=[]), {}]
            QTimer.singleShot(0,confirm)
            page.delete_btn.click()
            self.pump()
            self.assertEqual(c.call.call_args.args,("thread/delete",dict(threadId="thread")))
        self.assertEqual(page.drafts,{"unrelated":"Keep me"})
        self.assertFalse(self.ws.chat.thread or page.prompt.toPlainText())
        self.assertNotIn("My message",page.log.toPlainText())
        self.assertEqual(page.chats.count(),0)
        self.assertEqual(len(self.dash.projects),2)

    def test_project_removal_and_queued_chat_protection(self):
        from delete_ui import ConfirmDelete
        from deletion import Target
        self.ws.settings["enabled"] = False
        self.ws.change(dict(op="add",thread="thread",folder=str(self.folder),title="Waiting",prompt="Leave queued",
                            pc=False,auto=False))
        self.home.refresh()
        box = ConfirmDelete(self.home,Target.project(self.dash.selection))
        box.show()
        self.pump()
        self.assertFalse(box.save_btn.isVisible())
        self.assertIn("Queue",box.error.text())
        box.reject()
        self.ws.change(dict(op="remove",id=self.ws.jobs[0]["id"]))
        self.home.refresh()
        box = ConfirmDelete(self.home,Target.project(self.dash.selection))
        box.show()
        self.pump()
        with patch("deletion.Codex") as factory, patch("deletion.matches",return_value=True), \
                patch("delete_ui.daemon",side_effect=lambda fn:fn()):
            c = factory.return_value
            c.call.side_effect = [dict(project=self.ws.catalog[self.profile]["projects"][0]),{}]
            box.save_btn.click()
            self.pump()
        self.assertFalse(box.isVisible())
        self.assertEqual([r["name"] for r in self.dash.projects], ["Empty"])
        self.assertFalse(self.ws.settings["enabled"])
        self.assertTrue(self.folder.exists())
        self.assertTrue(self.ws.threads)

    def test_deleted_chat_discards_only_generated_queue_drafts(self):
        self.dash.resume.click()
        editor = self.home.queue.composer
        self.assertTrue(editor.prompt.toPlainText())
        editor.forget_chat("thread", "Saved chat")
        self.assertFalse(editor.thread.currentData() or editor.title.text() or editor.prompt.toPlainText())
        editor.thread.select("thread")
        editor.prompt.setPlainText("My own pending instructions")
        editor.title.setText("Manual draft")
        editor.forget_chat("thread", "Saved chat")
        self.assertFalse(editor.thread.currentData() or editor.auto.isChecked())
        self.assertEqual(editor.title.text(), "Manual draft")
        self.assertEqual(editor.prompt.toPlainText(), "My own pending instructions")

    def test_chat_queue_and_existing_task_model_controls(self):
        from model_ui import TaskModel
        from models import visible_models
        from test_models import SAMPLE
        self.ws.catalog[self.profile]["models"] = visible_models(SAMPLE)
        self.ws.settings["enabled"] = False
        self.home.refresh()
        self.home.go(3)
        page = self.home.chat
        page.picker.model.select("example-one")
        self.assertEqual(page.picker.effort.currentData(),"high")
        page.picker.effort.select("low")
        self.home.refresh()
        self.assertEqual(page.picker.value(), dict(model="example-one",effort="low"))
        self.home.go(0)
        self.dash.start_task()
        form = self.home.queue.composer
        self.assertEqual(form.picker.value(),dict(model="",effort=""))
        form.picker.model.select("example-two")
        self.assertFalse(form.picker.effort.isEnabled())
        form.auto.setChecked(False)
        form.prompt.setPlainText("Manual work")
        form.send.click()
        self.pump()
        job = self.ws.jobs[0]
        self.assertEqual(job["selectedModel"],"example-two")
        self.assertTrue(self.home.queue.model.isEnabled())
        task = TaskModel(self.home, job)
        task.picker.model.select("example-one")
        task.save()
        self.assertEqual(job["selectedModel"],"example-one")
        self.assertEqual(job["effort"],"high")
        self.assertFalse(self.ws.settings["enabled"] or job["auto"] or job["once"])
        self.assertEqual(page.picker.value(), dict(model="example-one",effort="low"))

    def test_paid_model_search_only_on_request(self):
        from settings_ui import ApiModels, Billing
        with patch.object(self.ws,"list_api_models",side_effect=lambda key, done:done(
                ["gpt-example","gpt-other","gpt-image-example","unrelated"])) as request:
            dialog = Billing(self.home)
            self.assertFalse(dialog.browse_models.isEnabled())
            dialog.project[0].setText("sk-sample")
            self.assertTrue(dialog.browse_models.isEnabled())
            request.assert_not_called()
            old = self.ws.settings["apiModel"]
            picker = ApiModels(dialog)
            request.assert_called_once()
            self.assertEqual(picker.list.count(),2)
            picker.search.setText("Other")
            self.assertEqual(picker.list.count(),1)
            picker.list.setCurrentRow(0)
            picker.save_btn.click()
            self.assertEqual(dialog.model.text(),"gpt-other")
            self.assertEqual(self.ws.settings["apiModel"],old)
            dialog.reject()

    def test_browser_controls_keep_prepaid_and_monthly_separate(self):
        from settings_ui import Credit
        from credit_link import proof, TAB_URL
        link = self.ws.credit_link
        link.port = 0
        self.home.go(3)
        box = Credit(self.home)
        box.show()
        self.addCleanup(box.reject)
        with patch("settings_ui.QDesktopServices.openUrl", return_value=True) as browser:
            box.connect_btn.click()
            self.pump()
            self.assertIn(link.ticket[:6].upper(), box.sync_note.text())
            self.assertEqual(browser.call_args.args[0].toString(), link.begin())
            self.assertFalse(box.manual.isVisible())
            self.assertEqual(box.disconnect_btn.text(), "Cancel setup")
            box.install_btn.click()
            self.assertEqual(browser.call_args.args[0].toString(),
                             link.begin().split("setup#")[0] + "reader.user.js")
            self.assertNotIn(link.ticket, browser.call_args.args[0].toString())
            link.guide(link.server, dict(ticket=link.ticket,action="detected"))
            box.update_credit()
            self.assertIn("Reader detected",box.sync_note.text())
            self.assertFalse(box.shortcuts.isVisible())
            key = link.receive(link.server, {"ticket":link.ticket})["key"]
            box.update_credit()
            self.assertTrue(box.sync_tab.isVisible())
            self.assertFalse(box.save_btn.isVisible())
            box.sync_tab.click()
            self.assertEqual(browser.call_args.args[0].toString(), TAB_URL)
            box.check.click()
            result = link.receive(link.server, {"challenge":"5"*64})
            self.assertEqual(result["command"],"refresh")
            nonce = result["nonce"]
            link.receive(link.server, dict(nonce=nonce, value="4321", proof=proof(key,"tab:"+nonce+":4321")))
            self.home.refresh()
            box.update_credit()
            self.pump()
            self.assertEqual(box.value.text(), "$43.21")
            self.assertEqual(self.home.credit.value.text(), "$43.21")
            self.assertEqual(self.home.credit.manage.text(),"Reader")
            self.assertIn("Read from", box.caption.text())
            self.assertNotIn("43.21", self.home.api.value.text())
            link.seen -= 600
            self.home.refresh()
            self.assertEqual(self.home.credit.headline.text(), "LAST CREDIT")
            box.disconnect_btn.click()
            self.home.refresh()
            self.pump()
            self.assertTrue(box.manual.isVisible())
            self.assertTrue(box.clear.isVisible())
            self.assertIsNone(link.server)
            self.assertFalse(self.ws.jobs)

    def test_chat_keyboard_drafts_and_stopping(self):
        from PySide6.QtCore import Qt, QEvent
        from PySide6.QtGui import QKeyEvent
        def enter(modifier=Qt.KeyboardModifier.NoModifier):
            self.app.sendEvent(page.prompt, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, modifier, "\r"))
        self.ws.change(dict(op="stop"))
        self.home.refresh()
        self.home.nav.button(3).click()
        self.pump()
        page = self.home.chat
        self.assertFalse(page.pc.isEnabled())
        self.assertFalse(page.send.isEnabled())
        self.assertIn("General chat",page.project.currentText())
        self.assertIn("Project: General chat", page.project_tag.text())
        self.assertFalse(page.project_tag.isEnabled())
        self.assertIn("My work", page.chats.item(0).text())
        self.assertTrue(page.project.isEnabled())
        self.assertIn("General chat",page.folder.currentText())
        page.prompt.insertPlainText("Row 1")
        enter(Qt.KeyboardModifier.ShiftModifier)
        page.prompt.insertPlainText("Row 2")
        self.assertEqual(page.prompt.toPlainText(), "Row 1\nRow 2")
        self.assertIsNone(self.ws.active)
        page.folder.setCurrentIndex(page.folder.findData(str(self.folder)))
        self.assertEqual(self.ws.chat.folder, str(self.folder))
        self.assertEqual(page.project.currentText(), "My work")
        self.assertEqual(page.prompt.toPlainText(), "Row 1\nRow 2")
        self.assertIn("Project: My work", page.project_tag.text())
        self.assertTrue(page.project_tag.isEnabled())
        enter()
        run = self.ws.active
        self.assertIsInstance(run,workspace.DirectRun)
        self.assertFalse(run.job["pc"])
        self.assertEqual(run.job["prompt"],"Row 1\nRow 2")
        self.assertEqual(run.job["projectId"], "a")
        self.assertIn("You · sending", page.log.toPlainText())
        self.assertIn("Row 1", page.log.toPlainText())
        self.assertFalse(self.ws.jobs)
        self.assertTrue(page.stop.isVisible())
        self.assertFalse(page.new.isEnabled())
        self.assertEqual(self.home.stop.text(), "Stop all")
        self.ws.live = "private partial"
        self.home.refresh()
        self.assertIn("private partial",page.log.toPlainText())
        self.assertFalse(self.home.state["live"])
        page.prompt.setPlainText("Next message")
        page.stop.click()
        self.assertTrue(run.cancelled)
        run.execute()
        self.home.refresh()
        self.assertFalse(self.ws.settings["enabled"])
        self.assertNotIn("private partial",self.ws.file.read_text())
        self.assertTrue(page.restore.isVisible())
        self.assertEqual(page.prompt.toPlainText(),"Next message")
        with patch("chat_ui.message",return_value=True):
            page.restore.click()
        self.assertEqual(page.prompt.toPlainText(),"Row 1\nRow 2")
        self.assertIsNone(self.ws.active)
        self.assertFalse(self.ws.jobs)

    def test_new_project_chat_uses_the_selected_root_and_keeps_existing_chats(self):
        self.home.go(3)
        page = self.home.chat
        page.prompt.setPlainText("Draft")
        page.project.select("a")
        self.assertEqual(self.ws.chat.project, "a")
        self.assertEqual(self.ws.chat.folder, str(self.folder))
        page.project.select("b")
        self.assertEqual(self.ws.chat.project, "b")
        self.assertFalse(self.ws.chat.folder)
        self.assertIn("Empty", page.project_tag.text())
        self.assertIn("My work", page.chats.item(0).text())
        page.project.select("")
        self.assertFalse(self.ws.chat.folder or self.ws.chat.project)
        self.assertFalse(self.ws.settings["threadProjects"])
        self.assertEqual(page.prompt.toPlainText(), "Draft")
        self.assertFalse(self.ws.active or self.ws.jobs)

    def test_saved_project_chat_reassign_unlink_menu_and_badge(self):
        from PySide6.QtCore import QTimer
        self.ws.set_project(self.profile, str(self.folder), "High", "reserve")
        self.home.refresh()
        self.home.open_chat(thread="thread")
        self.ws.chat.loading = False
        self.ws.chat.messages = [("You", "History")]
        self.home.refresh()
        self.pump()
        page = self.home.chat
        ident = self.ws.chat.ident
        page.prompt.setPlainText("Keep this draft")
        self.assertEqual(page.project.currentText(), "My work")
        self.assertIn("Project: My work", page.project_tag.text())
        self.assertFalse(page.folder.isEnabled())
        page.project.select("b")
        self.assertEqual(self.ws.chat.project, "b")
        self.assertEqual(self.ws.catalog[self.profile]["threads"][0]["project"], "b")
        self.assertIn("Project: Empty", page.project_tag.text())
        self.assertIn("Empty", page.chats.item(0).text())
        self.assertEqual(self.ws.chat.ident, ident)
        self.assertIn("History", page.log.toPlainText())
        page.search.setText("Empty")
        self.assertEqual(page.chats.count(),1)
        page.search.clear()
        self.dash.search.setText("My work")
        page.project_tag.click()
        self.assertEqual(self.home.pages.currentIndex(), 0)
        self.assertEqual(self.dash.selection["key"], self.profile + "/project/b")
        self.assertEqual(self.dash.table.current()["projectId"], "b")
        self.home.go(3)
        def menu_click(name, submenu=False):
            triggered = []
            def choose():
                popup = self.app.activePopupWidget()
                if not popup:
                    return
                try:
                    actions = popup.actions()
                    if submenu:
                        assign = next(a for a in actions if a.text() == "Assign project")
                        project_menu = assign.menu()
                        actions = project_menu.actions()
                    action = next((a for a in actions if a.text() == name), None)
                    if action:
                        action.trigger()
                        triggered.append(name)
                finally:
                    popup.close()
            QTimer.singleShot(0, choose)
            page.chat_menu(page.chats.visualItemRect(page.chats.item(0)).center())
            self.assertEqual(triggered, [name])
        menu_click("Unlink from project")
        self.assertEqual(self.ws.chat.project, "")
        self.assertIn("General chat", page.project.currentText())
        self.assertIn("Project: General chat", page.project_tag.text())
        self.assertIn("General chat", page.chats.item(0).text())
        menu_click("Empty", submenu=True)
        self.assertEqual(self.ws.chat.project, "b")
        self.assertIn("Empty", page.chats.item(0).text())
        self.assertEqual(self.ws.chat.folder, str(self.folder))
        self.assertEqual(self.ws.settings["projects"][self.profile], {
            str(self.folder): dict(priority="High", fallback="reserve")})
        self.assertEqual(page.prompt.toPlainText(), "Keep this draft")
        self.assertEqual(self.ws.chat.ident, ident)
        self.assertFalse(self.ws.active or self.ws.jobs)

    def test_chat_payment_controls_decline_and_approve_once(self):
        import threading
        from PySide6.QtCore import QTimer
        from unittest.mock import Mock
        from chat_ui import ChatRules
        from home import Approve
        self.ws.settings.update(enabled=False,reserve=60)
        self.ws.configure_api("paid-example",0,project_key="sk-local-test")
        self.home.refresh()
        self.home.open_chat(folder=str(self.folder))
        page = self.home.chat
        self.assertEqual(page.payment.currentData(),"codex")
        page.payment.select("api")
        self.assertTrue(page.manage.isVisible())
        self.assertFalse(page.picker.isVisible())
        self.assertIn("paid-example",page.api_model.text())
        self.assertIn("Codex only",page.status.text())
        page.prompt.setPlainText("Review my changes")
        page.send.click()
        self.assertIsNone(self.ws.active)
        self.assertEqual(page.prompt.toPlainText(),"Review my changes")
        box = ChatRules(self.home)
        box.rule.select("reserve")
        with patch("chat_ui.confirm_api",return_value=False):
            self.assertFalse(box.apply())
            self.assertFalse(self.ws.settings["projects"].get(self.profile))
        with patch("chat_ui.confirm_api",return_value=True):
            box.apply()
        box.reject()
        self.home.refresh()
        self.assertIn("One paid message",page.status.text())
        included, paid = Mock(), Mock()
        included.account_type.return_value="chatgpt"
        included.limits.return_value=self.ws.limits
        paid.start.return_value="tested"
        paid.call.return_value=dict(turn=dict(id="submitted"))
        paid.events.get.return_value=dict(method="turn/completed",params=dict(threadId="tested",
                                           turn=dict(id="submitted",status="completed")))
        def client(*a, **kw):
            return paid if kw.get("paid_model") else included
        answers=[]
        for accept in (False,True):
            if accept:
                page.payment.select("auto")
                self.assertTrue(page.picker.isVisible())
                self.assertIn("60%",page.status.text())
            page.send.click()
            self.assertFalse(page.payment.isEnabled())
            run = self.ws.active
            with patch.object(workspace,"matches",return_value=True), patch.object(workspace,"Codex",side_effect=client):
                worker=threading.Thread(target=run.execute,daemon=True)
                worker.start()
                limit=time.monotonic()+3
                while not self.ws.approvals and worker.is_alive() and time.monotonic()<limit:
                    time.sleep(.01)
                self.assertTrue(self.ws.approvals)
                self.home.refresh()
                def answer():
                    dialog = self.home.active_dialog
                    if isinstance(dialog,Approve):
                        answers.append((dialog.cancel_btn.isDefault(),dialog.save_btn.text()))
                        (dialog.save_btn if accept else dialog.cancel_btn).click()
                QTimer.singleShot(30,answer)
                self.home.review()
                worker.join(timeout=3)
                self.assertFalse(worker.is_alive())
                self.home.refresh()
                self.pump()
            if not accept:
                paid.authenticate_paid.assert_not_called()
                self.assertEqual(page.payment.currentData(),"codex")
                self.assertEqual(page.prompt.toPlainText(),"Review my changes")
            else:
                paid.authenticate_paid.assert_called_once()
                self.assertEqual(page.payment.currentData(),"auto")
                self.assertIn("You · Paid API",page.log.toPlainText())
        self.assertEqual(answers,[(True,"Send with paid API")]*2)
        page.new.click()
        self.assertEqual(page.payment.currentData(),"codex")
        self.assertFalse(self.ws.jobs or self.ws.settings["enabled"])

    def test_general_chat_paid_only_persists_until_leaving_and_approves_each_turn(self):
        from unittest.mock import Mock
        from chat_ui import ChatRules
        ws = self.ws
        ws.settings["enabled"] = False
        ws.configure_api("paid-example",0,project_key="sk-local-test")
        self.home.refresh()
        self.home.open_chat(folder="")
        page = self.home.chat
        self.assertIn("General chat",page.folder.currentText())
        self.assertEqual(page.rules.text(),"Chat options")
        dialog = ChatRules(self.home)
        self.assertFalse(hasattr(dialog,"rule"))
        dialog.reject()
        page.payment.select("api_only")
        self.assertIn("Paid API only",page.status.text())
        self.assertFalse(page.picker.isVisible())
        included, paid = Mock(), Mock()
        included.account_type.return_value = "chatgpt"
        paid.start.return_value = "fixture"
        paid.call.return_value = dict(turn=dict(id="submission"))
        paid.events.get.return_value = dict(method="turn/completed",params=dict(threadId="fixture",
                                          turn=dict(id="submission",status="completed")))
        with patch.object(workspace,"matches",return_value=True), patch.object(
                workspace,"Codex",side_effect=lambda *a,**kw:paid if kw.get("paid_model") else included):
            for i,accept in enumerate([False,True,True]):
                page.prompt.setPlainText("Question "+str(i))
                page.send.click()
                run = ws.active
                self.assertTrue(run)
                run.approve = Mock(return_value=accept)
                run.execute()
                run.approve.assert_called_once()
                self.home.refresh()
                self.pump()
                self.assertEqual(page.payment.currentData(),"api_only")
                if not accept:
                    self.assertEqual(page.prompt.toPlainText(),"Question 0")
                self.assertEqual(paid.call.call_count,i)
        self.assertFalse(ws.jobs or ws.settings["projects"] or ws.settings["enabled"])
        page.new.click()
        self.assertEqual(page.payment.currentData(),"codex")
        self.assertFalse(included.limits.called or included.start.called)

    def test_toggling_estimates_leaves_temporary_tabs_available_for_older_reader(self):
        from settings_ui import Credit
        from credit_link import proof
        link = self.ws.credit_link
        link.port = 0
        link.begin()
        key = link.receive(link.server,dict(ticket=link.ticket))["key"]
        self.ws.api.report = dict(connected=True,busy=False,spent=7.50,checked=time.time()-3)
        def send(value):
            nonce = link.receive(link.server,dict(challenge="a"*64))["nonce"]
            packet = dict(nonce=nonce,value=value,proof=proof(key,"tab:"+nonce+":"+value))
            self.assertTrue(link.receive(link.server,packet)["ok"])
        send("3234")
        self.home.refresh()
        box = Credit(self.home)
        box.show()
        self.addCleanup(box.reject)
        self.pump()
        with patch("application.QDesktopServices.openUrl",return_value=True) as launch:
            for _ in range(2):
                box.estimate.click()
                self.assertTrue(box.estimate.isChecked())
                box.estimate.click()
                self.assertFalse(box.estimate.isChecked())
                self.assertTrue(box.auto.isEnabled())
            box.auto.click()
            self.assertTrue(box.auto.isChecked() and box.auto.isEnabled())
            self.assertTrue(box.shortcuts.isVisible())
            self.assertIn("pending",box.sync_note.text())
            self.win.tick()
            launch.assert_not_called()
            box.auto.click()
            self.assertFalse(link.snapshot()["pendingAuto"])
            box.auto.click()
            link.last = 0
            send("chromium:3200")
            box.update_credit()
            self.assertTrue(link.snapshot()["auto"])
            self.assertFalse(box.shortcuts.isVisible())
            self.assertIn("Next check",box.sync_note.text())
            box.estimate.click()
            box.estimate.click()
            self.assertTrue(box.auto.isEnabled() and box.auto.isChecked())
            self.assertFalse(box.estimate.isChecked())
            launch.assert_not_called()

    def test_native_credit_temporary_checks_and_estimates(self):
        from settings_ui import Credit
        from credit_link import proof,TAB_URL
        link = self.ws.credit_link
        link.port = 0
        link.begin()
        key = link.receive(link.server,dict(ticket=link.ticket))["key"]
        self.ws.api.report = dict(connected=True,busy=False,spent=15.25,checked=time.time()-5)
        def send(value):
            nonce=link.receive(link.server,dict(challenge="a"*64))["nonce"]
            result=link.receive(link.server,dict(nonce=nonce,value=value,proof=proof(key,"tab:"+nonce+":"+value)))
            self.assertTrue(result["ok"])
        send("firefox:2095")
        self.home.refresh()
        box=Credit(self.home)
        box.show()
        self.addCleanup(box.reject)
        self.assertFalse(box.auto.isChecked() or box.estimate.isChecked())
        with patch("application.QDesktopServices.openUrl",return_value=True) as launch:
            box.estimate.click()
            link.seen=0
            self.ws.api.report.update(spent=16.05,checked=link.last+1)
            with patch("workspace.time.time",return_value=link.last+2):
                self.win.tick()
                box.update_credit()
            self.assertEqual(self.home.credit.value.text(),"≈ $20.15")
            self.assertEqual(box.value.text(),"≈ $20.15")
            self.assertIn("$20.95",box.caption.text())
            launch.assert_not_called()
            box.auto.click()
            self.assertTrue(box.auto.isChecked())
            box.check.click()
            self.win.tick()
            self.win.tick()
            self.assertEqual(launch.call_count,1)
            self.assertEqual(launch.call_args.args[0].toString(),TAB_URL+"-"+link.check_id)
            send("firefox:"+link.check_id+":4021")
            self.win.tick()
            box.update_credit()
            self.assertEqual(box.value.text(),"$40.21")
            self.assertEqual(self.home.credit.value.text(),"$40.21")
            self.assertIn("Next check",box.sync_note.text())
            box.auto.click()
            link.request()
            self.win.tick()
            self.assertEqual(launch.call_count,1)
            box.disconnect_btn.click()
            self.assertFalse(link.options)

    def test_direct_chat_two_messages_with_personal_reserve(self):
        self.ws.settings.update(enabled=False,reserve=90)
        self.ws.set_project(self.profile,str(self.folder),"High","reserve")
        self.ws._project_key = "sk-sample"
        self.ws.change(dict(op="add", folder=str(self.folder), title="Wait", prompt="Manual", pc=False, auto=False))
        initial = [dict(j) for j in self.ws.jobs], list(self.ws.events)
        self.ws.access["screen"] = True
        self.home.refresh()
        self.home.open_chat(folder=str(self.folder))
        page = self.home.chat
        page.pc.setChecked(True)
        with patch.object(workspace,"matches",return_value=True), patch.object(workspace,"Codex") as factory:
            client = factory.return_value
            client.account_type.return_value = "chatgpt"
            client.limits.return_value = self.ws.limits
            client.start.return_value = "sample"
            for i,msg in enumerate(["First", "Second"]):
                answer = "Result " + str(i) + " <b>plain</b>"
                page.prompt.setPlainText(msg)
                self.assertTrue(page.send.isEnabled())
                page.send.click()
                run = self.ws.active
                self.assertEqual(run.job["pc"],i==0)
                self.assertFalse(page.pc.isChecked())
                self.assertEqual(run.job["thread"], "sample" if i else "")
                if i:
                    self.assertEqual(run.job["lastTurn"],"t0")
                self.ws.schedule(self.profile)
                self.assertFalse(run.hold)
                turn = "t" + str(i)
                client.call.return_value = {"turn":{"id":turn}}
                client.events.get.side_effect = [
                    dict(method="item/agentMessage/delta",params=dict(threadId="sample",delta="Start")),
                    dict(method="item/completed",params=dict(threadId="sample",turnId=turn,
                        item=dict(type="agentMessage",text=answer))),
                    dict(method="turn/completed",params=dict(threadId="sample",turn=dict(id=turn,status="completed")))]
                run.execute()
                self.ws.schedule(self.profile)
                self.home.refresh()
                self.pump()
                self.assertIn(answer, page.log.toPlainText())
                self.assertEqual(self.ws.chat.messages[-2:],[("You",msg),("Codex",answer)])
                self.assertFalse(self.ws.settings["enabled"])
                self.assertFalse(self.ws.chat.note)
                self.assertEqual((self.ws.jobs,self.ws.events),initial)
                self.assertNotIn("paid_model",factory.call_args.kwargs)
                self.assertNotIn(answer,self.ws.file.read_text())
            client.authenticate_paid.assert_not_called()
            self.assertEqual(client.start.call_count,2)
            self.assertEqual(client.limits.call_count,2)
        self.assertEqual(self.ws.chat.thread, "sample")
        self.assertTrue(page.copy_reply.isVisible())
        with patch("chat_ui.QApplication.clipboard") as clipboard:
            page.copy_reply.click()
            clipboard.return_value.setText.assert_called_once_with("Result 1 <b>plain</b>")
        page.new.click()
        self.assertEqual(self.ws.chat.folder, str(self.folder))
        self.assertFalse(self.ws.chat.thread)
        self.assertFalse(page.copy_reply.isVisible())
        self.assertFalse(page.prompt.toPlainText())

    def test_chat_history_read_only_when_queued_and_unblocks_after_removal(self):
        self.ws.settings["enabled"] = False
        self.ws.change(dict(op="add",thread="thread",folder=str(self.folder),title="Waiting",prompt="Leave queued",
                            pc=False,auto=False))
        self.home.refresh()
        with patch("conversation.Codex") as factory, patch("conversation.matches",return_value=True), \
                patch("conversation.daemon",side_effect=lambda fn,*args: fn(*args)):
            client = factory.return_value
            info = dict(thread=dict(cwd=str(self.folder),updatedAt=10))
            client.call.side_effect = [info,dict(data=[dict(id="turn",items=[
                dict(type="userMessage",content=[dict(type="text",text="Hello")]),
                dict(type="agentMessage",text="Recent")])],nextCursor="prior"),info,
                dict(data=[dict(id="old",items=[dict(type="agentMessage",text="Earlier")])])]
            self.dash.direct.click()
            self.pump()
            page = self.home.chat
            self.assertEqual(self.home.pages.currentIndex(),3)
            self.assertIn("Recent",page.log.toPlainText())
            self.assertIn("queue task",page.status.text())
            self.assertTrue(page.older.isVisible())
            page.older.click()
            self.assertEqual(self.ws.chat.last,"turn")
            self.assertLess(page.log.toPlainText().index("Earlier"), page.log.toPlainText().index("Hello"))
            page.prompt.setPlainText("Do not send this")
            self.assertFalse(page.send.isEnabled())
            with self.assertRaisesRegex(ValueError,"queue task"):
                self.ws.send_message(page.ident,"Message")
            self.assertFalse(self.ws.jobs[0]["auto"])
            self.assertFalse(self.ws.settings["enabled"])
            self.home.change("remove",id=self.ws.jobs[0]["id"])
            self.assertTrue(page.send.isEnabled())
            page.new.click()
            self.assertFalse(page.prompt.toPlainText())
            client.start.assert_not_called()
            self.assertFalse(self.ws.active)

    def test_chat_refuses_exhausted_included_usage_and_keeps_draft(self):
        self.ws.settings.update(enabled=False)
        self.ws._project_key="sk-sample"
        self.home.go(3)
        page=self.home.chat
        page.prompt.setPlainText("Question about my code")
        page.send.click()
        run=self.ws.active
        self.assertEqual(run.job["folder"],self.ws.scratch())
        self.assertTrue(Path(self.ws.scratch()).is_dir())
        with patch.object(workspace,"matches",return_value=True), patch.object(workspace,"Codex") as factory:
            client=factory.return_value
            client.account_type.return_value="chatgpt"
            client.limits.return_value=dict(allowed=False,exhausted=True,windows=[dict(left=0,minutes=300,reset=None)])
            run.execute()
            client.start.assert_not_called()
            client.authenticate_paid.assert_not_called()
        self.home.refresh()
        self.assertIn("Not sent",page.status.text())
        self.assertEqual(page.prompt.toPlainText(), "Question about my code")
        self.assertFalse(self.ws.jobs)
        self.assertFalse(self.ws.chat.messages)
        self.assertEqual(self.home.stop.text(),"Enable queue")

    def test_chat_unknown_delivery_needs_review_before_resend(self):
        self.home.open_chat(folder=str(self.folder))
        page=self.home.chat
        page.prompt.setPlainText("Only once")
        page.send.click()
        with patch.object(workspace,"matches",return_value=True), patch.object(workspace,"Codex") as factory:
            client=factory.return_value
            client.account_type.return_value="chatgpt"
            client.limits.return_value=self.ws.limits
            client.start.return_value="uncertain"
            client.call.side_effect=ValueError("lost")
            self.ws.active.execute()
            self.assertEqual(client.call.call_count,1)
        self.home.refresh()
        self.assertIn("unknown",page.status.text())
        self.assertTrue(page.reload.isVisible())
        page.prompt.setPlainText("Only once")
        self.assertFalse(page.send.isEnabled())
        self.assertFalse(self.ws.jobs or self.ws.active)
        self.assertTrue(self.ws.settings["enabled"])

    def test_credit_dialog(self):
        from settings_ui import Credit
        box = Credit(self.home)
        box.show()
        box.amount.setText("some text")
        box.save_btn.click()
        self.assertTrue(box.isVisible())
        box.amount.setText("Credit balance $12.30")
        box.save_btn.click()
        self.home.refresh()
        self.assertEqual(self.home.credit.value.text(), "$12.30")
        self.assertEqual(self.home.credit.manage.text(), "Update")
        box = Credit(self.home)
        box.clear_balance()
        self.home.refresh()
        self.assertEqual(self.home.credit.manage.text(), "Set")
        self.assertIsNone(self.ws.view()["api"]["credit"])

    def test_projects_only_hide_restore_and_continuous(self):
        extra = dict(self.ws.threads[0], cwd=str(self.path/'deck'), id='not-a-project')
        self.ws.catalog[self.profile]['threads'].append(extra)
        self.ws.catalog_revision += 1
        self.home.refresh()
        self.assertEqual(len(self.dash.projects), 2)
        key = self.dash.selection['key']
        with patch('dashboard.message', return_value=True):
            self.dash.visibility.click()
        self.assertEqual(len(self.dash.projects), 1)
        self.dash.filter_by.select('hidden')
        self.assertEqual(self.dash.selection['key'], key)
        self.dash.visibility.click()
        self.dash.filter_by.select('all')
        self.assertEqual(len(self.dash.projects), 2)
        self.home.change('checklist', profile=self.profile, key=key,
                         items=[dict(step='Test', status='pending')])
        self.dash.start_task()
        form = self.home.queue.composer
        form.continuous.setChecked(True)
        with patch('tasks_ui.ReviewChecklist.exec', return_value=1):
            form.send.click()
        self.assertEqual(self.ws.jobs[0]['continuous'], key)
        self.assertFalse(form.continuous.isChecked())

    def test_paid_api_only_fourth_folder_choice_with_continuous_enabled(self):
        from chat_ui import ChatRules
        from settings_ui import Rules
        self.ws.settings['enabled'] = False
        self.home.refresh()
        project = self.dash.selection
        self.dash.start_task()
        form = self.home.queue.composer
        form.continuous.setChecked(True)
        combo = form.fallback
        self.assertTrue(combo.isEnabled())
        self.assertEqual(combo.accessibleName(),"Folder allowance")
        self.assertEqual([combo.itemText(i) for i in range(combo.count())],
                         ["Codex only","Paid API at 0%","Paid API at my reserve","Paid API only"])
        self.assertFalse(form.api_only.isVisible())
        combo.showPopup()
        self.pump()
        option = combo.model().index(3,0)
        self.assertTrue(combo.view().isVisible())
        self.assertTrue(combo.view().viewport().rect().intersects(combo.view().visualRect(option)))
        combo.view().clicked.emit(option)
        self.pump()
        self.assertFalse(combo.view().isVisible() or form.api_only.isVisible())
        self.assertEqual(combo.currentData(),"api_only")
        self.assertIn("Folder",form.note.text())
        self.assertFalse(self.ws.settings["projects"])
        form.continuous.setChecked(False)
        form.prompt.setPlainText("One task")
        with patch("tasks_ui.confirm_api",return_value=False):
            form.send.click()
        self.assertFalse(self.ws.jobs or self.ws.settings["projects"])
        with patch("tasks_ui.confirm_api",return_value=True):
            form.send.click()
        self.assertEqual(self.ws.jobs[0]["payment"],"project")
        self.assertEqual(self.dash.selection["fallback"],"api_only")
        box = Rules(self.home,self.dash.selection)
        self.assertEqual(box.fallback.findText("Paid API only"),4)
        box.reject()
        self.home.open_chat(folder=str(self.folder))
        page = self.home.chat
        self.assertEqual(page.payment.count(),1)
        self.assertEqual(page.payment.currentData(),"api_only")
        box = ChatRules(self.home)
        self.assertEqual(box.rule.currentText(),"Paid API only")
        box.rule.select("empty")
        with patch("chat_ui.confirm_api",return_value=True):
            box.save()
        self.home.refresh()
        self.assertEqual(page.payment.count(),4)
        self.assertEqual(page.payment.currentData(),"codex")
        self.ws.set_project(self.profile,str(self.folder),"Normal","api_only")
        self.home.refresh()
        self.assertEqual(page.payment.count(),1)
        self.assertEqual(page.payment.currentData(),"api_only")
        self.assertFalse(self.ws.settings["enabled"])

    def test_project_task_and_checklist_api_only_controls(self):
        from model_ui import TaskModel
        from tasks_ui import ReviewChecklist
        from settings_ui import paid_folders
        from project_table import queue_cells, project_cells
        self.ws.settings["enabled"] = False
        with patch('dashboard.confirm_api', return_value=True):
            self.assertTrue(self.dash.change_policy(self.dash.selection,"fallback","api_only"))
        self.assertEqual(project_cells(self.dash.selection)[3][0],"API only")
        self.assertIn("1 folder",paid_folders(self.ws.settings))
        self.home.open_chat(folder=str(self.folder))
        self.assertEqual(self.home.chat.payment.currentData(),"api_only")
        self.home.go(0)
        with patch('dashboard.confirm_api', return_value=True):
            self.assertTrue(self.dash.change_policy(self.dash.selection,"fallback","reserve"))
        self.home.change("reserve", reserve=23)
        key = self.dash.selection["key"]
        self.home.change("checklist",profile=self.profile,key=key,items=[dict(step="One",status="pending")])
        self.dash.start_task()
        form = self.home.queue.composer
        form.continuous.setChecked(True)
        self.assertTrue(form.fallback.isEnabled())
        self.assertEqual(form.fallback.currentData(),"reserve")
        review = ReviewChecklist(form,str(self.folder),["One"],"reserve","project","example")
        self.assertIn("23% reserve",review.billing.text())
        self.assertIn("23% reserve",form.note.text())
        self.assertTrue(review.cancel_btn.isDefault())
        review.reject()
        review = ReviewChecklist(form,str(self.folder),["One"],"empty","project","example")
        self.assertIn("confirmed 0%", review.billing.text())
        self.assertNotIn("23% reserve", review.billing.text())
        review.reject()
        form.api_only.click()
        self.assertFalse(form.picker.isEnabled())
        with patch("tasks_ui.ReviewChecklist.exec",return_value=0):
            form.send.click()
        self.assertFalse(self.ws.jobs)
        with patch("tasks_ui.ReviewChecklist.exec",return_value=1):
            form.send.click()
        job = self.ws.jobs[0]
        self.assertEqual(job["continuous"],key)
        self.assertEqual(job["payment"],"api_only")
        self.assertFalse(form.api_only.isChecked())
        self.assertEqual(queue_cells(self.home.state["jobs"][0])[2][1],"API only")
        self.assertEqual(self.dash.selection["fallback"],"reserve")
        self.ws.change(dict(op="thread_project", profile=self.profile, thread="thread", project="b"))
        form.thread.select("thread")
        form.title.setText("Thread task")
        form.prompt.setPlainText("Continue this conversation")
        form.send.click()
        subtitle = self.home.queue.table.records.cells[-1][0][1]
        self.assertIn("Chat: Saved chat", subtitle)
        self.assertIn("Open chat", subtitle)
        self.assertIn("Empty", subtitle)
        box = TaskModel(self.home,job)
        self.assertEqual(box.payment.currentData(),"api_only")
        box.payment.select("project")
        with patch("model_ui.message",return_value=True):
            box.save()
        self.home.refresh()
        self.assertEqual(job["payment"],"project")
        self.assertEqual(queue_cells(self.home.state["jobs"][0])[2][1],"At reserve")
        self.assertEqual(self.home.queue.table.records.cells[0][2][1],"At reserve")
        self.assertFalse(self.ws.settings["enabled"])
        box = TaskModel(self.home,job)
        box.payment.select("api_only")
        with patch("model_ui.confirm_task_api",return_value=False):
            self.assertFalse(box.apply())
        self.assertEqual(job["payment"],"project")
        with patch("model_ui.confirm_task_api",return_value=True):
            box.save()
        self.assertEqual(job["payment"],"api_only")

    def test_dashboard_search_and_real_composer(self):
        self.assertEqual(self.home.codex.value.text(), "50%")
        self.assertEqual(self.dash.table.records.rowCount(), 2)
        self.dash.search.setText("Saved chat")
        self.assertEqual(self.dash.table.records.rowCount(), 1)
        self.dash.resume.click()
        self.pump()
        self.assertEqual(self.home.pages.currentIndex(), 1)
        form = self.home.queue.composer
        self.assertIn("unfinished", form.prompt.toPlainText())
        self.assertEqual(form.folder_path, str(self.folder))
        self.assertEqual(form.thread.currentData(), "thread")
        self.assertTrue(form.send.isVisible())
        self.assertLessEqual(form.send.geometry().bottom(), self.home.queue.scroll.viewport().height())
        form.auto.setChecked(False)
        form.send.click()
        self.pump()
        self.assertEqual(len(self.ws.jobs), 1)
        self.assertFalse(self.ws.jobs[0]["auto"])
        self.assertEqual(self.ws.jobs[0]["thread"], "thread")
        self.assertEqual(self.dash.resume.text(), "Open in queue")
        self.home.go(0)
        self.dash.resume.click()
        self.pump()
        self.assertEqual(self.home.pages.currentIndex(), 1)
        self.assertEqual(self.home.queue.selected["id"], self.ws.jobs[0]["id"])
        self.home.queue.open_chat.click()
        self.assertEqual(self.home.pages.currentIndex(), 3)
        self.assertEqual(self.ws.chat.thread, "thread")
        self.home.queue.open_project.click()
        self.assertEqual(self.home.pages.currentIndex(), 0)
        self.assertEqual(self.dash.selection["key"], self.profile + "/project/a")
        self.assertEqual(len(self.ws.jobs), 1)
        self.assertFalse(form.prompt.toPlainText())
        self.home.queue.run.click()
        self.assertTrue(self.ws.jobs[0]["once"])
        self.home.queue.pause.click()
        self.assertEqual(self.ws.jobs[0]["state"], "Paused")
        self.home.queue.full_history()
        self.assertTrue(self.home.activity.output.toPlainText())

    def test_queue_links_follow_assignment_and_open_the_right_folder_rules(self):
        from settings_ui import Rules
        from PySide6.QtCore import Qt
        other = self.path / "Second"
        other.mkdir()
        self.ws.catalog[self.profile]["projects"][1]["roots"] = [dict(path=str(other))]
        self.ws.catalog_revision += 1
        self.home.change("add", thread="thread", folder=str(self.folder), title="Manual",
                         prompt="Continue", auto=False, pc=False)
        self.home.go(1)
        q = self.home.queue
        self.assertIn("My work", q.selected["linked"])
        self.assertIn("Open chat / Open project", q.table.records.cells[0][0][1])
        self.home.change("thread_project", thread="thread", project="b")
        self.assertEqual(q.selected["linkedProject"], self.profile + "/project/b")
        self.assertIn("Empty", q.selected["linked"])
        self.assertTrue(q.open_project.isVisible() and q.open_chat.isVisible())
        with patch.object(self.home, "dialog") as opened:
            q.rule.click()
            cls, project, folder = opened.call_args.args
        self.assertIs(cls, Rules)
        self.assertEqual(project["projectId"], "b")
        self.assertEqual(folder, str(self.folder))
        dialog = Rules(self.home, project, folder)
        self.assertEqual(dialog.listing.count(), 2)
        checked = [dialog.listing.item(i).data(Qt.ItemDataRole.UserRole) for i in range(2)
                   if dialog.listing.item(i).checkState() == Qt.CheckState.Checked]
        self.assertEqual(checked, [str(self.folder)])
        dialog.reject()
        self.dash.filter_by.select("paid")
        self.dash.search.setText("No results")
        q.open_project.click()
        self.assertEqual(self.dash.table.current()["key"], self.profile + "/project/b")
        self.assertEqual(self.dash.filter_by.currentData(), "all")
        self.assertFalse(self.dash.search.text())
        self.dash.resume.click()
        self.assertIn("Empty", q.table.records.cells[0][0][1])
        q.table.doubleClicked.emit(q.table.currentIndex())
        self.assertEqual(self.home.pages.currentIndex(), 3)
        self.assertEqual(self.ws.chat.thread, "thread")
        self.assertEqual(self.home.chat.project.currentData(), "b")
        self.home.chat.project.select("")
        self.home.go(1)
        self.assertTrue(q.open_project.isHidden())
        self.assertNotIn("Open project", q.table.records.cells[0][0][1])
        self.assertIn("Open chat", q.table.records.cells[0][0][1])
        other_profile = dict(self.home.state, jobs=[dict(self.ws.jobs[0], profile="another")])
        foreign = q.linked_jobs(other_profile, self.dash.projects)[0]
        self.assertFalse(foreign.get("linkedChat") or foreign.get("linkedProject"))
        self.assertFalse(self.ws.active or self.ws.jobs[0]["auto"] or self.ws.jobs[0]["once"])

    def test_continuous_folder_rule_changes_while_queued(self):
        self.home.change("reserve", reserve=20)
        self.ws.configure_api("gpt-5.4-mini", 0, project_key="sk-local-test")
        self.ws.limits["windows"][1]["left"] = 20
        key = self.dash.selection["key"]
        self.home.change("checklist", profile=self.profile, key=key, items=[dict(step="Check",status="pending")])
        self.dash.start_task()
        form = self.home.queue.composer
        form.continuous.setChecked(True)
        form.fallback.select("reserve")
        with patch("tasks_ui.ReviewChecklist.exec", return_value=1), patch("tasks_ui.confirm_api",return_value=True):
            form.send.click()
        q = self.home.queue
        self.assertEqual(self.ws.jobs[0]["projectId"], "a")
        self.assertEqual(q.selected["route"], "api")
        self.assertEqual(q.table.records.cells[0][2][1], "At reserve")
        self.assertEqual(q.selected["state"], "Queued")
        for rule, label, route in (("empty","At 0%",""), ("never","Codex only",""),
                                   ("api_only","API only","api"), ("reserve","At reserve","api")):
            self.home.change("project", folder=str(self.folder), priority="High", fallback=rule)
            self.assertEqual(q.table.records.cells[0][2][1], label)
            self.assertEqual(q.selected["route"], route)
            self.assertEqual(q.selected["state"], "Queued")
        self.home.change("reserve", reserve=19)
        self.assertEqual(q.selected["route"], "codex")
        q.table.doubleClicked.emit(q.table.currentIndex())
        self.assertEqual(self.home.pages.currentIndex(), 0)
        self.assertEqual(self.dash.selection["key"], key)

    def test_dashboard_rules_confirmation(self):
        row = self.dash.selection
        self.assertTrue(self.dash.change_policy(row, "priority", "High"))
        self.assertEqual(self.dash.selection["priority"], "High")
        with patch("dashboard.confirm_api",return_value=False):
            self.assertFalse(self.dash.change_policy(self.dash.selection, "fallback", "reserve"))
        self.assertEqual(self.dash.selection["fallback"], "never")
        with patch("dashboard.confirm_api",return_value=True):
            self.assertTrue(self.dash.change_policy(self.dash.selection, "fallback", "empty"))
        self.assertEqual(self.dash.selection["fallback"], "empty")
        self.assertFalse(self.ws.jobs)
        again = workspace.Workspace(self.owner, self.profile)
        self.assertEqual(again.settings["projects"][self.profile][str(self.folder)]["fallback"], "empty")

    def test_picker_long_labels_direct_tap_and_refresh(self):
        from PySide6.QtCore import Qt
        c = self.dash.filter_by
        changes = []
        c.activated.connect(changes.append)
        rows = [(str(i), "A long example " * 24 + str(i), "working folder " * 14 + str(i)) for i in range(105)]
        c.fill(rows, "70")
        self.assertTrue(c.toolTip().endswith("70"))
        self.assertTrue(c.itemData(70, Qt.ItemDataRole.AccessibleTextRole).endswith("70"))
        c.showPopup()
        self.pump()
        view = c.view()
        self.assertLessEqual(view.window().width(), c.popup_limit())
        self.assertLessEqual(c.maxVisibleItems(),8)
        self.assertTrue(view.isVisible())
        c.fill(rows, "70")
        self.assertTrue(view.isVisible())
        view.clicked.emit(c.model().index(71, 0))
        self.pump()
        self.assertFalse(view.isVisible())
        self.assertEqual(changes, [71])
        self.assertEqual(c.currentData(),"71")
        c.showPopup()
        self.pump()
        c.fill(rows[1:], "71")
        self.assertFalse(view.isVisible())
        self.assertEqual(c.currentData(),"71")
        self.assertEqual(changes, [71])

    def test_small_desktop_controls_are_visible(self):
        self.win.resize(980,620)
        self.pump()
        self.assertLessEqual(self.win.height(),620)
        self.assertLessEqual(self.win.width(),980)
        self.assertTrue(self.dash.resume.visibleRegion().contains(self.dash.resume.rect().center()))
        self.home.go(1)
        self.pump()
        self.assertFalse(self.home.queue.composer.isVisible())
        self.home.queue.enabled.click()
        self.pump()
        submit = self.home.queue.composer.send
        self.assertTrue(submit.visibleRegion().contains(submit.rect().center()))

    def test_active_chat_stays_manual_across_restart_and_enable(self):
        original = self.ws.threads[0]
        original.update(active=True, lastTurn="current", turn="inProgress")
        self.ws.catalog_revision += 1
        self.ws.change(dict(op="stop"))
        self.home.refresh()
        self.pump()
        self.assertEqual(self.dash.resume.text(), "Queue for later")
        self.dash.resume.click()
        self.pump()
        composer = self.home.queue.composer
        self.assertFalse(composer.auto.isChecked())
        self.assertFalse(composer.auto.isEnabled())
        composer.send.click()
        self.pump()
        self.assertEqual(len(self.ws.jobs), 1)
        again = workspace.Workspace(self.owner, self.profile)
        self.addCleanup(again.shutdown)
        again.limits = self.ws.limits
        self.assertFalse(again.settings["enabled"])
        job = again.jobs[0]
        self.assertFalse(job["auto"] or job["once"] or job["pc"])
        self.assertEqual(job["manualTurn"], "current")
        again.change(dict(op="enable"))
        again.schedule(self.profile)
        self.assertIsNone(again.active)
        again.threads = [original.copy()]
        again.schedule(self.profile)
        self.assertEqual(job["state"], "Waiting")
        for operation in ("run", "auto"):
            with self.assertRaises(ValueError):
                again.change(dict(op=operation, id=job["id"]))
        again.threads[0].update(active=False, lastTurn="different", turn="completed")
        with self.assertRaisesRegex(ValueError, "Chat changed"):
            again.change(dict(op="run", id=job["id"]))
        again.threads[0].update(lastTurn="current", updated=time.time()+10)
        again.schedule(self.profile)
        self.assertIsNone(again.active)
        self.assertEqual(job["runs"], 0)
        again.change(dict(op="run", id=job["id"]))
        again.schedule(self.profile)
        self.assertEqual(job["lastTurn"], "current")
        self.assertIsNone(job["updated"])
        self.assertFalse(job["auto"])
        self.assertEqual(job["runs"], 1)
        self.assertEqual(again.active.source, "codex")

    def test_checklist_tick_and_filter(self):
        from settings_ui import Checklist, CHECKED
        editor = Checklist(self.home, self.dash.selection)
        editor.editor.setPlainText("[x] Set up\n[ ] Verify\nShip")
        editor.save_btn.click()
        self.home.refresh()
        self.assertEqual(self.dash.selection["progress"][:2], (1, 3))
        self.dash.work.item(1).setCheckState(CHECKED)
        self.pump()
        self.assertEqual(self.dash.selection["progress"][:2], (2, 3))
        self.assertEqual(self.dash.selection["next"], "Ship")
        self.dash.filter_by.select("paid")
        self.assertIsNone(self.dash.selection)
        self.assertTrue(self.dash.empty_title.isVisible())
        self.dash.filter_by.select("todo")
        self.assertEqual(self.dash.table.records.rowCount(), 1)

    def test_budget_reserve_and_stop(self):
        from settings_ui import Reserve, Billing
        from PySide6.QtWidgets import QLineEdit
        d = Reserve(self.home)
        d.spin.setValue(31)
        d.save_btn.click()
        self.home.refresh()
        self.assertEqual(self.home.reserve.value.text(), "31%")
        self.assertIn("19%", self.home.reserve.caption.text())
        b = Billing(self.home)
        b.remember_project.setChecked(False)
        self.assertEqual(b.project[0].echoMode(), QLineEdit.EchoMode.Password)
        b.project[0].setText("sk-admin-placeholder")
        with self.assertRaises(ValueError):
            b.apply()
        b.project[0].setText("sk-local-placeholder")
        b.amount.setValue(9.75)
        b.save_btn.click()
        self.assertEqual(self.ws.settings["budget"], 9.75)
        self.assertFalse(b.project[0].text())
        self.assertNotIn("sk-local-placeholder", self.ws.file.read_text())
        self.assertNotIn(b"sk-local-placeholder", self.ws.snapshot())
        self.home.refresh()
        self.home.stop.click()
        self.assertFalse(self.ws.settings["enabled"])
        self.assertFalse(self.ws.view()["projectKey"])
        self.home.stop.click()
        self.assertTrue(self.ws.settings["enabled"])

    def test_api_key_feedback_in_memory_and_disconnect(self):
        from settings_ui import Billing
        dialog = Billing(self.home)
        key = "sk-sample-private-fixture"
        dialog.remember_project.setChecked(False)
        self.assertFalse(dialog.test.isEnabled())
        dialog.project[0].setText(key)
        self.assertTrue(dialog.test.isEnabled())
        with patch("workspace.inspect_model",return_value="verified") as fetch, \
             patch("workspace.daemon",side_effect=lambda target: target()):
            dialog.test.click()
            self.pump()
            fetch.assert_called_once_with(key, dialog.model.text())
        self.assertIn("Model found",dialog.status.text())
        self.assertFalse(self.ws.view()["projectKey"])
        self.assertFalse(self.ws.jobs)
        dialog.save_btn.click()
        self.pump()
        self.assertFalse(dialog.project[0].text())
        self.assertTrue(self.ws.view()["projectKey"])
        self.assertEqual(self.home.api.value.text(), "Model found")
        self.assertIn("No folders allow paid use", self.home.status.text())
        self.assertIn("No folders allow paid use", self.home.api.caption.text())
        self.assertNotIn(key.encode(),self.ws.snapshot())
        self.assertNotIn(key,self.ws.file.read_text())
        self.assertFalse(self.ws.settings["projects"])
        self.ws.set_project(self.profile, str(self.folder), "Normal", "empty")
        self.home.refresh()
        self.assertEqual(self.home.api.caption.text(), "1 folder allows paid use")
        dialog = Billing(self.home)
        self.assertTrue(dialog.test.isEnabled())
        dialog.project[1].setChecked(True)
        self.assertFalse(dialog.test.isEnabled())
        dialog.save_btn.click()
        self.pump()
        self.assertEqual(self.home.api.value.text(), "No key")
        self.assertFalse(self.ws.view()["projectKey"])

    def test_api_result_tracks_exact_key_and_model(self):
        from settings_ui import Billing
        dialog = Billing(self.home)
        dialog.project[0].setText("sk-sample-fixture")
        dialog.remember_project.setChecked(False)
        with patch.object(self.ws, "test_project_key") as start:
            dialog.test.click()
            callback = start.call_args.args[2]
            self.assertFalse(dialog.save_btn.isEnabled())
            dialog.model.setText("different-model")
            callback("verified")
            self.pump()
            self.assertIsNone(dialog.result)
            dialog.test.click()
            start.call_args.args[2]("rejected")
            self.pump()
            self.assertIn("rejected", dialog.status.text())
            self.assertFalse(dialog.save_btn.isEnabled())
            dialog.project[0].setText("sk-replaced-fixture")
            self.assertTrue(dialog.save_btn.isEnabled())
            dialog.save_btn.click()
        self.pump()
        self.assertEqual(self.home.api.value.text(), "Key added")
        self.home.stop.click()
        self.assertEqual(self.home.api.value.text(), "Key cleared")
        self.assertIn("cleared", self.home.status.text())
        self.assertFalse(self.ws.view()["projectKey"])

    def test_sensitive_fields_cleared_on_cancel_and_stop(self):
        from settings_ui import Billing
        dialog = Billing(self.home)
        dialog.project[0].setText("sk-temporary")
        dialog.admin[0].setText("sk-admin-temporary")
        self.ws.change(dict(op="stop"))
        with self.assertRaisesRegex(ValueError, "session changed"):
            dialog.apply()
        dialog.reject()
        self.assertFalse(dialog.project[0].text() or dialog.admin[0].text())
        self.assertFalse(self.ws.view()["projectKey"])

    def test_save_and_forget_from_manage(self):
        from settings_ui import Billing
        key = "sk-local-qt-test"
        with patch("settings_ui.daemon", side_effect=lambda fn: fn()), patch.object(secure_store,"replace") as put:
            b = Billing(self.home)
            b.show()
            self.assertTrue(b.remember_project.isChecked())
            self.assertFalse(b.remember_admin.isChecked())
            b.project[0].setText(key)
            b.save_btn.click()
            self.pump()
            self.assertEqual(put.call_args.args[1], {"project":key})
            self.assertFalse(b.project[0].text() or b.isVisible())
            self.assertEqual(self.home.api.value.text(),"Key saved")
            self.home.stop.click()
            self.assertEqual(self.home.api.value.text(),"Key saved")
            self.assertIn("Saved keys kept", self.home.status.text())
            b = Billing(self.home)
            self.assertFalse(b.project[0].text())
            self.assertEqual(b.project[1].text(), "Forget")
            b.project[1].setChecked(True)
            b.save_btn.click()
            self.pump()
            self.assertEqual(put.call_args.args[1], {})
            self.assertEqual(self.home.api.value.text(), "No key")
            self.assertFalse(self.ws.saved_keys)
            self.assertNotIn(key, self.ws.file.read_text())

    def test_cancelled_store_can_choose_session_only(self):
        from settings_ui import Billing
        b = Billing(self.home)
        b.show()
        b.project[0].setText("sk-exercise-cancel")
        with patch("settings_ui.daemon", side_effect=lambda fn: fn()), \
             patch.object(secure_store,"replace", side_effect=secure_store.StorageError("Wallet is locked")):
            b.save_btn.click()
            self.pump()
            self.assertTrue(b.error.isVisible())
            self.assertFalse(self.ws.view()["projectKey"])
            b.remember_project.setChecked(False)
            b.save_btn.click()
            self.pump()
            self.assertFalse(b.isVisible())
        self.assertEqual(self.home.api.value.text(),"Key added")
        self.assertFalse(self.ws.saved_keys)
        self.home.stop.click()
        self.assertFalse(self.ws.view()["projectKey"])

    def test_allowance_tab_report_and_local_limit(self):
        from settings_ui import Billing
        from api_usage import BILLING_URL, USAGE_URL
        self.ws.api.report = dict(connected=True, busy=False, spent=6.25, checked=time.time(),
                                  orgLimit=25, enforcing=False)
        self.home.refresh()
        self.assertEqual(self.home.api.headline.text(),"API LEFT")
        self.assertIn("$18.75", self.home.api.value.text())
        self.assertEqual(self.home.api.bar.value(),75)
        b = Billing(self.home)
        b.show()
        b.tabs.button(1).click()
        self.pump()
        self.assertIn("75%", b.available.text())
        self.assertTrue(b.usage_bar.isVisible())
        b.amount.setValue(10)
        self.assertIn("$3.75", b.available.text())
        self.assertIn("$6.25", b.report.text())
        with patch.object(self.ws.api,"refresh") as refresh:
            b.refresh_costs.click()
            refresh.assert_called_once_with()
        with patch("settings_ui.QDesktopServices.openUrl", return_value=True) as launch:
            b.billing.click()
            self.assertEqual(launch.call_args.args[0].toString(), BILLING_URL)
            b.open_web(USAGE_URL)
            b.open_web("https://example.invalid")
            self.assertEqual(launch.call_count,2)
        b.reject()
        self.assertEqual(self.ws.settings["budget"],0)

    def test_manage_locked_wallet_is_explicit(self):
        from settings_ui import Billing
        self.ws.vault_status = "locked"
        self.ws.saved_keys = {"project"}
        self.home.refresh()
        self.assertIn("Unlock",self.home.api.value.text())
        b = Billing(self.home)
        b.show()
        self.pump()
        self.assertFalse(b.save_btn.isVisible())
        self.assertFalse(b.pages.isEnabled())
        with patch("settings_ui.message",return_value=False):
            b.forget_keys()
        self.assertEqual(self.ws.saved_keys, {"project"})
        with patch.object(self.ws,"restore_keys") as unlock:
            b.retry()
            unlock.assert_called_once_with()
        self.assertFalse(self.ws.view()["api"]["connected"])

    def test_markdown_import_needs_save(self):
        from settings_ui import Checklist
        path = self.folder / "todo.md"
        data = "# Private notes\n- [x] Index projects\n- [ ] Verify queue\n"
        path.write_text(data)
        editor = Checklist(self.home, self.dash.selection)
        editor.load_checklist(path)
        self.assertNotIn("Private notes", editor.editor.toPlainText())
        self.assertFalse(self.ws.settings["checklists"])
        editor.save_btn.click()
        self.home.refresh()
        self.assertEqual(self.dash.selection["progress"][:2], (1, 2))
        self.assertEqual(self.dash.selection["next"], "Verify queue")
        self.assertEqual(path.read_text(), data)
        self.assertFalse(self.ws.jobs)

    def test_session_disconnect_and_unrelated_account(self):
        self.ws.configure_api("gpt-5.4-mini",0,project_key="sk-fake")
        self.ws.change(dict(op="add", folder=str(self.folder), title="Private", prompt="Private", auto=False, pc=False))
        with patch.object(accounts.SignIn, "start"):
            self.win.disconnect_account(False)
        self.assertFalse(self.ws.view()["projectKey"])
        self.assertTrue(self.win.welcome.isVisible())
        self.assertIsNone(accounts.previous()[1])
        self.assertIsNone(self.win.hosted)
        self.win.welcome.op = None
        self.win.connect_account(self.profile, accounts.Identity("two", "two@example.invalid", "free",""), False)
        self.assertEqual(self.win.ws.jobs, [])
        self.assertIsNone(accounts.previous()[1])

    def test_hidden_window_and_disabled_queue(self):
        form = self.home.queue.composer
        form.prompt.setPlainText("My draft")
        self.win.hide()
        self.win.present()
        self.assertEqual(form.prompt.toPlainText(), "My draft")
        self.home.stop.click()
        self.win.finish_session()
        self.win.connect_account(self.profile, self.owner, True)
        self.assertFalse(self.win.ws.settings["enabled"])
        self.assertEqual(self.win.hosted.stop.text(), "Enable queue")

    def test_live_account_change_hides_private_state(self):
        self.home.queue.composer.prompt.setPlainText("private draft")
        with patch.object(accounts.SignIn, "start"):
            self.ws.lose_account(self.profile)
            self.win.tick()
            self.pump()
        self.win.welcome.op = None
        self.assertTrue(self.win.welcome.isVisible())
        self.assertIsNone(self.win.hosted)
        self.assertIsNone(accounts.previous()[1])

    def test_approval_needs_explicit_consent(self):
        import threading
        from home import Approve
        pub = dict(id="approval", job="Fixture", title="Click", detail="Target button")
        item = dict(public=pub, ready=threading.Event(), allow=False)
        self.ws.approvals["approval"] = item
        self.home.refresh()
        self.assertTrue(self.home.banner.isVisible())
        box = Approve(self.home, pub)
        box.reject()
        self.assertFalse(item["allow"])
        self.assertTrue(item["ready"].is_set())
        item["ready"].clear()
        box = Approve(self.home, pub)
        box.save_btn.click()
        self.assertTrue(item["allow"])
        self.assertTrue(item["ready"].is_set())


if __name__ == "__main__":
    unittest.main()
