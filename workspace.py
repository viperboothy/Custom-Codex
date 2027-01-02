"""Durable, bounded task queue. Only this process owns the queue and its approvals."""
from copy import deepcopy
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from uuid import uuid4

from accounts import matches
from codex_bridge import ChatInUse, Codex, PROFILES, ROOT, daemon
from desktop import SPECS
from credit_link import CreditLink
from conversation import Conversation
from attachments import validate as check_attachments
from chat_context import READ_ONLY, direct_mode, library, memory_context, visible_prompt
from chat_sync import ChatSync
from locations import LINUX, STATE, WINDOWS, child_options, python_command
from models import SPEED_NAMES, speed_id, valid_id, validate_choice, turn_params
import inventory
import approval_policy as approvals
import task_control
import task_archive
import task_stats
import roadmap
import task_limits
import queue_policy
import batch_defaults
import shared_chat
import release_plan
import recovery
from routing import priority_of
import project_spend
import run_checks
import secure_store
from api_usage import ApiUsage, available_models, inspect_model, credit_basis, credit_snapshot, credit_estimate
from routing import (DEFAULT_API_MODEL, DIRECT_PAID, FALLBACKS, PAID_RULES, PENDING, PRIORITIES, Route,
                     allowance, api_only, choose, ordered, permits_fallback, project_rule,
                     sort_group, task_payment)

FILE = STATE / 'workspace.json'
RETRY = 'Continue the unfinished request after the interruption. Check existing work first and avoid repeating completed actions. Original request:\n'


def project_folder(value):
    folder = Path(value).expanduser()
    if not folder.is_absolute() or not folder.is_dir() or folder.resolve().parent == folder.resolve():
        raise ValueError('Choose an existing project folder with an absolute path.')
    return str(folder.resolve())


def helper(action, args, owner=None):
    python = python_command()
    if LINUX and Path('/usr/bin/python3').is_file():
        # AT-SPI, GI and D-Bus bindings match the distribution's system Python.
        python[0] = '/usr/bin/python3'
    p = subprocess.Popen(python + [str(ROOT / 'desktop.py'), 'action'],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, encoding='utf8', **child_options())
    if owner:
        with owner.lock:
            if owner.cancelled:
                p.kill()
                raise ValueError('Stopped')
            owner.helper = p
    try:
        stdout, _ = p.communicate(json.dumps([action, args]), timeout=100 if action == 'screenshot' else 25)
        if not stdout:
            raise ValueError('Desktop helper unavailable in this session.')
        data = json.loads(stdout)
        if 'error' in data:
            raise ValueError(data['error'])
        return data['result']
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
        if owner:
            owner.helper = None


def notify(title, body):
    try:
        import dbus
        from html import escape
        bus = dbus.SessionBus(private=True)
        service = 'org.freedesktop.Notifications'
        obj = bus.get_object(service, '/org/freedesktop/Notifications', introspect=False)
        return int(obj.Notify('Custom Codex', dbus.UInt32(0), 'custom-codex',
                              title, escape(body), dbus.Array([], signature='s'),
                              dbus.Dictionary({'desktop-entry':'custom-codex'}, signature='sv'),
                              dbus.Int32(4500), dbus_interface=service, timeout=5))
    except (ImportError, RuntimeError, OSError):
        pass
    except Exception as exc:
        if not isinstance(exc, dbus.DBusException):
            raise
    if shutil.which('notify-send'):
        try:
            subprocess.run(['notify-send', '-a', 'Custom Codex', '--', title, body],
                           timeout=6, capture_output=True)
        except (OSError, subprocess.TimeoutExpired):
            pass


