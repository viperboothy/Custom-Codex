"""Opt-in, ordered queue tasks in one fresh Codex thread.

A batch shares conversation history only. Each task still owns its request,
allowance, checks, approvals and result. Only the normal scheduler may send it.
"""
from copy import deepcopy
from uuid import uuid4

import inventory
from routing import project_rule, task_payment


def model(job):
    return [job.get(k) or "" for k in ("selectedModel", "effort", "speed")]


def check_edit(job, changes):
    """A single member cannot change the context reviewed for the entire group."""
    if part := job.get("sharedChat"):
        edited = dict(job, **changes)
        if (edited.get("pc") or edited.get("webCheck") or edited.get("continuous")
                or task_payment(edited) != "project" or model(edited) != part["model"]):
            raise ValueError("Keep the shared chat model and Codex only settings. "
                             "Leave the shared chat first to use different tools or a different model.")


def reserved(ws, profile, thread):
    return bool(thread) and any(j.get("sharedChat") and j["thread"] == thread and
                                j["profile"] == profile and j["state"] != "Done" for j in ws.jobs)


def scope_problem(job, settings, project):
    profile = settings["profile"]
    if job.get("teamWorkers"):
        return "A team requires separate chats. Review the team or choose one agent first."
    if (job["profile"] != profile or not project or not project.startswith(profile + "/")
            or project in settings.get("hiddenProjects", ())
            or job.get("projectId") and project != profile + "/project/" + job["projectId"]):
        return "Choose a visible project in the current profile."
    if (task_payment(job) != "project"
            or project_rule(settings, profile, job["folder"])["fallback"] != "never"):
        return "Shared chats require the Codex only folder rule."
    if job.get("boardTask") or job.get("continuous") or job.get("chatMode"):
        return "Roadmap, agent and continuous tasks keep their own chats."
    if job.get("pc") or job.get("webCheck"):
        return "Tasks with desktop or browser tools keep their own chats."
    return ""


def unavailable(jobs, settings, completed, folders):
    """Explain compatibility for both the visible review and the locked commit."""
    if len(jobs) < 2:
        return "Select at least two new tasks."
    first = jobs[0]
    project = first.get("queueOwner") or first.get("queueProject")
    later = {job["id"] for job in jobs}
    satisfied = set(completed)
    for job in jobs:
        if job.get("sharedChat"):
            return "Already linked tasks will keep their shared chat."
        if job.get("thread") or job.get("sent") or job.get("runs") or job.get("lastTurn"):
            return "Only tasks with no previous run or chat can share a new chat."
        if (job.get("queueOwner") or job.get("queueProject")) != project or job["folder"] != first["folder"]:
            return "Choose tasks in one project and working folder."
        if reason := scope_problem(job, settings, project):
            return reason
        if model(job) != model(first):
            return "Choose tasks with matching model, effort and speed."
        if later.intersection(job.get("dependsOn", ())):
            return "Put prerequisites before their dependent tasks."
        if not satisfied.issuperset(job.get("dependsOn", ())):
            return "Finish prerequisites outside this selection before sharing a chat."
        later.remove(job["id"])
        satisfied.add(job["id"])
    if first["folder"] not in folders:
        return "Refresh the project and check its working folder before sharing."
    return ""


def link(ws, jobs):
    """Link only the reviewed copies. The caller saves the whole selection at once."""
    project = jobs[0].get("queueProject") or ""
    completed = {j["id"] for j in ws.jobs if j["profile"] == ws.settings["profile"] and j["state"] == "Done"}
    if why := unavailable(jobs, ws.settings, completed, inventory.project_folders(ws, project)):
        raise ValueError(why)
    batch, after = uuid4().hex, ""
    for n, job in enumerate(jobs, 1):
        job["sharedChat"] = dict(batch=batch, project=project, position=n, after=after, model=model(job))
        after = job["id"]


def validate(jobs):
    """Reject corrupt links on load, including mixed profiles, loops and crossed threads."""
    indexed = {j["id"]: j for j in jobs}
    batches, threads, seen = {}, {}, set()
    for job in jobs:
        if "sharedChat" not in job:
            continue
        part = job["sharedChat"]
        batch, position, project = part["batch"], part["position"], part["project"]
        if (not isinstance(batch, str) or not batch or type(position) is not int or position < 1
                or (batch, position) in seen or not isinstance(part["after"], str) or part["after"] == job["id"]
                or bool(part["after"]) != (position > 1) or not isinstance(project, str)
                or not project.startswith(job["profile"] + "/") or not isinstance(part["model"], list)
                or len(part["model"]) != 3 or not all(isinstance(s, str) for s in part["model"])):
            raise ValueError("Invalid shared chat link.")
        seen.add((batch, position))
        scope = (project, job["profile"], job["folder"], job["thread"], part["model"])
        if batches.setdefault(batch, scope) != scope:
            raise ValueError("Shared task context changed.")
        if job["thread"] and threads.setdefault((job["profile"], job["thread"]), batch) != batch:
            raise ValueError("Two shared groups cannot use the same thread.")
        if position > 1 and (job["state"] != "Done" or part["after"] in indexed):
            prior = indexed.get(part["after"], {}).get("sharedChat", {})
            if prior.get("batch") != batch or prior.get("position") != position - 1:
                raise ValueError("Invalid shared chat order.")


