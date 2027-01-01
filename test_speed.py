"""Speed choices use the active profile's catalogue. No live inference or account data."""
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import codex_bridge
import models
import recovery
import test_models
import test_project_setup
import workspace as w


def catalogue():
    first, second = test_models.SAMPLE[:2]
    return models.visible_models([
        dict(first, serviceTiers=[dict(id="priority", description="More usage")]),
        dict(second, serviceTiers=[dict(id="priority"), dict(id="ultrafast")])])


class Protocol(unittest.TestCase):
    def setUp(self):
        self.client = codex_bridge.Codex.__new__(codex_bridge.Codex)
        self.client.paid_model = None
        self.client.models = Mock(return_value=catalogue())
        self.response = dict(thread={"id": "t"}, model="example-one", modelProvider="openai")
        self.job = dict(folder=str(Path.cwd()), thread="", selectedModel="example-one",
                        effort="high", speed="priority")

    def test_model_scoped_speeds_and_compatibility(self):
        offered = models.offered_speeds
        self.assertEqual(set(catalogue()["example-one"]["speeds"]), {"default", "priority"})
        self.assertEqual(set(catalogue()["example-two"]["speeds"]), {"default", "priority", "ultrafast"})
        self.assertEqual(set(offered(dict(additionalSpeedTiers=["fast", "ultrafast", "turbo"]))),
                         {"default", "priority", "ultrafast"})
        self.assertEqual(set(offered(dict(serviceTiers=[], additionalSpeedTiers=["fast"]))), {"default"})
        self.assertFalse(offered({}) or offered(dict(serviceTiers="fast")))
        self.assertEqual(list(offered(dict(serviceTiers=[None, {}, {"id": ["fast"]}, {"id": "custom"}]))),
                         ["default"])

    def test_only_safe_default_hints_leave_the_bridge(self):
        self.client.call = Mock(return_value={"config": dict(model="example-one", service_tier="fast",
                                                             other_settings="not for the picker")})
        self.assertEqual(self.client.model_defaults(), dict(model="example-one", speed="priority"))
        self.client.call.return_value = {"config": dict(model="invalid model", service_tier="future-tier")}
        self.assertEqual(self.client.model_defaults(), dict(model="", speed=""))

    def test_new_and_resumed_speed_is_requested_and_confirmed(self):
        for speed in ("default", "priority"):
            for thread in ("", "t"):
                job = dict(self.job, thread=thread, speed=speed)
                before = [dict(thread=dict(cwd=job["folder"], status=dict(type="idle"))),
                          dict(data=[])] if thread else []
                self.client.call = Mock(side_effect=before + [dict(self.response, serviceTier=speed)])
                self.assertEqual(self.client.start(job, False), "t")
                method, options = self.client.call.call_args.args[:2]
                self.assertEqual(method, "thread/resume" if thread else "thread/start")
                self.assertEqual(options["serviceTier"], speed)
                params = models.turn_params(job, "t", "Check", "codex")
                self.assertEqual((params["serviceTier"], params["effort"]), (speed, "high"))

    def test_missing_or_changed_confirmation_stops_before_prompt(self):
        for response in (self.response, dict(self.response, serviceTier=None),
                         dict(self.response, serviceTier="default"), dict(self.response, serviceTier="ultrafast")):
            self.client.call = Mock(return_value=response)
            with self.assertRaisesRegex(codex_bridge.RpcError, "did not confirm the chosen speed"):
                self.client.start(self.job, False)
            self.assertEqual(self.client.call.call_count, 1)
        self.client.models.return_value = models.visible_models(test_models.SAMPLE)
        self.client.call.reset_mock()
        with self.assertRaisesRegex(ValueError, "speed"):
            self.client.start(self.job, False)
        self.client.call.assert_not_called()

    def test_old_task_or_paid_turn_never_inherits_an_explicit_fast_request(self):
        self.client.call = Mock(return_value=self.response)
        old = self.job.copy()
        old.pop("speed")
        self.client.start(old, False)
        self.assertNotIn("serviceTier", self.client.call.call_args.args[1])
        self.assertNotIn("serviceTier", models.turn_params(old, "t", "Check", "codex"))
        self.client.paid_model = "paid"
        self.client.call.return_value = dict(self.response, model="paid")
        self.client.start(self.job, False)
        self.assertEqual(self.client.call.call_args.args[1]["serviceTier"], "default")
        params = models.turn_params(self.job, "t", "Check", "api")
        self.assertFalse(set(params) & {"model", "effort", "serviceTier"})