class Workspace:
    def __init__(self, owner=None, profile=None, notifier=None):
        self.owner = owner
        self.file = STATE / 'accounts' / (owner.key + '.json') if owner else FILE
        self.notifier = notifier or notify
        self.account_changed = False
        self._project_key = os.environ.pop('CUSTOM_CODEX_API_KEY', '').strip()
        if self._project_key.startswith('sk-admin-'):
            self._project_key = ''
        self.model_check = 'untested' if self._project_key else 'off'
        self.key_revision = 0
        self.key_io = threading.Lock()
        self.vault_status = ''
        self.vault_ticket = None
        self.saved_keys = set()
        self.credit_session = uuid4().hex
        self.api = ApiUsage()
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.settings = {'profile': profile or next(iter(PROFILES)), 'enabled': True, 'notify': True,
                         'apps': [], 'mode': 'ask', 'folders': [], 'budget': 0,
                         'reserve': 0, 'projects': {}, 'apiModel': DEFAULT_API_MODEL,
                         'checklists': {}, 'hiddenProjects': [], 'threadProjects': {}, 'archived': False}
        self.jobs, self.events = [], []
        self.maintenance = False
        self.recovery_notice = ""
        if self.file.exists():
            raw = self.file.read_bytes()
            data = recovery.read_queue(raw)
            if self.owner and data["settings"].get("appVersion") != recovery.locations.VERSION:
                recovery.save_point(self.file, "Before first launch of " + recovery.locations.VERSION, raw)
            self.recovery_notice = recovery.verify_start(self.file, data)
            self.settings.update(data['settings'])
            self.jobs, self.events = data['jobs'], data['events']
        self.settings.update(queue_policy.options(self.settings))
        queue_policy.recover(self.settings)
        self.shared_meter = task_limits.WindowMeter(None)
        inventory.migrate_queue_chats(self.settings, self.jobs)
        self.previous_version = self.settings.get("appVersion")
        self.settings['appVersion'] = recovery.locations.VERSION
        # Preserve manually configured folders from older workspaces.
        self.settings.setdefault('addedProjects', {k: list(v) for k, v in self.settings['projects'].items()})
        self.settings.setdefault('threadProjects', {})
        if profile:
            self.settings['profile'] = profile
        if self.settings['profile'] not in PROFILES:
            self.settings.update(profile=next(iter(PROFILES)), enabled=False)
        self.access = {'screen': False, 'input': False}
        self.limits, self.error, self.checked = None, '', 0
        self.threads, self.thread_error = [], ''
        self.runs = ()
        self.side_request = None
        self.held_followups = {}
        self.media = None
        self.approvals = {}
        self.previews = set()
        self.catalog = {self.settings['profile']: {'projects': [], 'threads': [], 'loading': True}}
        self.catalog_revision = 0
        self.synced_at = {}
        self.publish_lock = threading.Lock()
        self.publish_revision = 0
        self.brief_errors = {}
        self.briefs_paused = False
        self.catalog_epoch = 0
        self.deleting = None
        self.catalog_errors = {}
        self.scanning = True
        self.scan = threading.Event()
        self.manual_sync = None
        self.scan_client = None
        self.scan.set()
        self.refresh = True
        self.reload_threads = True
        self.closing = False
        self.monitor_client = None
        self.next_poll = 0
        for job in self.jobs:
            if job['state'] == 'Running':
                job['state'] = 'Review'
                job.pop("pauseAfter", None)
                job["recovered"] = True
                task_stats.interrupt(job)
                if job.get("source") == "codex" and job.get("sent"):
                    if job.get("limitTokens"):
                        job["missingTokens"] = True
                    if job.get("limitPercent"):
                        job["missingAllowance"] = True
                if reason := task_limits.reached(job):
                    task_limits.pause(job, reason)
                job.pop("waitingSince", None)
                if job.pop('fixPending', False):
                    job['webFailed'] = True
                self.record(job, 'Recovery', 'The bridge closed during a turn. Check the project before continuing.')
        if self.recovery_notice:
            self.record(None, "Update recovery", self.recovery_notice)
        self.save()
        self.wake.set()
        self.worker = None
        self.chat = Conversation(self)
        self.sync = ChatSync(self)
        self.credit_link = CreditLink(self)
        self.credit_link.restore()
        self.restore_keys()
        self.scan_thread = daemon(self.discover)
        self.monitor_thread = daemon(self.monitor)

    @property
    def active(self):
        """Oldest runner, or None when the whole workspace is idle."""
        return next(iter(self.runs), None)

    @active.setter
    def active(self, run):
        # Foreground Chat owns the workspace exclusively.
        self.runs = (run,) if run else ()

    @property
    def live(self):
        return getattr(self.active, "live", "")

    @live.setter
    def live(self, value):
        if self.active:
            self.active.live = value

    def run_for(self, job):
        return next((r for r in self.runs if r.job is job), None)

    def start_run(self, run):
        if run.job.get("direct"):
            run.job["startedAt"] = self.chat.started_at = time.time()
            self.chat.ended_at = None
        self.runs += (run,)
        try:
            run.worker = self.worker = daemon(run.execute)
        except RuntimeError:
            self.end_run(run)
            if run.job.get("direct"):
                self.chat.pending = ""
                raise ValueError("Could not start a Chat worker. Try again when resources are available.") from None
            note = "Could not start a worker. Check available resources, then run the task again."
            run.job.update(state="Review", runs=run.job["runs"] - 1)
            task_stats.stop(run.job, "Review", note)
            self.record(run.job, "Review", note)

    def end_run(self, run):
        if run.job.get("direct") and self.chat.ident == run.job["id"]:
            self.chat.finish_timer(run)
            self.chat.busy = False
        self.runs = tuple(r for r in self.runs if r is not run)
        for key, item in list(self.approvals.items()):
            if item.get("owner") is run:
                item.update(cancelled=True, allow=False)
                item["ready"].set()
                self.approvals.pop(key)

    def save(self):
        recovery.save_queue(self.file, dict(settings=self.settings, jobs=self.jobs, events=self.events))

    def _add_event(self, job, kind, text, alert=False, request=""):
        """Append activity under the lock. The caller commits the complete operation."""
        now = time.time()
        if job:
            job['modified'] = now
        self.events.append({'job': job['id'] if job else '', 'title': job['title'] if job else '',
                            'time': now, 'kind': kind, 'text': text[:32000],
                            'run': job['runs'] if job else 0})
        self.events = self.events[-750:]
        if alert:
            history = self.settings.setdefault('notifications', [])
            history.append(dict(time=now, profile=job['profile'] if job else self.settings['profile'],
                                job=job['id'] if job else '', title=job['title'] if job else '',
                                kind=kind, text=text[:250]))
            if request:
                history[-1]["request"] = request
            del history[:-200]

    def record(self, job, kind, text, alert=False, *, request=""):
        if job and job.get('direct'):
            self.chat.event(job, kind, text)
            if alert and self.settings['notify']:
                daemon(self.notifier, kind, "Direct chat")
            return
        self._add_event(job, kind, text, alert, request)
        self.save()
        if alert and self.settings['notify']:
            daemon(self.notifier, kind, job['title'] if job else text[:160])

    def snapshot(self):
        return json.dumps(self.view()).encode()

    def visible_threads(self):
        """Expose a newly accepted queue thread while the full catalog catches up."""
        active = {}
        known = {t["id"]: t for t in self.threads}
        for run in self.runs:
            if not getattr(run, "turn", None) or run.job.get("direct"):
                continue
            j = run.job
            profile, tid = j["profile"], j.get("thread")
            if tid and profile == self.settings["profile"]:
                item = known.get(tid)
                if not item:
                    project = self.settings["threadProjects"].get(profile, {}).get(tid, j.get("projectId"))
                    item = dict(id=tid, title=j["title"], cwd=j["folder"], profile=profile, project=project,
                                updated=int(j.get("modified") or time.time()), archived=False,
                                model=j.get("codexModel", ""), effort=j.get("effort", ""))
                active[tid] = dict(item, active=True, lastTurn=run.turn, turn="inProgress")
        if active:
            return [*active.values(), *(t for t in self.threads if t["id"] not in active)]
        return self.threads

    def view(self):
        """Copy mutable queue state, sharing only immutable strings and event records."""
        self.api.refresh(force=False)
        with self.lock:
            report = self.api.snapshot(self.settings['budget'])
            entry = self.settings.get('credits', {}).get(self.settings['profile'])
            report['credit'] = deepcopy(entry)
            report['link'] = self.credit_link.snapshot()
            same_session = entry and entry.get('session', self.credit_session) == self.credit_session
            # Never silently combine a browser organization with a reporting
            # key. Only the user can confirm that both refer to the same one.
            now = time.time()
            report['creditBase'] = bool(same_session and credit_basis(entry, report, now))
            can_estimate = report['creditBase'] and (entry.get('source') != 'billing' or
                                                    (report['link']['estimate'] and not report['link']['live']))
            report['estimate'] = credit_estimate(entry, report, now) if can_estimate else None
            jobs, upcoming = [], ""
            streams = {r.job["id"]: getattr(r, "live", "") for r in self.runs if not r.job.get("direct")}
            # Confirmation belongs to the current turn only. Do not persist it as a user preference.
            speeds = {r.job["id"]: speed_id(getattr(getattr(r, "client", None), "run_speed", ""))
                      for r in self.runs if not r.job.get("direct") and getattr(r, "turn", None)
                      and getattr(r, "source", None) == "codex"}
            by_id = {j["id"]: j for j in self.jobs}
            for job in ordered(self.jobs, self.settings):
                route = self.route(job, report, by_id)
                wait = queue_policy.waiting(self, job, route, report, now)
                if job["state"] in PENDING:
                    # With a single slot every writer will be gone by the next
                    # start. In parallel mode the order of finishes is unknown.
                    after_current = (len(streams) == self.settings["maxRunning"] == 1
                                     and not queue_policy.waiting(self, job, route, report, now, ignore_running=True))
                    if not upcoming and (not wait or after_current):
                        upcoming = job["id"]
                    if not wait and len(streams) >= self.settings["maxRunning"]:
                        wait = "Waiting for a free slot"
                    elif not wait and upcoming != job["id"]:
                        wait = "Waiting for earlier tasks"
                jobs.append(dict(deepcopy(job), chatHold=self.chat_hold(job), waitReason=wait,
                                 confirmedSpeed=speeds.get(job["id"], ""),
                                 needsMe=queue_policy.needs_me(job),
                                 rule=dict(project_rule(self.settings, job['profile'], job['folder']),
                                           priority=priority_of(job, self.settings)),
                                 route=route.source, reason=route.reason))
                row = jobs[-1]
                row["taskStatus"], row["taskDetail"] = task_stats.task_status(row, by_id)
            threads = self.visible_threads()
            catalog = self.catalog.copy()
            if threads is not self.threads:
                profile = self.settings["profile"]
                base = catalog.get(profile, {})
                writing = {r.job.get("thread") for r in self.runs if getattr(r, "turn", None)}
                catalog[profile] = dict(base, threads=[*(t for t in threads if t["id"] in writing),
                    *(t for t in base.get("threads", []) if t["id"] not in writing)])
            return dict(settings=deepcopy(self.settings), jobs=jobs, events=list(self.events),
                streams=streams, upNext=upcoming, quiet=queue_policy.quiet(self.settings, now),
                chat=self.chat.view(), api=report, projectKey=bool(self._project_key), modelCheck=self.model_check,
                vaultStatus=self.vault_status, savedKeys=sorted(self.saved_keys),
                access=self.access.copy(), limits=deepcopy(self.limits), error=self.error, checked=self.checked,
                threads=list(threads), threadError=self.thread_error, live='' if self.chat.busy else self.live,
                catalog=catalog, connectedProfiles=bool(self.owner),
                revision=self.catalog_revision, scanning=self.scanning,
                syncedAt=self.synced_at.copy(),
                catalogErrors=self.catalog_errors.copy(), accountChanged=self.account_changed,
                pendingQuestions=[(r.job["profile"], r.job["thread"]) for r in self.runs
                                  if getattr(r, "activity", None) and r.activity.pending],
                approvals=[p['public'] for p in self.approvals.values() if not p['ready'].is_set()])

    def chat_hold(self, job):
        if not job.get('manualTurn') or job['profile'] != self.settings['profile']:
            return ''
        t = next((t for t in self.threads if t['id'] == job['thread']), None)
        if not t or t.get('archived') or t.get('cwd') != job['folder']:
            return 'Original chat unavailable'
        if t.get('active'):
            return 'Waiting for the original chat to finish'
        if not t.get('lastTurn') or t.get('historyError'):
            return 'Checking the original chat'
        if t.get('lastTurn') != job['manualTurn']:
            return 'Chat changed. Review it and queue a new continuation.'
        return ''

    def route(self, job, report=None, by_id=None):
        if job.get("teamWorkers"):
            return Route("", batch_defaults.REVIEW)
        if job.get("reviewTeam"):
            return Route("", roadmap.TEAM_HOLD)
        if job.get("sharedChat") and job["state"] != "Done" and (why := shared_chat.hold(self, job, by_id)):
            return Route("", why)
        if job.get("boardTask") and (why := roadmap.hold(self, job)):
            return Route("", why)
        if job.get("ownerHold"):
            return Route("", "Manual review only · automatic starts locked")
        if job.get("limitComplete"):
            return Route("", "Accept the finished result in Task limits")
        run = self.run_for(job)
        active_paid = bool(run and getattr(run, "meter", None) and run.meter.day)
        if reason := task_limits.reached(job, in_flight=active_paid):
            return Route("", reason)
        hold = self.chat_hold(job)
        if job.get("dependsOn") and (why := task_control.dependency_reason(self.jobs, job)):
            return Route('', why)
        if hold:
            return Route('', hold)
        if job.get('waitForRelease'):
            return Route('', 'Close the finished chat in Codex, then refresh and select Run once')
        if report is None:
            report = self.api.snapshot(self.settings['budget'])
        personal = self.scratch() if job.get('direct') else None
        if personal and job['folder'] == personal and not self.private_chat_folder():
            return Route('', 'The personal chat folder moved. Choose a regular folder.')
        route = choose(job, self.settings, self.limits, bool(self._project_key), report,
                       any(self.access.values()), personal_folder=personal)
        if self.vault_status and (route.source == 'api' or
                                  route.reason in ('Needs API project key', 'Connect cost reporting')):
            return Route('', 'Opening saved keys' if self.vault_status == 'loading' else
                         'Unlock saved keys under API access')
        if route.source == 'api' and self.model_check == 'rejected':
            return Route('', 'Project key rejected. Check API access.')
        if route.source == 'api' and (job.get('testRepairPending') or job.get('includedRepair')):
            return Route('', 'Automatic repair waits for included Codex allowance')
        if route.source == 'api' and (reason := task_control.hold(job, self.settings)):
            return Route('', reason)
        if route.source == 'api' and (reason := project_spend.hold(self.settings, job)):
            return Route('', reason)
        if route.source and not job.get("direct"):
            if reason := queue_policy.daily_hold(self.settings, route.source, job):
                return Route("", reason)
        return route

    def set_project(self, profile, folder, priority, fallback, record=True):
        if profile != self.settings['profile'] and profile not in self.catalog:
            raise ValueError('Select the matching profile before changing this project.')
        if priority not in PRIORITIES or fallback not in FALLBACKS:
            raise ValueError('Invalid project policy.')
        policies = self.settings['projects'].setdefault(profile, {})
        if policies.get(folder) == {'priority': priority, 'fallback': fallback}:
            return
        if (self.chat.profile == profile and self.chat.folder == folder and
                project_rule(self.settings, profile, folder)['fallback'] != fallback):
            self.chat.forget_payment()
        policies[folder] = {'priority': priority, 'fallback': fallback}
        if folder not in self.settings['folders']:
            self.settings['folders'].append(folder)
        for run in self.runs:
            if run.job['folder'] == folder and run.source == 'api' and run.job['profile'] == profile:
                if (fallback == 'never' or (not api_only(run.job, self.settings)
                        and not permits_fallback(fallback, run.trigger))):
                    run.cancel()
        self.refresh = True
        if record:
            self.record(None, 'Project settings', f'{folder} · {priority} · {FALLBACKS[fallback]}')

    def _apply_thread_projects(self, profile, catalog):
        overrides = self.settings.get('threadProjects', {}).get(profile, {})
        if not overrides:
            return catalog
        for thread in catalog.get('threads', []):
            if thread['id'] in overrides:
                thread.setdefault('nativeProject', thread.get('project') or '')
                thread['project'] = overrides[thread['id']]
        return catalog

    def set_thread_project(self, profile, thread, project):
        """Organize a chat locally. Its original folder and paid permissions stay in force."""
        catalog = self.catalog.get(profile)
        if not catalog or profile != self.settings['profile']:
            raise ValueError('Select the matching profile and refresh local chats.')
        current = self.chat.thread == thread and self.chat.profile == profile
        if not thread or not (current or any(t['id'] == thread and not t.get('archived') and t.get('cwd')
                                            for t in catalog['threads'])):
            raise ValueError('This chat is unavailable. Refresh local chats.')
        if current and self.chat.busy:
            raise ValueError('Finish or stop the current reply before changing its project.')
        if shared_chat.reserved(self, profile, thread):
            raise ValueError("Finish or leave the shared chat before changing its project.")
        target = next((r for r in inventory.indexed_rows(profile, catalog, self.settings, self.jobs)
                       if project and inventory.assignment(r) == project
                       and r['key'] not in self.settings['hiddenProjects']), None)
        if project != '' and not target:
            raise ValueError('This project is unavailable. Refresh projects and select it again.')
        mapping = self.settings['threadProjects'].setdefault(profile, {})
        # Remember an explicit unlink even if the server or working folder implies a project.
        mapping[thread] = project
        self.settings.get("linkedChatProjects", {}).get(profile, {}).pop(thread, None)
        self.settings.get('codexUnlinks', {}).get(profile, {}).pop(thread, None)
        def assign(items):
            return [dict(item, project=project, nativeProject=item.get('nativeProject', item.get('project') or ''))
                    if item['id'] == thread else item for item in items]
        self.catalog[profile] = dict(catalog, threads=assign(catalog['threads']))
        self.threads = assign(self.threads)
        self.catalog_revision += 1
        if current:
            self.chat.forget_payment()
            self.chat.project = project
        self.record(None, 'Chat project', 'Assigned to ' + target['name'] if target else 'Cleared project')

    def track_chat_folder(self, data):
        """Keep a saved thread in its own profile. Track a reviewed local root only."""
        profile = self.settings["profile"]
        thread = data.get("thread")
        if (self.chat.thread != thread or self.chat.profile != profile or self.chat.busy
                or self.chat.ident != data.get("chatId") or not thread):
            raise ValueError("Select the saved chat again.")
        folder = project_folder(data["folder"])
        if folder == self.scratch():
            raise ValueError("The personal scratch folder cannot become a project.")
        source = data.get("source")
        name = Path(folder).name
        if source:
            row = next((p for p in inventory.project_rows(self.view()) if p["key"] == source
                        and p["profile"] != profile and p["key"] not in self.settings["hiddenProjects"]
                        and folder in p["roots"] and inventory.assignment(p) and self.owner), None)
            if not row:
                raise ValueError("The source project changed. Choose its folder again.")
            name = row["name"]
        elif (folder != self.chat.folder and not any(j["folder"] == folder and j["profile"] == profile
                for j in self.jobs)):
            raise ValueError("Select the working folder or a local queue project.")
        matches = [r for r in inventory.indexed_rows(profile,self.catalog[profile],self.settings,self.jobs)
                   if folder in r["roots"] and inventory.assignment(r)]
        if len(matches) > 1 or any(r["key"] in self.settings["hiddenProjects"] for r in matches):
            raise ValueError("Select or restore the existing project in Projects first.")
        if matches:
            return self.set_thread_project(profile,thread,inventory.assignment(matches[0]))
        prior = deepcopy(self.settings)
        try:
            added = self.settings["addedProjects"].setdefault(profile, [])
            if folder not in added:
                added.append(folder)
            self.settings.setdefault("localNames",{}).setdefault(profile,{})[folder] = name[:90]
            if folder not in self.settings["folders"]:
                self.settings["folders"].append(folder)
            self.set_thread_project(profile, thread, "folder/" + folder)
        except Exception:
            self.settings = prior
            raise

    def project_group(self, data):
        profile = data['profile']
        if profile not in self.catalog:
            raise ValueError('Refresh projects before editing the selected profile.')
        row = next((r for r in inventory.indexed_rows(profile, self.catalog[profile],
                    self.settings, self.jobs) if r['key'] == data['key']), None)
        if row is None:
            raise ValueError('This project changed. Refresh and select it again.')
        if data['op'] == 'visibility':
            hidden = set(self.settings['hiddenProjects'])
            if data['hide']:
                hidden.add(row['key'])
            else:
                hidden.discard(row['key'])
            self.settings['hiddenProjects'] = sorted(hidden)
            self.record(None, 'Project hidden' if data['hide'] else 'Project restored', row['name'])
            return
        if data['op'] == 'checklist':
            if 'expectedItems' in data and data['expectedItems'] != row['manual']:
                raise ValueError('My checklist changed. Review it again.')
            items = data['items']
            if (not isinstance(items, list) or len(items) > 200 or any(not isinstance(s, dict)
                    or not isinstance(s.get('step'), str) or not 1 <= len(s['step'].strip()) <= 500
                    or s.get('status') not in ('completed', 'pending', 'inProgress') for s in items)):
                raise ValueError('Use at most 200 checklist items, each up to 500 characters.')
            self.settings['checklists'][row['key']] = [
                dict(step=s['step'].strip(), status=s['status']) for s in items]
            self.record(None, 'Checklist', row['name'])
            return
        folders = list(dict.fromkeys(data['folders']))
        if not folders or set(folders) - set(row['folders']):
            raise ValueError('One or more folders changed. Review the project again.')
        changes = []
        for folder in folders:
            prev = project_rule(self.settings, profile, folder)
            priority, fallback = data.get('priority', prev['priority']), data.get('fallback', prev['fallback'])
            if priority not in PRIORITIES or fallback not in FALLBACKS:
                raise ValueError('Invalid priority or API setting.')
            # It must always be possible to revoke a permission on a disconnected drive.
            if fallback != 'never' and fallback != prev['fallback'] and project_folder(folder) != folder:
                raise ValueError('A project folder moved. Refresh the dashboard.')
            changes.append((folder, priority, fallback))
        for folder, priority, fallback in changes:
            self.set_project(profile, folder, priority, fallback, record=False)
        self.record(None, 'Project settings', row['name'] + '\n' + '\n'.join(
            f'{folder} · {priority} · {FALLBACKS[fallback]}' for folder, priority, fallback in changes))

    def _move(self, job, step):
        priority = priority_of(job, self.settings)
        peers = [j for j in self.jobs if j['profile'] == job['profile']
                 and not task_archive.is_archived(j)
                 and sort_group(j) == sort_group(job)
                 and priority_of(j, self.settings) == priority]
        dest = peers.index(job) + step
        if 0 <= dest < len(peers):
            i, k = self.jobs.index(job), self.jobs.index(peers[dest])
            self.jobs[i], self.jobs[k] = self.jobs[k], self.jobs[i]
            self.refresh = True

    @staticmethod
    def validate_project_key(model, project_key):
        if not valid_id(model):
            raise ValueError('Enter an API model ID.')
        if project_key and (project_key.startswith('sk-admin-') or not project_key.startswith('sk-')
                            or not project_key.isascii() or not project_key.isprintable()
                            or any(char.isspace() for char in project_key)):
            raise ValueError('Use a standard OpenAI project key for paid tasks.')

    @staticmethod
    def validate_admin_key(value):
        if value and (not value.startswith('sk-admin-') or not value.isascii()
                      or not value.isprintable() or any(c.isspace() for c in value)):
            raise ValueError('Cost reporting needs an organization Admin API key.')

    def _scope(self):
        profile = self.settings['profile']
        return secure_store.scope_id(self.owner.key if self.owner else '', profile, PROFILES[profile])

    def restore_keys(self):
        """Load only opted-in keys, after the matching Codex login is confirmed."""
        with self.lock:
            if self.account_changed or self.closing or not self.owner or self.vault_status == 'loading':
                return
            scope = self._scope()
            self.saved_keys = set(self.settings.get('keyStorage', {}).get(scope, ())) & {'project', 'admin'}
            if not self.saved_keys:
                return
            expected = self.saved_keys.copy()
            ticket = self.vault_ticket = object()
            self.vault_status = 'loading'
            # Never let environment-supplied keys stand in for a locked saved entry.
            if 'project' in expected:
                self._project_key, self.model_check = '', 'off'
            if 'admin' in expected:
                self.api.replace('')

        def restore():
            with self.key_io:
                with self.lock:
                    if ticket is not self.vault_ticket:
                        return
                try:
                    saved = secure_store.read(scope)
                    if set(saved) != expected:
                        raise ValueError
                    self.validate_project_key('check', saved.get('project'))
                    self.validate_admin_key(saved.get('admin'))
                except (secure_store.StorageError, ValueError, OSError):
                    saved = None
                with self.lock:
                    if ticket is not self.vault_ticket or self.account_changed or self.closing:
                        return
                    self.key_revision += 1
                    self.vault_status = '' if saved else 'locked'
                    if saved and 'project' in expected:
                        self._project_key, self.model_check = saved['project'], 'untested'
                    if saved and 'admin' in expected:
                        self.api.replace(saved['admin'])
                    self.refresh = True
                    self.wake.set()

        daemon(restore)

    def clear_api(self, keep_saved=False):
        self.chat.forget_payment()
        if self.media:
            self.media.cancel()
        self.key_revision += 1
        if not keep_saved:
            self.vault_ticket = None
            self.vault_status = ''
            self.saved_keys = set()
        if 'project' not in self.saved_keys:
            self.model_check = 'cleared' if self._project_key else 'off'
            self._project_key = ''
        if 'admin' not in self.saved_keys:
            self.api.replace('')

    def test_project_key(self, model, replacement, done):
        """An explicit, read-only request. Never run a model or change a rule."""
        self._model_lookup(model.strip(), replacement, done)

    def list_api_models(self, replacement, done):
        self._model_lookup(None, replacement, done)

    def _model_lookup(self, model, replacement, done):
        with self.lock:
            if self.account_changed or self.closing:
                raise ValueError('Reconnect your Codex account first.')
            key = self._project_key if replacement is None else replacement
            if not key:
                raise ValueError('Enter an OpenAI project key to check model access.')
            self.validate_project_key('list' if model is None else model, key)
            revision = self.key_revision

        def worker():
            with self.lock:
                stale = revision != self.key_revision or self.account_changed or self.closing
            try:
                result = 'expired' if stale else (available_models(key) if model is None else inspect_model(key, model))
            except Exception:
                result = 'unavailable'
            with self.lock:
                if revision != self.key_revision or self.account_changed or self.closing:
                    result = 'expired'
                elif model is not None and key == self._project_key and self.settings['apiModel'] == model:
                    self.model_check = result
                    self.refresh = True
                    self.wake.set()
            try:
                done(result)
            except RuntimeError:
                # The settings window may already have closed.
                pass

        daemon(worker)

    def configure_api(self, model, budget, project_key=None, admin_key=None, check=None,
                      *, remember=None, expected_revision=None):
        """Persist credentials only after explicit selection. Never hold the queue lock over an OS prompt."""
        model = model.strip()
        self.validate_project_key(model, project_key)
        self.validate_admin_key(admin_key)
        if not 0 <= budget <= 1e9:
            raise ValueError('Enter a valid monthly USD budget.')
        with self.key_io:
            with self.lock:
                if self.account_changed or self.closing:
                    raise ValueError('Reconnect your Codex account first.')
                revision = self.key_revision
                if expected_revision is not None and revision != expected_revision:
                    raise ValueError('The session changed. Reopen API settings to continue.')
                if self.vault_status == 'loading':
                    raise ValueError('Wait for the saved keys to load.')
                if self.vault_status == 'locked' and not (project_key == admin_key == ''):
                    raise ValueError('Unlock the saved keys or forget them before changing these settings.')
                previous = {'project': self._project_key, 'admin': self.api.key}
                proposed = dict(previous)
                if project_key is not None:
                    proposed['project'] = project_key
                if admin_key is not None:
                    proposed['admin'] = admin_key
                requested = self.saved_keys if remember is None else set(remember)
                persistent = {k: v for k, v in proposed.items() if k in requested and v}
                prior = {k: previous[k] for k in self.saved_keys if previous[k]}
                writing = persistent != prior or set(persistent) != self.saved_keys
                if writing:
                    scope = self._scope()
                    self.validate_project_key(model, persistent.get('project'))
                    self.validate_admin_key(persistent.get('admin'))
            if writing:
                try:
                    secure_store.replace(scope, persistent)
                except secure_store.Unconfirmed:
                    # Keep the previous OS entry and the settings file consistent.
                    try:
                        secure_store.replace(scope, prior)
                    except secure_store.StorageError:
                        raise secure_store.StorageError(
                            'Could not confirm or undo the save. Check the system credential store before retrying.'
                        ) from None
                    raise
            with self.lock:
                stale = self.account_changed or self.closing or self.key_revision != revision
                if not stale:
                    self._apply_api(model, budget, project_key, admin_key, check, set(persistent))
                    return
            if writing and (persistent or prior):
                secure_store.replace(scope, prior)
            raise ValueError('The session changed. Reopen API settings to continue.')

    def _apply_api(self, model, budget, project_key, admin_key, check, saved):
        self.chat.forget_payment()
        if project_key is not None:
            for run in self.runs:
                if run.source == 'api':
                    run.cancel()
        if saved or self.saved_keys:
            scope = self._scope()
            selected = self.settings.setdefault('keyStorage', {})
            if saved:
                selected[scope] = sorted(saved)
            else:
                selected.pop(scope, None)
        self.saved_keys = saved
        self.vault_status = ''
        self.key_revision += 1
        if model != self.settings['apiModel'] or project_key is not None:
            self.model_check = 'untested'
        self.settings.update(apiModel=model, budget=round(budget, 2))
        if project_key is not None:
            self._project_key = project_key
        if check in ('verified', 'restricted', 'missing', 'limited', 'unavailable', 'rejected'):
            self.model_check = check
        if not self._project_key:
            self.model_check = 'off'
        if project_key is not None or admin_key is not None:
            # A newly supplied key may represent a different billing organization.
            self.settings.get('credits', {}).pop(self.settings['profile'], None)
            if (self.credit_link.key or self.credit_link.ticket or
                    self.settings.get('creditLinks', {}).get(self.credit_link.scope)):
                self.credit_link.close(forget=True)
        if admin_key is not None:
            self.api.replace(admin_key)
        self.refresh = True
        status = ('No project key.' if not self._project_key else
                  'Project key saved securely.' if 'project' in saved else 'Session-only project key.')
        if self.model_check == 'verified':
            status += ' Model lookup succeeded.'
        if 'admin' in saved:
            status += ' Cost reporting key saved securely.'
        self.record(None, 'API settings', status + ' Folder permissions are unchanged.')
        self.wake.set()

    def refresh_paid_usage(self):
        # Cost reporting does not need a browser. A conversation can contain
        # many short paid turns, so keep temporary visits on their own timer.
        if self.credit_link.server and self.credit_link.key and not self.credit_link.options.get("auto"):
            self.credit_link.request()
        self.api.refresh()

    def scratch(self):
        return str(STATE.resolve() / 'chat-folders' / (self._scope() if self.owner else 'local'))

    def private_chat_folder(self):
        folder = Path(self.scratch())
        return (folder.is_dir() and not folder.is_symlink() and not folder.parent.is_symlink()
                and folder.resolve() == folder)

    def model_choice(self, model, effort, speed=''):
        models = self.catalog.get(self.settings['profile'], {}).get('models', {})
        validate_choice(models, model, effort, speed)
        choice = dict(selectedModel=model, effort=effort) if model else {}
        if speed:
            choice['speed'] = speed
        return choice

    def chat_folder(self, ident):
        with self.lock:
            if ident != self.chat.ident or self.closing or self.account_changed:
                raise ValueError('The chat changed. Select it again.')
            if not self.chat.folder:
                folder = Path(self.scratch())
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                if not self.private_chat_folder():
                    raise ValueError('Choose a regular folder for this chat.')
                self.chat.folder = str(folder)
            if project_folder(self.chat.folder) != self.chat.folder:
                raise ValueError('Choose a local project folder before sending.')
            return self.chat.folder

    def send_message(self, ident, text, pc=False, model='', effort='', payment='codex', *,
                     speed='', mode=None, attachments=(), imported='', webCheck='', checkpoint=False):
        """A single foreground turn. Never enable, enqueue or resume background work here."""
        with self.lock:
            if self.maintenance:
                raise ValueError('Finish the update first.')
            if self.media:
                raise ValueError('Wait for the image or transcription request to finish.')
            if self.deleting:
                raise ValueError('Wait for deletion to finish.')
            if payment not in ('codex', 'auto', *DIRECT_PAID):
                raise ValueError('Choose Codex, Auto or Paid API for this message.')
            mode = direct_mode(mode, pc)
            files = check_attachments(attachments)
            if self.chat.origin and not self.chat.last:
                imported = self.chat.origin.excerpt()
            if not isinstance(imported, str) or len(imported) > 80000:
                raise ValueError('Choose a shorter conversation excerpt.')
            choice = {} if payment in DIRECT_PAID else self.model_choice(model, effort, speed)
            folder = self.chat_folder(ident)
            checks = run_checks.options(webCheck, checkpoint)
            if (webCheck or checkpoint) and (mode in READ_ONLY or folder == self.scratch()):
                raise ValueError("Choose a project folder and Development mode to use project checks.")
            if payment != 'api_only' and self.chat.paid_approval:
                self.chat.forget_payment()
            if payment in DIRECT_PAID:
                proposal = self.route(dict(direct=True, folder=folder, profile=self.chat.profile,
                                           payment=payment, pc=pc, chatMode=mode))
                if proposal.source != 'api':
                    raise ValueError(proposal.reason)
            job = self.chat.prepare(ident, text.strip(), pc, payment)
            job.update(choice)
            job.update(chatMode=mode, attachments=files, imported=imported, **checks)
            job['memory'] = memory_context(self, job)
            job['projectGuide'] = release_plan.data(self.settings, job).get("instructions","")
            self.chat.pending = visible_prompt(job)
            self.start_run(DirectRun(self, job))

    def stop_message(self):
        with self.lock:
            if self.active and self.active.job.get('direct'):
                self.chat.note = 'Stopping…'
                self.active.cancel()

    @staticmethod
    def validate_task_payment(payment, fallback):
        if payment not in ('project', 'api_only'):
            raise ValueError('Select a task allowance.')
        if payment == 'api_only' and fallback not in PAID_RULES:
            raise ValueError('Allow paid use for this folder before selecting Paid API only for this task.')

    def queue_target(self, profile, key):
        """Resolve against the current account's visible projects, never a supplied path or name."""
        if not isinstance(key, str) or key in self.settings["hiddenProjects"] or profile not in self.catalog:
            raise ValueError("Refresh projects and choose a visible project.")
        for other, catalog in self.catalog.items():
            if other != profile and not self.owner:
                continue
            if not key.startswith(other + "/"):
                continue
            for row in inventory.indexed_rows(other, catalog, self.settings, self.jobs):
                if row["key"] == key and inventory.assignment(row):
                    return row
        raise ValueError("That project is unavailable. Refresh projects and choose again.")

    def reflect_queue_chat(self, job):
        """Publish the saved link to the open chat and index, without moving its writer."""
        profile, thread = job["profile"], job.get("thread")
        if not thread or not job.get("queueProject"):
            return
        project = self.settings["threadProjects"].get(profile, {}).get(thread, "")
        def update(items):
            return [dict(t, project=project or t.get("nativeProject", t.get("project") or ""),
                         nativeProject=t.get("nativeProject", t.get("project") or ""))
                    if t["id"] == thread else t for t in items]
        if profile in self.catalog:
            current = self.catalog[profile]
            self.catalog[profile] = dict(current, threads=update(current.get("threads", [])))
        if profile == self.settings["profile"]:
            self.threads = update(self.threads)
        if self.chat.profile == profile and self.chat.thread == thread:
            self.chat.forget_payment()
            self.chat.project = project
        self.publish_revision += 1
        self.catalog_revision += 1

    def assign_queue_project(self, job, data):
        """Save the task and its linked conversation in one local write."""
        if job.get("sharedChat") and any(
                j.get("sharedChat", {}).get("batch") == job["sharedChat"]["batch"] and j["state"] != "Done"
                for j in self.jobs):
            raise ValueError("Finish or leave the shared chat before changing its project.")
        profile = job["profile"]
        if (profile not in self.catalog or profile != data["profile"] or
                data.get("expected") != job.get("queueProject") or data["folder"] != job["folder"]):
            raise ValueError("The task or its project changed. Select it again.")
        key = data["queueProject"]
        track = data.get("track", False)
        if track:
            folder = project_folder(job["folder"])
            if (folder != job["folder"] or folder == self.scratch()
                    or key != profile + "/folder/" + folder):
                raise ValueError("Choose an existing task folder outside personal chat storage.")
            current = inventory.indexed_rows(profile, self.catalog[profile], self.settings, self.jobs)
            if any(inventory.assignment(p) and folder in p["roots"] for p in current):
                raise ValueError("This folder is already tracked. Select or restore its project first.")
        if key is not None and key != "" and not track:
            self.queue_target(profile, key)
        old = job.get("queueProject")
        original = self.settings
        if key and job.get("thread") and self.chat.busy and self.chat.profile == profile and self.chat.thread == job["thread"]:
            raise ValueError("Finish the direct chat reply before changing this project.")
        if track or (key and job.get("thread")):
            self.settings = deepcopy(original)
        if track:
            self.settings["addedProjects"].setdefault(profile, []).append(folder)
            if folder not in self.settings["folders"]:
                self.settings["folders"].append(folder)
        if key is None:
            job.pop("queueProject", None)
        else:
            job["queueProject"] = key
        try:
            inventory.link_queue_chat(self.settings, job)
            self.save()
        except Exception:
            self.settings = original
            if old is None:
                job.pop("queueProject", None)
            else:
                job["queueProject"] = old
            raise
        if key and job.get("thread"):
            self.reflect_queue_chat(job)
        else:
            self.catalog_revision += 1

    def prepare_job(self, data, *, validated_project=None):
        """Validate a queue request without changing settings or dispatching a task. Caller holds lock."""
        if data.get('profile', self.settings['profile']) != self.settings['profile']:
            raise ValueError('Switch to the matching profile before queueing work.')
        folder = project_folder(data['folder'])
        current = project_rule(self.settings, self.settings['profile'], folder)['fallback']
        if data.get('expectedRule', current) != current:
            raise ValueError('The folder rule changed. Review the task and queue it again.')
        payment = data.get('payment', 'project')
        fallback = data.get('fallback', current)
        self.validate_task_payment(payment, fallback)
        choice = {} if 'api_only' in (payment, fallback) else self.model_choice(
            data.get('model', ''), data.get('effort', ''), data.get('speed', ''))
        thread = data.get('thread') or ''
        if thread:
            if self.chat.busy and self.chat.thread == thread:
                raise ValueError('Finish the direct chat turn before queueing this conversation.')
            item = next((t for t in self.threads if t['id'] == thread), None)
            if (not item or item.get('archived') or not item['cwd']
                    or str(Path(item['cwd']).resolve()) != folder):
                raise ValueError('Choose an available chat in its original folder.')
            if item['active'] and (data['auto'] or not item.get('lastTurn')):
                raise ValueError('Wait for chat details and turn off automatic start to queue an active chat.')
            if any(j['thread'] == thread and j["profile"] == self.settings["profile"]
                   and j['state'] not in ('Done', 'Failed') for j in self.jobs):
                raise ValueError('This thread is already queued.')
        prompt = data['prompt'].strip()
        if not prompt or len(prompt) > 30000:
            raise ValueError('Enter a task of up to 30,000 characters.')
        profile = self.settings['profile']
        checklist_key = data.get('continuous')
        project_key = checklist_key or data.get('projectKey')
        if project_key:
            # A roadmap transaction already resolved this row through queue_target under this lock.
            row = validated_project or next((r for r in inventory.indexed_rows(
                profile, self.catalog[profile], self.settings, self.jobs) if r['key'] == project_key), None)
            if (not row or row["key"] != project_key or row["profile"] != profile
                    or folder not in row['folders'] or project_key in self.settings['hiddenProjects']
                    or (thread and not any(t['id'] == thread for t in row['threads']))):
                raise ValueError('Choose the task in its original project and folder.')
        if checklist_key:
            steps = row['manual']
            if steps != data.get('approved') or not any(i['status'] != 'completed' for i in steps):
                raise ValueError('Review the project checklist and select at least one unfinished item.')
            if not data['auto']:
                raise ValueError('Enable Run and auto-resume for continuous development.')
            if any(j.get('continuous') == checklist_key and j['state'] != 'Done' for j in self.jobs):
                raise ValueError('This checklist already has a task. Review it in Queue.')
        job = dict(id=uuid4().hex, folder=folder, thread=thread, title=data['title'].strip()[:90]
                   or Path(folder).name, prompt=prompt, auto=bool(data['auto']), pc=bool(data['pc']),
                   profile=self.settings['profile'], state='Queued', runs=0, sent=False, payment=payment,
                   after=0, stalls=0, once=False, queuedAt=time.time(), updated=item['updated'] if thread else None)
        job.update(choice)
        job.update(task_limits.values(data))
        if milestone := release_plan.data(self.settings, job).get("active"):
            job["milestone"] = milestone
        job.update(run_checks.options(data.get("webCheck", ""), data.get("checkpoint", False)))
        if project_key and row.get('projectId'):
            job['projectId'] = row['projectId']
        link = data.get("queueProject")
        if link is not None:
            if link != "" and not (validated_project and project_key and link == project_key):
                self.queue_target(profile, link)
            job["queueProject"] = link
        if checklist_key:
            job.update(continuous=checklist_key, approved=deepcopy(steps))
        if thread and item['active']:
            job['manualTurn'] = item['lastTurn']
        batch_defaults.prepare(self, job, data, validated_project)
        return job

    def _request_run(self, job, data):
        """Validate and prepare one request. Only the normal scheduler starts a turn."""
        if job.get("teamWorkers"):
            raise ValueError(batch_defaults.REVIEW)
        op = data["op"]
        if job.get("limitComplete"):
            raise ValueError("This task finished. Review the result in Task limits.")
        if reason := task_limits.reached(job):
            raise ValueError(reason + ". Review Task limits before continuing.")
        if job.get("nextSettings"):
            raise ValueError("Review pending task settings before resuming.")
        if op == 'fix' or job.get('webFailed'):
            if op != 'fix' or not job.get('webFailed') or not job.get('webCheck'):
                raise ValueError('Use Fix and retest to review a failed browser check.')
            if job.get('fixes',0) >= job.get('maxFixes', run_checks.MAX_FIXES):
                raise ValueError('Three repair attempts used. Review the project before creating another task.'
                                 if job.get('maxFixes', 3) == 3 else 'Task repair limit reached.')
            if data.get('report') != job.get('webReport') or job['state'] not in ('Review', 'Paused'):
                raise ValueError('The report changed. Review the task again.')
        if self.settings['profile'] != job['profile']:
            raise ValueError('Choose the matching profile under Account → Profile.')
        if not self.settings['enabled']:
            raise ValueError('Enable the queue first.')
        if hold := self.chat_hold(job):
            self.scan.set()
            raise ValueError(hold + ' Refresh the project list and try again.')
        if self.checklist_changed(job):
            raise ValueError('Checklist changed. Remove this task and queue the updated list.')
        if job.get('manualTurn'):
            # That exact turn can finish after the user queues it. Recheck its ID
            # and the folder against the server immediately before resuming.
            job.update(lastTurn=job['manualTurn'], updated=None)
        elif op == 'fix':
            job.update(fixPending=True, webFailed=False, sent=False)
        elif job['state'] == 'Review' and not job.get("sharedChat"):
            job.update(lastTurn=None, updated=None)
        job.pop('waitForRelease', None)
        job.pop("recovered", None)
        job.pop("limitReason", None)
        job.setdefault("queuedAt", time.time())
        job.update(state='Queued', once=True, after=0, stalls=0)

    def _selected_tasks(self, data):
        """Called under the workspace lock. Commit exactly the reviewed set or none of it."""
        start = data["op"] == "start_selected"
        share = data.get("shareChat", False)
        if type(share) is not bool:
            raise ValueError("Review the conversation choice.")
        selection = data.get("selection")
        if not isinstance(selection, (tuple, list)) or not selection:
            raise ValueError("Select at least one task.")
        jobs = {j["id"]: j for j in self.jobs}
        owners = None
        changes = []
        for token in selection:
            if not isinstance(token, (tuple, list)) or not token or not isinstance(token[0], str):
                raise ValueError("Review your task selection again.")
            job = jobs.pop(token[0], None)
            owner = None
            if job and "queueProject" not in job:
                if owners is None:
                    view = dict(catalog=self.catalog, jobs=self.jobs, settings=self.settings, connectedProfiles=bool(self.owner))
                    owners = inventory.queue_owners(inventory.project_rows(view))
                owner = owners.get((job["profile"], job["id"]), {}).get("key", "")
            if not job or tuple(token) != queue_policy.selection_token(job, self.settings, owner=owner):
                raise ValueError("A selected task or folder rule changed. Review the selection again.")
            if reason := queue_policy.selection_hold(job, self.settings["profile"]):
                raise ValueError(job["title"] + " · " + reason)
            if job.get("boardTask"):
                roadmap.guard(self, job, {"op": "run"})
            if not start and not share and job["state"] == "Staged":
                continue
            updated = job.copy()
            if share and "queueProject" not in updated:
                updated["queueProject"] = owner
            if start:
                self._request_run(updated, {"op": "run"})
            else:
                # Staged stays outside PENDING, even after restart or an Auto preference change.
                updated.update(state="Staged", once=False)
                updated.setdefault("queuedAt", time.time())
            changes.append((job, job.copy(), updated))
        if share:
            shared_chat.link(self, [updated for _, _, updated in changes])
        if not changes:
            return
        previous = list(self.events)
        try:
            for job, _, updated in changes:
                job.clear()
                job.update(updated)
                note = ("Requested one run when available." if start else
                        "Queued for manual start. Use Run once or Start selected.")
                self._add_event(job, "Queue", (task_stats.shared_label(job) + " · " if share else "") + note)
            self.save()
        except Exception:
            for job, before, _ in changes:
                job.clear()
                job.update(before)
            self.events = previous
            raise
        self.refresh = True
        self.wake.set()

    def change(self, data):
        with self.lock:
            op = data['op']
            if self.maintenance and op not in ('answer','stop','pause','pause_after'):
                raise ValueError('Wait for the update check to finish.')
            if self.deleting and op not in ('answer', 'stop', 'refresh', 'pause'):
                raise ValueError('Wait for deletion to finish.')
            if (self.account_changed or self.closing) and op != 'stop':
                raise ValueError('Reconnect your Codex account first.')
            if op in ("queue_selected", "start_selected"):
                return self._selected_tasks(data)
            if op == "batch_defaults":
                return batch_defaults.save(self, data)
            if op in ("archive_tasks", "restore_tasks"):
                return task_archive.save(self, data)
            if op == 'add':
                job = self.prepare_job(data)
                profile, folder = job['profile'], job['folder']
                # Folder choices, task limits and chat grouping are one durable change.
                prior, events, refresh = self.settings, list(self.events), self.refresh
                self.settings = deepcopy(prior)
                self.jobs.append(job)
                try:
                    if 'priority' in data or 'fallback' in data:
                        self.set_project(profile, folder, data['priority'], data['fallback'], record=False)
                    elif folder not in self.settings['folders']:
                        self.settings['folders'].append(folder)
                    inventory.link_queue_chat(self.settings, job)
                    self.record(job, 'Queued', job['prompt'])
                except Exception:
                    self.settings, self.events, self.refresh = prior, events, refresh
                    self.jobs.remove(job)
                    raise
                self.reflect_queue_chat(job)
                if job['payment'] == 'api_only':
                    self.record(job, 'Task allowance', 'Paid API only · requires ongoing folder permission.')
                if job.get('manualTurn'):
                    self.record(job, 'Manual start', 'The original chat is still working. After it ends, refresh and select Run once.')
                self.refresh = True
            elif op in ('group', 'checklist', 'visibility'):
                self.project_group(data)
            elif op == 'archived':
                self.settings['archived'] = bool(data['value'])
                self.scan.set()
            elif op == 'notifications':
                self.settings['notify'] = bool(data['value'])
            elif op == 'project':
                profile = data.get('profile', self.settings['profile'])
                folder = data['folder']
                if folder not in self.settings['projects'].get(profile, {}):
                    folder = project_folder(folder)
                self.set_project(profile, folder, data['priority'], data['fallback'])
                if data.get('track'):
                    added = self.settings['addedProjects'].setdefault(profile, [])
                    if folder not in added:
                        added.append(folder)
            elif op == 'track_chat_folder':
                self.track_chat_folder(data)
            elif op == 'thread_project':
                profile = data.get('profile', self.settings['profile'])
                self.set_thread_project(profile, data['thread'], data.get('project', ''))
            elif op == 'reserve':
                value = data['reserve']
                if type(value) is not int or not 0 <= value <= 100:
                    raise ValueError('Choose a reserve from 0 to 100%.')
                if value != self.settings['reserve']:
                    self.chat.forget_payment()
                self.settings['reserve'] = value
                self.refresh = True
                self.record(None, 'Personal reserve', f'Keep {value}% of each Codex allowance window.')
            elif op == 'refresh':
                if self.credit_link.key:
                    try:
                        self.credit_link.request()
                    except ValueError:
                        pass  # Credit has its own status. Other refreshes still need to run.
                self.api.refresh()
                self.refresh = self.reload_threads = True
                self.scan.set()
            elif op == 'credit':
                profile = self.settings['profile']
                if data['profile'] != profile or self.key_revision != data['revision']:
                    raise ValueError('Reopen API credit for the current account and profile.')
                if self.credit_link.key:
                    raise ValueError('Disconnect browser sync before entering a manual balance.')
                cents = data['cents']
                entries = self.settings.setdefault('credits', {})
                if cents is None:
                    entries.pop(profile, None)
                elif type(cents) is int and abs(cents) < 10**14:
                    entries[profile] = credit_snapshot(cents, self.api.snapshot(0), time.time())
                    if 'admin' not in self.saved_keys:
                        entries[profile]['session'] = self.credit_session
                else:
                    raise ValueError('Enter a valid credit balance.')
            elif op == 'budget':
                budget = float(data['budget'] or 0)
                if not 0 <= budget <= 1e9:
                    raise ValueError('Enter a valid monthly USD budget.')
                if round(budget, 2) != self.settings['budget']:
                    self.chat.forget_payment()
                self.settings['budget'] = round(budget, 2)
                self.refresh = True
            elif op == 'settings':
                profile = data['profile']
                if profile not in PROFILES or data['mode'] not in ('ask', 'inspect'):
                    raise ValueError('Invalid preference.')
                if self.active:
                    raise ValueError('Stop the running task before changing desktop or profile settings.')
                switching = profile != self.settings['profile']
                if switching:
                    if self.owner and profile not in self.catalog:
                        raise ValueError('Connect the matching account for this profile first.')
                    self.publish_revision += 1
                    self.credit_link.close()
                    self.clear_api()
                    self.limits, self.checked, self.threads, self.error = None, 0, [], ''
                    self.threads = [t for t in self.catalog.get(profile, {}).get('threads', [])
                                    if not t.get('archived')]
                    self.refresh = self.reload_threads = True
                    self.scan.set()
                self.settings.update(profile=profile, apps=list(dict.fromkeys(data['apps'])),
                                     mode=data['mode'], notify=bool(data['notify']))
                if switching:
                    self.close_previews()
                    self.sync.lock()
                    self.chat.reset()
                    self.credit_link.restore()
                    self.restore_keys()
                self.access.update(screen=bool(data['screen']), input=bool(data['input']))
                self.refresh = True
                self.record(None, 'Preferences', f'{profile} selected. PC permissions apply until Stop or restart.')
            elif op == 'permissions':
                approvals.manage(self, data)
            elif op == 'answer':
                item = self.approvals.get(data['id'])
                if (not item or item['ready'].is_set() or
                        (item.get('expires') and time.monotonic() >= item['expires'])):
                    raise ValueError('This approval has expired.')
                scope = data.get('scope', 'once') if data['allow'] is True else 'once'
                title = data.get('title', '').strip()
                if scope != 'once':
                    if scope not in approvals.SCOPES or not item['public'].get('canSaveCommand'):
                        raise ValueError('This approval can only be used once.')
                    title = title or "Command " + item["public"]["identity"]
                    if not title.isprintable() or len(title) > 70:
                        raise ValueError('Use a single line of up to 70 characters.')
                item.update(scope=scope, title=title)
                item['allow'] = data['allow'] is True
                item['remember'] = bool(item['allow'] and item['public'].get('canRemember')
                                        and data.get('remember') is True)
                item['ready'].set()
                return
            elif op == 'queue_policy':
                before = queue_policy.options(self.settings)
                if 'expected' in data and data['expected'] != before:
                    raise ValueError('Queue settings changed. Reopen the dialog.')
                selected = queue_policy.options(self.settings, data)
                self.settings.update(selected)
                try:
                    self.save()
                except OSError:
                    self.settings.update(before)
                    raise
                queue_policy.enforce(self)
                self.refresh = True
                self.record(None, 'Queue settings', f"Up to {selected['maxRunning']} simultaneous tasks.")
            elif op == 'drain':
                self.settings['enabled'] = False
                self.record(None, 'Queue', 'New starts paused. Current turns can finish.')
            elif op == 'stop':
                self.close_previews()
                self.sync.lock()
                self.publish_revision += 1
                self.briefs_paused = True
                self.settings['enabled'] = False
                self.clear_api(keep_saved=True)
                self.access = {'screen': False, 'input': False}
                for run in self.runs:
                    run.cancel()
                    run.command_rules.clear()
                for command in self.settings.get("commandPermissions", {}).values():
                    command["enabled"] = False
                self.record(None, 'Stopped', 'Queue stopped. Desktop access revoked. Saved commands disabled. Session-only keys cleared.'
                            + (' Remembered keys kept.' if self.saved_keys else ''))
            elif op == 'enable':
                self.settings['enabled'] = True
                self.refresh = True
                self.record(None, 'Queue', 'Queue enabled. Paused tasks stay paused.')
            else:
                job = next((j for j in self.jobs if j['id'] == data['id']), None)
                if not job:
                    raise ValueError('Task no longer exists.')
                if task_archive.is_archived(job):
                    raise ValueError("Restore this task from the archive before changing it.")
                if job.get("reviewTeam") and op not in ("up", "down"):
                    raise ValueError(roadmap.TEAM_HOLD)
                if job.get("boardTask"):
                    roadmap.guard(self, job, data)
                if op == "queue_project":
                    self.assign_queue_project(job, data)
                    return
                if op == "move_profile":
                    return task_control.move_profile(self, job, data)
                if op == "leave_shared":
                    return shared_chat.leave(self, job, data.get("expected"))
                if op == "owner_hold":
                    value = data.get("value")
                    if (type(value) is not bool or job['profile'] != self.settings['profile']
                            or job["state"] != "Paused" or job.get("nextSettings") or job.get("limitComplete")
                            or job.get("ownerHold", False) == value):
                        raise ValueError("Select a paused task with no pending changes in this profile.")
                    if value:
                        job.update(ownerHold=True, auto=False, once=False, unattended=False)
                    else:
                        job.pop("ownerHold", None)
                    job["editVersion"] = job.get("editVersion", 0) + 1
                    self.record(job, "Manual review", "Locked for the owner. No starts allowed." if value else
                                "Manual hold removed. This task is still paused.")
                    return
                if job.get("ownerHold") and op not in ("up", "down", "remove"):
                    raise ValueError("Locked for manual review. Release the hold from More first.")
                if op in ('configure', 'duplicate', 'pause_after', 'clear_changes', 'task_spend', 'task_limits',
                          'confirm_task','single_agent'):
                    before = deepcopy(job)
                    events = self.events.copy()
                    try:
                        task_control.operate(self, job, data)
                    except Exception:
                        job.clear()
                        job.update(before)
                        self.events = events
                        raise
                    if op in ("configure", "task_limits", "task_spend"):
                        if run := self.run_for(job):
                            run.enforce_limits()
                        self.refresh = True
                    self.wake.set()
                    return
                if op in ('up', 'down'):
                    self._move(job, 1 if op == 'down' else -1)
                elif op == 'pause':
                    if run := self.run_for(job):
                        run.cancel()
                    elif job['state'] in (*PENDING, "Staged"):
                        job['waitingSeconds'] = task_stats.durations(job)[1]
                        job.pop('queuedAt', None)
                        job.update(state='Paused', once=False)
                elif job['state'] == 'Running' and op == 'auto':
                    current = job.get('nextSettings', {}).get('auto', job['auto'])
                    task_control.operate(self, job, dict(op="configure", auto=not current, unattended=False))
                    self.wake.set()
                    return
                elif job['state'] == 'Running':
                    raise ValueError('Pause this task first.')
                elif op == 'task_model' and job['state'] != 'Done':
                    if job['profile'] != self.settings['profile']:
                        raise ValueError('Switch to the matching profile first.')
                    current = project_rule(self.settings, job['profile'], job['folder'])['fallback']
                    if data.get('expectedRule', current) != current:
                        raise ValueError('The folder rule changed. Reopen Task settings.')
                    checks = run_checks.options(data.get("webCheck", job.get("webCheck", "")),
                                                data.get("checkpoint", job.get("checkpoint", False)))
                    previous = task_payment(job)
                    payment = data.get('payment', previous)
                    if job.get("sharedChat"):
                        shared_chat.check_edit(job, dict(checks, payment=payment, selectedModel=data["model"],
                                                         effort=data["effort"], speed=data.get("speed", "")))
                    if payment != previous:
                        self.validate_task_payment(payment, current)
                    if 'api_only' not in (payment, current):
                        choice = self.model_choice(data['model'], data['effort'], data.get('speed', ''))
                        job.pop('selectedModel', None)
                        job.pop('effort', None)
                        job.pop('speed', None)
                        job.update(choice)
                        self.record(job, 'Codex model', (data['model'] or 'Automatic') +
                                    (' · ' + data['effort'] if data['effort'] else '') +
                                    (' · ' + SPEED_NAMES[choice['speed']] if choice.get('speed') else ''))
                    if any(job.get(k, "" if k=="webCheck" else False)!=v for k,v in checks.items()):
                        if job.get("webCheck") != checks["webCheck"]:
                            for name in ("webReport", "webFailed", "fixPending", "fixes"):
                                job.pop(name, None)
                        job.update(checks)
                        self.record(job, "Verification", "Browser " + ("on" if job["webCheck"] else "off") +
                                    " · Checkpoint " + ("on" if job["checkpoint"] else "off"))
                    if payment != previous:
                        job['payment'] = payment
                        self.record(job, 'Task allowance', 'Paid API only' if payment == 'api_only'
                                    else 'Follow folder rule · ' + FALLBACKS[current])
                        self.refresh = True
                        self.wake.set()
                    return
                elif op == 'remove':
                    if any(j.get("sharedChat", {}).get("after") == job["id"] and j["state"] != "Done"
                           for j in self.jobs):
                        raise ValueError("Leave the shared chat on the next task before removing this one.")
                    if any(job['id'] in j.get('dependsOn', []) + j.get('nextSettings', {}).get('dependsOn', [])
                           and j["state"] != "Done" for j in self.jobs):
                        raise ValueError('Remove this prerequisite from dependent tasks first.')
                    self.jobs.remove(job)
                elif op == 'auto':
                    if job.get("teamWorkers"):
                        raise ValueError(batch_defaults.REVIEW)
                    if job.get('manualTurn'):
                        raise ValueError('This chat was active when queued. Start it manually with Run once first.')
                    job['auto'] = not job['auto']
                    if not job['auto']:
                        job['unattended'] = False
                    self.refresh = True
                elif op in ('run','fix') and job['state'] != 'Done':
                    self._request_run(job, data)
                    self.refresh = True
                else:
                    raise ValueError('Action no longer available.')
                self.record(job, 'Queue', {'auto': 'Auto resume ' + ('on' if job['auto'] else 'off'),
                    'fix': 'Requested one repair and browser retest.',
                    'run': 'Requested one run when available.', 'pause': 'Pause requested.',
                    'remove': 'Removed from queue.', 'up': 'Moved up.', 'down': 'Moved down.'}[op])
            self.save()
            self.wake.set()

    def close_previews(self):
        if getattr(self, "side_request", None):
            self.side_request.cancel()
        for preview in list(getattr(self, "previews", ())):
            preview.close()
        if hasattr(self, "previews"):
            self.previews.clear()

    def shutdown(self):
        """Close local processes without changing the user's saved dispatch preference."""
        with self.lock:
            self.closing = True
            self.held_followups.clear()
            self.close_previews()
            self.sync.lock()
            self.credit_link.close()
            self.chat.reset()
            self.clear_api()
            workers = [getattr(r, "worker", None) for r in self.runs]
            workers.append(getattr(self.side_request, "worker", None))
            for run in self.runs:
                run.cancel()
            client = self.monitor_client
            scanner = self.scan_client
            self.wake.set()
            self.scan.set()
        if client:
            client.close()
        if scanner:
            scanner.close()
        for thread in (*workers, self.monitor_thread, self.scan_thread, self.deleting):
            if thread and thread is not threading.current_thread():
                thread.join(timeout=3)

    def lose_account(self, profile):
        with self.lock:
            self.catalog.pop(profile, None)
            self.catalog_revision += 1
            for key in list(self.held_followups):
                if key[0] == profile:
                    self.held_followups.pop(key)
            if profile != self.settings['profile']:
                return
            self.account_changed = True
            self.close_previews()
            self.sync.lock()
            self.limits, self.threads, self.checked = None, [], 0
            self.credit_link.close()
            self.chat.reset()
            self.clear_api()
            self.access.update(screen=False, input=False)
            for run in self.runs:
                run.cancel()
            self.wake.set()
            self.scan.set()

    def sync_now(self):
        with self.lock:
            self.manual_sync = (self.settings['profile'], self.chat.ident)
            self.scan.set()

    def discover(self):
        cache = {}

        def closing():
            return self.closing or self.account_changed

        def attach(client):
            self.scan_client = client

        while not closing():
            with self.lock:
                sync = library(self.settings, self.settings['profile']).get('liveLocal', True)
            self.scan.wait(25 if sync else 180)
            self.scan.clear()
            with self.lock:
                if closing():
                    break
                primary = self.settings['profile']
                include_archived = self.settings['archived']
                epoch = self.catalog_epoch
                open_chat = self.chat.ident, self.chat.last
                requested = self.manual_sync == (primary, self.chat.ident)
                self.manual_sync = None
                # A reply can change within the same timestamp as a previous turn.
                # Only bypass the summary cache for the open conversation.
                if self.chat.thread:
                    cache = {k: v for k, v in cache.items() if k[:2] != (primary, self.chat.thread)}
                self.scanning = True

            for profile in dict.fromkeys([primary, *PROFILES]):
                if closing():
                    return
                if profile != primary and (not self.owner or not PROFILES[profile].is_dir()):
                    continue

                def publish(catalog, profile=profile, epoch=epoch):
                    with self.lock:
                        if epoch != self.catalog_epoch:
                            return
                        if catalog is None:
                            self.lose_account(profile)
                            return
                        catalog = self._apply_thread_projects(profile, catalog)
                        self.catalog[profile] = catalog
                        self.catalog_errors.pop(profile, None)
                        if catalog['warning']:
                            self.catalog_errors[profile] = catalog['warning']
                        elif not catalog.get('loading'):
                            self.synced_at[profile] = time.time()
                        self.catalog_revision += 1
                        if self.settings['profile'] == profile:
                            self.threads = [t for t in catalog['threads'] if not t.get('archived') and t['cwd']]
                            self.thread_error = catalog['warning']
                            # Restored goals and shared chats can be held until project discovery.
                            if (self.settings["enabled"] and not catalog.get("loading") and not catalog["warning"]
                                    and any(j["profile"] == profile and j["state"] in PENDING
                                            and (j.get("boardTask") or j.get("sharedChat"))
                                            and (j["auto"] or j.get("once")) for j in self.jobs)):
                                self.refresh = True
                                self.wake.set()
                            if ((requested or library(self.settings, profile).get('liveLocal', True))
                                    and open_chat == (self.chat.ident, self.chat.last)):
                                self.chat.follow_local(catalog)

                try:
                    inventory.fetch(profile, self.owner, cache, include_archived,
                                    lambda epoch=epoch: closing() or epoch != self.catalog_epoch, publish, attach)
                    if (profile == primary and epoch == self.catalog_epoch and profile not in self.catalog_errors
                            and not self.catalog.get(profile, {}).get('loading', True)):
                        from project_brief import refresh_links
                        refresh_links(self, profile)
                except Exception:
                    with self.lock:
                        self.catalog_errors[profile] = 'Could not refresh projects. Check the Codex profile.'
                        if self.settings['profile'] == profile:
                            self.thread_error = self.catalog_errors[profile]
                        self.catalog_revision += 1
            with self.lock:
                self.scanning = False

    def monitor(self):
        client = None
        last_profile = None
        while not self.closing and not self.account_changed:
            self.wake.wait(2)
            self.wake.clear()
            with self.lock:
                if self.closing or self.account_changed:
                    break
                profile = self.settings['profile']
                task_stats.attention(self)
                if not self.refresh and time.time() < self.next_poll:
                    continue
                reload_list = self.reload_threads
                self.reload_threads = self.refresh = False
            try:
                if self.owner or client is None or last_profile != profile or client.proc.poll() is not None:
                    if client:
                        client.close()
                    client = Codex(profile)
                    self.monitor_client = client
                    if self.closing:
                        client.close()
                        break
                    client.initialize()
                    last_profile = profile
                if self.owner and not matches(client, self.owner):
                    self.lose_account(profile)
                    continue
                if reload_list:
                    self.scan.set()
                try:
                    limits = client.limits()
                except Exception as exc:
                    with self.lock:
                        if profile == self.settings["profile"]:
                            for run in self.runs:
                                if run.source == "codex" and (run.job.get("limitPercent") or self.settings["dailyPercent"]):
                                    run.sample_allowance(None)
                    # Explicit API-only work needs a verified account but does not
                    # depend on an included-usage reading. Auto fallback still does.
                    with self.lock:
                        if (self.owner and profile == self.settings['profile'] and not self.closing
                                and any(j['profile'] == profile and j['state'] in PENDING
                                        and api_only(j, self.settings) for j in self.jobs)):
                            self.limits, self.error, self.next_poll = None, str(exc), time.time() + 60
                            self.schedule(profile)
                            continue
                    raise
                self.api.refresh(force=False)
                with self.lock:
                    if self.closing or self.settings['profile'] != profile:
                        continue
                    self.limits, self.checked, self.error = limits, time.time(), ''
                    task_stats.limits(self, self.checked)
                    held = allowance(limits, self.settings['reserve']) != 'available'
                    self.next_poll = self.checked + (60 if held else 180)
                    for w in limits['windows']:
                        if w.get('reset') and w['reset'] > self.checked:
                            self.next_poll = min(self.next_poll, w['reset'] + 3)
                    self.schedule(profile)
            except Exception as exc:
                with self.lock:
                    if profile == self.settings['profile']:
                        self.limits, self.error, self.next_poll = None, str(exc), time.time() + 60
                if client:
                    client.close()
                    client = None

    def checklist_changed(self, job):
        return job.get('continuous') and self.settings['checklists'].get(job['continuous']) != job['approved']

    def schedule(self, profile):
        if self.closing or self.account_changed or profile != self.settings['profile']:
            return
        if self.media or (self.active and self.active.job.get('direct')):
            return
        status = allowance(self.limits, self.settings['reserve'])
        for run in self.runs:
            if run.source == 'codex':
                run.sample_allowance(self.limits)
                if status in ('reserved', 'empty'):
                    run.hold_for_limit('Personal reserve reached.' if status == 'reserved'
                                       else 'Codex allowance exhausted.')
        queue_policy.enforce(self)
        now = time.time()
        self.next_poll = min(self.next_poll, queue_policy.next_check(self.settings, now))
        if not self.settings['enabled']:
            # Drain only affects new turns. Reserve protection must stay live.
            self.poll_active()
            return
        report = self.api.snapshot(self.settings['budget'])
        ready = []
        by_id = {j["id"]: j for j in self.jobs}
        for job in ordered(self.jobs, self.settings):
            if job['profile'] != profile or job['state'] not in PENDING:
                continue
            if reason := task_limits.reached(job):
                self.record(job, "Paused", task_limits.pause(job, reason), True)
                continue
            if self.checklist_changed(job):
                job['state'] = 'Review'
                self.record(job, 'Review', 'Checklist changed. Remove this task and queue the updated list.', True)
                continue
            if status in ('reserved', 'empty'):
                job.update(after=0, stalls=0)
            route = self.route(job, report, by_id)
            if not route.source:
                job.update(state='Waiting', readySource='')
                if job['after'] > time.time():
                    self.next_poll = min(self.next_poll, job['after'])
                if report.get('busy') and (self.settings['budget'] or report.get('connected')):
                    self.next_poll = min(self.next_poll, time.time() + 5)
                continue
            if job['state'] != 'Ready' or job.get('readySource') != route.source:
                job.update(state='Ready', readySource=route.source)
                self._add_event(job, 'Ready', route.reason, True)
                ready.append(job['title'])
            if (len(self.runs) >= self.settings["maxRunning"]
                    or queue_policy.waiting(self, job, route, report, time.time())):
                continue
            source = route.source
            before, events = job.copy(), list(self.events)
            notices = list(self.settings.get("notifications", ()))
            job.update(state='Running', once=False, runs=job['runs'] + 1, source=source)
            task_stats.start(job, self.limits)
            action = 'Resuming' if job['thread'] else 'Starting'
            description = 'Paid API · ' + self.settings['apiModel'] if source == 'api' else 'Codex'
            if source == 'codex' and job.get('selectedModel'):
                description += ' · ' + job['selectedModel']
                if job.get('effort'):
                    description += ' · ' + job['effort']
                if job.get('speed'):
                    description += ' · ' + SPEED_NAMES.get(job['speed'], 'Unavailable speed')
            try:
                self.record(job, action, description + ' · ' + job['folder'], source == 'api')
            except OSError:
                job.clear()
                job.update(before)
                self.events = events
                self.settings["notifications"] = notices
                raise
            self.start_run(Run(self, job, source))
        self.poll_active()
        self.save()
        if ready and self.settings['notify']:
            daemon(self.notifier, "Ready", ready[0] if len(ready) == 1 else f"{len(ready)} tasks ready")

    def poll_active(self):
        for run in self.runs:
            if run.source == 'codex':
                percent = run.job.get("limitPercent") or self.settings["dailyPercent"]
                delay = 10 if percent else (20 if self.settings['reserve'] else 60)
                self.next_poll = min(self.next_poll, time.time() + delay)


