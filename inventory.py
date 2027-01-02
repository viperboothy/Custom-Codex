"""Read-only Codex project index, explicit work items and per-folder routing rules."""
from collections import Counter, defaultdict
import os
from pathlib import Path
import re
import time

from accounts import matches
from codex_bridge import Codex, RpcError, turn_still_open
from routing import project_rule

CHECKBOX = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+\[([xX ])\]\s+(.+)$")
GOALS = {"active": "In progress", "paused": "Paused", "blocked": "Blocked",
         "usageLimited": "Waiting for allowance", "budgetLimited": "Budget reached",
         "complete": "Goal complete"}
TURN = {"completed": "Last turn finished", "failed": "Failed", "interrupted": "Interrupted",
        "inProgress": "In progress"}


def clean_text(text, size=250):
    return " ".join(str(text or "").split())[:size]


def timestamp(value):
    if type(value) not in (int, float) or value <= 0:
        return 0
    return int(value / 1000 if value > 100000000000 else value)


def canonical(raw):
    if not raw or not isinstance(raw, str) or "\0" in raw:
        return ""
    try:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            return ""
        return str(path.resolve())
    except (OSError, ValueError, RuntimeError):
        return ""


def checklist(text):
    """Only count explicit Markdown boxes outside code fences."""
    steps = []
    block = False
    for line in text.splitlines():
        if line.lstrip().startswith(("\x60\x60\x60", "~~~")):
            block = not block
            continue
        match = CHECKBOX.match(line)
        if match and not block:
            steps.append({"step": clean_text(match[2], 500),
                          "status": "completed" if match[1].lower() == "x" else "pending"})
    return steps


def turn_details(client, thread):
    """Use a short display summary without retrieving command output or inline pictures."""
    result = {}
    try:
        data = client.call("thread/turns/list", {"threadId": thread["id"], "limit": 1,
                           "itemsView": "summary", "sortDirection": "desc", "deferImages": True})["data"]
        turn = data[0] if data else {}
        result["turn"] = turn.get("status", "")
        result["lastTurn"] = turn.get("id", "")
        if turn_still_open(turn):
            result["active"] = True
            result["turn"] = "inProgress"
        for item in turn.get("items", []):
            if item.get("type") == "userMessage":
                request = " ".join(x.get("text", "") for x in item.get("content", [])
                                   if x.get("type") == "text")
                result["request"] = request.strip()[:2000]
            if item.get("type") == "agentMessage" and item.get("text"):
                reply = item["text"].strip()
                result["reply"] = reply[:4500]
                result["checklist"] = checklist(reply)
        err = turn.get("error") or {}
        if err.get("codexErrorInfo") in ("usageLimitExceeded", "rateLimitExceeded"):
            result["limited"] = True
    except RpcError:
        result["historyError"] = True
    if not thread.get("archived"):
        try:
            goal = client.call("thread/goal/get", {"threadId": thread["id"]}).get("goal")
            if goal:
                result["goal"] = {"objective": clean_text(goal.get("objective"), 2000),
                                  "status": goal.get("status"),
                                  "updated": timestamp(goal.get("updatedAt"))}
        except RpcError:
            result["goalError"] = True
    return result


def fetch(profile, owner, cache, include_archived, closing, publish, attach):
    """Stream a project list first, then add the most recent thread summaries."""
    client = Codex(profile)
    attach(client)
    try:
        if closing():
            return
        client.initialize(inventory=True)
        if owner and not matches(client, owner):
            publish(None)
            return
        warning = ""
        try:
            models = client.models()
        except (RpcError, TypeError, KeyError, AttributeError, ValueError):
            models = {}
        try:
            defaults = client.model_defaults() if models else {}
        except (RpcError, TypeError, KeyError, AttributeError, ValueError):
            defaults = {}
        try:
            projects = client.projects()
        except RpcError:
            projects = []
            warning = "Codex could not list saved projects. Showing manually added projects."
        threads = client.threads()
        if include_archived:
            try:
                threads += client.threads(archived=True)
            except RpcError:
                warning = "Archived chats could not be loaded."
        unique = {}
        for thread in threads:
            thread["profile"] = profile
            thread["cwd"] = canonical(thread["cwd"])
            thread["updated"] = timestamp(thread.get("updated"))
            thread["title"] = clean_text(thread["title"], 170)
            unique.setdefault(thread["id"], thread)
        threads = list(unique.values())
        pending = []
        for t in threads:
            key = (profile, t["id"], t["updated"], t["archived"])
            saved = cache.get(key)
            if saved and time.monotonic() - saved[0] < 180 and not t["active"]:
                t.update(saved[1])
            elif not t["archived"]:
                pending.append((key, t))

        def update(busy):
            if not closing():
                if owner and not matches(client, owner):
                    publish(None)
                    return False
                publish({"projects": projects, "threads": [t.copy() for t in threads], "models": models,
                         "modelDefaults": defaults,
                         "loading": busy, "warning": warning})
                return True
            return False

        if not update(bool(pending)):
            return
        since = time.monotonic()
        for key, thread in pending:
            if closing():
                return
            details = turn_details(client, thread)
            thread.update(details)
            if not (thread["active"] or details.get("historyError") or details.get("goalError")):
                cache[key] = (time.monotonic(), details)
            if time.monotonic() - since > 1.5:
                if not update(True):
                    return
                since = time.monotonic()
        if pending:
            update(False)
        keep = {(profile, t["id"], t["updated"], t["archived"]) for t in threads}
        for key in list(cache):
            if key[0] == profile and key not in keep:
                cache.pop(key)
    finally:
        attach(None)
        client.close()


