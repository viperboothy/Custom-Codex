"""Project-local references and explicitly reviewed, profile-scoped skills.

The renderer never stats a path. At selection time, validate it against the
current chat root. All context is a snapshot, never a grant to run a tool.
"""
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote
import os
import re
import stat

from attachments import Attachment, IMAGES, MAX_SIZE, MAX_TEXT, extract, image_bytes
from chat_context import library, edit_library

_SKIP = {"node_modules", "vendor", "build", "target", "dist", "__pycache__", "venv", "env",
         "cache", "coverage", "site-packages", "deriveddata", "out", "bin", "obj"}
_PRIVATE = {"auth.json", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "credentials", "credentials.json",
            "tokens.json", "token.json", "secrets.json", "keychain", "passwd", "shadow", "ntuser.dat",
            "desktop.ini", "workspace.json", "session.json", "secrets", "private", "key.json"}
_KEYS = {".key", ".pem", ".p12", ".pfx", ".kdbx", ".jks", ".keystore", ".der", ".env", ".gpg"}
_LINE = re.compile(r"(?:(?:#L|:)([1-9]\d{0,7})(?::\d+|-(?:L)?\d+)?)$")
_SKILLS = (".agents/skills", ".codex/skills")


def allowed_name(name):
    return (bool(name) and not name.startswith((".", "~")) and name == name.strip(" .")
            and name.casefold() not in _PRIVATE and Path(name).suffix.lower() not in _KEYS
            and not re.search(r'[\x00-\x1f\x7f:/\\*?"<>|\u202a-\u202e\u2066-\u2069]', name)
            and not re.fullmatch(r"(?i:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?", name))


def reference(value):
    """Parse a code span / Markdown target with an optional line, without I/O."""
    if not isinstance(value, str) or not value or len(value) > 1024:
        return None
    value = unquote(value).replace("\\", "/")
    pos = _LINE.search(value)
    name = value[:pos.start()] if pos else value
    if name.startswith(("//", "~")) or "#" in name or "//" in name:
        return None
    path = Path(name)
    if not path.suffix or len(path.suffix) > 18 or not re.fullmatch(r"\.[a-zA-Z][a-zA-Z0-9]*", path.suffix):
        return None
    if not all(allowed_name(part) for part in path.parts if part != path.anchor):
        return None
    if path.drive and not path.is_absolute():
        return None
    return str(path), int(pos[1]) if pos else 1


def file_link(value):
    if reference(value) is not None:
        return "cc-file:/" + value.encode("utf-8").hex()
    return ""


def decode_link(value):
    if not re.fullmatch(r"cc-file:/[0-9a-f]{2,8192}", value):
        return None
    try:
        return reference(bytes.fromhex(value[9:]).decode("utf-8"))
    except ValueError:
        return None


def _ordinary(path):
    return not path.is_symlink() and not getattr(path, "is_junction", lambda: False)()


def checked_root(folder):
    root = Path(folder)
    if (not folder or not root.is_absolute() or root == root.parent or str(root).startswith(("//", "\\\\"))
            or root == Path.home() or not _ordinary(root) or not root.is_dir() or root.resolve() != root):
        raise ValueError("Choose a local project folder in Chat first. You can also use Attach to choose a file.")
    return root


def resolve(folder, name, *, directory=False, skill=False):
    root = checked_root(folder)
    path = Path(name)
    if path.is_absolute():
        if not path.is_relative_to(root):
            raise ValueError("This reference is outside the current project folder.")
        path = path.relative_to(root)
    if not path.parts or path.drive or len(path.parts) > 80:
        raise ValueError("Choose a file in the current project folder.")
    if skill and (len(path.parts) < 4 or path.parts[:2] not in ((".agents", "skills"), (".codex", "skills"))):
        raise ValueError("Select a discovered project skill.")
    dest = root
    for i, part in enumerate(path.parts):
        if not (skill and i == 0) and not allowed_name(part):
            raise ValueError("Hidden, private or unsafe paths are not available here.")
        dest /= part
        if not _ordinary(dest):
            raise ValueError("Links to other files and folders are not followed.")
    if not dest.resolve().is_relative_to(root) or not (dest.is_dir() if directory else dest.is_file()):
        raise ValueError("This item is unavailable in the current project folder.")
    return dest


