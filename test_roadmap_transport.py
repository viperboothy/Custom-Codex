"""Four local test turns using disposable CLI threads and synthetic responses on loopback."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import threading
import unittest
from unittest.mock import patch

import roadmap
import test_roadmap
import test_transport
import workspace


class AgentReplies(test_transport.ResponsesFixture):
    def do_POST(self):
        if self.path != "/v1/responses" or self.headers.get("Authorization") != "Bearer sk-local-test":
            self.send_error(403)
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        payload = json.dumps(request["input"])
        marker = re.search(r"STEP_DONE_[0-9a-f]{32}", payload)
        phrases = ("Plan only. Divide these duties", "Perform only this assignment (Designer)",
                   "Perform only this assignment (Tester)", "Combine the separate worker reports")
        role = next((n for n, phrase in enumerate(phrases) if phrase in payload), None)
        if not marker or role is None or role in self.server.requests:
            self.send_error(400)
            return
        self.server.requests[role] = request
        if role in (1, 2):
            # Neither worker can get a reply until its peer has also submitted a turn.
            try:
                self.server.workers.wait(20)
            except threading.BrokenBarrierError:
                self.send_error(504)
                return
        text = self.server.replies[role] + "\n" + marker[0]
        item = dict(type="message", id="msg_1", role="assistant", status="completed",
                    content=[dict(type="output_text", text=text)])
        result = dict(id="resp_example", object="response", status="completed", model=request["model"],
                      output=[item], usage=dict(input_tokens=12, output_tokens=1, total_tokens=13))
        events = [
            dict(type="response.created", response=dict(result, status="in_progress", output=[])),
            dict(type="response.output_item.added", output_index=0, item=dict(item, status="in_progress", content=[])),
            dict(type="response.output_text.delta", output_index=0, item_id="msg_1", content_index=0, delta=text),
            dict(type="response.output_item.done", output_index=0, item=item),
            dict(type="response.completed", response=result),
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for n, event in enumerate(events):
            event["sequence_number"] = n
            self.wfile.write(("event: " + event["type"] + "\ndata: " + json.dumps(event) + "\n\n").encode())
        self.wfile.flush()


@unittest.skipUnless(os.getenv("CC_TEST_CLIENT") == "1", "Requires bundled local Codex CLI")
class LocalTeam(unittest.TestCase):
    def test_disposable_lead_and_workers_respect_scope_review_budget_and_synthesis(self):
        case = test_roadmap.ProjectBoard()
        self.addCleanup(case.doCleanups)
        case.setUp()
        ws, folder = case.ws, case.folders[0]
        workers = [str(Path(folder)/name) for name in ("ui", "tests")]
        for path in workers:
            Path(path).mkdir()
        ws.settings.update(maxRunning=2)
        threads = [dict(id=f"sample{i}", project=None, title="Test chat", updated=1,
                        cwd=path, active=False, archived=False) for i, path in enumerate(workers)]
        ws.catalog = {"Local":dict(threads=threads, projects=[])}
        ws.change(dict(op="project", folder=folder, priority="Normal", fallback="never", track=True))
        case.key = "Local/folder/" + folder
        ident = case.goal(thread="")
        case.enqueue(ident, team=True, roles=[dict(role=name, folder=path) for name, path in
                                             zip(("Designer", "Tester"), workers)],
                     budget=2000, parallel=2)
        with ThreadingHTTPServer(("127.0.0.1", 0), AgentReplies) as server:
            endpoint = f"http://127.0.0.1:{server.server_port}/v1"
            (case.home/"config.toml").write_text(f'model="gpt-5.4"\nopenai_base_url="{endpoint}"\n')
            (case.home/"auth.json").write_text('{"OPENAI_API_KEY":"sk-local-test"}')
            server.requests = {}
            server.workers = threading.Barrier(2)
            server.replies = ("1. Inspect UI\n2. Check layout", "First result", "Second result", "Joint result")
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                with patch.object(workspace.Codex, "account_type", return_value="chatgpt"):
                    for group in ((0,), (1, 2), (3,)):
                        ws.schedule("Local")
                        self.assertEqual(len(ws.runs), len(group))
                        pending = [(run, threading.Thread(target=run.execute, daemon=True)) for run in ws.runs]
                        for run, worker in pending:
                            worker.start()
                        for run, worker in pending:
                            worker.join(35)
                            if worker.is_alive():
                                run.cancel()
                                if run.client:
                                    run.client.close()
                                worker.join(5)
                                self.fail("Local test turn did not complete")
                        for i in group:
                            job = ws.jobs[i]
                            self.assertEqual(job.get("source"), "codex")
                            self.assertEqual(job.get("boardReply"), server.replies[i], job.get("outcome"))
                            if i:
                                self.assertEqual(job["state"], "Done")
                        if group == (0,):
                            ws.schedule("Local")
                            self.assertFalse(ws.runs)
                            roadmap.confirm_step(ws, case.key, case.rows[ident], ws.jobs[0]["id"], 1,
                                                 "Reviewed", ["Review UI", "Exercise narrow windows"])
            finally:
                server.shutdown()
        self.assertEqual(len(server.requests), 4)
        self.assertTrue(roadmap.returned(case.rows[ident], ws.jobs))
        self.assertEqual(len({j["thread"] for j in ws.jobs}), 4)
        self.assertEqual(sum(j["codexTokens"] for j in ws.jobs), 52)
        self.assertIn("Exercise narrow windows", json.dumps(server.requests[2]["input"]))
        for reply in ("First result", "Second result"):
            self.assertIn(reply, json.dumps(server.requests[3]["input"]))
        for request in server.requests.values():
            self.assertFalse(any(tool.get("type") == "web_search" for tool in request["tools"]))
            self.assertFalse(any(tool.get("name") == "spawn_agent" for tool in request["tools"]))
