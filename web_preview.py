"""Local website selection, read-only project assets and the private browser worker."""

import json
import os
import re
import stat
import subprocess
from pathlib import Path, PurePosixPath

from locations import BUNDLE, LINUX, ROOT, WINDOWS, child_options, python_command

SIZES = (("Desktop", 1440, 900), ("Tablet", 768, 1024), ("Phone", 390, 844))
AUTO = "auto"
ENTRIES = (
    "index.html",
    "index.htm",
    "dist/index.html",
    "build/index.html",
    "out/index.html",
    "public/index.html",
)
HELP = "Install the full Custom Codex desktop download to use Browser preview. A code update alone cannot add the browser engine."
MISSING = "No start page found. Build index.html or choose an existing HTML file in this project."
HTML = (".html", ".htm")
TYPES = {
    ".html": "text/html",
    ".htm": "text/html",
    ".css": "text/css",
    ".mjs": "text/javascript",
    ".js": "text/javascript",
    ".json": "application/json",
    ".webmanifest": "application/manifest+json",
    ".wasm": "application/wasm",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".gif": "image/gif",
    ".avif": "image/avif",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".otf": "font/otf",
    ".ttf": "font/ttf",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".webm": "video/webm",
    ".mp4": "video/mp4",
    ".vtt": "text/vtt",
}
PRIVATE = {
    "node_modules",
    "__pycache__",
    "venv",
    "auth.json",
    "config.json",
    "credentials.json",
    "session.json",
    "settings.json",
    "workspace.json",
    "secrets.json",
    "package-lock.json",
    "package.json",
    "key.json",
    "tokens.json",
    "token.json",
    "private",
    "secrets",
}
LIMIT = 24 * 1024 * 1024


def distribution_link(rel):
    """These link targets can be stat'ed, never served to the browser."""
    name = PurePosixPath(rel).name.lower()
    return name.endswith((".zip", ".tar.gz")) or name in ("sha256sums", "sha256sums.txt")