def snapshot(folder, name, *, skill=False):
    """Read one bounded regular file. Pin parent directories on POSIX."""
    dest = resolve(folder, name, skill=skill)
    parent = None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        if os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY"):
            parent = os.open(folder, flags | os.O_DIRECTORY)
            for part in dest.relative_to(folder).parts[:-1]:
                next_dir = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
                os.close(parent)
                parent = next_dir
            fd = os.open(dest.name, flags, dir_fd=parent)
        else:
            fd = os.open(dest, flags | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= MAX_SIZE:
                raise ValueError("Choose a non-empty regular file of at most 12 MB.")
            data = f.read(MAX_SIZE + 1)
            if not data or len(data) > MAX_SIZE:
                raise ValueError("Choose a non-empty regular file of at most 12 MB.")
            return data
    finally:
        if parent is not None:
            os.close(parent)


def attachment(folder, name, *, skill=False):
    data = snapshot(folder, name, skill=skill)
    return selected_file(name, data)


def selected_file(name, data):
    suffix = Path(name).suffix.lower()
    title = Path(name).name[:160]
    if suffix in IMAGES:
        return Attachment(title, image=image_bytes(data))
    return Attachment(title, text=extract(data, suffix))


def line_excerpt(folder, name, line):
    """Keep the requested source line in view even when the full file cannot be attached."""
    data = snapshot(folder, name)
    suffix = Path(name).suffix.lower()
    if suffix in IMAGES or suffix in (".docx", ".xlsx", ".pdf", ".pptx") or len(data) <= MAX_TEXT:
        return selected_file(name, data), 1, 0
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        value = data.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeError:
        raise ValueError("Choose a readable text or document file.") from None
    if "\x00" in value or not value.strip():
        raise ValueError("There is no readable text in this file.")
    if len(value) <= MAX_TEXT:
        return Attachment(Path(name).name[:160], text=value), 1, 0
    total = value.count("\n") + 1
    # Work in blocks to avoid a second allocation for millions of short lines.
    index, remaining = 0, min(total, line) - 1
    while remaining:
        end = min(len(value), index+8192)
        count = value.count("\n", index, end)
        if count < remaining:
            index = end
            remaining -= count
        else:
            for _ in range(remaining):
                index = value.index("\n", index, end) + 1
            break
    start = max(0, min(index - MAX_TEXT // 2, len(value) - MAX_TEXT))
    if start > 0:
        start = value.find("\n", start, index) + 1 or index
    end = min(len(value), start + MAX_TEXT)
    if end < len(value):
        previous = value.rfind("\n", index + 1, end)
        if previous > 0:
            end = previous
    base = value.count("\n", 0, start) + 1
    title = Path(name).name[:112] + f" · excerpt from line {base}"
    return Attachment(title, text=value[start:end]), base, total


def project_items(folder, limit=4500, *, depth=8):
    """Return names only. Do not traverse links, private entries or dependency trees."""
    root = checked_root(folder)
    todo = deque([(root, 0)])
    items = []
    scanned = 0
    while todo and scanned < limit * 3 and len(items) < limit:
        current, level = todo.popleft()
        try:
            if not _ordinary(current) or not current.resolve().is_relative_to(root):
                continue
            with os.scandir(current) as entries:
                for entry in entries:
                    if scanned >= limit * 3 or len(items) >= limit:
                        break
                    scanned += 1
                    if not allowed_name(entry.name) or not _ordinary(Path(entry.path)):
                        continue
                    path = Path(entry.path)
                    directory = entry.is_dir(follow_symlinks=False)
                    if directory:
                        if entry.name.casefold() in _SKIP:
                            continue
                        if level < depth:
                            todo.append((path, level + 1))
                    elif not entry.is_file(follow_symlinks=False):
                        continue
                    items.append((str(path.relative_to(root)), directory))
        except OSError:
            continue
    return sorted(items, key=lambda x: x[0].casefold())


def folder_listing(folder, name):
    path = resolve(folder, name, directory=True)
    entries = project_items(path, limit=300, depth=0)
    listing = "\n".join("- " + value + ("/" if directory else "") for value, directory in entries)
    return Attachment("Folder listing.md", text=f"## {name}\nLocal listing · up to 300 entries, names only\n" +
                      (listing or "(no visible entries)"))


@dataclass(frozen=True)
class Skill:
    name: str
    content: str = ""
    source: str = ""
    resources: tuple = ()


def discover(folder):
    try:
        root = checked_root(folder)
    except (OSError, ValueError):
        return []
    found = []
    for location in _SKILLS:
        base = root / location
        if not _ordinary(base.parent) or not _ordinary(base) or not base.is_dir():
            continue
        try:
            with os.scandir(base) as entries:
                for i, entry in enumerate(entries):
                    if i == 100:
                        break
                    if not allowed_name(entry.name):
                        continue
                    name = str(Path(location) / entry.name / "SKILL.md")
                    try:
                        path = resolve(root, name, skill=True)
                        resources = []
                        for subdir in ("scripts", "references", "assets"):
                            other = path.parent / subdir
                            if other.is_dir() and _ordinary(other):
                                resources.extend(str(Path(subdir) / n) for n, d in project_items(
                                    other, limit=35, depth=2) if not d)
                        found.append(Skill(entry.name, source=name, resources=tuple(resources)))
                    except (ValueError, OSError):
                        continue
        except OSError:
            continue
    return sorted(found, key=lambda record: record.name.casefold())


def load_skill(folder, skill, resource=""):
    if resource and resource not in skill.resources:
        raise ValueError("Select a script or reference from this skill.")
    if not skill.source:
        return Attachment(skill.name[:150] + ".md", text=skill.content)
    name = str(Path(skill.source).parent / resource) if resource else skill.source
    return attachment(folder, name, skill=True)


def saved_skills(settings, profile):
    return [Skill(k, v) for k, v in sorted(library(settings, profile).get("skills", {}).items())
            if isinstance(v, str) and v.strip() and len(v) <= MAX_TEXT]


def save_skill(ws, profile, name, content, *, previous=None, delete=False):
    name, content = name.strip(), content.strip()
    if not (1 <= len(name) <= 90 and allowed_name(name)):
        raise ValueError("Give the skill a short, distinct name with no path separators.")
    if not delete and not 0 < len(content) <= 40000:
        raise ValueError("Use between 1 and 40,000 characters for instructions, checks and references.")

    def update(data):
        stored = data.setdefault("skills", {})
        if previous and (previous.source or stored.get(previous.name) != previous.content):
            raise ValueError("This skill changed. Reopen it from the list before saving.")
        if previous:
            del stored[previous.name]
        if not delete:
            if any(k.casefold() == name.casefold() for k in stored):
                raise ValueError("That name is already in use. Choose another name.")
            if len(stored) >= 80 or sum(map(len, stored.values())) + len(content) > 400000:
                raise ValueError("This profile’s skill library is full. Export and remove unused skills first.")
            stored[name] = content
    edit_library(ws, profile, update)
    return Skill(name, content)
