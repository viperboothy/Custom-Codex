"""Local queue preferences. A worker count is a request for review, never consent to delegate."""
import inventory
import models
import queue_policy
import roadmap
from routing import project_rule, task_payment


REVIEW = "Review the team or choose one agent before starting this task."
STALE = "The project, selection or task settings changed. Review the batch again."


def empty():
    return dict(model="", effort="", speed="", workers=1)


def read(settings, key):
    return settings.get("batchDefaults", {}).get(key, empty()).copy()


def check_workers(n):
    if type(n) is not int or not 1 <= n <= roadmap.MAX_TEAM:
        raise ValueError("Choose a single agent or 2–8 workers.")


def check_fields(values):
    if not isinstance(values, dict) or values.keys() != empty().keys():
        raise ValueError("Review the batch defaults.")
    check_workers(values["workers"])
    if (not all(isinstance(values[k], str) and (not values[k] or models.valid_id(values[k]))
                for k in ("model", "effort"))
            or not isinstance(values["speed"], str) or values["speed"] not in models.SPEED_NAMES
            or (not values["model"] and (values["speed"] or values["effort"]))):
        raise ValueError("Review the Codex model, effort and speed.")


def validate(settings, jobs):
    saved = settings.get("batchDefaults", {})
    if not isinstance(saved, dict):
        raise ValueError("Invalid batch defaults.")
    for key, values in saved.items():
        if not isinstance(key, str) or not key.partition("/")[2].startswith(("project/", "folder/")):
            raise ValueError("Invalid project for batch defaults.")
        check_fields(values)
    for job in jobs:
        if "teamWorkers" in job:
            check_workers(job["teamWorkers"])
            restored = job["state"] == "Review" and job.get("recovered") is True and not job.get("auto")
            if (job["teamWorkers"] == 1 or (job["state"] not in ("Staged", "Paused") and not restored)
                    or job.get("once")
                    or job.get("boardTask") or job.get("sharedChat") or job.get("reviewTeam")):
                raise ValueError(REVIEW)


def owner_rows(ws, jobs):
    view = dict(settings=ws.settings, jobs=jobs, catalog=ws.catalog, connectedProfiles=bool(ws.owner))
    return inventory.queue_owners(inventory.project_rows(view))


def skip(job, settings):
    """Expose the same reasons in the task picker and at commit time."""
    if job["profile"] != settings["profile"] or job["state"] in ("Done","Running"):
        return queue_policy.selection_hold(job,settings["profile"])
    if task_payment(job) == "api_only" or project_rule(settings, job["profile"], job["folder"])["fallback"] == "api_only":
        return "Paid API only"
    if job.get("boardTask") or job.get("reviewTeam"):
        return "Existing roadmap or team"
    if job.get("sharedChat"):
        return "Shared chat settings"
    if job.get("once"):
        return "Run already requested"
    if job.get("runs") or job.get("sent") or job.get("lastTurn") or job.get("movedWork"):
        return "Already started"
    # A new automatic task can be updated while it is still waiting. The workspace lock and
    # review token prevent racing a scheduler that has already picked it up.
    return queue_policy.selection_hold(dict(job, auto=False), settings["profile"])


def team_problem(ws, job, project, workers):
    if job.get("thread") or job.get("continuous"):
        return "Existing chats and checklists need individual team review"
    if (not project or project["key"] in ws.settings.get("hiddenProjects",())
            or project["profile"] != job["profile"] or job["folder"] not in project["folders"]
            or job.get("projectId") not in (None, project.get("projectId"))):
        return "The working folder belongs to another project"
    if 0 < job.get("limitTokens", 0) < workers + 2:
        return "The task token limit is too low for these workers and two lead turns"
    return roadmap.split_hold(ws, dict(job, state="Staged", once=False))


def edit_workers(ws,job,count):
    """Keep a one-task override separate from the future project preference."""
    check_workers(count)
    if count > 1:
        row = owner_rows(ws,ws.jobs).get((job["profile"],job["id"]))
        if reason := skip(job, ws.settings) or team_problem(ws, job, row, count):
            raise ValueError(reason + ". Choose one agent or review this task separately.")
    set_workers(job,count)


