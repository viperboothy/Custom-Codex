"""Task configuration changes are validated twice and applied only at turn boundaries."""
from copy import deepcopy
from pathlib import Path
import os
import re
import shlex
import time

import approval_policy
import inventory
import project_spend
import shared_chat
import task_limits
import task_stats
from routing import PRIORITIES, PAID_RULES, project_rule, task_payment, PENDING
import run_checks


def dependency_reason(jobs, job):
    by_id = {j["id"]: j for j in jobs}
    for ident in job.get("dependsOn", []):
        previous = by_id.get(ident)
        if not previous or previous["profile"] != job["profile"]:
            return "Missing prerequisite · choose another task"
        if previous["state"] != "Done":
            return "Waiting for " + previous["title"] + " · " + previous["state"]
    return ""


def dependencies(ws, job, values):
    if not isinstance(values, list) or len(values) > 50 or not all(isinstance(v, str) for v in values):
        raise ValueError("Choose up to 50 prerequisite tasks.")
    jobs = {j["id"]: j for j in ws.jobs if j["profile"] == job["profile"]}
    seen, pending = set(), list(values)
    while pending:
        ident = pending.pop()
        if ident == job["id"]:
            raise ValueError("Tasks cannot depend on themselves, even through another task.")
        if ident not in jobs:
            raise ValueError("Choose an existing task in this profile.")
        if ident in seen:
            continue
        seen.add(ident)
        node = jobs[ident]
        pending.extend(node.get("dependsOn", []))
        if previous := node.get("sharedChat", {}).get("after"):
            pending.append(previous)
        pending.extend(node.get("nextSettings", {}).get("dependsOn", []))
    return list(dict.fromkeys(values))


def hold(job, settings):
    if job.get("limitUSD"):
        if not project_spend.summary(settings, job)["rates"]:
            return "Set API token prices in Project health for this task"
    return ""


def choices(ws, job):
    return [(p["key"], p["name"], p["manual"]) for p in inventory.indexed_rows(
        job["profile"], ws.catalog.get(job["profile"], {}), ws.settings, ws.jobs)
        if job["folder"] in p["folders"] and p["key"] not in ws.settings.get("hiddenProjects", [])
        and (not job.get('projectId') or p.get("projectId") == job["projectId"])
        and any(step["status"] != "completed" for step in p["manual"])]


def text_field(value, limit, name):
    if not isinstance(value, str) or "\x00" in value or len(value) > limit:
        raise ValueError(f"Use up to {limit} characters for {name}.")
    value = value.strip()
    if re.search(r"\bsk-(?:proj-|admin-)?[a-zA-Z0-9_-]{16,}", value):
        raise ValueError("Keep keys in API access.")
    return value


def revision(job):
    return job["runs"], job.get("editVersion", 0), job["state"]


def transfer_hold(jobs, job, *, assisting=False):
    """An assignment can cross profiles. Execution can move only as an independent unit."""
    if job["state"] == "Running":
        return "Wait for the running turn to finish or pause the task first."
    if job.get("ownerHold") or job.get("limitComplete") or job.get("nextSettings"):
        return "Review the manual hold, completed result or pending settings before moving."
    if ((job.get("continuous") and not assisting) or job.get("boardTask") or job.get("boardClosed")
            or job.get("sharedChat") or job.get("reviewTeam")):
        return "Keep checklists, roadmap steps and shared conversations together. Use Assign project for a display link."
    if job.get("dependsOn") or any(job["id"] in j.get("dependsOn", []) or
                                    job["id"] in j.get("nextSettings", {}).get("dependsOn", []) for j in jobs):
        return "This task has a prerequisite link. Review task dependencies before moving."
    if job.get("fixPending") or job.get("testRepairPending") or job.get("followUpOnly"):
        return "Finish the pending repair or chat follow-up before moving."
    if job["state"] != "Done" and (job.get("testCommand") or job.get("webCheck")):
        return "Review and remove automatic checks in Task settings before moving. Set them up in the destination."
    return ""