def empty_row(profile, ident, title, roots, kind, updated=0):
    return dict(key=profile + "/" + ident, name=title, profile=profile, roots=roots, kind=kind,
                updated=updated, jobs=[], threads=[], folders=list(roots))


def assignment(row):
    """Local folder references are never Codex project IDs."""
    if not row:
        return ""
    if row.get("projectId"):
        return row["projectId"]
    return "folder/" + row["roots"][0] if row.get("tracked") else ""


def project_roots(projects):
    """Only a project's own roots can imply membership for a different chat."""
    by_root = defaultdict(list)
    for row in projects:
        if assignment(row):
            for root in row["roots"]:
                by_root[os.path.normcase(root)].append(row)
    return by_root


def folder_project(folder, by_root):
    if folder:
        for path in (Path(folder), *Path(folder).parents):
            matches = by_root.get(os.path.normcase(str(path)))
            if matches:
                return matches[0] if len(matches) == 1 else None
    return None


def indexed_rows(profile, catalog, settings, jobs):
    """Preserve named projects even with no chats. Assign by ID, then deepest unique root."""
    rows = {}
    overrides = settings.get("threadProjects", {}).get(profile, {})
    for data in catalog.get("projects", []):
        roots = list(dict.fromkeys(filter(None, (canonical(x.get("path")) for x in data.get("roots", [])))))
        ident = str(data["id"])
        updated = timestamp(data.get("recencyAt") or data.get("updatedAt") or data.get("createdAt"))
        row = empty_row(profile, "project/" + ident, clean_text(data["name"]) or "Untitled project",
                        roots, "project", updated)
        row.update(projectId=ident, projectVersion=timestamp(data.get("updatedAt")))
        rows[ident] = row
    # Pre-index deliberately tracked folders, even before the first chat. A nested
    # folder must win over its parent. Don't duplicate a named project's exact root.
    named = project_roots(rows.values())
    for folder in settings.get("addedProjects", {}).get(profile, ()):
        if not folder or os.path.normcase(folder) in named:
            continue
        ident = "folder/" + folder
        display = settings.get("localNames", {}).get(profile, {}).get(folder)
        row = empty_row(profile, ident, display or Path(folder).name or folder, [folder], "folder")
        row["tracked"] = True
        rows[ident] = row
    by_folder = project_roots(rows.values())

    def locate(folder, project=None, infer=True):
        row = rows.get(project)
        if not row and infer:
            row = folder_project(folder, by_folder)
        if not row:
            # Keep explicitly unlinked conversations out of a tracked folder's
            # project, even if the original working directory is that exact root.
            ident = ("folder/" if infer else "unlinked/") + folder
            row = rows.setdefault(ident, empty_row(profile, ident,
                    (Path(folder).name or folder) if folder else "Chats without a folder",
                    [folder] if folder else [], "folder"))
        if folder and folder not in row["folders"]:
            row["folders"].append(folder)
        return row

    assigned = {}
    for t in catalog.get("threads", []):
        thread = dict(t)
        if thread["id"] in overrides:
            thread["project"] = overrides[thread["id"]]
        # Empty is an explicit unlink. A later folder scan must not undo it.
        cleared = thread["id"] in settings.get("codexUnlinks", {}).get(profile, {}) and not thread.get("project")
        row = locate(thread["cwd"], thread.get("project"), infer=thread["id"] not in overrides and not cleared)
        assigned[thread["id"]] = row
        row["threads"].append(thread)
        row["updated"] = max(row["updated"], t["updated"], (t.get("goal") or {}).get("updated", 0))
    for job in jobs:
        if job["profile"] == profile:
            row = assigned.get(job.get("thread"))
            if not row and job.get("continuous"):
                row = next((r for r in rows.values() if r["key"] == job["continuous"]), None)
            row = row or locate(job["folder"], job.get("projectId"))
            row["jobs"].append(job)
            row["updated"] = max(row["updated"], timestamp(job.get("modified")))
            if job["folder"] not in row["folders"]:
                row["folders"].append(job["folder"])
    for folder in settings.get("projects", {}).get(profile, {}):
        if not any(folder in row["folders"] for row in rows.values()):
            locate(folder)
    counts = Counter(p for row in rows.values() for p in row["folders"])
    for row in rows.values():
        row["shared"] = [p for p in row["folders"] if counts[p] > 1]
        row["rules"] = {p: project_rule(settings, profile, p) for p in row["folders"]}
        for prop in ("priority", "fallback"):
            values = {rule[prop] for rule in row["rules"].values()}
            row[prop] = values.pop() if len(values) == 1 else "mixed" if values else ""
        row["threads"].sort(key=lambda t: (t.get("archived", False), -t["updated"]))
        summarize(row, settings.get("checklists", {}).get(row["key"], []))
        yield row


