"""Local task evidence, durations and estimates. Never infer completed work from elapsed time."""
import datetime
import math
import shared_chat
import task_limits
import time
import re

from routing import balance, PENDING, FALLBACKS, task_payment


def needs_review(status):
    return status in ("Blocked", "Awaiting testing", "Partially completed", "Awaiting approval")


def _check_status(job):
    """A required check can be missing even when the completion gate refused it."""
    failed, missing = [], []
    if job.get("testResult") == "Failed":
        failed.append("Required test failed")
    elif job.get("testFailed") or (job.get("testCommand") and job.get("testResult") != "Passed"):
        missing.append("Required test unverified")
    if job.get("webCheck") or job.get("webFailed"):
        report = (job.get("webReport") or "").strip()
        if not report or report.startswith("Browser check unavailable.") or type(job.get("webFailed")) is not bool:
            missing.append("Browser check unverified")
        elif job.get("webFailed"):
            failed.append("Browser check failed")
    if failed:
        return "Blocked", " · ".join(failed + missing)
    if missing:
        return "Awaiting testing", " · ".join(missing)
    return "", ""


def task_status(job, jobs_by_id=None):
    """Describe one task for display only. Project files and free text are never task evidence."""
    state = job["state"]
    if job.get("reviewTeam"):
        return "Paused", "Original on hold for its agent team"
    if job.get("teamWorkers") and not (job.get("ownerHold") or job.get("limitReason")):
        if job.get("recovered"):
            return "Review", "Restored task · choose one agent before reviewing"
        return "Review team", f"{job['teamWorkers']} workers"
    if state == "Paused" or job.get("ownerHold") or job.get("limitReason"):
        return state, ("Manual review only" if job.get("ownerHold") else job.get("limitReason") or "")
    after = job.get("sharedChat", {}).get("after")
    if state in PENDING and after and jobs_by_id is not None:
        previous = jobs_by_id.get(after)
        if previous and job.get("waitReason") == shared_chat.waiting_for(previous):
            status, detail = _check_status(previous)
            if previous["state"] == "Failed" or (previous["state"] == "Review" and status == "Blocked"):
                reason = detail if status == "Blocked" else "Task failed"
                return "Blocked", "Shared chat · " + previous["title"] + " · " + reason
    dependencies = job.get("dependsOn", ())
    if state in PENDING and dependencies and jobs_by_id is not None and not job.get("testRepairPending"):
        # Other holds can take priority. Compare the scheduler's own reason,
        # never keywords in a title, prompt, checklist, reply or model output.
        if wait := job.get("waitReason"):
            from task_control import dependency_reason
            prior = (jobs_by_id[i] for i in dependencies if i in jobs_by_id)
            if wait != dependency_reason(prior, job):
                return state, ""
        for ident in dependencies:
            previous = jobs_by_id.get(ident)
            if not previous or previous["profile"] != job["profile"]:
                return "Blocked", "Missing prerequisite · choose another task"
            if previous["state"] == "Done":
                continue
            if previous["state"] == "Failed" or (previous["state"] == "Review"
                    and _check_status(previous)[0] == "Blocked"):
                return "Blocked", "Prerequisite failed · " + previous["title"]
            break  # The scheduler waits on the first unfinished prerequisite.
    if state not in ("Done", "Review", "Failed"):
        return state, ""
    status, detail = _check_status(job)
    if status == "Blocked" or (status and (state == "Done" or job.get("testFailed") or job.get("webFailed"))):
        return status, detail
    if state != "Done":
        return state, ""
    steps = job.get("approved") or job.get("plan") or []
    if steps:
        done = sum(s.get("status") == "completed" for s in steps)
        source = "checklist" if job.get("approved") else "plan"
        return ("Completed" if done == len(steps) else "Partially completed",
                f"{done}/{len(steps)} {source} steps")
    if job.get("testCommand") or job.get("webCheck"):
        return "Completed", "Required checks passed"
    if confirmation_choice(job) is False:
        return "Completed", "Marked complete by you"
    return "Turn finished", ""


def confirmation_choice(job):
    """True to mark this run, False to undo its mark, None for ineligible tasks."""
    if (job["state"] != "Done" or not job.get("id") or type(job.get("runs")) is not int or job["runs"] <= 0
            or job.get("boardTask") or job.get("reviewTeam") or job.get("ownerHold") or job.get("limitReason")
            or job.get("approved") or job.get("plan") or job.get("testCommand") or job.get("webCheck")
            or _check_status(job)[0]):
        return None
    mark = job.get("ownerCompletion")
    return not (mark == [job["id"], job["runs"]] and type(mark[1]) is int)


