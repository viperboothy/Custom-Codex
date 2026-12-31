"""Local task evidence, durations and estimates. Never infer completed work from elapsed time."""
import datetime
import math
import task_limits
import time
import re

from routing import balance, PENDING, FALLBACKS, task_payment


def stamp(value):
    if not value:
        return "Unknown"
    return datetime.datetime.fromtimestamp(value).strftime("%d %b, %H:%M:%S")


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
    elif job.get("queuedAt") and job.get("state") in PENDING:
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


def stop(job, state, message):
    now = time.time()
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
        log.append(dict(run=job["runs"], source=job["source"], started=started, ended=now,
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
    active = ws.active
    if not active or active.job.get("direct"):
        return
    job = active.job
    if stale(job) and not job.get("stalled"):
        job["stalled"] = True
        ws.record(job, "Check activity", "No new output for " + str(job.get("stallMinutes",15)) +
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
    lines = [job["title"], job["state"] + "  ·  " + source + "  ·  Run " + str(job["runs"])]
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
                 "Paused": "Review changes, then choose Run once when ready.",
                 "Done": "Review the completed work and release checklist.",
                 "Running": "Review any pending requests in Approvals."}.get(job["state"], job.get("reason"))
    if job.get("limitReason"):
        next_step = ("Review the result in Task limits. Accept it without sending another request."
                     if job.get("limitComplete") else "Review Task limits before choosing Run once.")
    if next_step:
        lines.extend(["", "Next step", next_step])
    return re.sub(r"sk-[A-Za-z0-9_-]{12,}", "[redacted]", "\n".join(lines))
