"""Small stdio client for the installed Codex app server."""
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import threading

from locations import (BUNDLE, HOME, PROFILES, ROOT, VERSION, WINDOWS, child_options,
                       codex_executable, python_command)
from models import speed_id, valid_id, validate_choice, visible_models
from chat_context import GUIDANCE, READ_ONLY, REFERENCE_RULE
API_ENDPOINT = 'https://api.openai.com/v1'


class RpcError(RuntimeError):
    pass


class ChatInUse(RpcError):
    """The other client still has this chat open for writing. No new turn was sent."""


def turn_still_open(turn):
    """Another server can describe its unfinished turn as interrupted with no end time."""
    return (turn.get('status') == 'inProgress' or
            (turn.get('status') == 'interrupted' and turn.get('startedAt') is not None
             and turn.get('completedAt') is None))


def daemon(fn, *args):
    thread = threading.Thread(target=fn, args=args, daemon=True)
    thread.start()
    return thread


class Codex:
    def __init__(self, profile, desktop=None, *, paid_model=None):
        cmd = [str(codex_executable())]
        self.paid_model = paid_model
        self.run_model = None
        self.run_speed = ""
        if paid_model:
            # Keep the normal profile's thread storage, but never write its login.
            overrides = {'cli_auth_credentials_store': 'ephemeral', 'forced_login_method': 'api',
                         'model_provider': 'openai', 'openai_base_url': API_ENDPOINT,
                         'model': paid_model, 'model_reasoning_effort': 'medium',
                         'service_tier': 'default'}
            for key, value in overrides.items():
                cmd.extend(['-c', f'{key}={json.dumps(value)}'])
        if desktop:
            address, tools = desktop if isinstance(desktop, tuple) else (desktop, 'desktop')
            python, *flags = python_command()
            config = {'command': python,
                      'args': flags + [str(ROOT / 'desktop.py'), 'mcp', str(address), tools],
                      'tool_timeout_sec': 240, 'enabled': True, 'required': True}
            for key, value in config.items():
                cmd.extend(['-c', f'mcp_servers.custom_pc.{key}={json.dumps(value)}'])
        cmd += ['app-server', '--stdio']
        PROFILES[profile].mkdir(mode=0o700, parents=True, exist_ok=True)
        env = dict(os.environ, CODEX_HOME=str(PROFILES[profile]))
        if BUNDLE:
            env['PATH'] = str(BUNDLE / 'codex' / 'codex-path') + os.pathsep + env.get('PATH', '')
        # Keep Qt and our private Python runtime out of user project commands.
        for key in ('QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH', 'PYTHONHOME', 'PYTHONPATH'):
            env.pop(key, None)
        if BUNDLE and 'LD_LIBRARY_PATH' in env:
            env['LD_LIBRARY_PATH'] = os.pathsep.join(x for x in env['LD_LIBRARY_PATH'].split(os.pathsep)
                                                    if x and not x.startswith(str(BUNDLE)))
        for name in ('CODEX_THREAD_ID', 'OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_ADMIN_KEY',
                     'CUSTOM_CODEX_API_KEY', 'OPENAI_BASE_URL'):
            env.pop(name, None)
        self.proc = subprocess.Popen(cmd, cwd=HOME, env=env, text=True, encoding='utf8',
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, **child_options())
        self.incoming = queue.Queue()
        self.events = queue.Queue()
        self.sequence = 0
        self.lock = threading.Lock()
        self.closing = threading.Lock()
        self.reader = daemon(self._read)

    def _read(self):
        try:
            for line in self.proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if 'method' in msg:
                    if 'id' in msg or msg['method'] in (
                        'turn/started', 'turn/completed', 'item/completed', 'item/started', 'error',
                        'item/agentMessage/delta', 'account/rateLimits/updated', 'turn/plan/updated',
                        'thread/compacted', 'serverRequest/resolved',
                        'account/login/completed', 'account/updated', 'thread/tokenUsage/updated'):
                        self.events.put(msg)
                elif str(msg.get('id', '')).startswith('steer-'):
                    # Keep ordering relative to turn/completed and isolate late
                    # replies from the synchronous limit and interrupt RPCs.
                    self.events.put({'method': 'local/steerReply', 'params': msg})
                else:
                    self.incoming.put(msg)
        finally:
            self.proc.stdout.close()
            self.incoming.put(None)
            self.events.put(None)

    def send(self, obj):
        with self.lock:
            self.proc.stdin.write(json.dumps(obj) + '\n')
            self.proc.stdin.flush()

    def initialize(self, *, inventory=False):
        params = {'clientInfo': {'name': 'custom_codex', 'title': 'Custom Codex', 'version': VERSION}}
        if inventory:
            params['capabilities'] = {'experimentalApi': True}
        self.call('initialize', params)
        self.send({'method': 'initialized'})

    def account(self):
        return self.call('account/read', {'refreshToken': False})

    def account_type(self):
        result = self.account()
        return (result.get('account') or {}).get('type')

    def authenticate_paid(self, project_key):
        """Hand the key only to an isolated, in-memory Codex login over stdin."""
        if not self.paid_model or not project_key:
            raise RpcError('A paid run requires a project key and an API model.')
        config = self.call('config/read', {})['config']
        if (config.get('cli_auth_credentials_store') != 'ephemeral'
                or config.get('forced_login_method') != 'api'
                or config.get('model_provider') != 'openai'
                or config.get('openai_base_url') != API_ENDPOINT):
            raise RpcError('Codex could not isolate API authentication. Paid work is paused.')
        try:
            result = self.call('account/login/start', {'type': 'apiKey', 'apiKey': project_key})
            if result.get('type') != 'apiKey' or self.account_type() != 'apiKey':
                raise RpcError('Unexpected account type.')
        except Exception:
            raise RpcError('API login failed. Check the project key in API settings.') from None

    def call(self, method, params, timeout=45):
        self.sequence += 1
        self.send({'method': method, 'id': self.sequence, 'params': params})
        try:
            msg = self.incoming.get(timeout=timeout)
        except queue.Empty:
            raise RpcError(f'Codex timed out during {method}.') from None
        if msg is None or msg.get('id') != self.sequence:
            raise RpcError('Codex disconnected during ' + method)
        if 'error' in msg:
            raise RpcError(msg['error'].get('message', 'Codex request failed')[:1200])
        return msg['result']

    def limits(self):
        data = self.call('account/rateLimits/read', {'excludeResetCreditDetails': True})
        buckets = data.get('rateLimitsByLimitId') or {}
        limit = buckets.get('codex') or data.get('rateLimits') or {}
        windows = []
        for name in ('primary', 'secondary'):
            w = limit.get(name)
            if w and w.get('usedPercent') is not None:
                windows.append({'minutes': w.get('windowDurationMins'), 'reset': w.get('resetsAt'),
                                'left': max(0, min(100, 100 - w['usedPercent']))})
        if not windows:
            raise RpcError('No usage window returned. Check the selected Codex profile and sign-in.')
        ordinary = data.get('ordinaryUsageAllowed')
        reason = limit.get('rateLimitReachedType')
        spend_block = limit.get('spendControlReached')
        empty = any(w['left'] == 0 for w in windows)
        allowed = ordinary is True and not reason and not spend_block and not empty
        # Never interpret a sign-in failure, missing data or workspace spending
        # restriction as consent to pay. Percentages alone can be rounded.
        exhausted = (ordinary is False and empty and not spend_block
                     and reason in (None, 'rate_limit_reached'))
        return {'windows': windows, 'allowed': allowed, 'exhausted': exhausted,
                'plan': limit.get('planType')}

    def pages(self, method, **params):
        seen = set()
        while True:
            result = self.call(method, dict(params, limit=100))
            yield from result['data']
            cursor = result.get('nextCursor')
            if not cursor:
                return
            if cursor in seen:
                raise RpcError('Codex returned a repeated page. Refresh to try again.')
            seen.add(cursor)
            params['cursor'] = cursor

    def projects(self):
        return list(self.pages('project/list', sortKey='recencyAt', sortDirection='desc'))

    def models(self):
        return visible_models(self.pages('model/list', modelProvider='openai', includeHidden=False))

    def model_defaults(self):
        # Return only safe picker hints. Config may contain unrelated private settings.
        config = self.call('config/read', {})['config']
        model = config.get('model')
        return dict(model=model if valid_id(model) else "", speed=speed_id(config.get('service_tier')))

    def threads(self, archived=False):
        records = self.pages('thread/list', sortKey='updated_at', modelProviders=[],
                             currentAccountOnly=True, archived=archived,
                             sourceKinds=['cli', 'vscode', 'exec', 'appServer', 'unknown'])
        return [{'id': t['id'], 'title': (t.get('name') or t.get('preview') or t['id'])[:170],
                 'cwd': t.get('cwd'), 'updated': t.get('updatedAt') or 0,
                 'model': t.get('model') or '', 'effort': t.get('reasoningEffort') or '',
                 'project': t.get('projectId'), 'archived': archived,
                 'active': (t.get('status') or {}).get('type') == 'active'}
                for t in records]

    def start(self, task, pc):
        opts = {'cwd': task['folder'], 'sandbox': 'workspace-write', 'approvalPolicy': 'on-request',
                'approvalsReviewer': 'user'}
        mode = task.get("chatMode")
        if mode in READ_ONLY:
            opts.update(sandbox="read-only", approvalPolicy="never")
        if mode == "research":
            opts.update(config={"web_search": "live"}, useSearchMcp=False)
        # Opt in for this thread only. In the bundled 0.180.0 CLI this
        # experimental tool is otherwise disabled in the default mode.
        opts.setdefault("config", {})["features"] = {"default_mode_request_user_input": True}
        if mode in GUIDANCE:
            opts["developerInstructions"] = GUIDANCE[mode] + " " + REFERENCE_RULE
        if mode == "plan" or task.get("boardTask"):
            # Keep planning local and prevent workers starting an untracked team.
            opts["config"]["features"].update(multi_agent=False, multi_agent_v2=False)
            opts["config"]["web_search"] = "disabled"
            opts["modelProvider"] = "openai"
        if task.get("boardTask"):
            opts["config"]["sandbox_workspace_write"] = {"network_access": False}
            opts["developerInstructions"] = (opts.get("developerInstructions", "") +
                " Only perform your assigned local role. Do not start other agents, "
                "use web search or contact external tools or services.")
        if task.get('projectId') and not task.get('thread'):
            opts['projectId'] = task['projectId']
        paid = getattr(self, 'paid_model', None)
        selected = task.get('selectedModel') if not paid else None
        speed = task.get('speed', '') if not paid else ''
        if paid:
            opts.update(model=self.paid_model, modelProvider='openai', serviceTier='default')
        elif selected or speed:
            validate_choice(self.models(), selected, task.get('effort'), speed)
            opts.update(model=selected, modelProvider='openai')
            if speed:
                opts['serviceTier'] = speed
            if not task['thread']:
                opts['allowProviderModelFallback'] = False
        elif task.get('direct') or task.get('sharedChat'):
            opts['modelProvider'] = 'openai'
        elif task.get('lastSource') == 'api':
            model = task.get('codexModel') or self.call('config/read', {})['config'].get('model')
            if model:
                opts['model'] = model
        if pc:
            opts['developerInstructions'] = opts.get('developerInstructions', '') + ' ' + (
                'Use only custom_pc tools for desktop interaction. Ask the user if the target '
                'is ambiguous. Never use shell tools to operate the desktop or take screenshots.')
        if task.get('webCheck'):
            from run_checks import guidance
            opts['developerInstructions'] = opts.get('developerInstructions', '') + ' ' + guidance(task)
        if task['thread']:
            info = self.call('thread/read', {'threadId': task['thread']})['thread']
            def check_latest():
                last = self.call('thread/turns/list', {'threadId': task['thread'], 'limit': 1,
                                 'sortDirection': 'desc', 'itemsView': 'notLoaded'})['data']
                if last and turn_still_open(last[0]):
                    raise RpcError('The original chat may still be working. Wait for it to finish, then refresh.')
                if task.get("sharedChat") and not task.get("lastTurn") and last:
                    raise RpcError("The new shared chat already has a turn. Review it before continuing.")
                if task.get('lastTurn') and (not last or last[0]['id'] != task['lastTurn']):
                    raise RpcError('A different turn is now the latest. Review the thread before continuing.')
            check_latest()
            if info['status']['type'] == 'active':
                raise RpcError('The original chat may still be working. Wait for it to finish, then refresh.')
            if task.get('updated') and info['updatedAt'] > task['updated']:
                raise RpcError('This session changed after selection. Review it before continuing.')
            if Path(info['cwd']).resolve() != Path(task['folder']):
                raise RpcError('The thread folder changed. Select this thread again.')
            opts.update(threadId=task['thread'], excludeTurns=True)
            try:
                response = self.call('thread/resume', opts, 90)
            except RpcError as exc:
                if 'already has an active writer' not in str(exc).casefold():
                    raise
                raise ChatInUse('The original Codex client still has this chat open. Once its work has '
                                'finished, close that chat there, wait a moment, refresh and select Run once. '
                                'No continuation was sent.') from None
        else:
            response = self.call('thread/start', opts, 90)
        if (task.get('direct') or task.get('boardTask') or task.get('sharedChat')) and response.get('modelProvider') != 'openai':
            raise RpcError('This chat needs the OpenAI provider. No message was sent.')
        if task.get("sharedChat") and task.get("thread"):
            if response["thread"]["id"] != task["thread"]:
                raise RpcError("The shared chat changed. No message was sent.")
            # Another writer could have finished a turn between the first read and resume.
            check_latest()
        if mode in READ_ONLY and (response.get("sandbox") or {}).get("type") != "readOnly":
            raise RpcError("Codex did not confirm read-only access. No message was sent.")
        if mode == "plan" and (response["sandbox"].get("networkAccess") is not False
                               or response.get("approvalPolicy") != "never"):
            raise RpcError("Codex did not confirm local planning permissions. No message was sent.")
        if task.get("boardTask"):
            sandbox = response.get("sandbox") or {}
            expected = "readOnly" if mode in READ_ONLY else "workspaceWrite"
            if (sandbox.get("type") != expected or sandbox.get("networkAccess") is not False
                    or response.get("approvalPolicy") != opts["approvalPolicy"]):
                raise RpcError("Codex did not confirm local project permissions. No message was sent.")
        self.run_model = response.get('model')
        if selected and (self.run_model != selected or response.get('modelProvider') != 'openai'):
            raise RpcError('Codex did not confirm the chosen model. Choose another model. No prompt was sent.')
        self.run_speed = "" if paid else speed_id(response.get('serviceTier'))
        if speed and self.run_speed != speed:
            raise RpcError('Codex did not confirm the chosen speed. Refresh or choose another speed. No prompt was sent.')
        if getattr(self, 'paid_model', None) and (response.get('modelProvider') != 'openai'
                                              or self.run_model != self.paid_model):
            raise RpcError('The paid model or provider changed. Check API settings.')
        return response['thread']['id']

    def compact(self, thread):
        """The server acknowledges this RPC before assigning a turn ID."""
        import time
        self.call("thread/compact/start", {"threadId": thread})
        until = time.monotonic() + 20
        while True:
            try:
                event = self.events.get(timeout=max(0, until - time.monotonic()))
            except queue.Empty:
                break
            if event is None:
                break
            p = event.get("params", {})
            if event.get("method") == "turn/started" and p.get("threadId") == thread:
                return p["turn"]["id"]
            if "id" in event:
                self.send({"id":event["id"], "error":{"code":-32601, "message":"Unsupported during compaction"}})
            if time.monotonic() >= until:
                break
        raise RpcError("Compaction status unknown. Reload the conversation before retrying.")

    def interrupt(self, thread, turn):
        if turn:
            try:
                self.send({'id': 'stop', 'method': 'turn/interrupt',
                           'params': {'threadId': thread, 'turnId': turn}})
                self.incoming.get(timeout=1.5)
            except (OSError, queue.Empty, ValueError):
                pass
        self.close()

    def pause_at_reserve(self, thread, turn, finished):
        """Request a pause, leaving the stream open for the terminal turn status."""
        try:
            # turn/start can return its ID before the server accepts an interrupt.
            # Only retry that specific race, always targeting the original turn.
            for attempt, delay in enumerate((.05, .1, .2, .4, .8, 1.6, 0)):
                if finished.is_set():
                    return
                request_id = f'reserve-{attempt}'
                self.send({'method': 'turn/interrupt', 'id': request_id,
                           'params': {'threadId': thread, 'turnId': turn}})
                ack = self.incoming.get(timeout=3)
                if not ack or ack.get('id') != request_id:
                    break
                reason = ack.get('error', {}).get('message', '').lower()
                if 'no active turn to interrupt' not in reason or finished.wait(delay):
                    break
            if not finished.wait(12):
                self.close()
        except (OSError, ValueError, queue.Empty):
            if not finished.is_set():
                self.close()

    def close(self):
        with self.closing:
            if self.proc.poll() is None:
                try:
                    if WINDOWS:
                        self.proc.terminate()
                    else:
                        os.killpg(self.proc.pid, signal.SIGTERM)
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    if WINDOWS:
                        self.proc.kill()
                    else:
                        os.killpg(self.proc.pid, signal.SIGKILL)
                    self.proc.wait()
                except ProcessLookupError:
                    self.proc.wait()
            with self.lock:
                try:
                    self.proc.stdin.close()
                except BrokenPipeError:
                    pass
            self.reader.join(timeout=1)

