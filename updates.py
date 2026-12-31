"""Verify and activate compatible signed code releases without writing into the application bundle."""
from io import BytesIO
from pathlib import Path
import hashlib
import json
import os
import re
import sys
import tempfile
import zipfile

from locations import BUNDLE, STATE, VERSION, atomic_json
from update_key import VERIFY_KEY

RUNTIME = "custom-codex-desktop-2.7-runtime1"
RELEASE = re.compile(r"Custom-Codex-([0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5})-Update\.zip")
ENTRY = re.compile(r"[a-z][a-z0-9_-]{0,60}(?:\.user)?\.(?:py|svg|js|json|qss|html)")
LIMIT = 8 * 1024 * 1024
REQUIRED = {"app.py", "application.py", "locations.py", "desktop.py", "home.py", "updates.py", "update_key.py"}
BASE_VERSION = VERSION
STARTUP_NOTICE = ""


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,5}\.\d{1,5}\.\d{1,5}", value, re.ASCII):
        raise ValueError("Invalid release version.")
    return tuple(map(int, value.split(".")))


def pack(release, files, signing_key):
    """Called only by the publisher or an isolated test with an ephemeral key."""
    version(release)
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    manifest = json.dumps(dict(runtime=RUNTIME, version=release, files=hashes),
                          sort_keys=True, separators=(",", ":")).encode()
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", manifest)
        z.writestr("manifest.sig", signing_key.sign(manifest).signature)
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def unpack(raw):
    from nacl.signing import VerifyKey
    try:
        if len(raw) > LIMIT:
            raise ValueError
        with zipfile.ZipFile(BytesIO(raw)) as z:
            entries = z.infolist()
            names = set(z.namelist())
            if (len(entries) > 175 or len(entries) != len(names) or
                    sum(i.file_size for i in entries) > 2 * LIMIT or
                    any(i.file_size > 2 * 1024 * 1024 for i in entries) or
                    z.getinfo("manifest.json").file_size > 32768 or z.getinfo("manifest.sig").file_size != 64):
                raise ValueError
            raw_manifest = z.read("manifest.json")
            VerifyKey(bytes.fromhex(VERIFY_KEY)).verify(raw_manifest, z.read("manifest.sig"))
            manifest = json.loads(raw_manifest)
            release = manifest["version"]
            version(release)
            hashes = manifest["files"]
            if (manifest["runtime"] != RUNTIME or not isinstance(hashes, dict) or not REQUIRED.issubset(hashes)
                    or names != set(hashes) | {"manifest.json", "manifest.sig"}):
                raise ValueError
            files = {}
            for name, digest in hashes.items():
                if not ENTRY.fullmatch(name) or name.split(".")[0] in ("aux", "nul", "prn", "con"):
                    raise ValueError
                data = z.read(name)
                if hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError
                if name.endswith(".py"):
                    compile(data, name, "exec")
                files[name] = data
            if (f'VERSION = "{release}"'.encode() not in files["locations.py"] or
                    VERIFY_KEY.encode() not in files["update_key.py"]):
                raise ValueError
            return release, files
    except Exception:
        raise ValueError("Invalid signature, damaged files or incompatible runtime. Install a verified full release.") from None


def read(path):
    if not path.is_file() or path.is_symlink():
        raise ValueError("Choose a regular update file.")
    with path.open("rb") as f:
        data = f.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("Update file is too large.")
    return data


class Updates:
    def __init__(self, root, current):
        self.root, self.current = Path(root), current
        self.prefs = self.root / "preferences.json"
        self.ready = self.root / "verified.zip"

    def settings(self):
        try:
            data = json.loads(self.prefs.read_text(encoding="utf8"))
            path = data.get("folder")
            if isinstance(path, str) and Path(path).is_absolute():
                return path, data.get("auto") is True
        except (ValueError, OSError, AttributeError):
            pass
        return "", False

    def configure(self, folder, auto):
        if folder and (not Path(folder).is_absolute() or not Path(folder).is_dir()):
            raise ValueError("Choose an existing update folder.")
        if auto and not folder:
            raise ValueError("Select the folder where you receive signed updates.")
        atomic_json(self.prefs, dict(folder=str(Path(folder).resolve()) if folder else "", auto=bool(auto)))

    def staged(self):
        if self.ready.exists():
            return unpack(read(self.ready))[0]
        return ""

    def check(self, folder):
        root = Path(folder)
        if not folder or not root.is_absolute() or not root.is_dir():
            raise ValueError("The selected update folder is unavailable.")
        found = []
        for path in root.iterdir():
            m = RELEASE.fullmatch(path.name)
            if m and version(m[1]) > version(self.current):
                found.append((version(m[1]), path))
        for number, path in sorted(found, reverse=True):
            try:
                data = read(path)
                release, _ = unpack(data)
                if version(release) == number:
                    return release, data
            except (OSError, ValueError):
                continue
        if found:
            raise ValueError("Newer files failed verification or require a new full download. Nothing changed.")
        return "", b""

    def stage(self, data):
        release, _ = unpack(data)
        if version(release) <= version(self.current):
            raise ValueError("This release is already installed or older.")
        try:
            staged = self.staged()
        except ValueError:
            staged = ""
        if staged and version(staged) > version(release):
            raise ValueError("A newer update is already staged.")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as f:
                tmp = Path(f.name)
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.ready)
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)
        return release

    def revert(self):
        self.configure("", False)
        self.ready.unlink(missing_ok=True)

    def activate(self):
        if not self.ready.is_file():
            return None
        raw = read(self.ready)
        release, files = unpack(raw)
        if version(release) <= version(self.current):
            return None
        path = self.root / ("version-" + hashlib.sha256(raw).hexdigest())
        if not path.exists():
            with tempfile.TemporaryDirectory(dir=self.root) as temporary:
                staging = Path(temporary) / "app"
                staging.mkdir(mode=0o700)
                for name, data in files.items():
                    (staging / name).write_bytes(data)
                try:
                    staging.rename(path)
                except OSError:
                    if not path.exists():
                        raise
        # Recheck both the manifest and the complete extracted set on every launch.
        if (path.is_symlink() or set(p.name for p in path.iterdir()) != set(files)
                or any(read(path / name) != data for name, data in files.items())):
            raise ValueError("The installed update changed. Running the original version.")
        return release, path


def updater():
    import locations
    identity = str(BUNDLE or locations.ROOT)
    folder = STATE / "updates" / hashlib.sha256(identity.encode()).hexdigest()[:24]
    return Updates(folder, locations.VERSION)


def boot():
    """The launcher always begins in the original bundle. No write access to that bundle is required."""
    global STARTUP_NOTICE
    if not BUNDLE:
        return
    try:
        active = updater().activate()
    except Exception:
        STARTUP_NOTICE = "A saved update failed verification. Using the original installation."
        return
    if active:
        import locations
        release, path = active
        sys.path.insert(0, str(path))
        locations.ROOT = path
        locations.VERSION = release