class Run:
    def __init__(self, workspace, job, source='codex'):
        from live_control import TurnActivity
        self.activity = TurnActivity()
        self.ws, self.job, self.lock = workspace, job, workspace.lock
        self.source = source
        self.trigger = allowance(workspace.limits, workspace.settings['reserve'])
        self.hold = ''
        self.finished = threading.Event()
        self.cancelled = False
        self.command_rules = {}
        self.remember_payment = False
        self.client = self.helper = self.web_process = None
        self.site = run_checks.Checks(self)
        self.meter = None
        self.post = False
        self.controls = {}
        self.turn = None
        self.chat_rows = []
        self.chat_times = []
        self.completed_items = set()
        self.window_meter = task_limits.WindowMeter(workspace.limits)
        self.usage_mark = None
        self.task_stop = ""
        self.submitting = False
        self.live = ""
        self.worker = None
        self.usage_day = ""

    def append_queue_message(self, role, text):
        self.chat_times.extend([None] * (len(self.chat_rows) - len(self.chat_times)))
        self.chat_rows.append((role, text))
        self.chat_times.append(time.time())

    def enforce_limits(self):
        """Trip the task stop before any reserve, retry or paid fallback can run."""
        if self.job.get("direct") or self.task_stop:
            return
        reason = task_limits.reached(self.job, in_flight=bool(self.meter and self.meter.day))
        if not reason and self.job.get("limitUSD") and self.meter and not self.meter.price:
            reason = "API token prices unavailable. Review the task cost"
        if reason:
            self.task_stop = self.job["limitReason"] = reason
            self.hold_for_limit(reason)
            self.ws.save()

    def sample_allowance(self, limits, *, final=False):
        if (self.job.get("direct") or self.source != "codex" or (self.post and not final)
                or not (self.submitting or self.turn)):
            return
        previous = dict(self.job.get("codexDrops", {}))
        valid = self.window_meter.update(self.job, limits)
        row = queue_policy.ledger(self.ws.settings)
        before = dict(row.get("codexDrops", {}))
        if not valid:
            if self.job.get("limitPercent"):
                self.job["missingAllowance"] = True
            if self.ws.settings["dailyPercent"]:
                row["missingAllowance"] = True
        else:
            self.ws.shared_meter.update(row, limits)
        self.enforce_limits()
        queue_policy.enforce(self.ws)
        if not valid or previous != self.job.get("codexDrops", {}) or before != row.get("codexDrops", {}):
            self.ws.save()

    def use_tokens(self, usage):
        if self.source != "codex" or self.job.get("direct"):
            return
        last = usage.get("last") if isinstance(usage, dict) else None
        totals = usage.get("total") if isinstance(usage, dict) else None
        n = last.get("totalTokens") if isinstance(last, dict) else None
        total = totals.get("totalTokens") if isinstance(totals, dict) else None
        if (type(n) is not int or type(total) is not int or not 0 <= n <= total < 10**14
                or (self.usage_mark is not None and total < self.usage_mark)):
            queue_policy.ledger(self.ws.settings)["missingTokens"] = True
            if self.job.get("limitTokens"):
                self.job["missingTokens"] = True
        elif total != self.usage_mark and n:
            # Total includes prior turns on a resumed thread. Start at the
            # first request's last count, then include gaps between events.
            if self.usage_mark is not None:
                n = max(n, total - self.usage_mark)
            self.usage_mark = total
            self.job["turnTokens"] = self.job.get("turnTokens", 0) + n
            self.job["codexTokens"] = self.job.get("codexTokens", 0) + n
            row = queue_policy.ledger(self.ws.settings)
            row["codexTokens"] = row.get("codexTokens", 0) + n
        self.enforce_limits()
        if self.job.get("boardTask"):
            import roadmap
            roadmap.enforce(self.ws, self.job)
        queue_policy.enforce(self.ws)
        self.ws.save()

    def revoke_controls(self):
        for item in self.ws.approvals.values():
            if item.get('owner', self) is not self:
                continue
            item['cancelled'] = True
            item['allow'] = False
            item['ready'].set()
        if self.helper:
            self.helper.kill()
        if self.web_process:
            self.web_process.kill()

    def cancel(self):
        self.cancelled = True
        self.revoke_controls()
        if self.client:
            daemon(self.client.interrupt, self.job['thread'], self.turn)

    def hold_for_limit(self, reason):
        if self.cancelled or self.hold or self.post:
            return
        self.hold = reason
        self.revoke_controls()
        if self.turn and self.client:
            daemon(self._interrupt_for_limit)

    def _interrupt_for_limit(self):
        # Wait for the real turn/completed notification so a successful turn
        # racing the interrupt is never repeated. A disconnect goes to Review.
        self.client.pause_at_reserve(self.job['thread'], self.turn, self.finished)

    def check(self):
        if self.cancelled or self not in self.ws.runs:
            raise ValueError('Task stopped.')

    def approve(self, label, detail, *, payment=False, command=None, blocks_reader=False):
        key = uuid4().hex
        with self.lock:
            self.check()
            if self.hold:
                return False
            job, ws = self.job, self.ws
            policy = approvals.policy(ws, job)
            rule = approvals.matched(self, command)
            if rule:
                rule.update(uses=rule["uses"] + 1, last=time.time())
                approvals.history(ws, job, "Reused", label, rule)
                ws.record(job, "Reused", label + " · " + rule["scope"] + " · " + rule["digest"][:10])
                return True
            timeout = 110 if payment else policy["timeout"]
            now = time.time()
            item = {'owner': self, 'public': {'id': key, 'jobId': job.get('id', ''), 'title': label, 'detail': detail, 'job': job['title'],
                               'deadline': now + timeout if timeout else 0},
                    'expires': time.monotonic() + timeout if timeout else 0,
                    'allow': False, 'ready': threading.Event(), 'blocksReader': blocks_reader}
            if payment:
                item['public']['payment'] = True
                if job.get('direct') and job.get('payment') == 'api_only':
                    item['public']['canRemember'] = True
            elif command and policy["mode"] == "reviewed":
                item["public"].update(canSaveCommand=True, identity=command["digest"][:10], cwd=command["cwd"])
            ws.approvals[key] = item
            ws.record(job, 'Approval needed', label, True, request=key)
            self.activity.question_wait(self)
        answered = item['ready'].wait(timeout or None)
        with self.lock:
            ws.approvals.pop(key, None)
            self.activity.question_wait(self)
            cancelled = self.cancelled or self.hold or item.get("cancelled") or self not in ws.runs
            accepted = bool(answered and item["allow"] and not cancelled)
            rule = None
            if accepted and command and item.get("scope", "once") != "once":
                if approvals.policy(ws, job)["mode"] == "reviewed":
                    rule = approvals.save_rule(self, command, item["scope"], item["title"])
            if payment:
                self.remember_payment = accepted and item.get('remember', False)
            outcome = 'Cancelled' if cancelled else 'Expired' if not answered else 'Approved' if accepted else 'Denied'
            approvals.history(ws, job, outcome, label, rule)
            note = label + (" · " + rule["scope"] + " · " + rule["digest"][:10] if rule else "")
            ws.record(job, outcome, note)
            self.check()
            return accepted

    def desktop_action(self, action, args):
        if action == run_checks.TOOL:
            return self.site.tool(args)
        if self.site.choice and not self.job['pc']:
            raise ValueError("Desktop tools are off for this task.")
        with self.lock:
            self.check()
            if self.hold:
                raise ValueError(self.hold)
            access = self.ws.access.copy()
            settings = self.ws.settings
            if action not in SPECS or set(args) != set(SPECS[action][1]):
                raise ValueError('Invalid desktop request.')
            if not all(isinstance(x, str) and 0 < len(x) <= 2000 for x in args.values()):
                raise ValueError('Invalid desktop argument.')
            if action == 'approved_apps':
                return {'type': 'text', 'text': json.dumps(settings['apps'] if access['input'] else [],
                                                           ensure_ascii=False)}
            app = args.get('app', '')
            if action == 'screenshot':
                if not access['screen']:
                    raise ValueError('Screenshot sharing is off.')
            elif not access['input'] or app not in settings['apps']:
                raise ValueError('App is outside the approved list.')
            if action in ('click', 'type_text'):
                if not access['input']:
                    raise ValueError('Desktop input is off.')
                target = self.controls.get((app, args['control']))
                if not target:
                    raise ValueError('Inspect the app first.')
                args['expected'] = target
            label = f'{action} {app}'.strip()
            if 'expected' in args:
                label += ' · ' + args['expected']['role'] + ' ' + args['expected']['name']
        if action != 'inspect_app' or settings['mode'] == 'ask':
            details = json.dumps(args, ensure_ascii=False, indent=2) if args else (
                'Choose the area to share. The selected image will be sent to Codex.')
            if not self.approve(label, details):
                raise ValueError('Desktop action declined.')
        result = helper(action, args, self)
        with self.lock:
            self.check()
            if action == 'inspect_app':
                self.controls = {(app, item['control']): item for item in result}
            elif action in ('click', 'type_text'):
                self.controls.clear()
            self.ws.record(self.job, 'Desktop', label)
        if action == 'screenshot':
            return result
        return {'type': 'text', 'text': json.dumps(result, ensure_ascii=False)}

    @contextmanager
    def desktop_server(self):
        if not self.job['pc'] and not self.site.choice:
            yield None
        elif WINDOWS:
            from multiprocessing.connection import Listener
            address = r'\\.\pipe\CustomCodex-' + uuid4().hex
            with Listener(address=address, family='AF_PIPE') as server:
                daemon(self.listen, server)
                yield address
        else:
            with tempfile.TemporaryDirectory(prefix='cc-', dir='/tmp') as tmp, socket.socket(socket.AF_UNIX) as server:
                address = str(Path(tmp) / 'pc.sock')
                server.bind(address)
                server.listen()
                daemon(self.listen, server)
                yield address

    def listen(self, server):
        if not WINDOWS:
            server.settimeout(1)
        while self in self.ws.runs and not self.cancelled:
            try:
                conn = server.accept() if WINDOWS else server.accept()[0]
            except socket.timeout:
                continue
            except OSError:
                return
            with conn:
                try:
                    if WINDOWS:
                        if not conn.poll(10):
                            continue
                        request = conn.recv_bytes(32000)
                    else:
                        conn.settimeout(10)
                        with conn.makefile('rb') as stream:
                            request = stream.readline(32000)
                    action, args = json.loads(request)
                    reply = {'content': [self.desktop_action(action, args)]}
                except Exception as exc:
                    reply = {'isError': True, 'content': [{'type': 'text', 'text': str(exc)}]}
                    with self.lock:
                        if self in self.ws.runs:
                            self.ws.record(self.job, 'Desktop unavailable', str(exc))
                try:
                    if WINDOWS:
                        conn.send_bytes(json.dumps(reply).encode())
                    else:
                        conn.sendall(json.dumps(reply).encode() + b'\n')
                except OSError:
                    pass

    def request(self, msg):
        method, params = msg['method'], msg.get('params', {})
        if method == 'item/tool/requestUserInput':
            from live_control import ask
            return ask(self, msg)
        if method in ('item/commandExecution/requestApproval', 'item/fileChange/requestApproval'):
            label = 'Command outside sandbox' if 'commandExecution' in method else 'File changes outside workspace'
            detail = json.dumps(params, indent=2, ensure_ascii=False)
            identity = approvals.command_identity(self, params) if 'commandExecution' in method else None
            if identity:
                detail = (params["command"] + "\n\nWorking folder\n" + params["cwd"] +
                          ("\n\nReason\n" + str(params["reason"]) if params.get("reason") else "") +
                          "\n\nFull request\n" + detail)
            allowed = self.job.get("chatMode") not in READ_ONLY and self.approve(
                label, detail, command=identity, blocks_reader=True)
            result = {'decision': 'accept' if allowed else 'decline'}
        elif method == 'item/permissions/requestApproval':
            result = {'permissions': {}}
        elif method == 'mcpServer/elicitation/request':
            # Only route our own tool requests to desktop_action, where the
            # actual target, selected permissions and user decision are checked.
            meta = params.get('_meta') or {}
            local = (not self.cancelled and not self.hold
                     and params.get('threadId') == self.job['thread']
                     and params.get('serverName') == 'custom_pc'
                     and meta.get('codex_approval_kind') == 'mcp_tool_call'
                     and ((self.job['pc'] and meta.get('tool_name') in SPECS)
                          or (self.site.choice and meta.get('tool_name') == run_checks.TOOL)))
            result = {'action': 'accept' if local else 'decline', 'content': {} if local else None}
        else:
            self.client.send({'id': msg['id'], 'error': {'code': -32601, 'message': 'Unsupported request'}})
            with self.lock:
                self.ws.record(self.job, 'Unsupported request', method)
            return
        self.client.send({'id': msg['id'], 'result': result})

    def tools(self, address):
        if not self.site.choice:
            return address
        return address, "both" if self.job["pc"] else "browser"

    def starting_payment(self):
        if self.source=="api":
            self.meter = project_spend.Meter(self.ws,self.job,self.ws.settings["apiModel"])
            self.meter.begin()

    def finish_turn(self):
        state, note = self.watch()
        with self.lock:
            self.check()
            self.post = True
            if self.meter:
                self.meter.finish(state == 'Done')
            read_final = (self.source == "codex" and (self.job.get("limitPercent") or self.ws.settings["dailyPercent"])
                          and not self.hold and not self.job.get("direct"))
        if read_final:
            # Recheck the account before allowing a short checklist item to
            # queue another turn. Never race the interrupt RPC on this client.
            try:
                final = self.client.limits()
            except Exception:
                final = None
            with self.lock:
                self.sample_allowance(final, final=True)
        return self.site.finish(state, note)

    def checklist_prompt(self):
        job = self.job
        if self.ws.checklist_changed(job):
            raise ValueError('Checklist changed. Review the updated list.')
        pending = next(((i,s) for i,s in enumerate(job['approved']) if s['status'] != 'completed'), None)
        if pending is None:
            raise ValueError("This checklist is complete. Review the saved follow-up before starting again.")
        self.index, step = pending
        self.marker = 'CHECKLIST_DONE_' + uuid4().hex
        self.reply = ''
        return (job['prompt'] + '\n\nContinuous development. Work only on the current checklist item '
                f'{self.index + 1} of {len(job["approved"])} this turn.\n' + step['step']
                + '\nCheck existing work before changing files. Respect all approval boundaries. '
                'Report the changes and verification. Only if this item is complete and verified, '
                'end the final reply with this exact line by itself: ' + self.marker +
                '\nIf blocked, unverified or awaiting input, explain and stop without the marker.')

    def advance_checklist(self):
        job = self.job
        if self.ws.checklist_changed(job):
            return 'Review', 'Checklist changed during work. Review the result and queue the updated list.'
        if self.site.choice and not self.site.verified:
            return 'Review', 'The browser did not verify this item.'
        lines = self.reply.strip().splitlines()
        if len(lines) < 2 or lines[-1].strip() != self.marker:
            return 'Review', 'Item completion was not confirmed. Check the last response before retrying.'
        steps = deepcopy(job['approved'])
        steps[self.index]['status'] = 'completed'
        self.ws.settings['checklists'][job['continuous']] = steps
        job.update(approved=deepcopy(steps), sent=False, stalls=0, after=0)
        job.pop('fixes',None)
        left = sum(s['status'] != 'completed' for s in steps)
        if not left:
            return 'Done', 'Checklist complete.'
        return 'Queued', f'Item {self.index + 1} complete. {left} remaining.'

    def watch(self):
        last_error = {}
        while True:
            msg = self.client.events.get()
            self.check()
            if msg is None:
                raise ValueError('Codex disconnected. Check the last turn before continuing.')
            if 'id' in msg:
                self.request(msg)
                continue
            method, p = msg['method'], msg.get('params', {})
            if method == 'local/steerReply':
                with self.lock:
                    self.activity.receive(self, p)
                continue
            if method == 'account/rateLimits/updated':
                with self.lock:
                    if observed := task_limits.event_limits(p):
                        self.sample_allowance(observed)
                    self.ws.next_poll = min(self.ws.next_poll, max(time.time(), self.ws.checked + 4))
                    self.ws.wake.set()
                continue
            if p.get('threadId') != self.job['thread']:
                continue
            with self.lock:
                same_turn = p.get('turnId') == self.turn
                if method == 'serverRequest/resolved' and (same_turn or not p.get('turnId')):
                    self.activity.resolve(self, p.get('requestId'))
                if same_turn:
                    task_stats.action(self.job)
                    self.activity.observe(method, p, self.job.get('testCommand'))
                if method == 'thread/tokenUsage/updated' and same_turn:
                    usage = p.get('tokenUsage', {})
                    if self.meter:
                        self.meter.update(usage)
                        if not self.job.get("direct") and not self.meter.valid:
                            queue_policy.ledger(self.ws.settings)["missingCost"] = True
                            queue_policy.enforce(self.ws)
                            self.ws.save()
                        if self.job.get("limitUSD") and not self.meter.valid:
                            self.meter.finish(False)
                        self.enforce_limits()
                    else:
                        self.use_tokens(usage)
                item = p.get('item', {})
                if same_turn and method in ('item/started','item/completed'):
                    task_control.observe(self.job, item, method == 'item/completed')
                if method == 'turn/plan/updated' and p.get('turnId') == self.turn and not self.job.get('direct'):
                    self.job['plan'] = self.activity.plan
                    self.job['modified'] = time.time()
                    self.ws.save()
                if p.get('turnId') and not same_turn:
                    continue
                if method == 'item/agentMessage/delta':
                    self.live = (self.live + p.get('delta', ''))[-20000:]
                if method == 'item/completed' and item.get('type') == 'agentMessage':
                    ident = item.get('id')
                    if ident and ident in self.completed_items:
                        continue
                    if ident:
                        self.completed_items.add(ident)
                    if (self.job.get('continuous') and p.get('turnId') == self.turn
                            and item.get('phase') in (None, 'final_answer')):
                        self.reply = item.get('text') or ''
                    text = item.get('text') or ''
                    if self.job.get('boardTask') and same_turn and item.get('phase') in (None, 'final_answer'):
                        # Keep the true final line for the board's completion check.
                        self.job['boardReply'] = (text if len(text) <= 12000 else
                            text[:7900] + '\n[Excerpt · see full reply in Chat]\n' + text[-4000:])
                    if self.job.get('continuous') and text.rstrip().endswith(self.marker):
                        text = text.rstrip().removesuffix(self.marker).rstrip()
                    if text and not self.job.get("direct"):
                        self.append_queue_message("Codex", text)
                    self.ws.record(self.job, 'Codex', text)
                    self.live = ''
                if method == 'item/started' and item.get('type') == 'webSearch' and self.job.get('direct'):
                    self.ws.record(self.job, 'Action', 'Searching the web · ' + (item.get('query') or ''))
                if method == 'item/started' and item.get('type') in ('commandExecution','fileChange','mcpToolCall'):
                    if not self.job.get('direct'):
                        self.job['actionCount'] = self.job.get('actionCount', 0) + 1
                    self.ws.record(self.job, 'Action', item.get('command') or item.get('tool') or item['type'])
                if method == 'error':
                    last_error = p.get('error') or {}
                if method == 'turn/completed' and p['turn']['id'] == self.turn:
                    turn = p['turn']
                    if turn['status'] == 'completed':
                        return 'Done', 'Codex completed the turn.'
                    if self.hold and turn['status'] == 'interrupted':
                        return 'Waiting', self.hold
                    err = turn.get('error') or last_error
                    if self.source == 'codex' and err.get('codexErrorInfo') in ('usageLimitExceeded', 'rateLimitExceeded'):
                        return 'Waiting', err.get('message') or 'Allowance exhausted.'
                    return 'Review', err.get('message') or 'Turn ' + turn['status']

    def execute(self):
        job, ws = self.job, self.ws
        state, message = 'Review', 'Check the last turn.'
        busy = False
        try:
            with self.desktop_server() as address:
                if str(Path(job['folder']).resolve(strict=True)) != job['folder']:
                    raise ValueError('Project folder moved.')
                with self.lock:
                    self.check()
                    model = ws.settings['apiModel'] if self.source == 'api' else None
                    self.client = Codex(job['profile'], self.tools(address), paid_model=model)
                self.client.initialize(inventory=True)
                if ws.owner and self.source != 'api' and not matches(self.client, ws.owner):
                    ws.lose_account(job['profile'])
                    raise ValueError('The selected Codex account changed.')
                if self.source == 'api':
                    self.client.authenticate_paid(ws._project_key)
                elif self.client.account_type() != 'chatgpt':
                    raise ValueError('Select a profile signed in with ChatGPT for Codex usage.')
                if self.source == "api" and job.get("fixPending"):
                    if not self.approve("Approve one paid fix and retest?",
                            "One repair turn can charge your API key. Model  ·  " + model + "\n" + job["folder"] +
                            "\n\n" + job.get("webReport","")[:1600], payment=True):
                        raise ValueError("Paid repair declined. No API request sent.")
                if ws.owner:
                    recovery.snapshot(ws, "Before run " + str(job["runs"]))
                self.site.prepare()
                with self.lock:
                    self.check()
                    opening = shared_chat.start_params(ws, job) if job.get("sharedChat") else job
                thread = self.client.start(opening, job['pc'])
                with self.lock:
                    self.check()
                    job.pop('manualTurn', None)
                    if job.get("sharedChat"):
                        shared_chat.bind(ws, job, thread)
                    elif not job.get('thread') and job.get("queueProject"):
                        job['thread'] = thread
                        inventory.link_queue_chat(ws.settings, job)
                        ws.save()
                        ws.reflect_queue_chat(job)
                    job['thread'] = thread
                    route = ws.route(job)
                    # Authentication and resuming a thread may take time. Recheck
                    # the decision before the first request that can incur a charge.
                    stale = self.source == 'api' and not api_only(job, ws.settings) and (
                        not 0 <= time.time() - ws.checked <= 45 or any(
                        ws.checked < (w.get('reset') or 0) <= time.time()
                        for w in (ws.limits or {}).get('windows', [])))
                    model_changed = self.source == 'api' and model != ws.settings['apiModel']
                    if self.hold or route.source != self.source or stale or model_changed:
                        self.hold = self.hold or 'Rechecking allowance and project settings.'
                        state, message = 'Waiting', self.hold
                        return
                    if self.source == 'codex' and self.client.run_model:
                        job['codexModel'] = self.client.run_model
                    job['lastSource'] = self.source
                    extra = task_control.guidance(job)
                    prompt = self.checklist_prompt() if job.get('continuous') else job['prompt']
                    if job.get("followUpOnly") and not job.get("continuous"):
                        if not (job.get("instructions") or job["sent"]):
                            raise ValueError("The follow-up is empty. Review the next instructions in Task settings.")
                        prompt = ("The previous task is complete. Work only on the follow-up in this conversation. "
                                  "Do not repeat the original request or redo completed steps.")
                    if job.get('boardTask'):
                        import roadmap
                        prompt = roadmap.prompt(ws, job)
                    if extra:
                        prompt = extra.strip() + '\n\n' + prompt
                    if job.get('testRepairPending'):
                        job['testRepairs'] = job.get('testRepairs', 0) + 1
                        job['includedRepair'] = True
                        job.pop('testRepairPending')
                    if job.get('fixPending'):
                        prompt = run_checks.repair(job) + '\n\n' + prompt
                    if job['sent']:
                        prompt = RETRY + prompt
                    elif job.get("movedWork"):
                        prompt = ("This task moved between local profiles. Its earlier conversation is separate. "
                                  "Check existing work first, preserve completed steps and ask if context is missing. "
                                  "Do not repeat a previous external action.\n\n" + prompt)
                    job['sent'] = True
                    ws.record(job, 'Session', thread)
                    # Compute queue context at dispatch. Never put notes in the durable job or event log.
                    guide = release_plan.data(ws.settings, job).get("instructions","")
                    params = turn_params(dict(job, memory=memory_context(ws, job), projectGuide=guide), thread, prompt, self.source)
                    queue_policy.begin(self)
                    self.starting_payment()
                    ws.save()
                    self.window_meter = task_limits.WindowMeter(ws.limits)
                    self.submitting = True
                    if job.get('fixPending'):
                        # Count a dispatched request even if the transport never returns an acknowledgement.
                        job['fixes'] = job.get('fixes', 0) + 1
                        ws.save()
                result = self.client.call('turn/start', params)
                with self.lock:
                    self.turn = result['turn']['id']
                    job.update(lastTurn=self.turn, updated=None, plan=[])
                    self.append_queue_message("You · Paid API" if self.source == "api" else "You", prompt)
                    ws.catalog_revision += 1
                    ws.scan.set()
                    job.pop('instructions', None)
                    ws.save()
                    if self.hold:
                        daemon(self._interrupt_for_limit)
                state, message = self.finish_turn()
        except ChatInUse as exc:
            busy, message = True, str(exc)
        except Exception as exc:
            message = str(exc)
            if self.source == 'codex' and ('usage limit' in message.lower() or 'rate limit exceeded' in message.lower()):
                state = 'Waiting'
        finally:
            self.finished.set()
            if self.client:
                self.client.close()
            with self.lock:
                self.activity.close(self)
                if busy:
                    # A completed turn can still be held by the original client. No
                    # prompt was submitted. A retry always requires a new manual click.
                    job.update(waitForRelease=True, runs=job['runs'] - 1, once=False)
                    state = 'Waiting'
                if self.cancelled:
                    state, message = 'Paused', 'Turn stopped. Check work already performed before continuing.'
                if job.pop("fixPending",False) and state != "Done":
                    job["webFailed"] = True
                    if state not in ("Paused","Review"):
                        state, message = "Review", "Repair stopped. Review the report before retrying. " + message
                # A repair interrupted at the reserve must never become a paid
                # fallback on the next poll. Keep it included until the attempt ends.
                if state != "Waiting":
                    job.pop("includedRepair", None)
                if job.get("testCommand"):
                    state, message = task_control.gate(job, state, message)
                    ws.record(job, "Project test", job.get("testResult", "No result"))
                if state == 'Done' and job.get('continuous'):
                    state, message = self.advance_checklist()
                if self.source == 'api' and state == 'Review' and not self.post:
                    message = 'Paid API stopped. Check the key, model and thread before retrying. ' + re.sub(
                        r'sk-[A-Za-z0-9_-]+', '[hidden]', message)
                if state == 'Waiting' and not self.hold and not busy:
                    job['stalls'] += 1
                    job['after'] = time.time() + 300 * job['stalls']
                    if job['stalls'] >= job.get('maxFailures', 3):
                        state = 'Review'
                        message = 'Repeated limit errors despite available allowance. ' + message
                state, message = task_control.boundary(ws, job, state, message)
                if (self.source == "codex" and self.submitting and job.get("limitTokens")
                        and self.usage_mark is None):
                    job["missingTokens"] = True
                reason = self.task_stop or task_limits.reached(job)
                if reason:
                    pause = task_limits.pause(job, reason, completed=state == "Done")
                    state, message = "Paused", pause + (" " + message if message != reason else "")
                if job.get('boardTask'):
                    import roadmap
                    state, message = roadmap.finish(ws, job, state, message)
                ws.chat.finish_queue(self)
                task_stats.stop(job, state, message)
                job['state'] = state
                if job.get("unattended") or job.get("reportEnabled"):
                    job["lastReport"] = task_stats.report(job, ws.events)[:40000]
                queue_policy.finish(self)
                ws.end_run(self)
                queue_policy.enforce(ws)
                ws.catalog_revision += 1
                ws.scan.set()
                if self.source == 'api' and self.turn:
                    ws.refresh_paid_usage()
                ws.refresh = ws.reload_threads = True
                ws.record(job, state, message, True)
                ws.wake.set()

