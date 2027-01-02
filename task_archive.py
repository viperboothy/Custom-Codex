"""Project work cycles. Archived tasks remain completed prerequisites in the local queue."""
import time

import inventory
import task_control
import task_stats


STALE = "The tasks or their project changed. Reopen the archive and check your selection."


def eligible(job):
    return (task_stats.task_complete(job) and not any(job.get(k) for k in (
        "nextSettings", "ownerHold", "reviewTeam", "teamWorkers", "testRepairPending", "fixPending",
        "waitingSince", "limitReason", "boardPending")))


def is_archived(job):
    mark = job.get("taskArchive")
    return (isinstance(mark, dict) and type(mark.get("run")) is int and mark["run"] == job["runs"]
            and type(mark.get("at")) in (int, float) and 0 < mark["at"] < float("inf")
            and isinstance(mark.get("reply"), str) and len(mark["reply"]) <= 32000 and eligible(job))


def token(job):
    return (job["id"], job["profile"], *task_control.revision(job), job.get("taskArchive", {}).get("at"))


def reply_for(job, events):
    """Use the exact task and run even when several tasks share a conversation."""
    for event in reversed(events):
        if (event.get("job") == job["id"] and event.get("run") == job["runs"]
                and event.get("kind") == "Codex" and isinstance(event.get("text"), str)
                and event["text"].strip()):
            return event["text"]
    saved = job.get("archivedReply", {})
    if (isinstance(saved, dict) and saved.get("id") == job["id"] and saved.get("run") == job["runs"]
            and isinstance(saved.get("text"), str)):
        return saved["text"][:32000]
    return job["taskArchive"]["reply"] if is_archived(job) else ""


def save(ws, data):
    """Revalidate the entire selection under Workspace.lock. No scheduling or chat changes."""
    restoring = data["op"] == "restore_tasks"
    key, selection = data.get("key"), data.get("selection")
    profile = ws.settings["profile"]
    if not isinstance(selection, (list, tuple)) or not selection:
        raise ValueError("Choose at least one task.")
    if restoring and key == "":
        # Global history also reaches tasks whose project was removed or hidden.
        members = ws.jobs
    else:
        ws.queue_target(profile, key)
        rows = inventory.project_rows(dict(settings=ws.settings, jobs=ws.jobs, catalog=ws.catalog,
                                           connectedProfiles=bool(ws.owner)))
        row = next((r for r in rows if r["key"] == key and inventory.assignment(r)), None)
        if not row:
            raise ValueError(STALE)
        members = row.get("archivedJobs" if restoring else "jobs", ())
    available = {j["id"]: j for j in members if j["profile"] == profile}
    live = {r.job["id"] for r in ws.runs}
    edits = []
    for item in selection:
        if not isinstance(item, (list, tuple)) or not item or not isinstance(item[0], str):
            raise ValueError(STALE)
        job = available.pop(item[0], None)
        if (not job or job["id"] in live or tuple(item) != token(job) or not eligible(job)
                or is_archived(job) != restoring):
            raise ValueError(STALE)
        edits.append((job, job.copy()))
    at = time.time()
    try:
        for job, _ in edits:
            if restoring:
                mark = job.pop("taskArchive")
                if mark["reply"]:
                    # Restore the saved result even after the rolling activity log expires.
                    job["archivedReply"] = dict(id=job["id"], run=mark["run"], text=mark["reply"])
            else:
                job["taskArchive"] = dict(run=job["runs"], at=at, reply=reply_for(job, ws.events)[:32000])
                job.pop("archivedReply", None)
            job["editVersion"] = job.get("editVersion", 0) + 1
        ws.save()
    except Exception:
        for job, before in edits:
            job.clear()
            job.update(before)
        raise
    ws.refresh = True
