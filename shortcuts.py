"""User-initiated desktop integration. Each shortcut points at this extracted copy."""
import os
from pathlib import Path
import plistlib
import subprocess
import sys

from locations import BUNDLE, HOME, MAC, ROOT, WINDOWS, xdg


def command():
    if not BUNDLE:
        return [str(sys.executable), "-B", str(ROOT / "app.py")]
    if MAC:
        return [str(BUNDLE.parent / "MacOS/Custom Codex")]
    return [str(BUNDLE.parent / ("Custom Codex.exe" if WINDOWS else "Custom Codex"))]


def startup_file():
    if WINDOWS:
        return (Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup"
                / "Custom Codex.lnk")
    if MAC:
        return HOME / "Library/LaunchAgents/local.customcodex.desktop.plist"
    return xdg("CONFIG", ".config") / "autostart/custom-codex.desktop"


def desktop_file(path, background=False):
    args = command() + (["--background"] if background else [])
    if any("\n" in s or "\r" in s for s in args):
        raise ValueError("Move the app to a folder without line breaks.")

    def quote(s):
        s = s.replace("\\", "\\\\\\\\").replace("%", "%%")
        for char in ('"', '$', '\x60'):
            s = s.replace(char, "\\\\" + char)
        return '"' + s + '"'
    data = ["[Desktop Entry]", "Version=1.0", "Type=Application", "Name=Custom Codex",
            "Comment=Manage your Codex projects and queue",
            "Exec=" + " ".join(map(quote, args)), "Icon=" + str(ROOT / "icon.svg"),
            "Terminal=false", "StartupNotify=false", "StartupWMClass=custom-codex",
            "Categories=Development;", ""]
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text("\n".join(data), encoding="utf8")
    path.chmod(0o755)


def windows_link(path, background):
    from comtypes.client import CreateObject
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    shortcut = CreateObject("WScript.Shell", dynamic=True).CreateShortcut(str(path))
    exe, *args = command()
    shortcut.TargetPath = exe
    shortcut.WorkingDirectory = str(Path(exe).parent)
    shortcut.Arguments = subprocess.list2cmdline(args + (["--background"] if background else []))
    shortcut.Save()


def set_startup(enabled):
    path = startup_file()
    if not enabled:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if WINDOWS:
        windows_link(path, True)
    elif MAC:
        if "/AppTranslocation/" in command()[0]:
            raise ValueError("Move Custom Codex into Applications before enabling login launch.")
        path.write_bytes(plistlib.dumps(dict(Label="local.customcodex.desktop", RunAtLoad=True,
                                             ProgramArguments=command() + ["--background"])))
    else:
        desktop_file(path, True)


def menu_entry():
    if WINDOWS:
        path = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Custom Codex.lnk"
        windows_link(path, False)
    elif MAC:
        raise ValueError("Drag Custom Codex to Applications in Finder.")
    else:
        path = xdg("DATA", ".local/share") / "applications/custom-codex.desktop"
        desktop_file(path)
    return path
