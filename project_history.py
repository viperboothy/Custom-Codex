"""Bounded, private per-folder history. Never put checkpoints or captures in the project."""

import difflib
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import locations
from locations import atomic_json
from web_preview import (
    PRIVATE,
    TYPES,
    FileChanged,
    Site,
    root_path,
    stable_read,
    test_steps,
    validate_report,
)

SKIP = (PRIVATE - {"package.json", "package-lock.json"}) | {
    "build",
    "dist",
    "out",
    "target",
    "vendor",
    "cache",
    "coverage",
    "tmp",
    "logs",
    "env",
    "packages-cache",
    "bower_components",
    "site-packages",
    "runtime",
    "backups",
}
SOURCE = set(TYPES) | set(
    (
        ".md .txt .rst .xml .tsx .jsx .ts .vue .svelte .astro .scss .sass .less .toml "
        ".php .py .rb .rs .go .cs .c .cpp .h .hpp .java .swift .kt .sh .bat .ps1 .sql "
        ".yaml .yml .qss .cjs .mts .csv .dart .lua .gd .ini .cfg .conf .lock"
    ).split()
)
SECRET = re.compile(
    rb"sk-(?:admin-|proj-)?[A-Za-z0-9_-]{22,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    rb"(?i:(?:password|secret|api[-_]?key|access[-_]?token)\s*[:=]\s*[\"']?[^\s\"']{8,})"
)
MAX_BYTES = 64 * 1024 * 1024
MAX_FILES = 1200
MAX_ITEM = 8 * 1024 * 1024
HISTORY = 12


def storage(ws, profile, folder):
    ident = json.dumps([ws.file.name, profile, os.path.normcase(str(folder))])
    return ws.file.parent / "project-tools" / hashlib.sha256(ident.encode()).hexdigest()


def read(path, default=None):
    try:
        if path.stat().st_size > 2_000_000:
            raise ValueError("The project history entry is too large.")
        return json.loads(path.read_text(encoding="utf8"))
    except FileNotFoundError:
        return default
    except (ValueError, OSError):
        raise ValueError("A local history file could not be read.") from None


def saved_steps(store):
    return test_steps(read(store / "interactions.json", []))


def put_steps(store, steps):
    atomic_json(store / "interactions.json", test_steps(steps))


def steps_key(steps):
    return hashlib.sha256(json.dumps(test_steps(steps), sort_keys=True).encode()).hexdigest()


def source_changed(folder, report):
    """Check only files previously read by this static page, never a server."""
    if not report or not report.get("assets"):
        return False
    try:
        site = Site(folder, report["entry"])
        site.watched = {name: tuple(meta) if meta else None for name, meta in report["assets"].items()}
        return site.changed()
    except (OSError, ValueError, TypeError, AttributeError):
        return True


def token():
    return f"{time.time_ns():020d}-{uuid4().hex[:10]}"


def captures(store):
    return sorted(
        (p for p in (store / "checks").glob("*-*") if not p.is_symlink() and (p / "report.json").is_file()),
        reverse=True,
    )


def reports(store):
    for path in captures(store):
        try:
            item = read(path / "report.json")
            if (
                not item
                or not isinstance(item.get("time"), (float, int))
                or not isinstance(item.get("label"), str)
            ):
                continue
            if not item.get("failure"):
                validate_report(item, item["entry"])
            yield path, item
        except (AttributeError, KeyError, ValueError, TypeError):
            continue


def clear_history(store):
    """Only delete checkpoint archives and completed check folders for this project."""
    for path in checkpoints(store):
        path.unlink(missing_ok=True)
    for path in captures(store):
        shutil.rmtree(path)


def verify_page(store, folder, choice, *, owner=None, label="Manual", steps=None, keep=True):
    from web_preview import verify

    if steps is None:
        steps = saved_steps(store)
    if not keep:
        return verify(folder, choice, owner, steps=steps)
    dest = store / "checks" / token()
    dest.mkdir(parents=True, mode=0o700)
    try:
        result = verify(folder, choice, owner, steps=steps, pictures=dest)
        result.update(time=time.time(), label=label, stepsKey=steps_key(steps))
        atomic_json(dest / "report.json", result)
    except Exception as exc:
        shutil.rmtree(dest, ignore_errors=True)
        if (
            label != "Before work"
            and isinstance(exc, (OSError, ValueError))
            and not getattr(owner, "cancelled", False)
        ):
            # Never leave the previous passing report looking current after a failed verification.
            reason = (
                str(exc)[:260]
                if isinstance(exc, ValueError)
                else "Could not load the page or save the report."
            )
            failure = dict(
                time=time.time(),
                label=label,
                entry=choice,
                failure=reason,
                sizes=[],
                tests=len(steps),
                stepsKey=steps_key(steps),
            )
            try:
                atomic_json(dest / "report.json", failure)
            except OSError:
                pass
        raise
    finally:
        for old in captures(store)[HISTORY:]:
            shutil.rmtree(old, ignore_errors=True)
    return result


def tracked(rel):
    if (
        not isinstance(rel, str)
        or not 1 <= len(rel) <= 600
        or not rel.isprintable()
        or "\\" in rel
        or ":" in rel
    ):
        return False
    for part in rel.split("/"):
        if (
            not part
            or part.startswith(".")
            or part.endswith((" ", "."))
            or part.casefold() in SKIP
            or re.fullmatch(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", part)
        ):
            return False
    name = rel.split("/")[-1].lower()
    if re.search(
        r"(^|[._-])(auth|key|credentials?|secrets?|passwords?|tokens?|cookies?|vault|session|private|env)([._-]|$)",
        name,
    ):
        return False
    return Path(name).suffix in SOURCE or name in {
        "makefile",
        "dockerfile",
        "license",
        "readme",
        "package.json",
    }


def file_info(root, rel):
    if not tracked(rel):
        raise ValueError("Invalid checkpoint filename.")
    root_path(root)
    path = root
    for part in rel.split("/"):
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise ValueError("A project path is a link or junction.")
    if not path.resolve().is_relative_to(root):
        raise ValueError("The file is outside the project.")
    try:
        st = path.stat()
    except FileNotFoundError:
        return path, None
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > MAX_ITEM:
        raise ValueError("A file is too large, shared or special.")
    return path, st


def contents(root, rel):
    path, meta = file_info(root, rel)
    if meta is None:
        return None
    data = stable_read(path, meta)
    if SECRET.search(data):
        raise ValueError("Potentially sensitive file excluded.")
    return data, meta.st_mode & 0o777


def fingerprint(value):
    if value is None:
        return None
    return hashlib.sha256(value[0]).hexdigest(), value[1]


def scan(folder, store, cancelled=lambda: False):
    root = root_path(folder)
    private = locations.STATE.resolve()
    if root.is_relative_to(private):
        raise ValueError("Choose a source folder outside Custom Codex’s private storage.")
    data, skipped, total, examined = {}, 0, 0, 0

    def failed(_):
        raise ValueError("A folder is unavailable for checkpointing.")

    for base, dirs, files in os.walk(root, onerror=failed):
        base = Path(base)
        total_dirs = len(dirs)
        dirs[:] = [
            name
            for name in dirs
            if not name.startswith(".")
            and name.casefold() not in SKIP
            and not (base / name).is_symlink()
            and not (base / name).is_junction()
            and (base / name) != private
            and not store.is_relative_to(base / name)
        ]
        skipped += total_dirs-len(dirs)
        examined += len(files) + 1
        if examined > 16000 or len(data) > MAX_FILES:
            raise ValueError(
                "The project is too large for a local checkpoint. Choose a smaller source folder."
            )
        for name in sorted(files):
            if cancelled():
                raise ValueError("Checkpoint stopped.")
            rel = (base / name).relative_to(root).as_posix()
            if not tracked(rel):
                skipped += 1
                continue
            try:
                value = contents(root, rel)
            except FileChanged:
                raise
            except ValueError:
                skipped += 1
                continue
            if value is None:
                raise ValueError("Files changed. Review the checkpoint again.")
            total += len(value[0])
            if total > MAX_BYTES or len(data) >= MAX_FILES:
                raise ValueError("A checkpoint can include at most 1,200 source files and 64 MB.")
            data[rel] = value
    return data, skipped


def checkpoints(store):
    return sorted(
        (p for p in (store / "points").glob("*.zip") if p.is_file() and not p.is_symlink()), reverse=True
    )


def summary(path):
    with zipfile.ZipFile(path) as z:
        if z.getinfo("index.json").file_size > 1500000:
            raise ValueError("Invalid checkpoint.")
        return json.loads(z.read("index.json"))


def snapshot(folder, store, label, cancelled=lambda: False):
    data, skipped = scan(folder, store, cancelled)
    return save_files(store, label, data, skipped, cancelled)


def save_files(store, label, data, skipped, cancelled=lambda: False):
    dest = store / "points" / (token() + ".zip")
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    index = dict(time=time.time(), label=str(label)[:90], skipped=skipped, files={})
    temp = dest.with_suffix(".part")
    try:
        with temp.open("xb") as f:
            os.chmod(temp, 0o600)
            with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as z:
                for i, (rel, value) in enumerate(data.items()):
                    if cancelled():
                        raise ValueError("Checkpoint stopped.")
                    index["files"][rel] = [i, *fingerprint(value)]
                    z.writestr(str(i), value[0])
                z.writestr("index.json", json.dumps(index))
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)
    for old in checkpoints(store)[HISTORY:]:
        old.unlink(missing_ok=True)
    return dest


def original(path):
    rows = summary(path)["files"]
    if not isinstance(rows, dict) or len(rows) > MAX_FILES:
        raise ValueError("Invalid checkpoint.")
    data, total = {}, 0
    with zipfile.ZipFile(path) as archive:
        for rel, (index, digest, mode) in rows.items():
            if not tracked(rel) or type(mode) is not int or not 0 <= mode <= 0o777:
                raise ValueError("Invalid checkpoint name or file mode.")
            info = archive.getinfo(str(index))
            total += info.file_size
            if info.file_size > MAX_ITEM or total > MAX_BYTES:
                raise ValueError("Invalid checkpoint size.")
            value = archive.read(info), mode
            if fingerprint(value)[0] != digest or SECRET.search(value[0]):
                raise ValueError("Invalid checkpoint contents.")
            data[rel] = value
    return data


@dataclass
class Comparison:
    before: dict
    now: dict
    skipped: int

    def changes(self):
        return {
            rel: "Added" if rel not in self.before else "Deleted" if rel not in self.now else "Changed"
            for rel in sorted(self.before.keys() | self.now.keys())
            if self.before.get(rel) != self.now.get(rel)
        }

    def diff(self, rel):
        then, now = self.before.get(rel), self.now.get(rel)
        a, b = (then or (b"",))[0], (now or (b"",))[0]
        if a == b:
            return "Only file permissions or existence changed."
        if len(a) + len(b) > 196608 or b"\0" in a + b:
            return f"Binary or large file. Size changed from {len(a):,} to {len(b):,} bytes."
        lines = [x.decode("utf8", errors="replace").splitlines(keepends=True) for x in (a, b)]
        if max(map(len, lines)) > 3000:
            return "This file has too many lines for an inline comparison."
        return "".join(difflib.unified_diff(*lines, fromfile="Checkpoint", tofile="Now"))[:35000]


def compare(folder, store, path):
    if path not in checkpoints(store):
        raise ValueError("Choose an available checkpoint.")
    data, skipped = scan(folder, store)
    return Comparison(original(path), data, skipped)


def write_file(root, rel, value, expected):
    if contents(root, rel) != expected:
        raise ValueError("The file changed since review. Compare it again.")
    path, _ = file_info(root, rel)
    if value is None:
        path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    file_info(root, rel)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            out.write(value[0])
            out.flush()
            os.fsync(out.fileno())
            out.close()
            temp.chmod(value[1])
            if contents(root, rel) != expected:
                raise ValueError("The file changed since review.")
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def restore(folder, store, reviewed, selected):
    root = root_path(folder)
    changes = reviewed.changes()
    if not selected or not set(selected).issubset(changes):
        raise ValueError("Select reviewed changes to undo.")
    current, skipped = scan(folder, store)
    if any(contents(root, rel) != reviewed.now.get(rel) for rel in selected):
        raise ValueError("Some files changed. Review the comparison again.")
    recovery = save_files(store, "Before restore", current, skipped)
    written = []
    try:
        for rel in dict.fromkeys(selected):
            write_file(root, rel, reviewed.before.get(rel), reviewed.now.get(rel))
            written.append(rel)
    except Exception:
        for rel in reversed(written):
            write_file(root, rel, current.get(rel), reviewed.before.get(rel))
        raise
    return recovery


def describe(path):
    index = summary(path)
    when = datetime.fromtimestamp(index["time"]).strftime("%d %b, %H:%M:%S")
    n = len(index["files"])
    return f"{when}  ·  {index['label']}  ·  {n} file{'s' if n != 1 else ''}  ·  {index['skipped']} excluded"
