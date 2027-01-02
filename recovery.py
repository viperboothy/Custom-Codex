"""Private, verified queue recovery points. A restore never starts work or imports credentials."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from uuid import uuid4
import zipfile

import locations
import task_limits
import queue_policy
import roadmap
import shared_chat
import batch_defaults
import task_archive
from locations import atomic_json

MAX_BYTES = 96*1024*1024
HISTORY = 8
_snapshot_lock = threading.Lock()


class DamagedQueue(ValueError):
    """Only a verified account can choose a recovery copy at sign-in."""


def directory(file):
    return file.parent / "queue-recovery" / file.stem


def identity(queue):
    # Only stable fields. Activity and allowance refresh while a dialog is open.
    keys = ("id", "profile", "folder", "thread", "lastTurn", "title", "prompt", "auto", "once", "pc",
            "state", "runs", "projectId", "queueProject", "payment", "selectedModel", "effort", "speed", "checkpoint", "webCheck",
            "dependsOn", "continuous", "approved", "taskPriority", *task_limits.FIELDS, "roleTokenLimit", "approvalPolicy",
            "codexTokens", "codexDrops", "spentMicros", "unpricedTurns", "limitReason", "limitComplete",
            "missingAllowance", "missingTokens", "boardTask", "boardStage", "boardRole", "boardGate",
            "boardConfirmed", "boardPending", "boardDelegation", "boardEvidence", "boardReply", "chatMode",
            "ownerHold", "ownerCompletion", "unattended", "testCommand", "nextSettings", "instructions",
            "milestone", "sharedChat", "teamWorkers", "taskArchive")
    return dict(tasks=[{key: j.get(key) for key in keys} for j in queue["jobs"]],
                policies={key: queue["settings"].get(key) for key in
                          ("reserve", "apiModel", "budget", "releasePlans", "permissionPolicy", *queue_policy.DEFAULTS, "queueUsage")},
                projects=queue["settings"].get("projects",{}),
                added=queue["settings"].get("addedProjects",{}),
                assigned=queue["settings"].get("threadProjects",{}),
                linkedChats=queue["settings"].get("linkedChatProjects",{}),
                roadmaps=queue["settings"].get("roadmaps",{}),
                batchDefaults=queue["settings"].get("batchDefaults",{}),
                checklists=queue["settings"].get("checklists",{}))


def save_queue(file, state):
    """Never replace the last readable queue with a file that exceeds the reader's limit."""
    try:
        atomic_json(file, state, max_bytes=MAX_BYTES)
    except OverflowError:
        raise OSError("The local queue is full. Remove older tasks or choose fewer items.") from None


def read_queue(raw):
    if len(raw)>MAX_BYTES:
        raise ValueError("Queue exceeds the local recovery limit.")
    try:
        state=json.loads(raw)
        if not isinstance(state["settings"],dict) or not isinstance(state["events"],list) or not isinstance(state["jobs"],list):
            raise ValueError
        identity(state)
        queue_policy.validate(state["settings"])
        batch_defaults.validate(state["settings"],state["jobs"])
        roadmap.validate(state["settings"], state["jobs"])
        shared_chat.validate(state["jobs"])
        if len(set(j["id"] for j in state["jobs"])) != len(state["jobs"]):
            raise ValueError
        for j in state["jobs"]:
            task_limits.values(j)
            if "taskArchive" in j and not task_archive.is_archived(j):
                raise ValueError
            if type(j.get("ownerHold", False)) is not bool or (j.get("ownerHold") and
                    (j.get("auto") or j.get("once") or j["state"] != "Paused")):
                raise ValueError
            for key in ("codexTokens", "spentMicros", "unpricedTurns"):
                if type(j.get(key, 0)) is not int or j.get(key, 0) < 0:
                    raise ValueError
            for drop in j.get("codexDrops", {}).values():
                if type(drop) not in (int, float) or not 0 <= drop < float("inf"):
                    raise ValueError
            if (not all(isinstance(j[k], str) for k in ("id","profile","folder","prompt","title","state","thread"))
                    or not j["id"] or type(j["runs"]) is not int or j["runs"] < 0
                    or not all(type(j[k]) is bool for k in ("pc","auto","once"))):
                raise ValueError
        return state
    except (ValueError, KeyError, TypeError, AttributeError, UnicodeError):
        raise DamagedQueue("This queue is incomplete or damaged.") from None


