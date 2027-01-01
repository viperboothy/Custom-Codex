"""Account-local dispatch rules. One clock, ledger and scheduler for every queue worker."""
import os
import sys
import time

import project_spend
import task_limits
from routing import PENDING, project_rule, task_payment

MAX_RUNNING = 8
DEFAULTS = dict(maxRunning=1, quiet=False, quietStart=22*60, quietEnd=7*60,
                dailyTokens=0, dailyPercent=0, dailyUSD=0)


def options(settings, changes=None):
    data = {key: settings.get(key, value) for key, value in DEFAULTS.items()}
    if changes is not None:
        data.update({key: changes[key] for key in DEFAULTS if key in changes})
    if type(data["maxRunning"]) is not int or not 1 <= data["maxRunning"] <= MAX_RUNNING:
        raise ValueError(f"Choose between 1 and {MAX_RUNNING} simultaneous tasks.")
    if (type(data["quiet"]) is not bool or any(type(data[key]) is not int or not 0 <= data[key] < 1440
                                               for key in ("quietStart", "quietEnd"))):
        raise ValueError("Choose the quiet hours using local time.")
    if data["quiet"] and data["quietStart"] == data["quietEnd"]:
        raise ValueError("Choose different start and end times for quiet hours.")
    task_limits.values(dict(limitPercent=data["dailyPercent"], limitTokens=data["dailyTokens"],
                            limitUSD=data["dailyUSD"]))
    return data


def validate(settings):
    options(settings)
    for day, row in settings.get("queueUsage", {}).items():
        time.strptime(day, "%Y-%m-%d")
        for field in ("codexTokens", "spentMicros"):
            if type(row.get(field, 0)) is not int or row.get(field, 0) < 0:
                raise ValueError
        for field in ("missingTokens", "missingAllowance", "missingCost"):
            if type(row.get(field, False)) is not bool:
                raise ValueError
        for value in row.get("codexDrops", {}).values():
            if type(value) not in (float, int) or not 0 <= value < float("inf"):
                raise ValueError
        if any(source not in ("codex", "api") for source in row.get("open", {}).values()):
            raise ValueError