class DirectRun(Run):
    """Reuse the same workspace sandbox, approvals and event stream without a queue job."""

    def _policy(self):
        return self.ws.chat.payment_policy(self.job['payment'])

    def _route(self):
        self.check()
        if self.ws.chat.ident != self.job['id'] or self.ws.closing or self.ws.account_changed:
            raise ValueError('The chat or account changed. Select it again.')
        if self.ws.chat.held():
            raise ValueError(self.ws.chat.held())
        route = self.ws.route(self.job)
        if not route.source:
            raise ValueError(route.reason)
        if ((self.job.get('afterReply') or self.job.get('compact')) and
                (route.source != 'codex' or allowance(self.ws.limits, self.ws.settings['reserve']) != 'available')):
            raise ValueError('The included allowance is at or below reserve. Review before retrying.')
        return route.source

    def _check_approval(self, policy):
        if self._route() != 'api' or self._policy() != policy:
            raise ValueError('Allowance or payment settings changed. Review and resend.')
        if not api_only(self.job, self.ws.settings):
            now = time.time()
            if (not 0 <= now - self.ws.checked <= 45 or any(
                    self.ws.checked < (w.get('reset') or 0) <= now for w in self.ws.limits['windows'])):
                raise ValueError('The allowance check expired. Review and resend.')

    def _paid_client(self, address):
        """Ask only when the fresh allowance check actually selects a paid turn."""
        ws, job = self.ws, self.job
        with self.lock:
            policy = self._policy()
            reuse = job['payment'] == 'api_only' and ws.chat.can_reuse_payment()
            model = ws.settings['apiModel']
            report = ws.api.snapshot(ws.settings['budget'])
            if job['payment'] == 'api':
                reason = 'You selected Paid API for this message, even if included usage is available.'
            elif api_only(job, ws.settings):
                reason = 'Paid API only is selected. Each message can incur charges.'
            elif self.trigger == 'reserved':
                reason = f"Codex reached your {ws.settings['reserve']}% reserve."
            else:
                reason = 'Included Codex allowance is exhausted.'
            budget = (f"Reported monthly allowance left   ${report['left']:,.2f}"
                      if 'left' in report else "No monthly spending cap is available in the app.")
            detail = (reason + '\n\nAPI model   ' + model + '\nFolder   ' + job['folder'] +
                      '\n' + budget + '\n\nYour project key will be billed for this turn. It can include '
                      'chat history, project context and tool calls. Cost reports may lag. A single turn '
                      'can exceed the remaining budget.\n\nMode   ' + job.get('chatMode', 'development').title() +
                      (' · Live web search may incur charges.' if job.get('chatMode') == 'research' else '') +
                      ('\nSaved notes   ' + ', '.join(job['memory']) if job.get('memory') else '') +
                      ('\nIncludes a synced conversation excerpt.' if job.get('imported') else '') +
                      '\n\nMessage\n' + visible_prompt(job))
        if not reuse and not self.approve('Use paid API for this message?', detail, payment=True):
            raise ValueError('Paid API use declined or expired.')
        self.check()
        if ws.owner and not matches(self.client, ws.owner):
            ws.lose_account(job['profile'])
            raise ValueError('The signed-in account changed.')
        limits = None if api_only(job, ws.settings) else self.client.limits()
        with self.lock:
            if limits is not None:
                ws.limits, ws.checked, ws.error = limits, time.time(), ''
            self._check_approval(policy)
            ws.chat.note = 'Opening paid API chat…'
        # Keep the normal ChatGPT login untouched and use the same isolated
        # per-turn API client as the paid queue.
        self.client.close()
        with self.lock:
            self._check_approval(policy)
            self.client = Codex(job['profile'], self.tools(address), paid_model=model)
        self.client.initialize(inventory=True)
        with self.lock:
            self._check_approval(policy)
            project_key = ws._project_key
        self.client.authenticate_paid(project_key)
        return policy

    def execute(self):
        ws, job = self.ws, self.job
        result, note = 'Review', 'Check the conversation before trying again.'
        compacting = bool(job.get("compact"))
        requested = False
        try:
            with self.desktop_server() as address:
                if project_folder(job['folder']) != job['folder']:
                    raise ValueError('The working folder moved.')
                with self.lock:
                    self.check()
                    self.client = Codex(job['profile'], self.tools(address))
                # The server gates thread/start.projectId behind the same capability as project/list.
                self.client.initialize(inventory=True)
                if ws.owner and not matches(self.client, ws.owner):
                    ws.lose_account(job['profile'])
                    return
                if self.client.account_type() != 'chatgpt':
                    raise ValueError('Use a profile signed in with ChatGPT for direct messages.')
                limits = None if api_only(job, ws.settings) else self.client.limits()
                with self.lock:
                    self.check()
                    if limits is None and not api_only(job, ws.settings):
                        raise ValueError('The folder rule changed. Review your message and resend.')
                    if limits is not None:
                        ws.limits, ws.checked, ws.error = limits, time.time(), ''
                    self.source = ws.chat.source = self._route()
                    self.trigger = allowance(limits, ws.settings['reserve'])
                    ws.chat.note = 'Opening chat…'
                policy = self._paid_client(address) if self.source == 'api' else None
                self.check()
                self.site.prepare()
                thread = self.client.start(job, job['pc'])
                with self.lock:
                    self.check()
                    if policy:
                        self._check_approval(policy)
                    elif self._route() != 'codex':
                        raise ValueError('Allowance changed. Review and resend.')
                    if job['thread'] and thread != job['thread']:
                        raise ValueError('The conversation changed. Reload the chat.')
                    job['thread'] = thread
                    ws.chat.thread = thread
                    ws.chat.note = 'Compacting conversation…' if compacting else 'Sending…'
                    self.starting_payment()
                    requested = True
                if compacting:
                    turn = self.client.compact(thread)
                else:
                    start = self.client.call('turn/start', turn_params(job, thread, visible_prompt(job), self.source))
                    turn = start['turn']['id']
                with self.lock:
                    self.turn = turn
                    self.check()
                    job['sent'] = True
                    ws.chat.pending = ''
                    ws.chat.last, ws.chat.updated = self.turn, None
                    ws.chat.tail_rows = None
                    ws.chat.tail_size = 0
                    if not compacting:
                        ws.chat.append_message('You · Paid API' if self.source == 'api' else 'You', visible_prompt(job))
                        ws.chat.note = 'Working…'
                result, note = self.finish_turn()
        except ChatInUse:
            note = 'Close the finished chat in the other Codex window and try again.'
        except Exception as exc:
            note = str(exc) or 'Codex disconnected. Reload the conversation.'
        finally:
            self.finished.set()
            if self.client:
                self.client.close()
            with self.lock:
                self.activity.close(self)
                if self.cancelled:
                    note = 'Reply stopped. Check any changes before continuing.'
                if ws.chat.ident == job['id']:
                    ws.chat.pending = ''
                    if requested and not job['sent']:
                        # The server may have accepted a turn before the connection dropped.
                        ws.chat.thread = job['thread']
                        ws.chat.failed = True
                        note = ('Compaction status unknown. Reload before retrying.' if compacting else
                                'Message status unknown. Reload the conversation before resending.')
                    elif not requested and not compacting:
                        ws.chat.unsent = job['prompt']
                        note = 'Not sent · ' + note
                    if ws.live:
                        ws.chat.append_message('Codex · partial', ws.live)
                    ws.chat.note = '' if result == 'Done' else re.sub(r'sk-[A-Za-z0-9_-]+', '[hidden]', note)[:700]
                    ws.chat.busy = False
                    if job["sent"]:
                        ws.chat.ready = True
                    if result == 'Done' and compacting:
                        ws.chat.note = ('Context compacted.' if self.activity.compacted
                                        else 'Turn ended without a confirmed compaction event.')
                    elif result == 'Done':
                        if (self.remember_payment and job['payment'] == 'api_only' and not self.cancelled
                                and ws.chat.thread == job['thread'] and self._policy() == policy):
                            ws.chat.paid_approval = (job['thread'], policy)
                        ws.sync.completed(job['id'])
                ws.end_run(self)
                if not ws.closing and not ws.account_changed:
                    if self.activity.after:
                        from live_control import finish_deferred
                        finish_deferred(self, result)
                    if self.source == 'api' and requested:
                        ws.refresh_paid_usage()
                    ws.scan.set()
                    ws.refresh = True
                    ws.wake.set()