def move_profile(ws, job, data):
    """Same-account local handover under ws.lock. A previous thread is a bookmark, never a resume ID."""
    source, target = job["profile"], data.get("target")
    if (not ws.owner or not isinstance(target, str) or source == target or
            any(p not in ws.catalog or p in ws.catalog_errors for p in (source, target))):
        raise ValueError("Refresh both profiles in the same account and choose a different destination.")
    if (data.get("profile") != source or data.get("folder") != job["folder"] or
            data.get("thread") != job["thread"] or data.get("previous") != job.get("queueProject") or
            tuple(data.get("expected", ())) != revision(job)):
        raise ValueError("The task changed. Review the move again.")
    if why := transfer_hold(ws.jobs, job):
        raise ValueError(why)
    thread = job["thread"]
    if ws.run_for(job) or (thread and (
            (ws.chat.busy and ws.chat.profile == source and ws.chat.thread == thread)
            or any(t["id"] == thread and t.get("active") for t in ws.catalog[source].get("threads", ()))
            or any(r.job["profile"] == source and r.job.get("thread") == thread for r in ws.runs))):
        raise ValueError("Wait for the conversation to finish before moving this task.")
    key = data.get("queueProject")
    if key != "" and ws.queue_target(target, key)["profile"] != target:
        raise ValueError("Choose a project in the destination profile.")
    if not Path(job["folder"]).is_dir() or str(Path(job["folder"]).resolve()) != job["folder"]:
        raise ValueError("The task's working folder has moved. Restore it before transferring.")
    updated = job.copy()
    if thread:
        bookmark = dict(profile=source, thread=thread)
        history = [row for row in job.get("pastChats", ()) if row != bookmark]
        updated["pastChats"] = [*history, bookmark]
    for field in ("lastTurn", "manualTurn", "lastSource", "readySource", "waitForRelease", "codexModel",
                  "selectedModel", "effort", "speed", "projectId", "waitingSince", "pauseAfter", "pendingRule",
                  "milestone", "recovered", "approved", "includedRepair", "teamWorkers"):
        updated.pop(field, None)
    # The included-only mode is also used for older checklists. A folder rule alone
    # must not switch a transferred task to a paid API, even on a later run.
    updated.update(profile=target, queueProject=key, thread="", updated=None, sent=False, payment="legacy",
                   pc=False, auto=False, once=False, after=0, stalls=0, unattended=False, retryTests=False,
                   approvalPolicy=dict(mode="ask", timeout=110), editVersion=job.get("editVersion", 0)+1)
    if job["state"] != "Done":
        updated.update(state="Paused", movedWork=bool(job.get("movedWork") or job["sent"] or thread))
    original, events = job.copy(), ws.events.copy()
    try:
        job.clear()
        job.update(updated)
        ws._add_event(job, "Task moved", f"{source} → {target} · {job['state']}. Original chats remain in their profiles.")
        ws.save()
    except Exception:
        job.clear()
        job.update(original)
        ws.events = events
        raise
    ws.catalog_revision += 1
    ws.refresh = True
    ws.wake.set()