def confirm_turn(job, value):
    if type(value) is not bool or value is not confirmation_choice(job):
        raise ValueError("Select a finished reply with no task checklist or required checks.")
    if value:
        job["ownerCompletion"] = [job["id"], job["runs"]]
        return "Marked complete by you. Project checks are unchanged."
    job.pop("ownerCompletion")
    return "Your completion mark was removed. The finished reply stays in the queue."


def shared_label(job):
    shared = job.get("sharedChat")
    if not shared:
        return ""
    position = shared.get("position")
    return "Shared chat" + (f" · Task {position}" if position else "")


def display_status(job):
    """Use the view's dependency-aware assessment, or evaluate a standalone task."""
    return (job["taskStatus"], job.get("taskDetail", "")) if job.get("taskStatus") else task_status(job)


def task_complete(job):
    """A finished turn can still need review or have unsuccessful checks."""
    return job["state"] == "Done" and display_status(job)[0] == "Completed"


def stamp(value):
    if not value:
        return "Unknown"
    return datetime.datetime.fromtimestamp(value).strftime("%d %b, %H:%M:%S")


def clock_text(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def timing(job, now=None):
    """Wall time for the latest turn, plus cumulative active and waiting time."""
    now = time.time() if now is None else now
    started, ended = job.get("startedAt"), None
    interrupted = False
    if not started and job.get("turnHistory"):
        last = job["turnHistory"][-1]
        started, ended = last.get("started"), last.get("ended")
        interrupted = last.get("interrupted", False)
    if not started:
        return "", ""
    elapsed_value = clock_text((ended or now) - started)
    active, wait = durations(job, now)
    title = "  ·  Interrupted · Last seen " if interrupted else "  ·  Finished "
    return elapsed_value, ("Started " + stamp(started) + (title + stamp(ended) if ended else "") +
                           "\nTurn " + elapsed_value + "  ·  Task active " + clock_text(active) +
                           "  ·  Waiting " + clock_text(wait))


def waiting_details(job, state, now=None):
    """Explain the scheduler's actual decision. Never promise a dispatch time."""
    if job.get("state") not in PENDING:
        return ""
    now = time.time() if now is None else now
    settings = state["settings"]
    reason = job.get("waitReason") or job.get("reason", "")
    if job["profile"] != settings["profile"]:
        return "Switch to the task’s profile"
    if not settings["enabled"]:
        return "Enable queue to continue"
    if job.get("manualTurn") or not (job.get("auto") or job.get("once")):
        return "Manual start · Review, then choose Run once"
    deadline = None
    if reason.startswith("Quiet hours") or reason.endswith("resets at local midnight"):
        target = settings["quietEnd"] if reason.startswith("Quiet hours") else 0
        t = time.localtime(now)
        day = t.tm_mday + int(target <= t.tm_hour*60+t.tm_min)
        deadline = time.mktime((t.tm_year, t.tm_mon, day, target//60, target%60, 0, 0, 0, -1))
    elif reason == "Waiting to retry":
        deadline = job.get("after")
    elif (reason.startswith(("Waiting for allowance", "Waiting for included Codex allowance", "Keeping "))
          and not state.get("error") and 0 <= now - state.get("checked", 0) < 600):
        limits = state.get("limits")
        if balance(limits) is not None:
            blockers = [w.get("reset") for w in limits["windows"] if w["left"] <= settings["reserve"]]
            if blockers and all(type(t) in (int, float) and now < t < now + 366*86400 for t in blockers):
                deadline = max(blockers)
    if deadline and deadline > now:
        return "Recheck in " + clock_text(math.ceil(deadline - now)) + " · " + stamp(deadline) + " local"
    for keyword, step in (("API project key", "Review API access"), ("folder permission", "Review folder rules"),
                          ("desktop access", "Review Desktop permissions"), ("Review", "Review the task"),
                          ("budget", "Review spending limits"), ("queue settings", "Review Schedule and limits")):
        if keyword.lower() in reason.lower():
            return step
    return ("Run once pending" if job.get("once") else "Auto enabled") + " · Rechecks when eligible"


def elapsed(seconds):
    val = max(0, int(seconds))
    h, m = divmod(val // 60, 60)
    return (f"{h}h {m:02}m" if h else f"{m}m {val % 60:02}s") if val >= 60 else f"{val}s"


def durations(job, now=None):
    now = time.time() if now is None else now
    wait = job.get("waitingSeconds", 0)
    active = job.get("activeSeconds", 0)
    if job.get("startedAt"):
        current = max(0, now - job["startedAt"])
        approval = job.get("approvalSeconds", 0)
        if job.get("waitingSince"):
            approval += max(0, now - job["waitingSince"])
        active += max(0, current - approval)
        wait += approval
    elif job.get("queuedAt") and job.get("state") in (*PENDING, "Staged"):
        wait += max(0, now - job["queuedAt"])
    return active, wait


def start(job, limits):
    now = time.time()
    if job.get("queuedAt"):
        job["waitingSeconds"] = job.get("waitingSeconds", 0) + max(0, now - job["queuedAt"])
    job.pop("queuedAt", None)
    job.pop("waitingSince", None)
    job.pop("testResult", None)
    job.pop("stalled", None)
    job.update(startedAt=now, heartbeat=now, approvalSeconds=0, turnFiles={},
               turnSpent=0, turnTokens=0, startAllowance=balance(limits), actionCount=0)


def interrupt(job):
    """Recover only the time supported by durable observations, excluding any downtime."""
    start = job.get("startedAt")
    if not start:
        return
    signals = [job.get(k) for k in ("heartbeat", "modified", "waitingSince")]
    last = max([start] + [t for t in signals if type(t) in (int, float) and start <= t <= time.time()])
    job["interruptedAt"] = start
    stop(job, "Review", "Interrupted · duration through last saved activity", observed=last)


def stop(job, state, message, *, observed=None):
    now = time.time() if observed is None else observed
    job["activeSeconds"], job["waitingSeconds"] = durations(job, now)
    started = job.pop("startedAt", None)
    job.pop("waitingSince", None)
    job.pop("stalled", None)
    job.update(endedAt=now, outcome=message[:800])
    if state in PENDING:
        job["queuedAt"] = now
    files = job.setdefault("changedFiles", {})
    for path, kind in job.get("turnFiles", {}).items():
        if len(files) < 1000 or path in files:
            files[path] = kind
    if started:
        log = job.setdefault("turnHistory", [])
        log.append(dict(run=job["runs"], source=job.get("source",""), started=started, ended=now,
                        interrupted=observed is not None,
                        status=state, note=message[:400], actions=job.get("actionCount",0),
                        files=len(job.get("turnFiles", {})), spent=job.get("turnSpent",0),
                        tokens=job.get("turnTokens",0), test=job.get("testResult","")))
        del log[:-60]


def limits(ws, now):
    left = balance(ws.limits)
    if left is None:
        return
    profile = ws.settings["profile"]
    seq = ws.settings.setdefault("usageTrend", {}).setdefault(profile, [])
    resets = [(w.get("minutes"), w.get("reset")) for w in ws.limits["windows"]]
    if seq and (seq[-1][1] < left or seq[-1][2] != str(resets) or now < seq[-1][0]):
        seq.clear()
    if not seq or now - seq[-1][0] >= 30 or left != seq[-1][1]:
        seq.append([now, left, str(resets)])
        del seq[:-180]


def forecast(state, now=None):
    now = time.time() if now is None else now
    s = state["settings"]
    rows = [r for r in s.get("usageTrend", {}).get(s["profile"], []) if 0 <= now - r[0] <= 14400]
    left = balance(state.get("limits"))
    if left is None or not rows or now - rows[-1][0] > 600:
        return "Waiting for current allowance readings"
    if left <= s["reserve"]:
        return "At the configured reserve"
    delta = rows[0][1] - rows[-1][1]
    span = rows[-1][0] - rows[0][0]
    if span < 180 or delta <= 0:
        return "Learning the usage rate from recent readings"
    eta = (left - s["reserve"]) * span / delta
    return ("About " + elapsed(eta) + " to reserve at the recent rate" if eta <= 86400 else
            "More than a day to reserve at the recent rate") + " · resets can change this"


def stale(job, now=None):
    now = time.time() if now is None else now
    return (job["state"] == "Running" and not job.get("waitingSince") and job.get("heartbeat")
            and now - job["heartbeat"] >= job.get("stallMinutes", 15) * 60)


def attention(ws):
    for active in ws.runs:
        job = active.job
        if not job.get("direct") and stale(job) and not job.get("stalled"):
            job["stalled"] = True
            ws.record(job, "Check activity", "No new output for " + str(job.get("stallMinutes", 15)) +
                      " minutes. A long build or test may still be running.", True)


def action(job, now=None):
    if job.get("direct"):
        return
    now = time.time() if now is None else now
    if not job.get("heartbeat") or now - job["heartbeat"] > 1 or job.get("stalled"):
        job.update(heartbeat=now, stalled=False)


def spend(job):
    if not job.get("paidTurns"):
        return "No paid turns recorded by 3.0"
    cost = job.get("spentMicros", 0)/1e6
    text = f"Estimated \u0024{cost:,.4f} · {job['paidTurns']} paid turn(s)"
    if job.get("unpricedTurns"):
        text += f" · {job['unpricedTurns']} incomplete"
    if "confirmedMicros" in job:
        text += f" · You confirmed \u0024{job['confirmedMicros']/1e6:,.4f} through turn {job['confirmedTurns']}"
    if job.get("limitUSD"):
        text += f" · Limit \u0024{job['limitUSD']:.2f}"
    return text


def report(job, events=(), now=None):
    active, wait = durations(job, now)
    items = job.get("approved") or job.get("plan") or []
    complete = sum(i["status"] == "completed" for i in items)
    source = {"codex":"Codex", "api":"Paid API"}.get(job.get("source"),"Not started")
    left = job.get("startAllowance")
    status, detail = display_status(job)
    lines = [job["title"], status + "  ·  " + source + "  ·  Run " + str(job["runs"])]
    if detail:
        lines.append(detail)
    if shared := shared_label(job):
        lines.append(shared)
    if job.get("milestone"):
        lines.append("Milestone  ·  " + job["milestone"])
    lines.extend(["", "Activity",
        "Active " + elapsed(active) + "   ·   Waiting " + elapsed(wait) + "   ·   Last signal " +
        stamp(job.get("heartbeat", job.get("modified"))), job.get("outcome") or job.get("reason","")])
    if job.get("waitingSince"):
        lines.append("Waiting for your approval.")
    elif stale(job, now):
        lines.append("No recent output. A long operation may still be running.")
    if job.get("pauseAfter"):
        lines.append("Pause requested at the end of this turn.")
    if job.get("nextSettings"):
        lines.append("Changes pending for the next turn.")
    if job.get("instructions"):
        lines.append("Additional instructions are ready for the next turn.")
    lines.extend(["", "Progress"])
    if items:
        lines.append(f"{complete} of {len(items)} recorded items completed")
        for step in items:
            lines.append({"completed":"✓  ", "inProgress":"●  "}.get(step["status"],"○  ") + step["step"])
    else:
        lines.append("No checklist or plan has been recorded.")
    lines.extend(["", "Checks and changes"])
    if job.get("testCommand"):
        lines.append("Project test  ·  " + job.get("testResult", "No result") + "  ·  " + job["testCommand"])
    if job.get("webCheck"):
        lines.append("Browser  ·  " + (job.get("webReport") or "No result")[:900])
    if not (job.get("testCommand") or job.get("webCheck")):
        lines.append("No independent check selected.")
    files = dict(job.get("changedFiles", {}), **job.get("turnFiles", {}))
    lines.extend(kind + "  ·  " + key for key, kind in sorted(files.items()))
    if not files:
        lines.append("No file changes reported by the tools.")
    lines.append("Check the folder or compare a checkpoint for changes made by other tools.")
    lines.extend(["", "Usage", spend(job)])
    if caps := task_limits.summary(job):
        lines.append("Task limits  ·  " + caps)
    if job.get("limitReason"):
        lines.append(job["limitReason"])
    if job.get("codexDrops"):
        lines.append(f"Estimated Codex use  ·  {task_limits.points(job):g} percentage points")
    if left is not None:
        lines.append(f"Account allowance at latest start  ·  {left:g}%")
    if job.get("codexTokens"):
        lines.append(f"Recorded Codex token usage  ·  {job['codexTokens']:,} tokens")
    lines.append("Account percentage changes can include use from other apps.")
    if job.get("turnHistory"):
        lines.extend(["", "Recent turns"])
        for turn in reversed(job["turnHistory"]):
            lines.append(f"{stamp(turn['ended'])}  ·  Run {turn['run']}  ·  {turn['status']}  ·  {turn['source']}")
            lines.append(turn["note"])
    if events:
        matches = [e for e in events if e["job"] == job["id"] and e["kind"] in
                   ("Review", "Paused", "Denied", "Expired", "Cancelled", "Browser result", "Recovery",
                    "Project test","Permission needed","Check activity","Checkpoint")]
        if matches:
            lines.extend(["", "Recent checks and interruptions"])
            for e in matches[-12:]:
                lines.append(stamp(e["time"]) + "  ·  " + e["kind"] + "  ·  " + e["text"][:220])
    next_step = {"Review": "Review the latest reply, tests and partial work before retrying.",
                 "Staged": "Choose Run once or Start selected when you are ready.",
                 "Paused": "Review changes, then choose Run once when ready.",
                 "Done": "Review the completed work and release checklist.",
                 "Running": "Review any pending requests in Approvals."}.get(job["state"], job.get("reason"))
    if status == "Turn finished":
        next_step = "Review the reply. No task plan or required check confirms completion."
    elif status == "Blocked":
        next_step = ("Review the prerequisite in Task settings." if job["state"] in PENDING else
                     "Review the failed checks and any changes before retrying.")
    elif status == "Awaiting testing":
        next_step = "Run the missing checks before accepting the result."
    elif status == "Partially completed":
        next_step = "Review the remaining task steps."
    if job.get("limitReason"):
        next_step = ("Review the result in Task limits. Accept it without sending another request."
                     if job.get("limitComplete") else "Review Task limits before choosing Run once.")
    if next_step:
        lines.extend(["", "Next step", next_step])
    return re.sub(r"sk-[A-Za-z0-9_-]{12,}", "[redacted]", "\n".join(lines))
