"""Per-install runtime paths and per-OS-user settings. No application secrets."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import json

ROOT = Path(__file__).resolve().parent
VERSION = "4.0.0"
BUILD_LABEL = "Development preview"
APP_NAME = "Custom Codex"
WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")
BUNDLE = ROOT.parent if ROOT.name == "app" and (ROOT.parent / "runtime").is_dir() else None


def user_home(home):
    # The Linux ChatGPT host can mount a separate HOME below the desktop user's home.
    return home.parents[2] if home.parts[-3:] == (".local", "share", "chatgpt-home") else home


HOME = user_home(Path.home())


def xdg(key, default):
    path = os.getenv("XDG_" + key + "_HOME", "")
    if HOME == Path.home() and path and Path(path).is_absolute():
        return Path(path)
    return HOME / default


def state_dir():
    if WINDOWS:
        return Path(os.environ.get("LOCALAPPDATA") or HOME / "AppData/Local") / APP_NAME
    if MAC:
        return HOME / "Library/Application Support" / APP_NAME
    return xdg("STATE", ".local/state") / "custom-codex"


STATE = state_dir()


def profiles():
    values = {}
    custom = os.environ.get("CODEX_HOME")
    if custom and Path(custom).expanduser().is_absolute():
        values["Custom profile"] = Path(custom).expanduser().resolve()
    desktop = HOME / ".local/share/chatgpt-home/.codex"
    if desktop.is_dir() and desktop.resolve() not in values.values():
        values["ChatGPT"] = desktop.resolve()
    cli = (HOME / ".codex").resolve()
    if cli not in values.values():
        values["Codex CLI"] = cli
    return values


PROFILES = profiles()


def codex_executable():
    exe = "codex.exe" if WINDOWS else "codex"
    if BUNDLE:
        binary = BUNDLE / "codex" / "bin" / exe
        if not binary.is_file():
            raise FileNotFoundError("The Codex runtime is missing. Extract the complete download again.")
        return binary
    for path in [HOME / ".local/bin" / exe, HOME / ".codex/packages/standalone/current/bin" / exe,
                 Path("/opt/homebrew/bin") / exe, Path("/usr/local/bin") / exe]:
        if path.is_file():
            return path
    path = shutil.which(exe)
    if not path:
        raise FileNotFoundError("Install the Codex CLI or use the portable Custom Codex download.")
    return Path(path)


def python_command():
    # python.exe retains redirected standard I/O even when launched by pythonw.exe.
    python = Path(sys.executable)
    if WINDOWS:
        python = python.with_name("python.exe")
    return [str(python), "-E", "-s", "-B", "-X", "utf8"]


def child_options():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {"start_new_session": True}


def atomic_json(path, data, *, max_bytes=None):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".saving-", delete=False,
                                         encoding="utf8") as out:
            tmp = Path(out.name)
            json.dump(data, out)
            out.flush()
            if max_bytes is not None and os.fstat(out.fileno()).st_size > max_bytes:
                raise OverflowError("File exceeds the local size limit.")
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