def check(ws, job, data):
    """Return validated, serializable changes. Never mutate a running job here."""
    if ws.settings["profile"] != job["profile"] or job["state"] == "Done":
        raise ValueError("Select an unfinished task in this profile.")
    if "expected" in data and tuple(data["expected"]) != revision(job):
        raise ValueError("The task changed. Reopen settings and review the current turn.")
    effective = dict(job, **job.get("nextSettings", {}))
    rule = project_rule(ws.settings, job["profile"], job["folder"])["fallback"]
    if data.get("expectedRule", rule) != rule:
        raise ValueError("The folder allowance changed. Review the new rule.")
    result = {}
    for key in ("auto", "pc", "unattended", "reportEnabled", "retryTests"):
        if key in data:
            if type(data[key]) is not bool:
                raise ValueError("Choose on or off.")
            result[key] = data[key]
    if job.get("manualTurn") and (result.get("auto") or result.get("unattended")):
        raise ValueError("Start the held conversation manually first.")
    if "taskPriority" in data:
        if data["taskPriority"] not in ("", *PRIORITIES):
            raise ValueError("Choose a task priority.")
        result["taskPriority"] = data["taskPriority"]
    if "payment" in data:
        mode = data["payment"]
        if not (mode == "legacy" and task_payment(job) == "legacy"):
            ws.validate_task_payment(mode, rule)
        result["payment"] = mode
    if any(k in data for k in ("model", "effort", "speed")):
        mode = result.get("payment", task_payment(effective))
        if "api_only" not in (mode, rule):
            model = data.get("model", effective.get("selectedModel", ""))
            same = model == effective.get("selectedModel", "")
            effort = data.get("effort", effective.get("effort", "") if same else "")
            speed = data.get("speed", effective.get("speed", "") if same else "")
            selected = ws.model_choice(model, effort, speed)
            result.update(selectedModel=selected.get("selectedModel", ""), effort=selected.get("effort", ""))
            if speed or job.get("speed") or effective.get("speed"):
                result["speed"] = speed
    if "webCheck" in data or "checkpoint" in data:
        checks = run_checks.options(data.get("webCheck", effective.get("webCheck", "")),
                                    data.get("checkpoint", effective.get("checkpoint", False)))
        result.update(checks)
    if "approvalPolicy" in data:
        item = data["approvalPolicy"]
        result["approvalPolicy"] = approval_policy.preferences(**item) if item else {}
    for k, upper in (("maxFailures", 10), ("maxFixes", 3), ("stallMinutes", 1440)):
        if k in data:
            if type(data[k]) is not int or not (0 if k == "maxFixes" else 1) <= data[k] <= upper:
                raise ValueError("Review retry, repair and inactivity limits.")
            result[k] = data[k]
    if "dependsOn" in data:
        result["dependsOn"] = dependencies(ws, job, data["dependsOn"])
    result.update(task_limits.values(data))
    for k, size in (("instructions", 12000), ("testCommand", 512), ("milestone", 65)):
        if k in data:
            value = text_field(data[k], size, k)
            if k != "instructions" and value and not value.isprintable():
                raise ValueError("Use one line of plain text.")
            if k == "testCommand" and value:
                validate_test(value)
            result[k] = value
    if "continuous" in data:
        key = data["continuous"]
        if key and key != job.get("continuous"):
            row = next((x for x in choices(ws, job) if x[0] == key), None)
            if not row or data.get("approved") != row[2]:
                raise ValueError("Review the current checklist before enabling continuous work.")
            if not result.get("auto", effective["auto"]):
                raise ValueError("Enable auto-resume for a new continuous checklist.")
            if any(j is not job and j["state"] != "Done" and key in (
                j.get("continuous"), j.get("nextSettings", {}).get("continuous")) for j in ws.jobs):
                raise ValueError("Another task already uses this checklist.")
            result.update(continuous=key, approved=deepcopy(row[2]))
        elif not key:
            result.update(continuous="", approved=[])
    if result.get("auto") is False and "unattended" not in result:
        result["unattended"] = False
    if result.get("unattended", effective.get("unattended")):
        if not result.get("auto", effective["auto"]):
            raise ValueError("Enable automatic resume or turn off unattended development.")
        if not result.get("checkpoint", effective.get("checkpoint")):
            raise ValueError("Enable a recovery point before unattended work.")
    elif "unattended" in result:
        result["retryTests"] = False
    shared_chat.check_edit(effective, result)
    return result


def apply(job, changes):
    if "webCheck" in changes and changes["webCheck"] != job.get("webCheck", ""):
        for key in ("webReport", "webFailed", "fixPending", "fixes"):
            job.pop(key, None)
    if "testCommand" in changes and changes["testCommand"] != job.get("testCommand", ""):
        for key in ("testFailed", "testResult", "testRepairs", "testRepairPending"):
            job.pop(key, None)
    job.update(changes)
    for key in ("continuous", "approved", "selectedModel", "effort", "speed", "approvalPolicy", "dependsOn",
                "instructions", "taskPriority", "testCommand", "milestone"):
        if not job.get(key):
            job.pop(key, None)