def waiting_for(previous):
    return "Waiting for " + previous["title"] + " · " + previous["state"] + " · shared chat"


def hold(ws, job, by_id=None):
    """Recheck the scope before dispatch and again just before submitting a prompt."""
    part = job["sharedChat"]
    project = part["project"]
    if why := scope_problem(job, ws.settings, project):
        return why
    if job.get("queueProject") != project or job["folder"] not in inventory.project_folders(ws, project):
        return "Shared chat project or folder unavailable · refresh Projects"
    if model(job) != part["model"]:
        return "Restore the shared chat model or leave the shared chat"
    thread = job["thread"]
    if not thread and (job.get("sent") or job.get("lastTurn")):
        return "Shared conversation missing · review this task before continuing"
    if thread:
        profile = job["profile"]
        ref = project.removeprefix(profile + "/").removeprefix("project/")
        linked = ws.settings.get("threadProjects", {}).get(profile, {}).get(thread)
        if linked != ref or thread in ws.settings.get("linkedChatProjects", {}).get(profile, {}):
            return "Restore this chat to its original project before continuing"
    if not part["after"]:
        return ""
    previous = ((by_id if by_id is not None else {j["id"]: j for j in ws.jobs}).get(part["after"]))
    if not previous or previous.get("sharedChat", {}).get("batch") != part["batch"]:
        return "Previous shared chat task missing · review the selection"
    if previous["state"] != "Done":
        return waiting_for(previous)
    if not thread or previous["thread"] != thread or not previous.get("lastTurn"):
        return "Previous shared chat turn is unavailable · review the task"
    return ""


def recover_history(state, recent):
    """A queue restore cannot undo messages already sent in the same conversation."""
    for job in state["jobs"]:
        latest = recent.get(job["id"])
        if not latest or not latest.get("thread") or not (latest.get("sharedChat") or job.get("sharedChat")):
            continue
        # Never silently make an independent task join a different conversation.
        if (not job.get("sharedChat") or job["sharedChat"] != latest.get("sharedChat")
                or job["thread"] not in ("", latest["thread"])
                or any(job[k] != latest[k] for k in ("folder", "profile", "prompt"))):
            raise ValueError("The shared chat links changed. Restore a more recent queue copy.")
        if not job["thread"]:
            job["thread"] = latest["thread"]
            inventory.link_queue_chat(state["settings"], job)
        if latest["runs"] >= job["runs"] and latest.get("sent"):
            for key in ("runs", "sent", "lastTurn", "lastSource", "outcome", "limitComplete", "limitReason",
                        "testResult", "testFailed", "modified", "endedAt", "runtime"):
                if key in latest:
                    job[key] = latest[key]
            if latest["state"] == "Done":
                job["state"] = "Done"
    validate(state["jobs"])


def start_params(ws, job):
    """Use the prior task's confirmed turn only for the initial resume check."""
    if why := hold(ws, job):
        raise ValueError(why)
    after = job["sharedChat"]["after"]
    if after and not job.get("lastTurn"):
        previous = next(j for j in ws.jobs if j["id"] == after)
        return dict(job, lastTurn=previous["lastTurn"])
    return job.copy()


def bind(ws, job, thread):
    """Reserve the new thread for all remaining members before the first message."""
    if job["thread"]:
        if thread != job["thread"]:
            raise ValueError("The shared conversation changed. No request was sent.")
        return
    profile = job["profile"]
    if (not thread or job["sharedChat"]["after"]
            or any(j["thread"] == thread and j["profile"] == profile for j in ws.jobs)
            or any(t["id"] == thread for t in ws.catalog.get(profile, {}).get("threads", ()))):
        raise ValueError("Could not confirm a new shared conversation.")
    batch = job["sharedChat"]["batch"]
    members = [j for j in ws.jobs if j.get("sharedChat", {}).get("batch") == batch]
    previous = ws.settings
    try:
        ws.settings = deepcopy(previous)
        for member in members:
            member["thread"] = thread
        if not inventory.link_queue_chat(ws.settings, job):
            raise ValueError("Could not link the new chat to its project.")
        ws.save()
    except Exception:
        for member in members:
            member["thread"] = ""
        ws.settings = previous
        raise
    ws.reflect_queue_chat(job)


def leave(ws, job, expected):
    part = job.get("sharedChat")
    if not part or expected != part or job["profile"] != ws.settings["profile"]:
        raise ValueError("The shared task changed. Review it in Queue.")
    rest = [j for j in ws.jobs if j.get("sharedChat", {}).get("batch") == part["batch"]
            and j["sharedChat"]["position"] >= part["position"]]
    if any(j.get("sent") or j.get("lastTurn") or j.get("ownerHold")
           or j["state"] in ("Done", "Running") for j in rest):
        raise ValueError("Only unsent, unlocked tasks can leave a shared chat.")
    copies, events = [(j, j.copy()) for j in rest], ws.events.copy()
    try:
        for item in rest:
            item.pop("sharedChat")
            item.update(thread="", updated=None, once=False, auto=False, unattended=False, state="Paused",
                        editVersion=item.get("editVersion", 0)+1)
            ws._add_event(item, "Queue", "Left shared chat. Paused for a separate manual start.")
        ws.save()
    except Exception:
        for item, before in copies:
            item.clear()
            item.update(before)
        ws.events = events
        raise
    ws.refresh = True
    ws.wake.set()
