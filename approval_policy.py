"""Local, explicit decisions for one command in one exact workspace.

Run permissions never reach disk. Project permissions store a fingerprint and a
user-chosen description. The protocol reply remains a single-action decision.
"""
import hashlib
import json
import os
from pathlib import Path
import time
from uuid import uuid4

from project_spend import key as folder_key

TIMEOUTS = (0, 30, 60, 110, 300, 900, 3600)
MODES = ("ask", "reviewed")
SCOPES = ("once", "run", "project")


def policy(ws, job):
    defaults = ws.settings.get("permissionPolicy", {}).get(folder_key(job), {})
    out = dict(mode=defaults.get("mode", "reviewed"), timeout=defaults.get("timeout", 110))
    for key, value in job.get("approvalPolicy", {}).items():
        if key in out:
            out[key] = value
    if job.get("unattended") and "timeout" not in job.get("approvalPolicy", {}):
        out["timeout"] = 0
    return out


def preferences(mode, timeout):
    if mode not in MODES or type(timeout) is not int or timeout not in TIMEOUTS:
        raise ValueError("Choose how to handle new requests and remembered commands.")
    return dict(mode=mode, timeout=timeout)


def command_identity(run, params):
    job = run.job
    # Unknown or enhanced access always needs individual, interactive review.
    if (not isinstance(params, dict) or not run.turn or params.get("turnId") != run.turn
            or not job.get("thread") or params.get("threadId") != job["thread"]
            or params.get("kind", "command") != "command"
            or any(params.get(k) is not None for k in ("networkApprovalContext",
                    "additionalPermissions", "proposedNetworkPolicyAmendments"))
            or not params.get("itemId")):
        return None
    command, cwd = params.get("command"), params.get("cwd")
    if (not isinstance(command, str) or not command.strip() or len(command) > 8192
            or not isinstance(cwd, str) or not os.path.isabs(cwd) or not cwd):
        return None
    try:
        root = Path(job["folder"])
        directory = Path(cwd)
        if root.resolve(strict=True) != root or directory.resolve(strict=True) != directory:
            return None
        if not directory.is_relative_to(root) or not directory.is_dir():
            return None
        stat = directory.stat()
        # Keep every part of the request except dispatch identifiers, time and
        # the human-readable rationale. Subcommands, flags and access count.
        canonical = {k: v for k, v in params.items() if k not in (
            "threadId", "turnId", "itemId", "approvalId", "startedAtMs", "reason")}
        record = [folder_key(job), str(directory), stat.st_dev, stat.st_ino, canonical]
        token = hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":"),
                                          allow_nan=False).encode()).hexdigest()
        return dict(digest=token, cwd=str(directory), profile=job["profile"], folder=str(root))
    except (ValueError, OSError, TypeError, RuntimeError):
        return None


def active_rules(run):
    for rule in run.command_rules.values():
        yield rule
    yield from run.ws.settings.get("commandPermissions", {}).values()


def matched(run, identity):
    if identity and policy(run.ws, run.job)["mode"] == "reviewed":
        return next((r for r in active_rules(run) if r["digest"] == identity["digest"]
                     and r["profile"] == run.job["profile"] and r["folder"] == run.job["folder"]
                     and r.get("enabled") is True), None)


def save_rule(run, identity, scope, title):
    if scope == "once":
        return
    if not identity or scope not in ("run", "project"):
        raise ValueError("This request needs its own decision.")
    title = " ".join(title.split())[:70]
    if not title or not title.isprintable():
        raise ValueError("Name this permission so you can recognise it later.")
    store = run.command_rules if scope == "run" else run.ws.settings.setdefault("commandPermissions", {})
    digest = identity["digest"]
    if len(store) >= 250 and digest not in store:
        raise ValueError("Remove an old permission before adding another.")
    rule = dict(identity, scope=scope, label=title, id=uuid4().hex, created=time.time(), enabled=True, uses=0)
    store[digest] = rule
    return rule


def manage(ws, data):
    action = data["action"]
    stores = [ws.settings.setdefault("commandPermissions", {})]
    if ws.active:
        stores.append(ws.active.command_rules)
    if action == "reset":
        for rules in stores:
            rules.clear()
        ws.record(None, "Permissions", "All remembered commands for this account removed.")
        return
    if action == "configure":
        target = dict(profile=data["profile"], folder=data["folder"])
        if target['profile'] != ws.settings["profile"] or not Path(target['folder']).is_absolute():
            raise ValueError("Switch to the matching profile first.")
        value = preferences(data["mode"], data["timeout"])
        ws.settings.setdefault("permissionPolicy", {})[folder_key(target)] = value
        ws.record(None, "Permissions", "Updated the folder policy for future requests.")
        return
    for rules in stores:
        for digest, rule in list(rules.items()):
            if rule["id"] != data["id"] or rule["profile"] != ws.settings["profile"]:
                continue
            if action == "remove":
                del rules[digest]
            elif action == "toggle":
                rule["enabled"] = not rule["enabled"]
            elif action == "rename" and str(data.get("title", "")).strip():
                rule["label"] = " ".join(data["title"].split())[:70]
            else:
                raise ValueError("Choose a permission to change.")
            ws.record(None, "Permissions", "Command permission updated · " + digest[:10])
            return
    raise ValueError("This permission has ended or changed. Refresh the list.")


def history(ws, job, outcome, label, rule=None):
    log = ws.settings.setdefault("approvalHistory", [])
    log.append(dict(time=time.time(), task="Direct chat" if job.get("direct") else job["title"][:90],
                    profile=job["profile"], outcome=outcome, action=label[:90],
                    rule=rule["digest"][:10] if rule else "", scope=rule["scope"] if rule else "once"))
    del log[:-300]
    if job.get("direct"):
        ws.save()


def remaining(request):
    due = request.get("deadline")
    if not due:
        return "Waiting for you"
    left = max(0, int(due - time.time() + 0.999))
    return f"{left // 60}:{left % 60:02d} left" if left else "Expired"