def summarize(row, manual):
    """Each progress count names its evidence. Finished turns alone imply no project total."""
    jobs = row["jobs"]
    sessions = [t for t in row["threads"] if not t.get("archived")]
    goals = [t["goal"] for t in sessions if t.get("goal")]
    newest = sessions[0] if sessions else {}
    running = next((job for job in jobs if job["state"] == "Running"), None)
    # A goal marked active can be idle. Only an executing task or live turn lights up a row.
    live_chat = any(t.get("active") for t in sessions)
    row["inProgress"] = running is not None or live_chat
    focused = running or next((j for j in jobs if j["state"] != "Done"), jobs[0] if jobs else {})
    plan = focused.get("plan") or []
    evidence = []
    for label, steps in (("My checklist", manual), ("Task plan", plan),
                         ("Latest reply", newest.get("checklist", []))):
        if steps:
            evidence.append((label, [(s["step"], s["status"] == "completed") for s in steps]))
    if jobs:
        from task_stats import task_complete
        evidence.append(("Queue tasks", [(j["title"], task_complete(j)) for j in jobs]))
    if goals:
        evidence.append(("Codex goals", [(g["objective"], g["status"] == "complete") for g in goals]))
    row["evidence"] = evidence
    row["manual"] = manual
    row["progress"] = None
    if evidence:
        label, steps = evidence[0]
        row["progress"] = (sum(done for _, done in steps), len(steps), label)
    pending = [step for _, items in evidence for step, done in items if not done]
    for t in sessions:
        if t.get("turn") in ("failed", "interrupted") and not any(
                (j["profile"], j["thread"]) == chat_key(row["profile"], t) for j in jobs):
            pending.append("Review " + TURN[t["turn"]].lower() + " turn · " + (t.get("request") or t["title"]))
    row["remaining"] = list(dict.fromkeys(pending))
    if focused and focused["state"] != "Done":
        row["status"] = "Queued for later" if focused["state"] == "Staged" else focused["state"]
    elif live_chat:
        row["status"] = "In progress"
    elif goals:
        row["status"] = next((GOALS.get(g["status"], "Goal recorded") for g in goals
                              if g["status"] != "complete"), "Goals complete")
    elif newest.get("limited"):
        row["status"] = "Limit reached"
    elif newest.get("turn") in ("failed", "interrupted"):
        row["status"] = TURN[newest["turn"]]
    elif pending:
        row["status"] = "To do"
    elif jobs:
        row["status"] = "Queue complete"
    elif evidence:
        row["status"] = "Checklist complete"
    elif sessions:
        row["status"] = TURN.get(newest.get("turn"), "No task data")
    elif row["threads"]:
        row["status"] = "Archived chats"
    else:
        row["status"] = "No local chats"
    row["next"] = clean_text(pending[0], 220) if pending else (
        "No open tracked items" if evidence else "No checklist or goal recorded")


def chat_key(profile, thread):
    """A thread ID is only unique within the profile that owns it."""
    return (thread.get("profile", profile), thread["id"])


def link_queue_chat(settings, job):
    """Store the local chat choice in the same transaction as the queue link.

    A project in another profile is a dashboard reference only. Its ID must
    never be sent to the source profile, published as a native edit or used
    to grant a different folder access to tools or funds.
    """
    key, thread, profile = job.get("queueProject"), job.get("thread"), job["profile"]
    if not key or not thread:
        return False
    own = settings.setdefault("threadProjects", {})
    cross = settings.setdefault("linkedChatProjects", {})
    if key.startswith(profile + "/"):
        ref = key[len(profile)+1:]
        if not ref.startswith(("project/", "folder/")):
            return False
        own.setdefault(profile, {})[thread] = ref.removeprefix("project/")
        cross.get(profile, {}).pop(thread, None)
    else:
        cross.setdefault(profile, {})[thread] = key
        own.get(profile, {}).pop(thread, None)
    settings.get("codexUnlinks", {}).get(profile, {}).pop(thread, None)
    return True


