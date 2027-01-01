"""Local build reader. Copied beside managed builds for independent desktop launch."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

DIGEST = re.compile("[0-9a-f]{64}")


def safe_name(raw):
    if (not isinstance(raw, str) or not raw or not raw.isprintable() or len(raw) > 850
            or any(c in raw for c in ":\\") or raw.startswith("/")
            or any(not p or p.startswith(".") or p.endswith((" ", ".")) for p in raw.split("/"))):
        raise ValueError("Use ordinary relative paths inside the build folder.")
    return PurePosixPath(raw)


def read_json(path, limit=1024*1024):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("Missing or oversized build record.")
    try:
        data = json.loads(path.read_text(encoding="utf8"))
    except (RecursionError, UnicodeError, ValueError):
        raise ValueError("Unreadable build record.") from None
    if not isinstance(data, dict):
        raise ValueError("Invalid build information.")
    return data


def pointers(root):
    f = root / "versions.json"
    if not f.exists() and not f.is_symlink():
        return {}
    data = read_json(f, 1024)
    if any(k not in ("current", "previous", "prepared") or not isinstance(v, str)
           or not DIGEST.fullmatch(v) for k,v in data.items()):
        raise ValueError("Invalid local version record.")
    return data


def file_hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def revision(record):
    return hashlib.sha256(json.dumps(record,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def checked(root, version):
    if not isinstance(version,str) or not DIGEST.fullmatch(version):
        raise ValueError("Prepare a build first.")
    home = root / version
    payload = home / "files"
    if root.is_symlink() or home.is_symlink() or payload.is_symlink() or not payload.is_dir():
        raise ValueError("Local build is missing or was redirected.")
    record = read_json(home/"build.json", 8*1024*1024)
    hashes = record.get("hashes")
    if (revision(record) != version or record.get("kind") not in ("python-demo","portable")
            or not isinstance(hashes,dict) or record.get("entry") not in hashes):
        raise ValueError("Local build information changed. Prepare it again.")
    found = set()
    for path in payload.rglob("*"):
        if path.is_symlink() or getattr(path,"is_junction",lambda:False)():
            raise ValueError("A link was added to the prepared build.")
        if path.is_dir():
            continue
        name = path.relative_to(payload).as_posix()
        if (name not in hashes or not path.is_file() or path.stat().st_nlink!=1
                or file_hash(path) != hashes[name]):
            raise ValueError("The prepared files changed. Prepare the build again.")
        found.add(name)
    if found != set(hashes):
        raise ValueError("Some files are missing. Prepare this build again.")
    return record, payload / safe_name(record["entry"])


def start(root, version=None):
    record, exe = checked(root, version or pointers(root).get("current"))
    keep = ("PATH","DISPLAY","WAYLAND_DISPLAY","XDG_RUNTIME_DIR","XDG_SESSION_TYPE","XDG_CURRENT_DESKTOP",
            "DBUS_SESSION_BUS_ADDRESS","XAUTHORITY","LANG","LANGUAGE","LC_ALL","SystemRoot","SYSTEMROOT",
            "WINDIR","COMSPEC","ProgramFiles","ProgramFiles(x86)","USER","LOGNAME","USERNAME","TMP","TEMP",
            "HOME","USERPROFILE","LOCALAPPDATA","APPDATA","HOMEDRIVE","HOMEPATH","XDG_DATA_DIRS")
    env = {k:os.environ[k] for k in keep if k in os.environ}
    if record["kind"] == "python-demo":
        private = root/"demo-home"
        if private.is_symlink():
            raise ValueError("Choose a regular private preview directory.")
        private.mkdir(mode=0o700,exist_ok=True)
        for key,path in (("HOME","."),("USERPROFILE","."),("LOCALAPPDATA","local"),("APPDATA","data"),
                         ("XDG_STATE_HOME","state"),("XDG_DATA_HOME","data"),("XDG_CONFIG_HOME","config"),
                         ("XDG_CACHE_HOME","cache")):
            env[key] = str(private/path)
        if sys.platform.startswith("linux"):
            if not env.get('XAUTHORITY') and (Path.home()/'.Xauthority').is_file():
                env['XAUTHORITY'] = str(Path.home()/'.Xauthority')
            resources = Path(sys.executable).resolve().parent.parent.parent
            x11 = resources/"x11"
            # Prefer the OS library set if it already has the X11 dependencies.
            # Mixing an older XKB extension with a newer OS core can crash Qt.
            if x11.is_dir() and not any(all((base/f.name).is_file() for f in x11.iterdir())
                    for base in (Path("/usr/lib"),Path("/usr/lib64"),Path("/usr/lib/x86_64-linux-gnu"),
                                 Path("/usr/lib/aarch64-linux-gnu"))):
                env['LD_LIBRARY_PATH'] = os.pathsep.join(str(resources/k) for k in ('x11','speech'))
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        env['PYTHONNOUSERSITE'] = '1'
        args = [sys.executable, "-E", "-s", "-B", "-X", "utf8", str(exe), "--demo", "--no-auth"]
    else:
        args = [str(exe)]
    return subprocess.Popen(args, cwd=exe.parent, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=os.name!="nt",
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0)


if __name__ == "__main__":
    start(Path(__file__).resolve().parent)
