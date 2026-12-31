"""Offline model discovery, selection, queue persistence and paid fallback checks."""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from api_usage import available_models
from codex_bridge import Codex, RpcError
from models import visible_models, turn_params
import workspace as w

SAMPLE = [
    dict(model="example-one", id="choice-1", displayName="Example One", isDefault=True,
         inputModalities=["text"], defaultReasoningEffort="high", supportedReasoningEfforts=[
             dict(reasoningEffort="low",description="Quick"), dict(reasoningEffort="high",description="Thorough")]),
    dict(model="example-two", id="choice-2", displayName="Example Two"),
    dict(model="hidden",hidden=True), dict(model="picture",inputModalities=["image"]),
    dict(model="sk-example"), dict(model="bad model")
]


class ModelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = str(Path(tmp.name).resolve())
        for p in (patch.object(w, "FILE", Path(tmp.name) / "queue.json"),
                  patch.dict(w.PROFILES, {"fixture": Path(tmp.name)}, clear=True),
                  patch.dict(os.environ, {"OPENAI_ADMIN_KEY":"", "CUSTOM_CODEX_API_KEY":""}),
                  patch.object(w, "daemon", return_value=None)):
            p.start()
            self.addCleanup(p.stop)
        self.ws = w.Workspace()
        self.ws.settings.update(notify=False,enabled=False)
        self.ws.catalog["fixture"]["models"] = visible_models(SAMPLE)
        self.request = dict(op="add",folder=self.folder,thread="",prompt="Test",title="Test",
                            auto=False, pc=False, model="example-one",effort="high")

    def test_paginated_current_visible_models_only(self):
        c = Codex.__new__(Codex)
        c.call = Mock(side_effect=[dict(data=SAMPLE[:1],nextCursor="next"),
                                  dict(data=SAMPLE[1:], nextCursor=None)])
        models = c.models()
        self.assertEqual(list(models), ["example-one","example-two"])
        self.assertTrue(models["example-one"]["recommended"])
        self.assertEqual(models["example-one"]["default"], "high")
        self.assertEqual(models["example-one"]["efforts"]["low"], "Quick")
        self.assertFalse(c.call.call_args.args[1]["includeHidden"])
        self.assertEqual(c.call.call_args.args[1]["modelProvider"], "openai")
        self.assertEqual(c.call.call_args.args[1]["cursor"], "next")

    def test_new_and_resumed_model_checked_before_turn(self):
        c = Codex.__new__(Codex)
        c.paid_model = None
        c.models = Mock(return_value=visible_models(SAMPLE))
        job = dict(folder=self.folder,thread="",selectedModel="example-one",effort="high")
        response = dict(thread={"id":"new"},model="example-one",modelProvider="openai")
        c.call = Mock(return_value=response)
        self.assertEqual(c.start(job,False),"new")
        method, params = c.call.call_args.args[:2]
        self.assertEqual((method, params["model"]),("thread/start","example-one"))
        self.assertFalse(params["allowProviderModelFallback"])
        job["thread"] = "new"
        c.call = Mock(side_effect=[dict(thread=dict(cwd=self.folder, status=dict(type="idle"))),
                                   dict(data=[]), response])
        self.assertEqual(c.start(job,False),"new")
        self.assertEqual(c.call.call_args.args[0],"thread/resume")
        self.assertEqual(c.call.call_args.args[1]["model"], "example-one")
        job["thread"] = ""
        c.call = Mock(return_value=dict(response,model="unexpected"))
        with self.assertRaisesRegex(RpcError,"did not confirm"):
            c.start(job,False)
        c.models.return_value = {}
        c.call.reset_mock()
        with self.assertRaisesRegex(ValueError,"unavailable"):
            c.start(job,False)
        c.call.assert_not_called()

    def test_cross_route_choices(self):
        c = Codex.__new__(Codex)
        c.paid_model = "paid"
        c.call = Mock(return_value=dict(thread={"id":"new"},model="paid",modelProvider="openai"))
        job = dict(folder=self.folder,thread="",selectedModel="example-one",effort="high")
        c.start(job,False)
        self.assertEqual(c.call.call_args.args[1]["model"],"paid")
        paid = turn_params(job,"new","hello","api")
        self.assertNotIn("model",paid)
        self.assertNotIn("effort",paid)
        included = turn_params(job,"new","hello","codex")
        self.assertEqual((included["model"],included["effort"]),("example-one","high"))

    def test_invalid_or_unavailable_does_not_change_job_or_start_chat(self):
        ws = self.ws
        ws.chat.select(self.folder)
        before = ws.file.read_bytes()
        for model, effort in [("hidden",""),("example-one","ultra"),("sk-example",""),("","high")]:
            with self.assertRaises(ValueError):
                ws.change(dict(self.request, model=model,effort=effort))
            with self.assertRaises(ValueError):
                ws.send_message(ws.chat.ident,"hello",model=model,effort=effort)
        self.assertEqual(ws.file.read_bytes(), before)
        self.assertIsNone(ws.active)
        self.assertFalse(ws.jobs or ws.chat.busy)

    def test_independent_job_choice_survives_restart(self):
        ws = self.ws
        ws.change(self.request)
        job = ws.jobs[0]
        ws.chat.select(self.folder)
        ws.send_message(ws.chat.ident,"private message",model="example-two")
        self.assertEqual(ws.active.job["selectedModel"],"example-two")
        self.assertEqual(job["selectedModel"],"example-one")
        self.assertNotIn("private message",ws.file.read_text())
        ws.shutdown()
        ws = w.Workspace()
        restored = ws.jobs[0]
        self.assertEqual(restored["selectedModel"],"example-one")
        self.assertEqual(restored["effort"],"high")
        ws.catalog["fixture"]["models"] = visible_models(SAMPLE)
        ws.change(dict(op="task_model", id=job["id"], model="example-two", effort=""))
        self.assertEqual(restored["selectedModel"],"example-two")
        self.assertFalse(ws.settings["enabled"] or restored["auto"] or restored["once"])
        ws.change(dict(op="task_model", id=job["id"], model="", effort=""))
        self.assertNotIn("selectedModel",restored)
        self.assertNotIn("effort",restored)
        restored["state"] = "Running"
        with self.assertRaises(ValueError):
            ws.change(dict(op="task_model",id=job["id"],model="example-one",effort="low"))

    @patch("api_usage.verified_context")
    @patch("api_usage.HTTPSConnection")
    def test_api_list_only_gets_model_ids(self, connection, _):
        response = io.BytesIO(json.dumps(dict(data=[dict(object="model",id=x)
            for x in ("gpt-z","gpt-a","gpt-a","sk-sample","malformed id")])).encode())
        response.status = 200
        connection.return_value.getresponse.return_value = response
        self.assertEqual(available_models("sk-example"),["gpt-a","gpt-z"])
        connection.return_value.request.assert_called_once_with("GET","/v1/models",
                        headers={"Authorization":"Bearer sk-example","Accept":"application/json"})
        response.status = 401
        self.assertEqual(available_models("sk-example"),"rejected")
        self.assertTrue(connection.return_value.close.called)

    @patch("api_usage.verified_context")
    @patch("api_usage.HTTPSConnection")
    def test_api_model_pages_are_merged_with_an_encoded_cursor(self, connection, _):
        def page(name, more):
            data = dict(data=[dict(object="model", id=name)], has_more=more, last_id=name)
            response = io.BytesIO(json.dumps(data).encode())
            response.status = 200
            return response
        conn = connection.return_value
        conn.getresponse.side_effect = [page("ft:example",True),page("gpt-example",False)]
        self.assertEqual(available_models("sk-example"),["ft:example","gpt-example"])
        self.assertEqual(conn.request.call_args.args,("GET","/v1/models?after=ft%3Aexample"))
        conn.getresponse.side_effect = [page("ft:example",True),page("ft:example",True)]
        self.assertEqual(available_models("sk-example"),"unavailable")

    def test_model_list_worker_checks_revision_and_ignores_admin_key(self):
        with self.assertRaises(ValueError):
            self.ws.list_api_models("sk-admin-sample",lambda _:None)
        with patch.object(w, "daemon") as worker, patch.object(w, "available_models") as read:
            results=[]
            self.ws.list_api_models("sk-sample",results.append)
            callback = worker.call_args.args[0]
            self.ws.change({"op":"stop"})
            callback()
            self.assertEqual(results, ["expired"])
            read.assert_not_called()
