"""Review and update individual installed applications through the local package manager.

Only the desktop UI constructs a Manager. Neither the model tools nor the queue can
pass arguments, agree to licence terms or select packages on the user's behalf.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading

from locations import HOME

FLATPAK, BREW, WINGET = "Flatpak", "Homebrew", "WinGet"
ATOM = r"[a-zA-Z0-9][a-zA-Z0-9_.+-]*"
REF = re.compile(rf"({ATOM}(?:\.{ATOM})+)/({ATOM})/({ATOM})")
BREW_ID = re.compile(r"[a-z0-9][a-z0-9_.+@-]*(?:/[a-z0-9][a-z0-9_.+@-]*/[a-z0-9][a-z0-9_.+@-]*)?")
WIN_ID = re.compile(rf"{ATOM}(?:\.{ATOM})+")
COMMIT = re.compile("[0-9a-f]{12,64}")
GUARD = threading.Lock()
LIMIT = 6 * 1024 * 1024


def provider():
    if sys.platform.startswith("linux"):
        return FLATPAK, (Path("/usr/bin/flatpak"), Path("/usr/local/bin/flatpak"))
    if sys.platform == "darwin":
        return BREW, (Path("/opt/homebrew/bin/brew"), Path("/usr/local/bin/brew"))
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA", HOME/"AppData/Local"))
        return WINGET, (local/"Microsoft/WindowsApps/winget.exe",)
    return "", ()


def available():
    manager, paths = provider()
    return manager, next((p for p in paths if p.is_absolute() and p.is_file() and os.access(p,os.X_OK)), None)


def environment(manager):
    keep = ("HOME", "USER", "LOGNAME", "LANG", "TMPDIR", "DISPLAY", "WAYLAND_DISPLAY",
            "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
            "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "XDG_DATA_DIRS", "XDG_STATE_HOME", "TERM",
            "SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "LOCALAPPDATA", "PROGRAMDATA", "APPDATA",
            "USERPROFILE", "WINDIR", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
            "HOMEDRIVE", "HOMEPATH", "TMP", "TEMP", "USERNAME", "PATHEXT", "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)")
    env = {k:v for k,v in os.environ.items() if k.upper() in keep}
    if manager == WINGET:
        system = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        env["PATH"] = os.pathsep.join(map(str,(system/"System32",system,system/"System32/Wbem")))
    else:
        env.update(HOME=str(HOME), PATH="/usr/bin:/bin:/usr/sbin:/sbin", LC_ALL="C.UTF-8")
        if manager == BREW:
            env.update(HOMEBREW_NO_AUTO_UPDATE="1", HOMEBREW_NO_INSTALL_CLEANUP="1",
                       HOMEBREW_NO_ANALYTICS="1", HOMEBREW_NO_ENV_HINTS="1",
                       PATH="/opt/homebrew/bin:/usr/local/bin:"+env["PATH"],LC_ALL="en_US.UTF-8")
    return env


@dataclass(frozen=True)
class Package:
    manager: str
    scope: str
    identity: str
    name: str
    installed: str
    candidate: str
    origin: str = ""
    revision: str = ""
    previous: str = ""

    @property
    def details(self):
        current, new = self.installed, self.candidate
        if self.revision:
            current += " " + self.previous[:12]
            new += " " + self.revision[:12]
        return current.strip() + "  →  " + new.strip()

    @property
    def key(self):
        return self.manager, self.scope, self.identity


@dataclass(frozen=True)
class Report:
    packages: tuple
    warnings: tuple = ()


def clean(value, length=145):
    return value.strip() if isinstance(value,str) and value.isprintable() and len(value)<=length else ""


def flat_rows(raw):
    rows = {}
    for line in raw.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts)!=5:
            raise ValueError("Flatpak returned an unreadable list. Check for updates in the OS software centre.")
        ref, origin, name, ver, commit = parts
        ref = ref.removeprefix("app/")
        if not (REF.fullmatch(ref) and re.fullmatch(ATOM,origin) and COMMIT.fullmatch(commit)):
            raise ValueError("Flatpak returned an incomplete app reference. Refresh the software centre.")
        rows[ref,origin] = (clean(name) or ref.split("/")[0],clean(ver),commit)
    return rows


def brew_rows(raw):
    try:
        obj = json.loads(raw)
        if not isinstance(obj,dict) or not all(isinstance(obj.get(k),list) for k in ("formulae","casks")):
            raise ValueError
        result = []
        for group,kind in (("formulae","formula"),("casks","cask")):
            for row in obj[group]:
                if not isinstance(row,dict):
                    raise ValueError
                name = clean(row.get("name"))
                current = row.get("installed_versions")
                target = clean(row.get("current_version"))
                # Older versions can report a single installed version for casks.
                if isinstance(current,str):
                    current = [current]
                if not (BREW_ID.fullmatch(name) and target and isinstance(current,list)
                        and current and all(clean(v) for v in current)):
                    raise ValueError
                if row.get("pinned"):
                    continue
                result.append(Package(BREW,kind,name,name,", ".join(current),target))
        return Report(tuple(result))
    except (ValueError,TypeError,RecursionError):
        raise ValueError("Homebrew returned an unsupported list. Review brew outdated in Terminal.") from None


def winget_rows(raw):
    # Parse from the right. Require a table, exact identifiers and two complete versions.
    # Ignore progress indicators, footer counts, pins, truncated IDs and unknown versions.
    raw = re.sub(r"\033\[[0-9;?]*[a-zA-Z]", "", raw).replace("\r","\n")
    lines = [x.strip() for x in raw.splitlines() if x.strip()]
    starts = [i for i,x in enumerate(lines) if re.fullmatch("-{8,}",x)]
    if not starts:
        if "no installed package found" in raw.lower() or "no available upgrade" in raw.lower():
            return Report(())
        raise ValueError("WinGet did not return an upgrade list. Check the winget source in Windows first.")
    result, skipped = [], 0
    for line in lines[starts[0]+1:]:
        if re.fullmatch("-{8,}",line) or (result and re.match(r"^\d+\s+",line) and not re.search(r"\.",line)):
            break
        if line.lower().endswith(" winget"):
            line=line.rsplit(None,1)[0]
        parts = line.rsplit(None,3)
        if len(parts)<4 or not WIN_ID.fullmatch(parts[1]) or not clean(parts[0]):
            if "…" in line or "..." in line:
                skipped+=1
            continue
        name, app, old, new = parts
        if not all(re.fullmatch(ATOM,v) and "..." not in v and v.lower()!="unknown" for v in (app,old,new)):
            skipped+=1
            continue
        result.append(Package(WINGET,"winget",app,name,old,new))
    note = ("WinGet omitted or shortened some rows. Only complete package IDs and versions can be updated here.",)
    return Report(tuple(result),note if skipped else ())


class Manager:
    def __init__(self):
        self.name, self.path = available()

    def run(self, args, applying=False):
        if not self.path:
            raise ValueError("The supported package manager is unavailable on this computer.")
        try:
            proc = subprocess.run([str(self.path),*args], cwd=HOME, env=environment(self.name),
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if not applying else subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, shell=False, timeout=1800 if applying else 100,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0)
        except subprocess.TimeoutExpired:
            raise ValueError(f"{self.name} timed out. Check the package manager before retrying.") from None
        except OSError:
            raise ValueError(f"Could not start {self.name}. Check it in your OS first.") from None
        if proc.returncode:
            if self.name==WINGET and not applying and proc.returncode & 0xffffffff == 0x8A150014:
                return "No installed package found"
            raise ValueError(f"{self.name} exited with code {proc.returncode}. Check network, permissions "
                             "and any required agreements in the package manager.")
        if applying:
            return ""
        if len(proc.stdout)>LIMIT:
            raise ValueError(f"{self.name} returned too much data to review safely.")
        return proc.stdout.decode("utf-8-sig",errors="replace")

    def installed(self, scope):
        return flat_rows(self.run(["list","--"+scope,"--app","--columns=ref,origin,name,version,active"]))

    def scan(self):
        if self.name==BREW:
            return brew_rows(self.run(["outdated","--json=v2"]))
        if self.name==WINGET:
            return winget_rows(self.run(["upgrade","--source","winget","--disable-interactivity"]))
        if self.name!=FLATPAK:
            raise ValueError("This operating system does not have a supported package manager.")
        result, warnings = [], []
        for scope in ("user","system"):
            try:
                installed = self.installed(scope)
                if not installed:
                    continue
                offered = flat_rows(self.run(["remote-ls","--"+scope,"--app","--updates",
                                               "--columns=ref,origin,name,version,commit"]))
                for (ref,origin),(name,target,commit) in offered.items():
                    if (ref,origin) not in installed:
                        continue
                    local,current,prev = installed[ref,origin]
                    if prev!=commit:
                        result.append(Package(FLATPAK,scope,ref,local,current,target,origin,commit,prev))
            except ValueError as exc:
                warnings.append(scope.capitalize() + " apps · " + str(exc))
        return Report(tuple(result),tuple(warnings))

    def command(self, item):
        if self.name==FLATPAK:
            if not (item.scope in ("user","system") and REF.fullmatch(item.identity)
                    and re.fullmatch(ATOM,item.origin) and COMMIT.fullmatch(item.revision)):
                raise ValueError("Invalid Flatpak selection.")
            ref = "app/"+item.identity
            commit = self.run(["remote-info","--"+item.scope,"--show-commit",item.origin,ref]).strip()
            if not re.fullmatch("[0-9a-f]{64}",commit) or not commit.startswith(item.revision):
                raise ValueError("Flatpak now offers a different build. Refresh and review it again.")
            return ["update","--"+item.scope,"--app","--noninteractive","--no-related","--commit="+commit,ref]
        if self.name==WINGET and WIN_ID.fullmatch(item.identity) and re.fullmatch(ATOM,item.candidate):
            return ["upgrade","--source","winget","--id",item.identity,"--exact","--version",item.candidate,
                    "--disable-interactivity"]
        if self.name==BREW and item.scope in ("formula","cask") and BREW_ID.fullmatch(item.identity):
            return ["upgrade","--"+item.scope,item.identity]
        raise ValueError("Unsupported package selection.")

    def upgrade(self, item):
        if not GUARD.acquire(blocking=False):
            raise ValueError("A package update is already running.")
        try:
            if not isinstance(item,Package) or item.manager!=self.name:
                raise ValueError("Review an installed app first.")
            report = self.scan()
            if [p for p in report.packages if p.key==item.key] != [item]:
                raise ValueError("Installed app or available version changed. Check again before updating.")
            self.run(self.command(item),applying=True)
            report = self.scan()
            if self.name==FLATPAK:
                current = self.installed(item.scope).get((item.identity,item.origin))
                if not current or current[2]!=item.revision:
                    raise ValueError("Flatpak did not confirm the selected build. Check the software centre.")
            if any(p.key==item.key and p.installed==item.installed and p.previous==item.previous
                   for p in report.packages):
                raise ValueError("The same update is still listed. Check the package manager for details.")
            return report
        finally:
            GUARD.release()