def save_point(file, reason, raw=None):
    if file.is_symlink():
        raise ValueError("Choose a regular queue file.")
    raw = file.read_bytes() if raw is None else raw
    state=read_queue(raw)
    root=directory(file)
    if root.parent.is_symlink() or root.is_symlink():
        raise ValueError("Recovery storage cannot be a link.")
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    info=dict(created=time.time(), label=reason[:90], account=file.stem, tasks=len(state["jobs"]),
              sha256=hashlib.sha256(raw).hexdigest(),version=locations.VERSION)
    path=root/(str(time.time_ns())+"-"+uuid4().hex[:8]+".zip")
    temp=path.with_suffix(".part")
    try:
        with temp.open("xb") as f:
            os.chmod(temp,0o600)
            with zipfile.ZipFile(f,"w",zipfile.ZIP_DEFLATED,compresslevel=2) as z:
                z.writestr("queue.json",raw)
                z.writestr("summary.json",json.dumps(info))
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp,path)
        if load_point(file,path)[1]!=state:
            raise ValueError("Queue copy did not match the original.")
    except Exception:
        path.unlink(missing_ok=True)
        raise
    finally:
        temp.unlink(missing_ok=True)
    return path


def load_point(file,path):
    if path.parent!=directory(file) or path.is_symlink() or not path.is_file() or path.suffix!=".zip":
        raise ValueError("Recovery copy is unavailable.")
    try:
        with zipfile.ZipFile(path) as z:
            if (sorted(z.namelist())!=["queue.json","summary.json"] or
                    z.getinfo("summary.json").file_size>4096 or z.getinfo("queue.json").file_size>MAX_BYTES):
                raise ValueError
            info=json.loads(z.read("summary.json"))
            raw=z.read("queue.json")
        if info["account"]!=file.stem or hashlib.sha256(raw).hexdigest()!=info["sha256"]:
            raise ValueError
        return info, read_queue(raw)
    except (KeyError,TypeError,ValueError,OSError,RuntimeError,zipfile.BadZipFile):
        raise ValueError("Recovery verification failed. Choose another saved copy.") from None


def points(file):
    root=directory(file)
    if root.is_symlink() or root.parent.is_symlink():
        return
    for path in sorted(root.glob("*.zip"),reverse=True):
        try:
            info,_=load_point(file,path)
            yield path,info
        except (OSError,ValueError):
            continue


def prune(file):
    # Unrelated files and damaged backups are never deleted by the rotation.
    auto=manual=0
    pinned=expected_path(file)
    for path, info in points(file):
        if path==pinned:
            continue
        if info["label"].startswith("Before run"):
            auto+=1
            keep=auto<=3
        else:
            manual+=1
            keep=manual<=HISTORY
        if not keep:
            path.unlink(missing_ok=True)


def marker(file):
    return directory(file)/"next-launch.json"


def expected(file):
    try:
        m=marker(file)
        if m.is_symlink() or m.stat().st_size>4096:
            return {}
        item=json.loads(m.read_text(encoding="utf8"))
        if item["file"]!=Path(item["file"]).name or not item["file"].endswith(".zip"):
            return {}
        return item
    except (OSError,KeyError,TypeError,ValueError):
        return {}


def expected_path(file):
    return directory(file)/expected(file).get("file","")


def snapshot(ws,label):
    with ws.lock:
        if ws.closing or ws.account_changed or ws.deleting:
            raise ValueError("Reconnect this profile to continue.")
        # No access tokens, keychain contents, login sessions or Codex transcripts are copied.
        raw=json.dumps(dict(jobs=ws.jobs,settings=ws.settings,events=ws.events)).encode()
        file=ws.file
    # A second worker can finish writing and rotate snapshots before the
    # first worker has verified its new copy. Serialize only the disk step.
    with _snapshot_lock:
        path=save_point(file,label,raw)
        prune(file)
        return path