def clock(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def quiet(settings, now=None):
    if not settings.get("quiet"):
        return ""
    t = time.localtime(now)
    start, end = settings["quietStart"], settings["quietEnd"]
    minute = t.tm_hour * 60 + t.tm_min
    if (start <= minute < end if start < end else minute >= start or minute < end):
        return f"Quiet hours until {clock(end)} local time"
    return ""


def day(now=None):
    return time.strftime("%Y-%m-%d", time.localtime(now))


def next_check(settings, now):
    """Re-evaluate wall-clock rules on minute boundaries, even across clock changes."""
    if settings.get("quiet") or any(settings.get(key) for key in ("dailyUSD", "dailyTokens", "dailyPercent")):
        return (now // 60 + 1) * 60
    return float("inf")


def usage(settings, now=None):
    return settings.get("queueUsage", {}).get(day(now), {})


def ledger(settings, now=None):
    days = settings.setdefault("queueUsage", {})
    today = day(now)
    row = days.setdefault(today, {})
    for old in sorted(days)[:-31]:
        if old != today:
            del days[old]
    return row


def recover(settings):
    # An interrupted request must never count as a free turn after a restart.
    for row in settings.get("queueUsage", {}).values():
        for source in row.pop("open", {}).values():
            if source == "api":
                row["missingCost"] = True
            else:
                row.update(missingTokens=True, missingAllowance=True)


def begin(run):
    if run.job.get("direct"):
        return
    ws = run.ws
    if run.source == "codex" and not any(r is not run and r.source == "codex"
                                         and r.submitting and not r.post for r in ws.runs):
        ws.shared_meter = task_limits.WindowMeter(ws.limits)
    today = day()
    ledger(ws.settings).setdefault("open", {})[run.job["id"]] = run.source
    run.usage_day = today


def finish(run):
    if not run.usage_day:
        return
    ws = run.ws
    original = ws.settings.get("queueUsage", {}).get(run.usage_day, {})
    original.get("open", {}).pop(run.job["id"], None)
    if not original.get("open"):
        original.pop("open", None)
    row = ledger(ws.settings)
    if run.source == "api":
        # An interrupted turn may have reported some tokens before the last
        # request. A partial estimate cannot clear the daily budget check.
        if run.meter and not run.meter.settled:
            row["missingCost"] = True
    elif run.usage_mark is None:
        row["missingTokens"] = True
    run.usage_day = ""


def daily_hold(settings, source, job=None, now=None):
    row = usage(settings, now)
    if source == "api" and settings.get("dailyUSD"):
        if row.get("missingCost"):
            return "Daily API usage incomplete · review Queue settings"
        if row.get("spentMicros", 0) >= round(settings["dailyUSD"] * 1_000_000):
            return "Daily API limit reached · resets at local midnight"
        if job is not None and not project_spend.summary(settings, job)["rates"]:
            return "Set token prices in Project health for the daily API limit"
    if source == "codex":
        if settings.get("dailyTokens"):
            if row.get("missingTokens"):
                return "Daily token usage incomplete · review Queue settings"
            if row.get("codexTokens", 0) >= settings["dailyTokens"]:
                return "Daily Codex token limit reached · resets at local midnight"
        if settings.get("dailyPercent"):
            if row.get("missingAllowance"):
                return "Daily allowance reading incomplete · review Queue settings"
            if task_limits.points(row) >= settings["dailyPercent"]:
                return "Daily Codex percentage limit reached · resets at local midnight"
    return ""


def enforce(ws):
    for run in ws.runs:
        if not run.job.get("direct") and (why := daily_hold(ws.settings, run.source)):
            run.hold_for_limit(why)


def path_key(path):
    # Workspace validates and resolves the actual directory at entry and again
    # before a turn starts. Use lexical comparisons here to avoid blocking UI I/O.
    path = os.path.normcase(os.path.normpath(path))
    return path.casefold() if sys.platform == "darwin" else path


def overlaps(a, b):
    a, b = path_key(a), path_key(b)
    try:
        return os.path.commonpath((a, b)) in (a, b)
    except ValueError:  # Separate Windows drives.
        return False


def conflict(ws, job, source, report):
    for run in ws.runs:
        other = run.job
        if other is job:
            continue
        if other.get("direct"):
            return "Waiting for Chat"
        if job.get("thread") and job["thread"] == other.get("thread"):
            return "Chat in use by " + other["title"]
        if job.get("continuous") and job["continuous"] == other.get("continuous"):
            return "Checklist in use by " + other["title"]
        # Only two read-only workers of the very same reviewed team can share a
        # directory. Editors, unrelated teams and ordinary tasks keep the lock.
        readers = (job.get("boardTask") and job["boardTask"] == other.get("boardTask")
                   and job.get("boardStage") == other.get("boardStage") == "step"
                   and job.get("chatMode") == other.get("chatMode") == "inspect"
                   and job.get("queueProject") == other.get("queueProject"))
        if not readers and overlaps(job["folder"], other["folder"]):
            return "Folder in use by " + other["title"]
        if job.get("pc") and other.get("pc"):
            return "Desktop tools in use by " + other["title"]
        if source == run.source == "codex" and (job.get("limitPercent") or other.get("limitPercent")):
            return "Waiting for a separate Codex percentage reading"
        if source == run.source == "api" and (ws.settings.get("dailyUSD") or ws.settings.get("budget")
                                              or "orgLimit" in report):
            return "Waiting for shared API costs to update"
    return ""


def selection_token(job, settings, *, owner=None):
    """Bind the review to the task and its permissions, ignoring live timer and readiness changes."""
    state = "Pending" if job["state"] in PENDING else job["state"]
    rule = project_rule(settings, job["profile"], job["folder"])
    if owner is None:
        owner = job.get("queueOwner") or job.get("queueProject") or ""
    policy = settings.get("permissionPolicy", {}).get(project_spend.key(job), {})
    return (job["id"], job["profile"], job["folder"], job.get("queueProject"), job["thread"],
            job["runs"], job.get("editVersion", 0), state, job.get("once"), job["auto"], job["pc"],
            task_payment(job), rule["fallback"], job.get("taskPriority") or rule["priority"],
            job.get("lastTurn"), job.get("selectedModel"), job.get("effort"), job.get("speed"),
            owner, owner in settings.get("hiddenProjects", ()), job["title"], job["prompt"],
            job.get("unattended"), dict(policy), dict(job.get("approvalPolicy", {})),
            list(job.get("dependsOn", ())), job.get("projectId"), job.get("webCheck"), job.get("sent"),
            job.get("continuous"), job.get("boardTask"), job.get("sharedChat"),
            job.get("instructions"), job.get("testCommand"), job.get("checkpoint"), job.get("milestone"),
            *(job.get(k) for k in task_limits.FIELDS), job.get("reviewTeam"), job.get("teamWorkers"),
            tuple((row["step"],row["status"]) for row in job.get("approved",())) if job.get("continuous") else ())


def selection_hold(job, profile):
    """A batch never substitutes for an individual decision, repair or approval."""
    if job["profile"] != profile:
        return "Other profile"
    if job["state"] in ("Running", "Done"):
        return "Already running" if job["state"] == "Running" else "Already finished"
    if job.get("reviewTeam"):
        return "Review the agent team in Projects → Roadmap and goals"
    if job.get("ownerHold"):
        return "Locked for manual review"
    if job.get("boardClosed") or job.get("boardPending"):
        return "Review in Projects → Roadmap"
    if job.get("webFailed"):
        return "Use Fix and retest"
    if job.get("limitComplete") or job.get("limitReason"):
        return "Review Task limits"
    if why := task_limits.reached(job):
        return why
    if job.get("nextSettings"):
        return "Review pending task settings"
    if (job["state"] not in (*PENDING, "Staged", "Paused", "Failed") or job.get("recovered")
            or job.get("manualTurn") or job.get("waitForRelease") or job.get("chatHold")
            or job.get("waitingSince") or job.get("testFailed")):
        return "Review individually and use Run once"
    if job.get("once") or (job["state"] in PENDING and job["auto"]):
        return "Already scheduled"
    return ""


def needs_me(job):
    return bool(job["state"] in ("Paused", "Staged", "Review", "Failed") or job.get("waitingSince")
                or job.get("stalled") or job.get("waitForRelease") or job.get("manualTurn")
                or (job["state"] in PENDING and not (job.get("auto") or job.get("once"))))


def waiting(ws, job, route, report, now, *, ignore_running=False):
    """Explain the exact dispatch gates, excluding capacity to identify the next eligible task."""
    if job.get("reviewTeam"):
        return "On hold for the agent team · choose Review team"
    if job["state"] == "Staged":
        return "Queued for manual start · choose Run once or Start selected"
    if job["state"] not in PENDING:
        return ""
    if job.get("manualTurn") and not job.get("once"):
        return ws.chat_hold(job) or "Start this chat manually with Run once"
    if not (job.get("auto") or job.get("once")):
        return "Auto off · choose Run once or enable Auto"
    if not route.source:
        return route.reason
    if not ws.settings["enabled"]:
        return "Queue paused"
    if ws.media:
        return "Waiting for media"
    if ws.deleting or ws.maintenance:
        return "Waiting for maintenance"
    return quiet(ws.settings, now) or ("" if ignore_running else conflict(ws, job, route.source, report))