def check_path(rel, *, link=False):
    if not isinstance(rel, str) or not 0 < len(rel) <= 480 or not rel.isprintable():
        raise ValueError("Choose a short relative file path in this project.")
    for name in rel.split("/"):
        if (
            not name
            or name.startswith(".")
            or name.endswith((".", " "))
            or name.casefold() in PRIVATE
            or re.search(r'[\\:*?"<>|]', name)
            or re.fullmatch(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", name)
        ):
            raise ValueError("Choose a regular web file inside the project. Private files are excluded.")
    if PurePosixPath(rel).suffix.lower() not in TYPES and not (link and distribution_link(rel)):
        raise ValueError("Only local website assets can be opened.")
    return rel


STEPS = {
    "visible": "Visible",
    "click": "Click",
    "fill": "Fill text",
    "contains": "Shows text",
    "expanded": "Expanded",
    "checked": "Checked",
    "absent": "Absent",
    "focus": "Focus",
    "tab": "Press Tab",
    "enter": "Press Enter",
    "focused": "Has focus",
}


def test_steps(values):
    if not isinstance(values, list) or len(values) > 15:
        raise ValueError("Add up to 15 steps per interaction test.")
    result = []
    for step in values:
        if (
            not isinstance(step, dict)
            or not isinstance(step.get("action"), str)
            or step["action"] not in STEPS
        ):
            raise ValueError("Choose a supported interaction.")
        action = step["action"]
        selector = str(step.get("selector", "")).strip() if action not in ("tab", "enter") else ""
        text = str(step.get("value", "")) if action in ("fill", "contains") else ""
        if action not in ("tab", "enter") and not selector:
            raise ValueError("Enter a CSS selector for each target.")
        if len(selector) > 256 or len(text) > 256 or not (selector + text).isprintable():
            raise ValueError("Use up to 256 printable characters per field.")
        if action in ("fill", "contains") and not text:
            raise ValueError("Enter sample text for the test.")
        if re.search(r"sk-[\w-]{18,}", text + selector):
            raise ValueError("Use fictional test data, never keys or passwords.")
        result.append(dict(action=action, selector=selector, value=text))
    return result


def server_url(choice):
    if isinstance(choice, str) and re.fullmatch(r"http://127[.]0[.]0[.]1:[1-9][0-9]{3,4}", choice):
        port = int(choice.split(":")[-1])
        if 1024 <= port <= 65535 and port != 47371:
            return True
    return False


def check_choice(choice):
    if choice in ("", AUTO) or server_url(choice):
        return choice
    if not check_path(choice).lower().endswith(HTML):
        raise ValueError("Choose an HTML start page.")
    return choice


def root_path(folder):
    root = Path(folder)
    if (
        not root.is_absolute()
        or root == root.parent
        or not root.is_dir()
        or root.resolve(strict=True) != root
    ):
        raise ValueError("The project folder moved or is unavailable.")
    return root


def asset(root, rel, *, link=False):
    """Reject symlinks, devices, Windows junctions and alternate data streams."""
    check_path(rel, link=link)
    path = root
    for part in rel.split("/"):
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise ValueError("The preview cannot follow links or junctions.")
    meta = path.stat()
    if (
        not stat.S_ISREG(meta.st_mode)
        or meta.st_nlink != 1
        or not path.resolve(strict=True).is_relative_to(root)
    ):
        raise ValueError("Choose a regular local website file.")
    return path, meta


def start_page(folder, choice=AUTO):
    root = root_path(folder)
    if server_url(choice):
        return choice
    if check_choice(choice) == AUTO:
        for entry in ENTRIES:
            try:
                asset(root, entry)
            except FileNotFoundError:
                continue
            return entry
        raise ValueError(MISSING)
    if not choice:
        raise ValueError("Browser checks are off.")
    try:
        asset(root, choice)
    except FileNotFoundError:
        raise ValueError("The selected HTML page is missing. Check the browser settings.") from None
    return choice


def stamp(meta):
    return meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns


class FileChanged(ValueError):
    pass


def stable_read(path, info):
    """Check identity before reading, then compare path and handle to their own starting states."""
    flags = (
        os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    )
    with os.fdopen(os.open(path, flags), "rb") as src:
        opened = os.fstat(src.fileno())
        # After a Windows rename, stat and fstat can report different creation
        # times for the same file. Compare creation times only within each API.
        if (
            stamp(opened)[:4] != stamp(info)[:4]
            or not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or not WINDOWS
            and stamp(opened) != stamp(info)
        ):
            raise FileChanged("A file changed while opening it. Try again.")
        data = src.read(info.st_size + 1)
        if (
            len(data) != info.st_size
            or stamp(os.fstat(src.fileno())) != stamp(opened)
            or stamp(path.stat(follow_symlinks=False)) != stamp(info)
        ):
            raise FileChanged("A file changed while reading it. Try again.")
    return data


class Site:
    """Single project in a virtual browser origin. No listening socket or directory index."""

    def __init__(self, folder, choice):
        self.project = root_path(folder)
        self.entry = start_page(self.project, choice)
        self.server = self.entry if server_url(self.entry) else ""
        self.root = self.project
        self.home = self.entry
        if self.entry in ENTRIES and "/" in self.entry:
            self.root /= self.entry.split("/")[0]
            self.home = "index.html"
        self.reset()

    def reset(self):
        self.watched = {}
        self.bytes = 0
        self.unstable = False

    def lookup(self, rel, *, link=False):
        if self.server:
            raise ValueError("A server preview cannot read project files.")
        if not rel or rel.endswith("/"):
            rel += "index.html"
        elif not PurePosixPath(rel).suffix and not (link and distribution_link(rel)):
            rel += "/index.html"
        if len(self.watched) >= 1000 and rel not in self.watched:
            raise ValueError("The web page uses too many files.")
        try:
            path, info = asset(root_path(self.root), rel, link=link)
        except FileNotFoundError:
            self.watched.setdefault(rel, None)
            raise
        if self.watched.setdefault(rel, stamp(info)) != stamp(info):
            self.unstable = True
        return path, info

    def read(self, rel):
        path, info = self.lookup(rel)
        if info.st_size > LIMIT or self.bytes + info.st_size > 128 * 1024 * 1024:
            raise ValueError("The selected web assets are too large for preview.")
        data = stable_read(path, info)
        self.bytes += len(data)
        return TYPES[path.suffix.lower()], data

    def changed(self):
        if self.unstable:
            return True
        for rel, old in list(self.watched.items()):
            try:
                new = stamp(asset(root_path(self.root), rel, link=True)[1])
            except (OSError, ValueError):
                new = None
            if new != old:
                return True
        return False


def browser_command(mode):
    command = python_command()
    # Qt does not distribute WebEngine for native Windows ARM64. The full
    # Windows ARM download includes a separate x64 Python for this helper.
    if WINDOWS and BUNDLE and (BUNDLE / "preview-runtime").is_dir():
        command[0] = str(BUNDLE / "preview-runtime" / "python.exe")
    return command + [str(ROOT / "browser_engine.py"), mode]


def engine_available():
    if WINDOWS and BUNDLE and (BUNDLE / "preview-runtime" / "python.exe").is_file():
        return True
    from importlib.util import find_spec

    try:
        return find_spec("PySide6.QtWebEngineWidgets") is not None
    except (ImportError, ValueError):
        return False


def browser_env(check=False):
    # Do not pass API secrets, browser debug flags or profile overrides into the renderer.
    keep = {
        "HOME",
        "USER",
        "LANG",
        "LANGUAGE",
        "PATH",
        "SYSTEMROOT",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "COMMONPROGRAMFILES",
        "PROCESSOR_ARCHITECTURE",
        "NUMBER_OF_PROCESSORS",
        "USERNAME",
        "HOMEDRIVE",
        "HOMEPATH",
        "TEMP",
        "TMP",
        "TMPDIR",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "WINDIR",
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "XDG_RUNTIME_DIR",
        "XDG_STATE_HOME",
        "XDG_SESSION_TYPE",
        "XAUTHORITY",
        "LD_LIBRARY_PATH",
        "QT_QPA_PLATFORM",
        "XDG_DATA_DIRS",
        "FONTCONFIG_PATH",
        "FONTCONFIG_FILE",
        "DBUS_SESSION_BUS_ADDRESS",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in keep or k.startswith("LC_")}
    if check:
        env["QT_QPA_PLATFORM"] = "offscreen"
        if LINUX:
            # The unattended verifier uses software rendering. A stale X
            # session or a missing GLX provider must not abort it on startup.
            env["QT_QPA_OFFSCREEN_NO_GLX"] = "1"
            for name in ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS"):
                env.pop(name, None)
    env["QTWEBENGINE_CHROMIUM_FLAGS"] = (
        "--disable-gpu --disable-background-networking --disable-sync --no-first-run "
        "--disable-extensions --disable-component-update --disable-breakpad "
        "--disable-features=MediaRouter --disable-speech-api --disable-translate "
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"
    )
    return env


def validate_report(result, entry, tests=None):
    if not isinstance(result, dict) or result.get("entry") != entry:
        raise ValueError("The browser returned a report for a different page.")
    sizes = result.get("sizes")
    if not isinstance(sizes, list) or len(sizes) != len(SIZES):
        raise ValueError("The browser did not check every screen size.")
    count = result.get("tests")
    if type(count) is not int or not 0 <= count <= 15 or tests is not None and count != tests:
        raise ValueError("The browser did not confirm the requested interaction test.")
    for row, (name, width, height) in zip(sizes, SIZES):
        if (
            not isinstance(row, dict)
            or (row.get("name"), row.get("width"), row.get("height")) != (name, width, height)
            or not all(
                isinstance(row.get(k), list) and all(isinstance(x, str) for x in row[k])
                for k in ("errors", "warnings")
            )
            or type(row.get("links")) is not int
            or row["links"] < 0
            or type(row.get("files")) is not int
            or row["files"] <= 0
        ):
            raise ValueError("The browser returned an incomplete check.")
    return result


def passed(report):
    try:
        validate_report(report, report["entry"])
    except (ValueError, KeyError, TypeError):
        return False
    return not any(item["errors"] for item in report["sizes"])


def safe_label(value):
    text = re.sub(r"sk-[\w-]+|[\w-]{40,}", "[hidden]", str(value))
    return re.sub(r"[^\w ./()\[\]#@+%-]", "_", text, flags=re.UNICODE)[:120]


def report_text(report):
    status = "Local checks passed" if passed(report) else "Needs review"
    entry = report["entry"]
    output = [f"{status}  ·  {entry if server_url(entry) else safe_label(entry)}"]
    if report.get("failure"):
        output.append(report["failure"])
        return "\n".join(output)
    warnings = {}
    for s in report["sizes"]:
        result = "Failed" if s["errors"] else "Passed"
        output.append(
            f"{s['name']}  {s['width']} × {s['height']}  ·  {result}  ·  "
            f"{s['files']} file{'s' if s['files'] != 1 else ''}  ·  {s['links']} link{'s' if s['links'] != 1 else ''}"
        )
        output.extend("  • " + detail for detail in s["errors"][:8])
        for warn in s["warnings"]:
            warnings.setdefault(warn, []).append(s["name"])
    if report.get("tests"):
        output.append(
            f"Interaction test  ·  {report['tests']} step{'s' if report['tests'] != 1 else ''} requested per size"
        )
    if warnings:
        output.append("Notes")
        for note, names in list(warnings.items())[:8]:
            output.append("  • " + note + (" (" + ", ".join(names) + ")" if len(names) != len(SIZES) else ""))
    return "\n".join(output)


def verify(folder, choice, owner=None, timeout=48, *, steps=None, pictures=None):
    entry = start_page(folder, choice)
    actions = test_steps(steps or [])
    if not engine_available():
        raise ValueError(HELP)
    proc = subprocess.Popen(
        browser_command("check"),
        cwd=ROOT,
        env=browser_env(True),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        **child_options(),
    )
    try:
        if owner:
            with owner.lock:
                owner.check()
                if owner.cancelled or owner.web_process or owner.hold:
                    raise ValueError("The browser check is busy or paused.")
                owner.web_process = proc
        try:
            request = [str(folder), entry, actions, str(pictures or "")]
            raw, _ = proc.communicate(json.dumps(request).encode() + b"\n", timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ValueError("Browser verification timed out. Check for a stalled page or script.") from None
        try:
            response = json.loads(raw)
        except (ValueError, UnicodeError):
            raise ValueError(
                "Browser unavailable. Check the full installation and Chromium sandbox support."
            ) from None
        if isinstance(response, dict) and response.get("error"):
            raise ValueError(response["error"][:300])
        if proc.returncode:
            raise ValueError("The browser closed before verification finished.")
        return validate_report(response, entry, len(actions))
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        for pipe in (proc.stdin, proc.stdout):
            if pipe and not pipe.closed:
                try:
                    pipe.close()
                except OSError:
                    pass
        if owner:
            with owner.lock:
                if owner.web_process is proc:
                    owner.web_process = None
