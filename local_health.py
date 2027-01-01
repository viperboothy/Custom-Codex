"""Read-only, local diagnostics and strictly allowlisted report data."""
from pathlib import Path
import os
import platform
import re
import subprocess
import tempfile
import time

import locations
import recovery
from routing import balance


def local_path(value):
    """Accept explicit paths from a native picker. Decline URI and network-share names."""
    path = Path(value)
    if (not path.is_absolute() or str(value).startswith(("//", "\\\\")) or
            path.is_symlink() or path.parent.is_symlink()):
        raise ValueError("Choose a local file in a regular folder.")
    return path


def application_details():
    """Details for reports that explicitly opt into system metadata."""
    from PySide6.QtCore import qVersion
    return {
        "application": locations.VERSION,
        "installation": "Portable" if locations.BUNDLE else "Source",
        "system": platform.system(),
        "architecture": platform.machine(),
        "python": platform.python_version(),
        "qt": qVersion(),
    }


def cli_version():
    """Probe the installed local binary without opening a session or reading profile data."""
    try:
        binary = locations.codex_executable().resolve(strict=True)
        if not binary.is_file() or not os.access(binary, os.X_OK):
            return ""
        env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "TEMP", "TMP", "LANG")
               if k in os.environ}
        with tempfile.TemporaryDirectory(prefix="cc-check-") as folder:
            env.update(HOME=folder, USERPROFILE=folder, CODEX_HOME=folder)
            result = subprocess.run([str(binary), "--version"], timeout=5, cwd=folder, env=env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, **locations.child_options())
        match = re.fullmatch(rb"codex(?:-cli)? (\d{1,5}\.\d{1,5}\.\d{1,5})(?:-\S+)?", result.stdout.strip())
        return match[1].decode() if match and result.returncode == 0 else ""
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return ""


def local_inputs(home):
    """Capture the small UI snapshot before doing file checks on the worker."""
    state, ws = home.state, home.ws
    settings = state["settings"]
    profile = settings["profile"]
    paths = set(settings.get("projects", {}).get(profile, {}))
    paths.update(f for p in home.dashboard.projects if p["profile"] == profile for f in p["folders"])
    paths.update(j["folder"] for j in state["jobs"] if j["profile"] == profile)
    return dict(queue=ws.file, folders=tuple(sorted(paths)), signed_in=bool(ws.owner and not ws.account_changed),
                scheduler=bool(ws.monitor_thread and ws.monitor_thread.is_alive()),
                enabled=settings["enabled"], remaining=balance(state.get("limits")),
                checked=state.get("checked"), allowance_error=bool(state.get("error")),
                sync_error=bool(state["catalogErrors"].get(profile) or state["threadError"] or
                                ws.sync.status.startswith("Could not sync") or
                                any(key.startswith(profile + "/") for key in ws.brief_errors.copy())),
                synced=bool(state["syncedAt"].get(profile)), scanning=state["scanning"])


def diagnose(queue, folders, signed_in, scheduler, enabled, remaining, checked, allowance_error,
             sync_error, synced, scanning):
    """Report only fixed messages and counts. Never return a path or exception string."""
    from updates import updater
    from updates_ui import last_check
    rows = []

    def check(name, status, detail):
        rows.append(dict(name=name, status=status, detail=detail))

    cli = cli_version()
    if cli:
        check("Codex CLI", "OK", "The local executable answered a version check.")
    else:
        check("Codex CLI", "Review", "Check the CLI installation or extract the complete portable build.")
    if signed_in:
        check("Sign-in", "OK", "A verified local session is open. This check does not contact the service.")
    else:
        check("Sign-in", "Review", "Reconnect through Account and verify the selected profile.")
    try:
        if queue.is_symlink() or not queue.is_file() or queue.stat().st_size > recovery.MAX_BYTES:
            raise ValueError()
        with queue.open("rb") as stream:
            recovery.read_queue(stream.read(recovery.MAX_BYTES + 1))
        if not os.access(queue.parent, os.W_OK) or not os.access(queue, os.W_OK):
            raise OSError()
    except (OSError, ValueError, RecursionError):
        check("Local data", "Review", "Check write access and free space. Inspect saved copies in Settings → Storage.")
    else:
        check("Local data", "OK", "The saved queue passed the recovery reader and the data folder allows writes.")
    if not scheduler:
        check("Queue scheduler", "Review", "Save work and restart the application. Review any interrupted tasks.")
    elif enabled:
        check("Queue scheduler", "OK", "The scheduler thread is running. Individual task limits still apply.")
    else:
        check("Queue scheduler", "Paused", "The scheduler is running. Enable the queue when ready.")
    missing = 0
    for item in folders:
        try:
            if (str(item).startswith(("//", "\\\\")) or not Path(item).is_dir()
                    or not os.access(item, os.R_OK)):
                missing += 1
        except (OSError, ValueError):
            missing += 1
    if missing:
        check("Project folders", "Review", f"{missing} of {len(folders)} folders unavailable. Check mounts and access in Projects.")
    elif len(folders) == 1:
        check("Project folders", "OK", "The tracked folder is accessible.")
    elif folders:
        check("Project folders", "OK", f"All {len(folders)} tracked folders are accessible.")
    else:
        check("Project folders", "Idle", "This profile has no tracked folders.")
    if remaining is None or not checked or allowance_error:
        check("Allowance", "Review", "No reliable reading. Use Refresh, then check Codex left → Details.")
    elif not 0 <= time.time() - checked <= 5 * 60:
        check("Allowance", "Review", "The last reading is over five minutes old or the clock changed. Use Refresh.")
    else:
        check("Allowance", "OK", "A recent Codex allowance reading is available.")
    if sync_error:
        check("Synchronisation", "Review", "Open Sync to review the selected profile and its linked data.")
    elif scanning:
        check("Synchronisation", "Checking", "Project discovery is running. Run diagnostics again when it finishes.")
    elif synced:
        check("Synchronisation", "OK", "The latest local project scan succeeded.")
    else:
        check("Synchronisation", "Idle", "No completed scan for this profile yet. Open Sync to rescan.")
    client = updater()
    try:
        staged = client.staged()
    except (OSError, ValueError):
        check("Updates", "Review", "A pending package could not be verified. Review Settings → Updates.")
    else:
        info = last_check(client)
        if staged and staged != client.current:
            check("Updates", "Ready", "A verified update is prepared. Review it in Settings → Updates.")
        elif info and info["event"] == "Check failed":
            check("Updates", "Review", "The last update check failed. Review the source in Settings → Updates.")
        elif info:
            check("Updates", "OK", "The last check succeeded. No new request was made.")
        else:
            check("Updates", "Idle", "No previous update check. Use Settings → Updates when ready.")
    return dict(checks=rows, cli=cli)