def set_workers(job, workers):
    if workers == 1:
        job.pop("teamWorkers", None)
        return
    # Hold even an Auto task. Removing a preference must never restore a pending start.
    job.update(teamWorkers=workers, state="Staged", once=False)


def prepare(ws, job, data, project=None):
    """Called after payment and folder validation. Explicit choices win, including Auto."""
    profile = job["profile"]
    if task_payment(job) == "api_only" or data.get("fallback", project_rule(
            ws.settings,profile,job["folder"])["fallback"]) == "api_only":
        return
    if project is not None:
        # A reviewed roadmap owns its steps, delegation, and individual model overrides.
        # Split tasks instead carry the source task's choice, including explicit Auto.
        return
    check_workers(data.get("workers",1))
    if not ws.settings.get("batchDefaults") and data.get("workers",1)==1:
        return
    row = owner_rows(ws, [*ws.jobs, job]).get((profile,job["id"]))
    if not row or row["profile"] != profile or row["key"] in ws.settings["hiddenProjects"]:
        if data.get("workers", 1) != 1:
            raise ValueError("Choose a visible project for this team.")
        return
    saved = read(ws.settings, row["key"])
    if not any(k in data for k in ("model","speed","effort")) and saved["model"]:
        job.update(ws.model_choice(saved["model"],saved["effort"],saved["speed"]))
    workers = data.get("workers",saved["workers"])
    check_workers(workers)
    if workers > 1:
        if reason := team_problem(ws, job, row, workers):
            if "workers" in data:
                raise ValueError(reason + ". Choose one agent for this task.")
            return
        set_workers(job,workers)


def save(ws, data):
    """One locked transaction for the named project and exactly the reviewed subset."""
    key, values = data["key"], data["values"]
    future, tokens = data["future"], data["selection"]
    if type(future) is not bool or not isinstance(tokens,(list,tuple)) or not (future or tokens):
        raise ValueError("Choose at least one current task or save defaults for future tasks.")
    profile = ws.settings["profile"]
    row = ws.queue_target(profile,key)
    if row["profile"] != profile or read(ws.settings,key) != data.get("previous"):
        raise ValueError(STALE)
    check_fields(values)
    ws.model_choice(values["model"],values["effort"],values["speed"])
    members = owner_rows(ws,ws.jobs)
    available = {j["id"]:j for j in ws.jobs}
    edits = []
    for token in tokens:
        if not isinstance(token,(list,tuple)) or not token or not isinstance(token[0],str):
            raise ValueError(STALE)
        job = available.pop(token[0],None)
        if (not job or members.get((profile,job["id"]),{}).get("key") != key
                or tuple(token) != queue_policy.selection_token(job,ws.settings,owner=key)
                or skip(job,ws.settings)):
            raise ValueError(STALE)
        new = dict(job,editVersion=job.get("editVersion",0)+1)
        for field,option in (("selectedModel","model"),("effort","effort"),("speed","speed")):
            if values[option]:
                new[field] = values[option]
            else:
                new.pop(field,None)
        if values["workers"] > 1 and (reason := team_problem(ws, job, row, values["workers"])):
            raise ValueError(reason)
        set_workers(new,values["workers"])
        edits.append((job,job.copy(),new))
    previous,events = ws.settings,list(ws.events)
    try:
        if future:
            preferences = previous.get("batchDefaults",{}).copy()
            if values == empty():
                preferences.pop(key,None)
            else:
                preferences[key] = values.copy()
            ws.settings = dict(previous,batchDefaults=preferences)
        for job, _, new in edits:
            job.clear()
            job.update(new)
        note = "Future tasks and " if future else ""
        ws.record(None,"Batch defaults",f"{row['name']} · {note}{len(edits)} current task(s)")
    except Exception:
        ws.settings, ws.events = previous, events
        for job, old, _ in edits:
            job.clear()
            job.update(old)
        raise
    ws.refresh = True
    ws.wake.set()
