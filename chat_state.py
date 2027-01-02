"""On-device timers, optional text drafts and sidebar state, separate from queue backups."""
import json
from pathlib import Path
from hashlib import sha256
from time import time

from locations import atomic_json


def account_file(ws, suffix):
    return ws.file.with_name(ws.file.stem + "." + suffix + ".json")


def read_map(path, size=8*1024*1024):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > size:
            return {}
        data = json.loads(path.read_bytes())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def key_id(profile, key):
    return sha256(json.dumps([profile, key]).encode()).hexdigest()


def group_titles(projects):
    """Disambiguate same-named projects without exposing full paths in the list."""
    by_name = {}
    for p in projects:
        by_name.setdefault((p["profile"], p["name"].casefold()), []).append(p)
    titles = {}
    for projects in by_name.values():
        if len(projects) < 2:
            continue
        used = {}
        for project in sorted(projects, key=lambda p: p["key"]):
            folder = Path(project["roots"][0]).name if project["roots"] else ""
            label = project["name"] + (" · " + folder if folder else "")
            n = used[label] = used.get(label, 0) + 1
            titles[project["key"]] = label if n == 1 else f"{label} ({n})"
    return titles


def task_order(job):
    """Presentation only. The queue order is not the history of a shared chat."""
    state = job["state"]
    recent = job.get("endedAt") if state == "Done" else job.get("modified")
    return (state == "Running", state != "Done",
            recent or job.get("modified") or job.get("startedAt") or 0)


def task_status(job):
    from task_stats import display_status
    if job["state"] == "Running" and job.get("waitingSince"):
        return "Approval needed"
    status, _ = display_status(job)
    return job.get("waitReason") if status == job["state"] and job.get("waitReason") else status


def thread_tasks(jobs):
    from task_archive import is_archived
    current = {}
    for job in jobs:
        if job.get("thread") and not is_archived(job):
            key = job["profile"], job["thread"]
            if key not in current or task_order(job) > task_order(current[key]):
                current[key] = job
    return current


def thread_statuses(jobs):
    return {key: task_status(job) for key, job in thread_tasks(jobs).items()}


def load_drafts(ws, profile):
    if not ws.settings.get("persistDrafts"):
        return {}
    drafts = {}
    for ident, entry in read_map(account_file(ws, "drafts")).items():
        if not isinstance(entry, dict) or entry.get("profile") != profile:
            continue
        key, text = entry.get("key"), entry.get("text")
        if isinstance(key, list) and len(key) == 3 and key[0] == "new" and all(isinstance(x, str) for x in key):
            key = tuple(key)
        elif not isinstance(key, str) or not key:
            continue
        if ident == key_id(profile, key) and isinstance(text, str) and 0 < len(text) <= 30000:
            drafts[key] = text
    return drafts


def write_drafts(ws, profile, drafts):
    path = account_file(ws, "drafts")
    if not ws.settings.get("persistDrafts"):
        path.unlink(missing_ok=True)
        return
    data = read_map(path)
    others = {k: d for k, d in data.items() if isinstance(d, dict) and d.get("profile") != profile}
    for key, text in drafts.items():
        # Never include attachment bytes, generated secrets, imported copies or paid approvals.
        if (not text or not key or (isinstance(key, tuple) and key[0] != "new")):
            continue
        if len(text) > 30000:
            raise ValueError("A draft exceeds 30,000 characters. Shorten it to save drafts on disk.")
        others[key_id(profile, key)] = dict(profile=profile, key=key, text=text)
    if len(json.dumps(others)) > 8*1024*1024:
        raise ValueError("Saved drafts are full. Discard unused drafts before quitting.")
    if others:
        atomic_json(path, others)
    else:
        path.unlink(missing_ok=True)


def forget_threads(ws, profile, threads):
    threads = set(threads)
    for cache in (getattr(ws, "recent_turns", {}), getattr(ws, "held_followups", {})):
        for key in list(cache):
            if key[0] == profile and key[2] in threads:
                cache.pop(key)
    for kind in ("drafts", "seen", "timing"):
        path = account_file(ws, kind)
        data = read_map(path)
        changed = False
        for thread in threads:
            changed |= data.pop(key_id(profile, thread), None) is not None
        if changed:
            atomic_json(path, data)


TIMING_LIMIT = 2048


def _digest(value):
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def _valid_timing(record):
    if not isinstance(record, dict) or record.keys() != {"turn", "start", "end", "wait"}:
        return False
    start, end, wait = record["start"], record["end"], record["wait"]
    return (_digest(record["turn"])
            and all(type(n) in (float, int) for n in (start, end, wait))
            and 0 < start <= end < 10**10 and 0 <= wait <= end-start)


def save_timing(ws, job, turn, ended, waited):
    """Keep only the latest local turn per thread. Called under the workspace lock."""
    if not job.get("thread") or not turn or ws.account_changed or ws.closing:
        return
    profile = job["profile"]
    record = dict(turn=key_id(profile, turn), start=job.get("startedAt"), end=ended, wait=waited)
    if not _valid_timing(record):
        return
    path = account_file(ws, "timing")
    if path.is_symlink():
        return
    cache = {k: r for k, r in read_map(path, 1024*1024).items() if _digest(k) and _valid_timing(r)}
    key = key_id(profile, job["thread"])
    cache.pop(key, None)
    cache[key] = record
    atomic_json(path, dict(list(cache.items())[-TIMING_LIMIT:]))


def load_timing(ws, profile, thread, turn):
    if not thread or not turn or not getattr(ws, "file", None):
        return
    data = read_map(account_file(ws, "timing"), 1024*1024)
    record = data.get(key_id(profile, thread))
    if _valid_timing(record) and record["turn"] == key_id(profile, turn):
        return record["start"], record["end"], record["wait"]


class ReadState:
    """Only a newer completed turn is unread. First discovery is a baseline."""
    def __init__(self, ws):
        self.path = account_file(ws, "seen")
        self.seen = read_map(self.path)
        self.dirty = False
        self.unread = set()

    def observe(self, threads, profile, current):
        self.unread.clear()
        for item in threads:
            if not item.get("id") or item.get("active") or item.get("archived"):
                continue
            owner = item.get("profile", profile)
            thread = item["id"]
            key = key_id(owner, thread)
            token = item.get("lastTurn")
            if not token or item.get("historyError"):
                continue
            if key not in self.seen or (owner, thread) == current:
                if self.seen.get(key) != token:
                    self.seen[key] = token
                    self.dirty = True
            elif self.seen[key] != token:
                self.unread.add((owner, thread))

    def flush(self):
        if self.dirty:
            self.seen = dict(list(self.seen.items())[-10000:])
            atomic_json(self.path, self.seen)
            self.dirty = False