def operate(ws, job, data):
    op = data["op"]
    if job["profile"] != ws.settings["profile"]:
        raise ValueError("Switch to the matching profile.")
    if op == "single_agent":
        if (not job.get("teamWorkers") or job["state"] not in ("Paused","Staged","Review") or
                tuple(data.get("expected", ())) != revision(job)):
            raise ValueError("Review the latest team request first.")
        job.pop("teamWorkers")
        note = "One agent selected for this task. Manual start still required."
    elif op == "confirm_task":
        if tuple(data.get("expected", ())) != revision(job):
            raise ValueError("The task changed. Review its latest result first.")
        note = task_stats.confirm_turn(job, data.get("value"))
    elif op == "task_limits":
        changes = task_limits.values(data)
        if job["state"] == "Done" or not changes or tuple(data.get("expected", ())) != revision(job):
            raise ValueError("The task changed. Open Task limits again to review its usage.")
        if job.get("limitComplete"):
            if not data.get("acceptComplete"):
                raise ValueError("Review and accept the finished task first.")
            job.pop("limitComplete")
            job.pop("limitReason", None)
            job.update(state="Done", once=False)
            note = "Completed result accepted. No new turn was started."
        else:
            if job["state"] == "Running" and ws.run_for(job) is None:
                raise ValueError("This run changed. Open Task limits again.")
            if data.get("acceptUnknown") and job["state"] != "Running":
                job.pop("missingTokens", None)
                job.pop("missingAllowance", None)
            for key in changes:
                job.get("nextSettings", {}).pop(key, None)
            if not job.get("nextSettings"):
                job.pop("nextSettings", None)
                job.pop("pendingRule", None)
            if (job.get("boardTask") and "limitTokens" in changes
                    and changes["limitTokens"] != job.get("limitTokens", 0)):
                if changes["limitTokens"]:
                    job["roleTokenLimit"] = changes["limitTokens"]
                else:
                    job.pop("roleTokenLimit", None)
            job.update(changes)
            note = "Task limits saved. " + (task_limits.summary(job) or "All task limits are off.")
    elif op == "configure":
        changes = check(ws, job, data)
        if job["state"] == "Running":
            if "workers" in data:
                raise ValueError("Pause the running task before changing the team.")
            rule = project_rule(ws.settings, job["profile"], job["folder"])["fallback"]
            if job.get("nextSettings") and job.get("pendingRule", rule) != rule and "expectedRule" not in data:
                raise ValueError("Reopen Task settings to review the changed folder allowance.")
            # Usage stops apply now, independently of next-turn preferences.
            for field in task_limits.FIELDS:
                if field in changes:
                    job[field] = changes.pop(field)
                    job.get("nextSettings", {}).pop(field, None)
            if changes:
                job.setdefault("nextSettings", {}).update(changes)
                job["pendingRule"] = rule
            note = "Task limits apply immediately. Other changes are saved for the next turn."
        else:
            apply(job, changes)
            job.pop("nextSettings", None)
            job.pop("pendingRule", None)
            note = "Settings saved. The current start state is unchanged."
            if "workers" in data or job.get("teamWorkers"):
                import batch_defaults
                batch_defaults.edit_workers(ws,job,data.get("workers",job.get("teamWorkers")))
                note = ("Waiting for team review." if job.get("teamWorkers") else
                        "One agent selected. Manual start still required.")
    elif op == "pause_after":
        if job["state"] != "Running" or ws.run_for(job) is None:
            raise ValueError("This task is no longer running.")
        job["pauseAfter"] = not job.get("pauseAfter")
        note = "Will pause after this turn. Completed work stays complete." if job["pauseAfter"] else "Pause cancelled."
    elif op == "clear_changes":
        job.pop("nextSettings", None)
        job.pop("pendingRule", None)
        note = "Discarded changes for the next turn."
    elif op == "duplicate":
        # Copy the explicit model and project. A folder match alone cannot opt the copy into a team.
        copy = ws.prepare_job(dict(profile=job["profile"], title=("Copy of " + job["title"])[:90],
            folder=job["folder"], prompt=job["prompt"], auto=False, pc=False, workers=1,
            model=job.get("selectedModel", ""), effort=job.get("effort", ""), speed=job.get("speed", ""),
            payment="project", checkpoint=bool(job.get("checkpoint")), webCheck=job.get("webCheck","")))
        for key in ("milestone",*task_limits.FIELDS,"taskPriority","testCommand","projectId","queueProject","reportEnabled"):
            if key in job:
                copy[key] = job[key]
        if task_payment(job) == "legacy":
            copy["payment"] = "legacy"
        if task_payment(job) == "api_only":
            copy["payment"] = "api_only"
        copy["approvalPolicy"] = dict(mode="ask", timeout=110)
        ws.jobs.append(copy)
        ws.record(copy, "Duplicated", "New manual task. Review its allowance before starting.")
        return
    elif op == "task_spend":
        if job["state"] == "Running" or not job.get("paidTurns"):
            raise ValueError("Wait for a paid task to finish before confirming the provider amount.")
        dollars = project_spend.amount(data["dollars"])
        job.update(confirmedMicros=round(dollars * 1e6), spentMicros=round(dollars * 1e6),
                   confirmedTurns=job["paidTurns"], unpricedTurns=0)
        note = "Task total confirmed by you. Folder and organisation reporting are separate."
    else:
        raise ValueError("Select a task action.")
    if (op in ("configure", "task_limits", "task_spend") and job["state"] not in ("Done", "Running")
            and not job.get("limitComplete")):
        if reason := task_limits.reached(job):
            note += " " + task_limits.pause(job, reason)
        elif job.pop("limitReason", None):
            note += " Still paused. Choose Run once when ready."
    job["editVersion"] = job.get("editVersion", 0) + 1
    ws.record(job, "Task settings", note)