class SavedOptions(unittest.TestCase):
    def setUp(self):
        self.f = test_models.ModelTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.ws = self.f.ws
        self.ws.catalog["fixture"]["models"] = catalogue()
        self.request = dict(self.f.request, speed="priority")

    def test_reject_stale_and_invalid_choices_without_creating_work(self):
        self.ws.chat.select(self.f.folder)
        before = self.ws.file.read_bytes()
        for speed in ("ultrafast", "fast", True, "turbo", ["priority"]):
            with self.assertRaisesRegex(ValueError, "speed"):
                self.ws.change(dict(self.request, speed=speed))
            with self.assertRaisesRegex(ValueError, "speed"):
                self.ws.send_message(self.ws.chat.ident, "test", model="example-one", speed=speed)
        self.assertFalse(self.ws.jobs or self.ws.active or self.ws.chat.busy)
        self.assertEqual(before, self.ws.file.read_bytes())

    def test_snapshot_duplicate_restart_and_reset_are_independent(self):
        self.ws.change(self.request)
        job, = self.ws.jobs
        self.assertEqual(job["speed"], "priority")
        a = recovery.identity(self.ws.view())
        self.ws.change(dict(op="configure", id=job["id"], speed="default"))
        self.assertNotEqual(a, recovery.identity(self.ws.view()))
        self.assertEqual(models.task_selection(job), dict(model="example-one", effort="high", speed="default"))
        self.ws.change(dict(op="duplicate", id=job["id"]))
        self.assertEqual(self.ws.jobs[1]["speed"], "default")
        self.ws.change(dict(op="configure", id=job["id"], speed=""))
        self.assertNotIn("speed", job)
        self.ws.shutdown()
        ws = w.Workspace()
        self.addCleanup(ws.shutdown)
        self.assertNotIn("speed", ws.jobs[0])
        self.assertEqual(ws.jobs[1]["speed"], "default")
        self.assertFalse(ws.settings["enabled"] or any(j["auto"] for j in ws.jobs))

    def test_chat_override_leaves_queue_and_limits_untouched(self):
        self.ws.change(self.request)
        self.ws.chat.select(self.f.folder)
        self.ws.send_message(self.ws.chat.ident, "test", model="example-two", speed="ultrafast")
        self.assertEqual(self.ws.active.job["speed"], "ultrafast")
        self.assertEqual(self.ws.jobs[0]["speed"], "priority")
        self.assertFalse(self.ws.jobs[0].get("paidTurns") or self.ws.settings["enabled"])

    def test_project_wizard_preserves_pick_and_does_not_start_or_enable_paid_use(self):
        fixture = test_project_setup.SetupTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.ws.catalog["local"]["models"] = catalogue()
        plan = fixture.plan(queue="manual", model="example-two", speed="ultrafast", prompt="Plan")
        test_project_setup.create_project(fixture.ws, plan, fixture.expected)
        job, = fixture.ws.jobs
        self.assertEqual(job["speed"], "ultrafast")
        self.assertFalse(fixture.ws.active or job["auto"] or job.get("paidTurns"))


