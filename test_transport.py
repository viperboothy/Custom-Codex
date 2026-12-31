"""Opt-in local integration test with a real Codex binary and a loopback Responses fixture."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import codex_bridge
import workspace as w


class ResponsesFixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        # The CLI retries on HTTP if no WebSocket is available.
        try:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            # A cancelled probe may disconnect before the fallback starts.
            return

    def do_POST(self):
        api = self.headers.get('Authorization') == 'Bearer sk-paid-fixture' and hasattr(self.server, 'sources')
        if self.path != '/v1/responses' or (not api and self.headers.get('Authorization') != 'Bearer sk-local-test'):
            self.send_error(403)
            return
        if hasattr(self.server, 'sources'):
            self.server.sources.append('api' if api else 'codex')
        data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if hasattr(self.server, 'requests'):
            self.server.requests.append(data)
        self.server.models.append(data['model'])
        if hasattr(self.server, 'efforts'):
            self.server.efforts.append((data.get('reasoning') or {}).get('effort'))
        if hasattr(self.server, 'started') and len(self.server.models) == 1:
            self.server.started.set()
            if not self.server.finish.wait(35):
                self.send_error(504)
                return
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        text = 'OFFLINE_OK'
        if hasattr(self.server, 'checklists'):
            prompt = next((part.get('text','') for msg in reversed(data['input']) if msg.get('role') == 'user'
                           for part in reversed(msg['content']) if 'CHECKLIST_DONE_' in part.get('text','')), '')
            self.server.checklists.append(prompt)
            marker = re.search(r'CHECKLIST_DONE_[0-9a-f]{32}', prompt)
            if marker:
                text += '\n' + marker.group(0)
        item = {'type':'message', 'id':'msg_1', 'role':'assistant', 'status':'completed',
                'content':[{'type':'output_text', 'text':text}]}
        result = {'id':'resp_sample', 'object':'response', 'status':'completed', 'model':data['model'],
                  'output':[item], 'usage':{'input_tokens':12, 'output_tokens':1, 'total_tokens':13}}
        if hasattr(self.server, "usage"):
            result["usage"] = self.server.usage
        events = [
            {'type':'response.created', 'response':dict(result,status='in_progress',output=[])},
            {'type':'response.output_item.added', 'output_index':0, 'item':dict(item,content=[],status='in_progress')},
            {'type':'response.output_text.delta', 'item_id':'msg_1', 'output_index':0, 'content_index':0, 'delta':text},
            {'type':'response.output_item.done', 'output_index':0, 'item':item},
            {'type':'response.completed', 'response':result},
        ]
        for i,event in enumerate(events):
            event['sequence_number'] = i
            try:
                self.wfile.write(('event: '+event['type']+'\ndata: '+json.dumps(event)+'\n\n').encode())
            except (BrokenPipeError, ConnectionResetError):
                if not getattr(self.server, "interrupted", False):
                    raise
                return
            if event["type"] == "response.output_text.delta" and hasattr(self.server, "streamed"):
                self.wfile.flush()
                self.server.streamed.set()
                self.server.release_stream.wait(20)
        self.wfile.flush()


@unittest.skipUnless(os.environ.get('CC_TEST_CLIENT')=='1', 'Requires locally installed Codex CLI')
class ClientIntegration(unittest.TestCase):
    def test_research_images_notes_and_resume(self):
        from attachments import Attachment
        from chat_context import save_notes
        from base64 import b64decode
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(('127.0.0.1', 0), ResponsesFixture) as server:
            root = Path(tmp)
            folder, profile = root / 'work', root / 'profile'
            folder.mkdir()
            profile.mkdir()
            endpoint = f'http://127.0.0.1:{server.server_port}/v1'
            (profile/'config.toml').write_text(f'model="gpt-5.4"\nopenai_base_url="{endpoint}"\n')
            (profile/'auth.json').write_text('{"OPENAI_API_KEY":"sk-local-test"}')
            server.models, server.requests = [], []
            threading.Thread(target=server.serve_forever, daemon=True).start()
            with (patch.dict(codex_bridge.PROFILES, {'local':profile}, clear=True),
                  patch.object(w, 'FILE', root/'queue.json'),
                  patch.dict(os.environ, {'OPENAI_ADMIN_KEY':'', 'CUSTOM_CODEX_API_KEY':''}),
                  patch.object(w.Codex, 'account_type', return_value='chatgpt'),
                  patch.object(w.Codex, 'limits', return_value=dict(allowed=True,exhausted=False,windows=[dict(left=50)]))):
                with patch.object(w, 'daemon', return_value=None):
                    ws = w.Workspace()
                try:
                    ws.settings.update(notify=False, enabled=False)
                    ws.chat.select(str(folder))
                    save_notes(ws, "local", "folder/" + str(folder), "prefer teal", "test build 123")
                    img = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
                    doc = "only in documents\n" + ("line of reference text\n" * 3300) + "end of long document"
                    files = [Attachment("sample.png", image=img), Attachment("notes.txt", text=doc)]
                    ws.send_message(ws.chat.ident, "Check a source.", mode="research", attachments=files)
                    ws.worker.join(35)
                    self.assertFalse(ws.chat.busy or ws.chat.note, ws.chat.note)
                    request, = server.requests
                    payload = json.dumps(request["input"])
                    self.assertIn("prefer teal", payload)
                    self.assertIn("test build 123", payload)
                    self.assertIn("only in documents", payload)
                    self.assertIn("end of long document", payload)
                    self.assertEqual(payload.count("line of reference text"), 3300)
                    self.assertIn("input_image", payload)
                    self.assertIn("data:image/", payload)
                    self.assertTrue(any(t.get("type") == "web_search" and t.get("external_web_access") is True
                                        for t in request["tools"]), [t.get("type") for t in request["tools"]])
                    self.assertNotIn("only in documents", ws.file.read_text())
                    original = ws.chat.thread
                    for mode in ("assistant", "development"):
                        ws.send_message(ws.chat.ident, "Continue", mode=mode)
                        ws.worker.join(35)
                        self.assertFalse(ws.chat.busy or ws.chat.note, ws.chat.note)
                        self.assertEqual(original, ws.chat.thread)
                    self.assertEqual(len(server.requests), 3)
                    self.assertFalse(ws.settings["enabled"] or ws.jobs)
                finally:
                    ws.shutdown()
                    server.shutdown()

    def test_remove_disposable_project_and_archived_chat(self):
        """Use only a throwaway Codex home and private loopback inference fixture."""
        import accounts, deletion, inventory
        from uuid import uuid4
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(('127.0.0.1', 0), ResponsesFixture) as server:
            root = Path(tmp).resolve()
            folder, profile = root / "work", root / "profile"
            folder.mkdir()
            profile.mkdir()
            marker = folder / "keep.txt"
            marker.write_text("keep me")
            endpoint = f'http://127.0.0.1:{server.server_port}/v1'
            (profile/"config.toml").write_text(f'model="gpt-5.4"\nopenai_base_url="{endpoint}"\n')
            (profile/"auth.json").write_text('{"OPENAI_API_KEY":"sk-local-test"}')
            server.models = []
            threading.Thread(target=server.serve_forever, daemon=True).start()
            with (patch.dict(codex_bridge.PROFILES, {"fixture":profile}, clear=True),
                  patch.object(w, "STATE", root / "state"),
                  patch.dict(os.environ, {"OPENAI_ADMIN_KEY":"", "CUSTOM_CODEX_API_KEY":""}),
                  patch.object(deletion, "matches", return_value=True)):
                with patch.object(w, "daemon", return_value=None):
                    ws = w.Workspace(accounts.Identity("fixture","user@example.invalid","plus","local"))
                c = w.Codex("fixture")
                try:
                    c.initialize(inventory=True)
                    project = c.call("project/create", dict(name="Temporary", roots=[dict(path=str(folder))],
                                                           idempotencyKey=str(uuid4())))["project"]
                    result = c.call("thread/start", dict(projectId=project["id"], cwd=str(folder),
                                                         sandbox="workspace-write", approvalPolicy="on-request"))
                    thread = result["thread"]["id"]
                    c.call("turn/start", dict(threadId=thread, input=[dict(type="text", text="local test")]))
                    while (msg := c.events.get(timeout=20)) and msg["method"] != "turn/completed":
                        pass
                    self.assertTrue(msg)
                    c.close()
                    c = w.Codex("fixture")
                    c.initialize(inventory=True)
                    def refresh(archived=False):
                        items = [dict(t,profile="fixture") for t in c.threads(archived=archived)]
                        self.assertEqual([t["id"] for t in items], [thread])
                        ws.catalog["fixture"] = dict(threads=items,projects=c.projects())
                        ws.threads = [] if archived else items
                        return items[0]
                    refresh()
                    row = next(inventory.indexed_rows("fixture",ws.catalog["fixture"],ws.settings,ws.jobs))
                    deletion.delete(ws, deletion.Target.project(row))
                    self.assertEqual(c.projects(), [])
                    self.assertIsNone(refresh()["project"])
                    c.call("thread/archive", {"threadId":thread})
                    archived = refresh(True)
                    deletion.delete(ws, deletion.Target.chat(archived))
                    self.assertEqual(c.threads(archived=True), [])
                    self.assertEqual(c.threads(), [])
                    self.assertEqual(marker.read_text(), "keep me")
                finally:
                    c.close()
                    ws.shutdown()
                    server.shutdown()

    def test_direct_chat_while_queue_stopped(self):
        """Two manual messages, one real local Codex thread and no automatic dispatch."""
        from uuid import uuid4
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(('127.0.0.1', 0), ResponsesFixture) as server:
            root = Path(tmp)
            folder, profile = root / 'work', root / 'profile'
            folder.mkdir()
            profile.mkdir()
            endpoint = f'http://127.0.0.1:{server.server_port}/v1'
            (profile/'config.toml').write_text(f'model="gpt-5.4"\nopenai_base_url="{endpoint}"\n')
            (profile/'auth.json').write_text('{"OPENAI_API_KEY":"sk-local-test"}')
            server.models = []
            threading.Thread(target=server.serve_forever, daemon=True).start()
            with (patch.dict(codex_bridge.PROFILES, {'local':profile}, clear=True),
                  patch.object(w, 'FILE', root/'queue.json'),
                  patch.dict(os.environ, {'OPENAI_ADMIN_KEY':'', 'CUSTOM_CODEX_API_KEY':''}),
                  patch.object(w.Codex, 'account_type', return_value='chatgpt'),
                  patch.object(w.Codex, 'limits', return_value=dict(allowed=True,exhausted=False,windows=[dict(left=20)]))):
                with patch.object(w, 'daemon', return_value=None):
                    ws = w.Workspace()
                try:
                    ws.settings.update(notify=False, enabled=False, reserve=30)
                    ws.change(dict(op='add', folder=str(folder), thread='', title='Manual project',
                                   prompt='Wait for me', auto=False, pc=False))
                    original = json.dumps(ws.jobs)
                    finder = w.Codex("local")
                    try:
                        finder.initialize(inventory=True)
                        models = finder.models()
                        project = finder.call("project/create", dict(name="Chat project", roots=[dict(path=str(folder))],
                                                                       idempotencyKey=str(uuid4())))["project"]
                    finally:
                        finder.close()
                    ws.catalog["local"]["models"] = models
                    ws.catalog["local"]["projects"] = [project]
                    ws.chat.select(str(folder), project=project["id"])
                    options = [(m, info["default"]) for m, info in models.items() if info["default"]][:2]
                    self.assertEqual(len(options),2)
                    server.efforts = []
                    for i, prompt in enumerate(('Hi', 'What did I say?')):
                        ws.send_message(ws.chat.ident, prompt, model=options[i][0], effort=options[i][1])
                        ws.worker.join(30)
                        self.assertFalse(ws.chat.busy)
                        self.assertFalse(ws.chat.note, ws.chat.note)
                        self.assertEqual(ws.chat.messages[-2:], [('You',prompt),('Codex','OFFLINE_OK')])
                        if not i:
                            thread = ws.chat.thread
                            self.assertTrue(thread)
                        self.assertEqual(ws.chat.thread, thread)
                        self.assertFalse(ws.settings['enabled'])
                        self.assertEqual(json.dumps(ws.jobs), original)
                    self.assertEqual(list(zip(server.models, server.efforts)), options)
                    # Start a new workspace and rediscover the thread with a
                    # fresh client. No in-memory conversation is reused.
                    ws.shutdown()
                    with patch.object(w, 'daemon', return_value=None):
                        ws = w.Workspace()
                    finder = w.Codex("local")
                    try:
                        finder.initialize(inventory=True)
                        ws.threads = finder.threads()
                    finally:
                        finder.close()
                    self.assertIn(thread, [row["id"] for row in ws.threads])
                    saved = next(row for row in ws.threads if row["id"] == thread)
                    self.assertEqual(saved["project"], project["id"])
                    self.assertFalse(ws.chat.messages or ws.chat.thread)
                    self.assertFalse(ws.settings["enabled"])
                    self.assertEqual(json.dumps(ws.jobs), original)
                    ws.chat.select(thread=thread)
                    self.assertEqual(ws.chat.project, project["id"])
                    until = time.monotonic() + 20
                    while ws.chat.loading and time.monotonic() < until:
                        time.sleep(.1)
                    self.assertFalse(ws.chat.loading or ws.chat.failed, ws.chat.note)
                    self.assertEqual(ws.chat.messages, [('You','Hi'), ('Codex','OFFLINE_OK'),
                                                        ('You','What did I say?'), ('Codex','OFFLINE_OK')])
                    self.assertEqual(len(server.models), 2)
                    self.assertNotIn('What did I say?', ws.file.read_text())
                finally:
                    ws.shutdown()
                    server.shutdown()

    def test_chat_fallback_round_trip_and_denied_message(self):
        """One real local thread, distinct fake API logins, and a queue that stays off."""
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(('127.0.0.1',0), ResponsesFixture) as server:
            root = Path(tmp).resolve()
            folder, profile = root/'work', root/'profile'
            folder.mkdir()
            profile.mkdir()
            endpoint = f'http://127.0.0.1:{server.server_port}/v1'
            (profile/'config.toml').write_text(f'model="gpt-5.4"\nopenai_base_url="{endpoint}"\n')
            original = '{"OPENAI_API_KEY":"sk-local-test"}'
            (profile/'auth.json').write_text(original)
            server.models, server.sources = [], []
            threading.Thread(target=server.serve_forever,daemon=True).start()
            account_type = w.Codex.account_type
            def identify(client):
                return account_type(client) if client.paid_model else 'chatgpt'
            with (patch.dict(codex_bridge.PROFILES, {'local':profile}, clear=True),
                  patch.object(codex_bridge,'API_ENDPOINT',endpoint), patch.object(w,'FILE',root/'queue.json'),
                  patch.dict(os.environ, {'OPENAI_ADMIN_KEY':'', 'CUSTOM_CODEX_API_KEY':''}),
                  patch.object(w.Codex,'account_type',identify), patch.object(w.Codex,'limits') as limits):
                with patch.object(w,'daemon',return_value=None):
                    ws = w.Workspace()
                try:
                    ws.settings.update(enabled=False,notify=False,reserve=20)
                    ws.configure_api('gpt-5.4-mini',0,project_key='sk-paid-fixture')
                    ws.change(dict(op='add',folder=str(folder),title='Manual task',prompt='Wait for me',
                                   priority='Normal',fallback='reserve',auto=False,pc=False))
                    queued = json.dumps([ws.jobs,ws.events])
                    ws.chat.select(str(folder))
                    thread = ''
                    for i,(left,mode,approve) in enumerate([(45,'auto',None),(20,'auto',False),
                                                           (20,'auto',True),(60,'auto',None),(60,'api',True)]):
                        limits.return_value = dict(allowed=True,exhausted=False,windows=[dict(left=left)])
                        msg = f'Direct message {i}'
                        before = len(server.models)
                        ws.send_message(ws.chat.ident,msg,payment=mode)
                        if approve is not None:
                            until = time.monotonic()+15
                            while not ws.approvals and ws.chat.busy and time.monotonic()<until:
                                time.sleep(.04)
                            self.assertTrue(ws.approvals,ws.chat.note)
                            req = next(iter(ws.approvals.values()))['public']
                            self.assertTrue(req['payment'])
                            self.assertIn(msg,req['detail'])
                            self.assertIn('gpt-5.4-mini',req['detail'])
                            self.assertNotIn('sk-paid-fixture',req['detail'])
                            self.assertEqual(len(server.models),before)
                            ws.change(dict(op='answer',id=req['id'],allow=approve))
                        ws.worker.join(30)
                        self.assertFalse(ws.chat.busy,ws.chat.note)
                        if approve is False:
                            self.assertEqual(ws.chat.unsent,msg)
                            self.assertEqual(len(server.models),before)
                        else:
                            self.assertFalse(ws.chat.note, ws.chat.note)
                            self.assertEqual(ws.chat.messages[-1],('Codex','OFFLINE_OK'))
                            self.assertEqual(len(server.models),before+1)
                            self.assertEqual(server.sources[-1], 'api' if approve else 'codex')
                        thread = thread or ws.chat.thread
                        self.assertTrue(thread)
                        self.assertEqual(ws.chat.thread,thread)
                        self.assertEqual((profile/'auth.json').read_text(),original)
                        self.assertFalse(ws.settings['enabled'])
                        self.assertEqual(json.dumps([ws.jobs,ws.events]),queued)
                        self.assertNotIn(msg,ws.file.read_text())
                        self.assertNotIn('sk-paid-fixture',ws.file.read_text())
                    self.assertEqual(server.models,['gpt-5.4','gpt-5.4-mini','gpt-5.4','gpt-5.4-mini'])
                finally:
                    ws.shutdown()
                    server.shutdown()

    def test_personal_api_and_continuous_switches_with_real_threads(self):
        """Exercise normal app-server transport with separate fixture keys, without live inference."""
        from uuid import uuid4
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(('127.0.0.1',0),ResponsesFixture) as server:
            root = Path(tmp).resolve()
            folder, profile = root/'work', root/'profile'
            folder.mkdir()
            profile.mkdir()
            endpoint = f'http://127.0.0.1:{server.server_port}/v1'
            (profile/'config.toml').write_text(f'model="gpt-5.4"\nopenai_base_url="{endpoint}"\n')
            original = '{"OPENAI_API_KEY":"sk-local-test"}'
            (profile/'auth.json').write_text(original)
            server.models, server.sources = [], []
            threading.Thread(target=server.serve_forever,daemon=True).start()
            account_type = w.Codex.account_type
            def identify(client):
                return account_type(client) if client.paid_model else 'chatgpt'
            with (patch.dict(codex_bridge.PROFILES, {'local':profile}, clear=True),
                  patch.object(codex_bridge,'API_ENDPOINT',endpoint), patch.object(w,'FILE',root/'queue.json'),
                  patch.object(w,'STATE',root/'private'),patch.object(w.Codex,'account_type',identify),
                  patch.dict(os.environ, {'OPENAI_ADMIN_KEY':'', 'CUSTOM_CODEX_API_KEY':''}),
                  patch.object(w.Codex,'limits',side_effect=AssertionError("Paid chat checked Codex allowance"))):
                with patch.object(w,'daemon',return_value=None):
                    ws = w.Workspace()
                try:
                    ws.settings.update(enabled=False,notify=False,reserve=20)
                    ws.configure_api('gpt-5.4-mini',0,project_key='sk-paid-fixture')
                    thread = ''
                    for mode in ('api','api_only'):
                        before = len(server.sources)
                        ws.send_message(ws.chat.ident,'General question',payment=mode)
                        limit = time.monotonic()+15
                        while not ws.approvals and ws.chat.busy and time.monotonic()<limit:
                            time.sleep(.04)
                        self.assertTrue(ws.approvals,ws.chat.note)
                        approval = next(iter(ws.approvals.values()))['public']
                        self.assertTrue(approval['payment'])
                        self.assertIn(ws.scratch(),approval['detail'])
                        self.assertEqual(len(server.sources),before)
                        ws.change(dict(op='answer',id=approval['id'],allow=True))
                        ws.worker.join(35)
                        self.assertFalse(ws.chat.busy or ws.chat.note,ws.chat.note)
                        self.assertEqual(ws.chat.messages[-1],('Codex','OFFLINE_OK'))
                        self.assertEqual(ws.chat.folder,ws.scratch())
                        thread = thread or ws.chat.thread
                        self.assertTrue(thread)
                        self.assertEqual(ws.chat.thread,thread)
                        self.assertFalse(ws.jobs or ws.settings['projects'] or ws.settings['enabled'])
                    self.assertEqual(server.sources,['api','api'])
                    self.assertNotIn('General question',ws.file.read_text())
                    finder = w.Codex("local")
                    try:
                        finder.initialize(inventory=True)
                        project = finder.call("project/create", dict(name="Workflow", roots=[dict(path=str(folder))],
                                                                      idempotencyKey=str(uuid4())))["project"]
                    finally:
                        finder.close()
                    ws.catalog["local"]["projects"] = [project]
                    ws.set_project('local',str(folder),'Normal','reserve')
                    ws.chat.select(str(folder), project=project['id'])
                    ws.send_message(ws.chat.ident, 'Project question', payment='api_only')
                    deadline = time.monotonic() + 15
                    while not ws.approvals and ws.chat.busy and time.monotonic() < deadline:
                        time.sleep(.04)
                    self.assertTrue(ws.approvals, ws.chat.note)
                    ws.change(dict(op='answer', id=next(iter(ws.approvals)), allow=True))
                    ws.worker.join(35)
                    self.assertFalse(ws.chat.busy or ws.chat.note, ws.chat.note)
                    direct = ws.chat.thread
                    self.assertTrue(direct and direct != thread)
                    server.checklists = []
                    key = 'local/project/'+project['id']
                    steps = [dict(step=x,status='pending') for x in
                             ('First included item','Reserve item','Zero item','Recovered item','Paid-only item')]
                    ws.change(dict(op='checklist',key=key,profile='local',items=steps))
                    ws.change(dict(op='add',folder=str(folder),title='Workflow',prompt='Verify each item',
                                   auto=True,pc=False,continuous=key,approved=steps,payment='project'))
                    job = ws.jobs[0]
                    ws.change(dict(op='enable'))
                    task_thread = ''
                    sequence = ((61,'codex'),(20,'api'),(0,'api'),(77,'codex'),(77,'api'))
                    for index,(left,source) in enumerate(sequence):
                        if index == 2:
                            ws.set_project('local',str(folder),'Normal','empty')
                            with ws.lock:
                                ws.limits = dict(allowed=True,exhausted=False,windows=[dict(left=20)])
                                ws.schedule('local')
                            self.assertIsNone(ws.active)
                            self.assertEqual(job['state'],'Waiting')
                            self.assertEqual(len(server.checklists),2)
                        if index == 4:
                            ws.set_project('local',str(folder),'Normal','api_only')
                        with ws.lock:
                            ws.limits = dict(allowed=left>0,exhausted=left==0,windows=[dict(left=left)])
                            ws.checked = time.time()
                            ws.schedule('local')
                            self.assertTrue(ws.active,ws.events[-1])
                            self.assertEqual(ws.active.source,source)
                        ws.worker.join(35)
                        self.assertFalse(ws.active)
                        self.assertEqual(job['state'],'Done' if index==len(steps)-1 else 'Queued',ws.events[-1])
                        self.assertEqual(server.sources[-1],source)
                        self.assertEqual(len(server.checklists),index+1)
                        self.assertIn(steps[index]['step'],server.checklists[index])
                        self.assertEqual(job['approved'][index]['status'],'completed')
                        task_thread = task_thread or job['thread']
                        self.assertNotEqual(thread,task_thread)
                        self.assertEqual(job['thread'],task_thread)
                        self.assertEqual((profile/'auth.json').read_text(),original)
                    self.assertEqual(server.sources,['api','api','api','codex','api','api','codex','api'])
                    self.assertEqual(server.models,['gpt-5.4-mini','gpt-5.4-mini','gpt-5.4-mini','gpt-5.4',
                                                    'gpt-5.4-mini','gpt-5.4-mini','gpt-5.4','gpt-5.4-mini'])
                    finder = w.Codex("local")
                    try:
                        finder.initialize(inventory=True)
                        linked = {r['id']:r['project'] for r in finder.threads()}
                        self.assertEqual(linked[direct], project['id'])
                        self.assertEqual(linked[task_thread], project['id'])
                        self.assertIsNone(linked[thread])
                    finally:
                        finder.close()
                    self.assertNotIn('sk-paid-fixture',ws.file.read_text())
                    self.assertNotIn('CHECKLIST_DONE_',ws.file.read_text())
                    ws.schedule('local')
                    self.assertIsNone(ws.active)
                finally:
                    ws.shutdown()
                    server.shutdown()

    def test_manual_handover_from_another_server(self):
        """A second client sees the open turn and resumes that exact chat only on Run once."""
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(('127.0.0.1', 0), ResponsesFixture) as server:
            root = Path(tmp)
            folder, profile = root / 'work', root / 'profile'
            folder.mkdir()
            profile.mkdir()
            endpoint = f'http://127.0.0.1:{server.server_port}/v1'
            (profile/'config.toml').write_text(f'model="gpt-5.4"\nopenai_base_url="{endpoint}"\n')
            (profile/'auth.json').write_text('{"OPENAI_API_KEY":"sk-local-test"}')
            server.models = []
            server.started, server.finish = threading.Event(), threading.Event()
            threading.Thread(target=server.serve_forever, daemon=True).start()
            with (patch.dict(codex_bridge.PROFILES, {'local':profile}, clear=True),
                  patch.object(w, 'FILE', root/'queue.json'),
                  patch.dict(os.environ, {'OPENAI_ADMIN_KEY':'', 'CUSTOM_CODEX_API_KEY':''}),
                  patch.object(w.Codex, 'account_type', return_value='chatgpt')):
                with patch.object(w, 'daemon', return_value=None):
                    ws = w.Workspace()
                original = w.Codex('local')
                try:
                    ws.settings.update(notify=False, enabled=False)
                    ws.limits = dict(allowed=True, exhausted=False, windows=[dict(left=80)])
                    original.initialize()
                    thread = original.start(dict(thread='', folder=str(folder)), False)
                    turn = original.call('turn/start', dict(threadId=thread, input=[
                        dict(type='text', text='Original turn', text_elements=[])]))['turn']['id']
                    self.assertTrue(server.started.wait(20))

                    def read_chat(active):
                        # Use a fresh client for each refresh, as the desktop inventory does.
                        end = time.monotonic() + 10
                        while time.monotonic() < end:
                            client = w.Codex('local')
                            try:
                                client.initialize(inventory=True)
                                for item in client.threads():
                                    if item['id'] != thread:
                                        continue
                                    item.update(w.inventory.turn_details(client, item))
                                    if item.get('lastTurn') == turn and item['active'] == active:
                                        if active:
                                            with self.assertRaisesRegex(codex_bridge.RpcError, 'still be working'):
                                                client.start(dict(thread=thread, folder=str(folder)), False)
                                        return item
                            finally:
                                client.close()
                            time.sleep(.1)
                        self.fail('The independent client did not see the expected turn status.')

                    ws.threads = [read_chat(True)]
                    ws.change(dict(op='add', folder=str(folder), thread=thread, title='Local handover',
                                   prompt='Continue in the same chat', auto=False, pc=False))
                    job = ws.jobs[0]
                    self.assertEqual(job['manualTurn'], turn)
                    ws.change(dict(op='enable'))
                    with self.assertRaisesRegex(ValueError, 'original chat'):
                        ws.change(dict(op='run', id=job['id']))
                    server.finish.set()
                    while True:
                        event = original.events.get(timeout=15)
                        if event.get('method') == 'turn/completed':
                            self.assertEqual(event['params']['turn']['status'], 'completed')
                            break
                    ws.threads = [read_chat(False)]
                    ws.schedule('local')
                    self.assertEqual((job['state'], job['runs']), ('Ready', 0))
                    self.assertEqual(len(server.models), 1)
                    ws.change(dict(op='run', id=job['id']))
                    with ws.lock:
                        ws.schedule('local')
                    ws.worker.join(30)
                    self.assertTrue(job.get('waitForRelease'), ws.events[-1]['text'])
                    self.assertEqual((job['state'], job['runs'], job['manualTurn']), ('Waiting', 0, turn))
                    self.assertFalse(job['once'] or job['sent'] or job['auto'])
                    self.assertIn('Run once', ws.view()['jobs'][0]['reason'])
                    self.assertEqual(len(server.models), 1)
                    original.close()
                    ws.threads = [read_chat(False)]
                    ws.schedule('local')
                    self.assertIsNone(ws.active)
                    self.assertEqual(job['runs'], 0)
                    ws.change(dict(op='run', id=job['id']))
                    with ws.lock:
                        ws.schedule('local')
                    ws.worker.join(30)
                    self.assertEqual((job['state'], job['runs'], job['thread']), ('Done', 1, thread),
                                     ws.events[-1]['text'])
                    self.assertNotIn('waitForRelease', job)
                    self.assertNotIn('manualTurn', job)
                    self.assertFalse(job['auto'] or job['once'])
                    self.assertNotEqual(job['lastTurn'], turn)
                    self.assertEqual(server.models, ['gpt-5.4', 'gpt-5.4'])
                finally:
                    server.finish.set()
                    original.close()
                    ws.shutdown()
                    server.shutdown()

    def test_live_changes_pause_after_item_and_resume_after_reopening(self):
        """Two real Codex turns, held at the local test provider. No external calls."""
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), ResponsesFixture) as server:
            root = Path(tmp)
            folder, profile = root / "work", root / "profile"
            folder.mkdir()
            profile.mkdir()
            (profile/"config.toml").write_text(
                f'model="gpt-5.4"\nopenai_base_url="http://127.0.0.1:{server.server_port}/v1"\n')
            (profile/"auth.json").write_text('{"OPENAI_API_KEY":"sk-local-test"}')
            server.models, server.checklists, server.requests = [], [], []
            server.started, server.finish = threading.Event(), threading.Event()
            threading.Thread(target=server.serve_forever, daemon=True).start()
            with (patch.dict(codex_bridge.PROFILES, {"local": profile}, clear=True),
                  patch.object(w, "FILE", root/"queue.json"),
                  patch.dict(os.environ, {"OPENAI_ADMIN_KEY":"", "CUSTOM_CODEX_API_KEY":""}),
                  patch.object(w.Codex, "account_type", return_value="chatgpt")):
                def reopen():
                    with patch.object(w, "daemon", return_value=None):
                        ws = w.Workspace()
                    ws.settings.update(notify=False, reserve=20)
                    ws.limits = dict(allowed=True, exhausted=False, windows=[dict(left=60, minutes=300)])
                    ws.checked = time.time()
                    return ws
                ws = reopen()
                try:
                    key = "local/folder/" + str(folder)
                    steps = [dict(step=name, status="pending") for name in ("First item", "Second item")]
                    ws.set_project("local", str(folder), "Normal", "never")
                    ws.change(dict(op="checklist", key=key, profile="local", items=steps))
                    ws.change(dict(op="add", title="Plan", prompt="Check this item", folder=str(folder),
                                   continuous=key, approved=steps, auto=True, pc=False, payment="project"))
                    with ws.lock:
                        ws.schedule("local")
                    self.assertTrue(server.started.wait(30))
                    j = ws.jobs[0]
                    old_id, old_thread = j["id"], j["thread"]
                    ws.change(dict(op="configure", id=old_id, taskPriority="High",
                                   instructions="Keep the demo offline", reportEnabled=True))
                    ws.change(dict(op="pause_after", id=old_id))
                    self.assertEqual(j["state"],"Running")
                    self.assertNotIn("instructions", j)
                    server.finish.set()
                    ws.worker.join(40)
                    self.assertEqual(j["state"], "Paused", ws.events[-1]["text"])
                    self.assertEqual([x["status"] for x in j["approved"]], ["completed","pending"])
                    self.assertEqual(j["taskPriority"], "High")
                    self.assertTrue(j["lastReport"])
                    ws.shutdown()
                    ws = reopen()
                    j = ws.jobs[0]
                    ws.schedule("local")
                    self.assertIsNone(ws.active)
                    self.assertEqual((j["id"], j["thread"], j["runs"]), (old_id, old_thread, 1))
                    ws.change(dict(op="run", id=old_id))
                    with ws.lock:
                        ws.schedule("local")
                    ws.worker.join(45)
                    self.assertEqual(j["state"], "Done", ws.events[-1]["text"])
                    self.assertEqual((j["thread"],j["runs"]), (old_thread, 2))
                    self.assertEqual(len(server.checklists), 2)
                    self.assertNotIn("Keep the demo offline",server.checklists[0])
                    self.assertIn("Keep the demo offline",server.checklists[1])
                    self.assertIn("Second item",server.checklists[1])
                    self.assertNotIn("instructions",j)
                    self.assertEqual([x["status"] for x in j["approved"]], ["completed","completed"])
                finally:
                    server.finish.set()
                    ws.shutdown()
                    server.shutdown()

    def test_background_resume_after_restart(self):
        """Real app-server start, hold and automatic resume, with simulated usage windows."""
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(('127.0.0.1', 0), ResponsesFixture) as server:
            root = Path(tmp)
            folder, profile = root / 'work', root / 'profile'
            folder.mkdir()
            profile.mkdir()
            endpoint = f'http://127.0.0.1:{server.server_port}/v1'
            (profile/'config.toml').write_text(f'model="gpt-5.4"\nopenai_base_url="{endpoint}"\n')
            (profile/'auth.json').write_text('{"OPENAI_API_KEY":"sk-local-test"}')
            server.models = []
            threading.Thread(target=server.serve_forever, daemon=True).start()
            left = [0]

            def limits(client):
                return dict(allowed=left[0] > 0, exhausted=left[0] == 0,
                            windows=[dict(left=left[0], reset=None, minutes=300)])

            def wait_for(condition, timeout=25):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    if condition():
                        return
                    time.sleep(.03)
                self.fail('Queue did not reach expected state. ' +
                          str([(j['state'], j['runs']) for j in ws.jobs]) + ' ' + str(ws.events[-1:]))

            with (patch.dict(codex_bridge.PROFILES, {'local':profile}, clear=True),
                  patch.object(w, 'FILE', root / 'queue.json'),
                  patch.dict(os.environ, {'OPENAI_ADMIN_KEY':'', 'CUSTOM_CODEX_API_KEY':''}),
                  patch.object(w.Codex, 'account_type', return_value='chatgpt'),
                  patch.object(w.Codex, 'limits', limits)):
                ws = w.Workspace()
                try:
                    ws.change(dict(op='notifications', value=False))
                    ws.change(dict(op='reserve', reserve=20))
                    ws.change(dict(op='add', folder=str(folder), title='Local task', prompt='Probe only',
                                   auto=True, pc=False))
                    wait_for(lambda: ws.jobs[0]['state'] == 'Waiting')
                    self.assertEqual(ws.jobs[0]['runs'], 0)
                    left[0] = 60
                    ws.change(dict(op='refresh'))
                    wait_for(lambda: ws.active and ws.active.turn)
                    thread = ws.jobs[0]['thread']
                    left[0] = 20
                    ws.change(dict(op='refresh'))
                    wait_for(lambda: ws.jobs[0]['state'] == 'Waiting' and ws.active is None)
                    self.assertEqual(ws.jobs[0]['runs'], 1)
                    ws.shutdown()
                    ws = w.Workspace()
                    wait_for(lambda: ws.checked > 0 and ws.jobs[0]['state'] == 'Waiting')
                    self.assertIsNone(ws.active)
                    left[0] = 85
                    # Wake the normal monitor on its next poll. Never call Run or schedule manually.
                    with ws.lock:
                        ws.next_poll = time.time()
                        ws.wake.set()
                    wait_for(lambda: ws.jobs[0]['state'] == 'Done', timeout=45)
                    ws.change(dict(op='refresh'))
                    self.assertEqual(ws.jobs[0]['thread'], thread)
                    self.assertEqual(ws.jobs[0]['runs'], 2)
                    self.assertEqual(server.models, ['gpt-5.4'])
                    self.assertFalse(ws.view()['projectKey'])
                    self.assertTrue(any(e['kind'] == 'Resuming' for e in ws.events))
                finally:
                    ws.shutdown()
                    server.shutdown()

    def test_inflight_reserve_and_api_resume(self):
        self._interrupt_at_reserve(continuous=False)

    def test_inflight_checklist_resumes_the_same_item_at_reserve(self):
        self._interrupt_at_reserve(continuous=True)

    def _interrupt_at_reserve(self, continuous):
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(('127.0.0.1',0),ResponsesFixture) as server:
            base = Path(tmp)
            folder = base/'project'
            profile = base/'profile'
            folder.mkdir()
            profile.mkdir()
            endpoint = f'http://127.0.0.1:{server.server_port}/v1'
            (profile/'config.toml').write_text(f'model="gpt-5.4"\nopenai_base_url="{endpoint}"\n')
            original_login = '{"OPENAI_API_KEY":"sk-offline-only"}'
            (profile/'auth.json').write_text(original_login)
            server.models = []
            threading.Thread(target=server.serve_forever, daemon=True).start()

            # Emulate included auth only for the first turn. Both turns and the
            # interruption go through the installed Codex app server.
            account_type = w.Codex.account_type
            def fixture_type(client):
                return account_type(client) if client.paid_model else 'chatgpt'

            with (patch.dict(codex_bridge.PROFILES, {'ChatGPT':profile}, clear=True),
                  patch.object(codex_bridge,'API_ENDPOINT',endpoint),
                  patch.object(w,'FILE',base/'queue.json'),
                  patch.dict(os.environ,{'OPENAI_ADMIN_KEY':'','CUSTOM_CODEX_API_KEY':''}),
                  patch.object(w.Codex,'account_type',fixture_type)):
                with patch.object(w,'daemon'):
                    ws = w.Workspace()
                    ws.monitor_thread = None
                try:
                    ws.settings.update(notify=False,reserve=20)
                    ws.configure_api('gpt-5.4-mini',0,project_key='sk-local-test')
                    options = {}
                    if continuous:
                        server.checklists = []
                        key = 'ChatGPT/folder/' + str(folder)
                        steps = [dict(step='Keep finished work', status='completed'),
                                 dict(step='Resume only this item', status='pending')]
                        ws.set_project('ChatGPT', str(folder), 'High', 'reserve')
                        ws.change(dict(op='checklist', key=key, profile='ChatGPT', items=steps))
                        options = dict(continuous=key, approved=steps, payment='project')
                    ws.change(dict(op='add',folder=str(folder),priority='High',fallback='reserve',
                                   title='Sample',prompt='Offline check',pc=False,auto=True, **options))
                    ws.checked = time.time()
                    ws.limits = {'allowed':True,'exhausted':False,'windows':[{'left':21}]}
                    with ws.lock:
                        ws.schedule('ChatGPT')
                        active = ws.active
                        self.assertEqual(active.source,'codex')
                    for _ in range(500):
                        if active.turn or active.finished.wait(.02):
                            break
                    self.assertTrue(active.turn)
                    thread = ws.jobs[0]['thread']
                    with ws.lock:
                        ws.limits['windows'][0]['left'] = 20
                        ws.schedule('ChatGPT')
                    ws.worker.join(20)
                    self.assertEqual(ws.jobs[0]['state'],'Waiting', ws.events[-1]['text'])
                    if continuous:
                        self.assertEqual(ws.jobs[0]['approved'], steps)
                        self.assertFalse(server.checklists)
                    with ws.lock:
                        ws.checked = time.time()
                        ws.schedule('ChatGPT')
                        self.assertEqual(ws.active.source,'api')
                    ws.worker.join(40)
                    job = ws.jobs[0]
                    self.assertEqual(job['state'],'Done')
                    self.assertEqual(job['thread'],thread)
                    self.assertEqual(server.models,['gpt-5.4-mini'])
                    if continuous:
                        self.assertEqual(len(server.checklists), 1)
                        self.assertTrue(server.checklists[0].startswith(w.RETRY))
                        self.assertIn('Resume only this item', server.checklists[0])
                        self.assertNotIn('Keep finished work', server.checklists[0])
                        self.assertTrue(all(i['status'] == 'completed' for i in ws.settings['checklists'][key]))
                        ws.schedule('ChatGPT')
                        self.assertIsNone(ws.active)
                    self.assertEqual((profile/'auth.json').read_text(),original_login)
                    self.assertNotIn('sk-local-test',w.FILE.read_text())
                    self.assertTrue(any(e['text']=='OFFLINE_OK' for e in ws.events))
                    normal = w.Codex('ChatGPT')
                    try:
                        normal.initialize()
                        self.assertEqual(normal.start(job,False),thread)
                        self.assertEqual(normal.run_model,'gpt-5.4')
                    finally:
                        normal.close()
                finally:
                    ws.shutdown()
                    server.shutdown()


if __name__ == '__main__':
    unittest.main()