def boundary(ws, job, state, message):
    """A stop, an unverified result or changed billing must never become an automatic restart."""
    pause = job.pop("pauseAfter", False)
    if changes := job.get("nextSettings"):
        prior = job.get("continuous", "")
        current = project_rule(ws.settings, job["profile"], job["folder"])["fallback"]
        if job.get("pendingRule", current) != current:
            return "Review", "Folder allowance changed. Review pending settings before continuing."
        if changes.get("continuous") and changes.get("continuous") != prior:
            if changes.get("approved") != ws.settings["checklists"].get(changes["continuous"]):
                return "Review", "Checklist changed. Review the pending task settings."
        if job.get("webFailed") and changes.get("webCheck", job.get("webCheck")) != job.get("webCheck"):
            return "Review", "Browser verification failed. Review before changing the check."
        apply(job, changes)
        job.pop("nextSettings", None)
        job.pop("pendingRule", None)
        if job.get("testRepairPending") and state == "Queued" and (
                not job.get("auto") or not job.get("retryTests") or not job.get("unattended")):
            job.pop("testRepairPending", None)
            return "Review", "Test failed. Automatic repairs were turned off. Review before continuing."
        if prior and not job.get("continuous") and state == "Queued" and not job.get("testFailed"):
            state, message = "Done", "Continuous work ended. The remaining checklist is saved."
        if not prior and job.get("continuous") and state == "Done":
            state, message = "Queued", "The approved checklist is ready."
            job["sent"] = False
        if changes.get("instructions") and state == "Done":
            if job.get("continuous") and all(s["status"] == "completed" for s in job["approved"]):
                # The completed steps remain in the project checklist. A follow-up
                # is a separate message, with no approved checklist item to run.
                job.pop("continuous", None)
                job.pop("approved", None)
            state, message = "Paused", "Follow-up instructions saved. Choose Run once to send them."
            job.update(sent=False, followUpOnly=True)
    if pause and state in PENDING:
        state, message = "Paused", "Paused after this turn. " + message
        job["once"] = False
    return state, message