@unittest.skipUnless(os.environ.get("CC_TEST_CLIENT") == "1", "Local Codex executable required")
class SpeedTransport(unittest.TestCase):
    def test_queue_reports_actual_speed_stages_next_turn_and_waits_at_reserve(self):
        from test_live_tasks import LocalTransport
        fixture = LocalTransport()
        with fixture.fixture() as (ws, server, folder):
            ws.set_project("local", folder, "Normal", "never")
            server.requests, server.checklists = [], []
            server.release_stream.set()
            finder = w.Codex("local")
            try:
                finder.initialize(inventory=True)
                choices = finder.models()
            finally:
                finder.close()
            ws.catalog["local"]["models"] = choices
            model = next(k for k, info in choices.items() if "priority" in info["speeds"])
            key = "local/folder/" + folder
            steps = [dict(step=name, status="pending") for name in ("Read the sample", "Check the sample")]
            ws.change(dict(op="checklist", key=key, profile="local", items=steps))
            job = fixture.start(ws, server, folder, continuous=key, approved=steps, model=model, speed="priority")
            thread = job["thread"]
            self.assertTrue(thread)
            self.assertEqual(ws.view()["jobs"][0]["confirmedSpeed"], "priority")
            ws.change(dict(op="configure", id=job["id"], speed="default"))
            self.assertEqual((job["speed"], job["nextSettings"]["speed"]), ("priority", "default"))
            server.finish.set()
            ws.worker.join(40)
            self.assertEqual([e["status"] for e in job["approved"]], ["completed", "pending"])
            self.assertEqual(job["speed"], "default")
            with ws.lock:
                ws.limits["windows"][0]["left"] = 20
                ws.schedule("local")
            self.assertFalse(ws.active)
            self.assertEqual(job["state"], "Waiting")
            self.assertEqual(len(server.requests), 1)
            with ws.lock:
                ws.limits["windows"][0]["left"] = 80
                ws.schedule("local")
            ws.worker.join(40)
            self.assertEqual(job["state"], "Done", ws.events[-1]["text"])
            self.assertEqual([e["status"] for e in job["approved"]], ["completed", "completed"])
            self.assertEqual(job["thread"], thread)
            self.assertEqual([r.get("service_tier") for r in server.requests], ["priority", None])
            self.assertEqual(server.sources, ["codex", "codex"])
            self.assertFalse(job.get("paidTurns") or job.get("nextSettings"))

    def test_auto_keeps_the_chats_last_speed_with_a_different_profile_default(self):
        from test_transport import ResponsesFixture, ThreadingHTTPServer
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), ResponsesFixture) as server:
            root = Path(tmp)
            folder, profile = root / "work", root / "profile"
            folder.mkdir()
            profile.mkdir()
            endpoint = f"http://127.0.0.1:{server.server_port}/v1"
            config = f'service_tier="fast"\nopenai_base_url="{endpoint}"\n'
            (profile / "config.toml").write_text(config)
            (profile / "auth.json").write_text('{"OPENAI_API_KEY":"sk-local-test"}')
            server.models, server.requests = [], []
            threading.Thread(target=server.serve_forever, daemon=True).start()
            with (patch.dict(codex_bridge.PROFILES, {"local": profile}, clear=True),
                  patch.object(w, "FILE", root / "queue.json"),
                  patch.dict(os.environ, {"OPENAI_ADMIN_KEY": "", "CUSTOM_CODEX_API_KEY": ""}),
                  patch.object(w.Codex, "account_type", return_value="chatgpt"),
                  patch.object(w.Codex, "limits", return_value=dict(allowed=True, exhausted=False, windows=[dict(left=83)]))):
                with patch.object(w, "daemon", return_value=None):
                    ws = w.Workspace()
                try:
                    ws.settings.update(notify=False, enabled=False)
                    finder = w.Codex("local")
                    try:
                        finder.initialize(inventory=True)
                        choices = finder.models()
                        self.assertEqual(finder.model_defaults()["speed"], "priority")
                    finally:
                        finder.close()
                    ws.catalog["local"]["models"] = choices
                    model = next(name for name, row in choices.items() if "priority" in row["speeds"])
                    ws.chat.select(str(folder))
                    thread = None
                    for speed in ("", "default", "", "priority", "", "default"):
                        ws.send_message(ws.chat.ident, "Local test", model=model, speed=speed)
                        ws.worker.join(35)
                        self.assertFalse(ws.chat.busy or ws.chat.note, ws.chat.note)
                        self.assertEqual(ws.chat.messages[-1], ("Codex", "OFFLINE_OK"))
                        thread = thread or ws.chat.thread
                        self.assertEqual(ws.chat.thread, thread)
                    # Codex remembers the thread setting. Auto must not force the global Fast default.
                    self.assertEqual([r.get("service_tier") for r in server.requests],
                                     ["priority", None, None, "priority", "priority", None])
                    self.assertEqual((profile / "config.toml").read_text(), config)
                    self.assertFalse(ws.jobs or ws.settings["enabled"])
                finally:
                    ws.shutdown()
                    server.shutdown()