def migrate_queue_chats(settings, jobs):
    """Carry forward unambiguous 3.0.1 links once. Keep deliberate chat edits."""
    if "linkedChatProjects" in settings:
        return
    settings["linkedChatProjects"] = {}
    candidates = {}
    for j in jobs:
        if j.get("queueProject") and j.get("thread"):
            pair = j["profile"], j["thread"]
            candidates.setdefault(pair, {})[j["queueProject"]] = j
    for (profile, thread), choices in candidates.items():
        if len(choices) == 1 and not any(thread in settings.get(field, {}).get(profile, {})
                                         for field in ("threadProjects", "codexUnlinks")):
            link_queue_chat(settings, next(iter(choices.values())))


def folder_index(profile, catalog, settings, jobs):
    inferred = [j for j in jobs if "queueProject" not in j]
    return {r["key"]: frozenset(r["folders"])
            for r in indexed_rows(profile, catalog, settings, inferred) if assignment(r)}


def project_folders(ws, key):
    """Use the dashboard's current folder membership, never the task's own project link."""
    profile = ws.settings["profile"]
    catalog = ws.catalog.get(profile)
    if not catalog or not key.startswith(profile + "/") or key in ws.settings["hiddenProjects"]:
        return ()
    # Workspace publishes catalog snapshots and increments catalog_revision for local
    # chat edits. A newly tracked folder or an inferred queue row can also change
    # project membership. Share one index across every route in the monitor and UI.
    stamp = (profile, ws.catalog_revision, id(catalog), len(catalog.get("projects", ())),
             len(catalog.get("threads", ())), tuple(ws.settings["addedProjects"].get(profile, ())), len(ws.jobs))
    prior, folders = getattr(ws, "_project_folders", (None, {}))
    if stamp != prior:
        folders = folder_index(profile, catalog, ws.settings, ws.jobs)
        ws._project_folders = stamp, folders
    return folders.get(key, ())


def queue_owners(projects):
    """Resolve dashboard membership before hiding projects, including inferred links."""
    return {(j["profile"], j["id"]): p for p in projects if assignment(p) for j in p["jobs"]}


def project_rows(view):
    """Compose the local dashboard after resolving the real chat and folder owners.

    A task can have its own dashboard link, including to a different connected
    profile. Keep these out of folder access, billing, synced briefs and chat IDs.
    Missing means follow the original chat/folder. Empty is an explicit unlink.
    """
    index = view.get("catalog", {})
    rows = []
    jobs = view["jobs"]
    inferred = [j for j in jobs if "queueProject" not in j]
    for profile, catalog in index.items():
        rows.extend(indexed_rows(profile, catalog, view["settings"], inferred))
    targets = {p["key"]: p for p in rows if assignment(p)}
    changed = set()
    links = view["settings"].get("linkedChatProjects", {})
    by_thread = {}
    # Move only the display copy of the conversation. Folder policies and
    # native membership remain scoped to their original profile.
    if links and view.get("connectedProfiles", False):
        moves = []
        for row in rows:
            profile = row["profile"]
            mapping = links.get(profile, {})
            if not mapping:
                continue
            keep = []
            for t in row["threads"]:
                dest = targets.get(mapping.get(t["id"]))
                if dest and dest["profile"] != profile:
                    moves.append((dest, dict(t, profile=profile)))
                    by_thread[profile, t["id"]] = dest
                    changed.add(row["key"])
                else:
                    keep.append(t)
            row["threads"] = keep
        for dest, t in moves:
            dest["threads"].append(t)
            dest["updated"] = max(dest["updated"], timestamp(t.get("updated")))
            changed.add(dest["key"])
        for row in rows:
            for job in list(row["jobs"]):
                dest = by_thread.get((job["profile"], job.get("thread")))
                if dest and dest is not row and not job.get("continuous"):
                    row["jobs"].remove(job)
                    dest["jobs"].append(job)
                    changed.update((row["key"], dest["key"]))
    for job in jobs:
        row = targets.get(job.get("queueProject"))
        if not row or job["profile"] not in index:
            continue
        row["jobs"].append(job)
        row["updated"] = max(row["updated"], timestamp(job.get("modified")))
        changed.add(row["key"])
    from task_archive import is_archived
    for row in rows:
        # Resolve folder, chat and explicit links before separating old work.
        archived = [j for j in row["jobs"] if is_archived(j)]
        if archived:
            row["archivedJobs"] = archived
            row["jobs"] = [j for j in row["jobs"] if not is_archived(j)]
            changed.add(row["key"])
        if row["key"] in changed:
            row["threads"].sort(key=lambda t: (t.get("archived", False), -t["updated"]))
            summarize(row, row["manual"])
    return sorted(rows, key=lambda r: (r["kind"] == "folder", -r["updated"], r["name"].casefold()))