def prepare(ws,client,data,folders=(), *, automatic=False):
    """Stage a verified update after quiescence and an independently verified backup."""
    import project_history
    from updates import unpack
    release,_=unpack(data)
    with ws.lock:
        if (ws.active or ws.media or getattr(ws, "side_request", None) or ws.deleting
                or ws.closing or ws.account_changed or ws.approvals
                or (automatic and ws.maintenance)):
            raise ValueError("Wait for active work and any pending requests to finish first.")
        profile=ws.settings["profile"]
        if any(f not in {j["folder"] for j in ws.jobs if j["profile"]==profile} for f in folders):
            raise ValueError("Review the current project folders before updating.")
        ws.maintenance=True
    try:
        captured=[]
        for folder in dict.fromkeys(folders):
            dest=project_history.storage(ws,profile,folder)
            point=project_history.snapshot(folder,dest,"Before update to "+release)
            project_history.original(point)
            info=project_history.summary(point)
            captured.append(dict(folder=Path(folder).name,count=len(info["files"]),skipped=info["skipped"]))
        with ws.lock:
            if (ws.active or ws.media or getattr(ws, "side_request", None) or ws.deleting
                    or ws.closing or ws.account_changed or ws.settings["profile"]!=profile):
                raise ValueError("Active work or the account changed. Run the update check again.")
            point=snapshot(ws,"Before update to "+release)
            if identity(load_point(ws.file,point)[1])!=identity(dict(jobs=ws.jobs,settings=ws.settings)):
                raise ValueError("Queue changed during verification.")
            original=ws.settings["enabled"]
            # A background download keeps the current session usable. On the next
            # launch verify_start holds dispatch until the user reviews the queue.
            if not automatic:
                ws.settings["enabled"]=False
            try:
                ws.save()
                atomic_json(marker(ws.file),dict(file=point.name,version=release,enabled=original))
                client.stage(data)
            except Exception:
                marker(ws.file).unlink(missing_ok=True)
                ws.settings["enabled"]=original
                ws.save()
                raise
            ws.record(None,"Update","Verified queue and version " + release + ". Restart to continue.")
            return release,captured
    finally:
        with ws.lock:
            ws.maintenance=False
            ws.wake.set()


def verify_start(file, state):
    pending=expected(file)
    if not pending:
        return ""
    state["settings"]["enabled"]=False
    try:
        info,prior=load_point(file,expected_path(file))
        if pending["version"] != locations.VERSION:
            return "The expected update did not load. Check Application updates. The queue is off."
        if identity(state)!=identity(prior):
            return "Task or project links changed. Review recovery copies before enabling the queue."
        marker(file).unlink(missing_ok=True)
        return (f"Updated to {locations.VERSION}. Verified {info['tasks']} task links and local project settings. "
                "Review paused work in Queue. Enable the queue when ready.")
    except (ValueError, KeyError, OSError):
        return "Update recovery could not be verified. The queue is off. Review saved copies."


def recover(file, path):
    """Restore a reviewed offline copy. Jobs and grants stay held for the user."""
    _, state=load_point(file,path)
    recent = {}
    if file.exists():
        if file.is_symlink():
            raise ValueError("The queue file is a link.")
        raw=file.read_bytes()
        try:
            newest = read_queue(raw)
        except ValueError:
            bad=directory(file)/("unreadable-"+str(time.time_ns())+".bak")
            with bad.open("xb") as f:
                os.chmod(bad,0o600)
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
        else:
            save_point(file,"Before restoring the queue",raw)
            recent = {j["id"]: j for j in newest["jobs"]}
            shared_chat.recover_history(state, recent)
            # Restoring yesterday's checklist must not restore today's spendable balance.
            current = newest["settings"]
            if "queueUsage" in current:
                state["settings"]["queueUsage"] = current["queueUsage"]
            for field in queue_policy.DEFAULTS:
                if field in current:
                    state["settings"][field] = current[field]
            locked = {j["id"] for j in newest["jobs"] if j.get("ownerHold")}
            for job in state["jobs"]:
                if job["id"] in locked and job["state"] != "Done":
                    job["ownerHold"] = True
    s=state["settings"]
    s.update(enabled=False,commandPermissions={},keyStorage={},apps=[],mode="ask")
    for k in ("briefs","creditLinks","creditOptions","chatLinks"):
        s.pop(k,None)
    for prefs in s.get("chatLibrary",{}).values():
        prefs.pop("sync",None)
    for j in state["jobs"]:
        if j.get("boardTask") or j.get("sharedChat"):
            latest = recent.get(j["id"])
            if latest and any(j.get(k) != latest.get(k) for k in ("boardTask", "profile", "folder")):
                latest = None
            task_limits.recover_usage(j, latest)
            j.pop("boardMarker", None)
        if j["state"]!="Done":
            j.update(state="Paused" if j.get("ownerHold") else "Review",auto=False,once=False,
                     pc=False,recovered=True,unattended=False)
        for k in ("pauseAfter","startedAt","waitingSince","fixPending","testRepairPending","includedRepair",
                  "nextSettings","pendingRule","queuedAt"):
            j.pop(k,None)
        j.update(pc=False, auto=False, once=False, unattended=False, retryTests=False)
    save_queue(file, state)
    marker(file).unlink(missing_ok=True)
    return len(state["jobs"])