def validate_test(command):
    if len(command) > 512 or not command.isprintable() or any(x in command for x in ";&|$<>\x60"):
        raise ValueError("Use one test command without shell operators.")
    try:
        parts = shlex.split(command)
    except ValueError:
        parts = []
    if not parts or Path(parts[0]).name.lower() not in {
        "python", "python3", "py", "pytest", "npm", "pnpm", "yarn", "bun", "node", "deno", "go",
        "cargo", "dotnet", "make", "cmake", "ctest", "gradle", "gradlew", "mvn", "flutter",
        "swift", "xcodebuild", "ruby", "bundle", "uv", "tox", "jest", "vitest", "phpunit"}:
        raise ValueError("Use an installed test runner, such as python3 -m unittest or npm test.")


def command_matches(observed, expected):
    if not observed or not expected:
        return False
    if observed == expected:
        return True
    try:
        parts = shlex.split(observed)
    except (ValueError, TypeError):
        return False
    # Some app-server clients wrap the command in a login shell.
    return (len(parts) == 3 and Path(parts[0]).name in ("bash", "zsh", "sh", "fish", "pwsh", "powershell")
            and parts[1] in ("-c", "-lc", "-Command") and parts[2] == expected)


def guidance(job):
    content = ""
    if job.get("instructions"):
        content += "\n\nAdditional instructions from the user for this turn:\n" + job["instructions"]
    if job.get("testCommand"):
        if job.get("testRepairPending"):
            content += "\n\nFix the last failing test within the requested scope, then test again."
        content += ("\n\nAfter your final edits run this exact user-selected test command in the project "
                    "folder using the normal command tool. Respect all approval boundaries and report "
                    "any failure. Do not mark an item complete without a successful test.\n" + job["testCommand"])
    return content


def observe(job, item, finished):
    if job.get("direct"):
        return
    if item.get("type") == "fileChange":
        if job.get("testCommand"):
            job.pop("testResult", None)
        if finished:
            for f in item.get("changes", [])[:250]:
                try:
                    path = Path(f["path"])
                    if not path.is_absolute():
                        path = Path(job["folder"]) / path
                    rel = path.relative_to(job["folder"]).as_posix()
                    if ".." in Path(rel).parts or len(rel) > 600:
                        continue
                    kind = f.get("kind", {})
                    kind = kind.get("type") if isinstance(kind, dict) else kind
                    files = job.setdefault("turnFiles", {})
                    if len(files) < 500:
                        files[rel] = {"add":"Added", "delete":"Deleted"}.get(kind, "Edited")
                except (KeyError, ValueError, TypeError):
                    continue
    if (finished and item.get("type") == "commandExecution" and job.get("testCommand")
            and command_matches(item.get("command"), job["testCommand"])
            and os.path.normcase(str(item.get("cwd"))) == os.path.normcase(job["folder"])):
        ok = type(item.get("exitCode")) is int and item["exitCode"] == 0 and item.get("status") == "completed"
        job["testResult"] = "Passed" if ok else "Failed"


def gate(job, state, message):
    if state != "Done" or not job.get("testCommand"):
        return state, message
    if job.get("testResult") == "Passed":
        job["testFailed"] = False
        job["failureCount"] = job["testRepairs"] = 0
        return state, message
    job["testFailed"] = True
    job["failureCount"] = job.get("failureCount", 0) + 1
    detail = "Test failed." if job.get("testResult") == "Failed" else "No matching successful test was recorded."
    if (job.get("retryTests") and job.get("auto") and job.get("unattended")
            and job.get("testResult") == "Failed" and job.get("source") == "codex"
            and job.get("testRepairs", 0) < job.get("maxFixes", 3)
            and job["failureCount"] < job.get("maxFailures", 3) and not job.get("pauseAfter")):
        job["testRepairPending"] = True
        return "Queued", detail + " One included repair queued."
    return "Review", detail + " Review the result before continuing."
