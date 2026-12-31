"""Opt-in Markdown project briefs for local editors, Codex and ChatGPT file transfer."""

from copy import deepcopy
import hashlib
import os
from pathlib import Path
import re
import tempfile

from chat_context import note_values
from handoff import scrub
from inventory import clean_text, indexed_rows, summarize
from local_sync import tracked
from project_setup import steps_from_text

NAME = "CUSTOM_CODEX.md"
MAX = 1024 * 1024
CHANGED = "The brief was changed outside Custom Codex. Review the edited file before updating it."


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def make_brief(project, settings, include_notes=False):
    profile = project["profile"]
    if any(t.get("profile", profile) != profile for t in [*project["threads"], *project["jobs"]]):
        # A locally grouped foreign conversation can supply reply checklists and goals.
        # Recompute evidence from just the original profile before writing a shared file.
        project = dict(project, threads=[t for t in project["threads"] if t.get("profile", profile) == profile],
                       jobs=[j for j in project["jobs"] if j.get("profile", profile) == profile])
        summarize(project, project["manual"])
    scope = project["key"].removeprefix(profile + "/")
    lines = ["# " + clean_text(project["name"]), "", "Custom Codex project brief", ""]
    if include_notes:
        notes = note_values(settings, profile, scope)[1]
        lines.extend(["## Project notes", "", notes, ""])
    lines += ["## Checklist", ""]
    for item in project["manual"]:
        lines.append(("- [x] " if item["status"] == "completed" else "- [ ] ") + clean_text(item["step"], 500))
    lines += [
        "",
        "## Project status",
        "",
        project["status"] + "  ·  Priority " + (project["priority"] or "unset"),
        "Folders  ·  " + ", ".join(Path(path).name for path in project["roots"]),
        "",
    ]
    for label, steps in project["evidence"]:
        if label not in ("My checklist", "Queue tasks") and steps:
            lines += ["### " + label, ""]
            lines += [("- [x] " if done else "- [ ] ") + clean_text(text, 500) for text, done in steps]
            lines.append("")
    lines += ["### Queue", ""]
    lines.extend(
        "- "
        + clean_text(j["title"])
        + "  ·  "
        + j["state"]
        + ("  ·  Auto-resume" if j["auto"] else "  ·  Manual")
        for j in project["jobs"]
    )
    if not project["jobs"]:
        lines.append("No queued work.")
    lines += ["", "### Conversations", ""]
    lines.extend("- " + clean_text(t["title"]) for t in project["threads"] if not t.get("archived"))
    lines += [
        "",
        "Edit only the checklist and any project notes above. Return changes to Custom Codex for review.",
        "Project status, queue and chat titles are read-only summaries. This file cannot start tasks.",
        "",
    ]
    text = scrub("\n".join(lines))
    if len(text.encode("utf8")) > MAX:
        raise ValueError("This brief exceeds 1 MB. Shorten the notes or checklist.")
    return text


def parse_brief(text):
    text = text.replace("\r\n", "\n").strip() + "\n"
    if (
        "\0" in text
        or len(text.encode("utf8")) > MAX
        or scrub(text) != text
        or "[key removed]" in text
        or text.count("\n## Checklist\n") != 1
        or text.count("\n## Project status\n") != 1
        or text.count("\n## Project notes\n") > 1
    ):
        raise ValueError("Choose an unambiguous Custom Codex brief with no keys or hidden fields.")
    before, rest = text.split("\n## Checklist\n", 1)
    if "\n## Project status\n" not in rest:
        raise ValueError("Keep the original headings and their order.")
    checklist = rest.split("\n## Project status\n", 1)[0]
    for line in checklist.splitlines():
        if line.strip() and not re.fullmatch(r"[-+*] \[[ xX]\]\s+.+", line.strip()):
            raise ValueError("Checklist lines must start with - [ ] or - [x].")
    notes = None
    if "\n## Project notes\n" in before:
        notes = before.split("\n## Project notes\n", 1)[1].strip()
        if len(notes) > 12000:
            raise ValueError("Limit project notes to 12,000 characters.")
    return notes, steps_from_text(checklist)


def _read_bytes(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.resolve() != path:
        raise ValueError("Choose a regular project brief. The file may have moved.")
    with path.open("rb") as file:
        raw = file.read(MAX + 1)
    if len(raw) > MAX:
        raise ValueError("The file exceeds 1 MB.")
    return raw


def read_file(path):
    raw = _read_bytes(path)
    try:
        return raw.decode("utf-8-sig"), digest(raw)
    except UnicodeError:
        raise ValueError("Choose a UTF-8 Markdown file.") from None


def _replace(path, raw, previous):
    if path.resolve() != path or not path.parent.is_dir() or path.is_symlink():
        raise ValueError("Check the project folder. Its location has changed.")
    if not previous:
        if path.exists():
            raise ValueError("CUSTOM_CODEX.md already exists. Move it first or review it as an edited brief.")
        with open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as f:
            f.write(raw)
        return
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".brief-", delete=False) as f:
            temporary = Path(f.name)
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        if read_file(path)[1] != previous:
            raise ValueError(CHANGED)
        os.replace(temporary, path)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def _save(ws, key, link):
    prior = ws.settings
    ws.settings = deepcopy(prior)
    entries = ws.settings.setdefault("briefs", {})
    if link:
        entries[key] = link
    else:
        entries.pop(key, None)
    try:
        ws.save()
    except Exception:
        ws.settings = prior
        raise
    ws.brief_errors.pop(key, None)
    ws.catalog_revision += 1


def check(ws, profile):
    if (
        ws.deleting
        or ws.closing
        or ws.account_changed
        or profile != ws.settings["profile"]
        or profile not in ws.catalog
    ):
        raise ValueError("Refresh and select the project in its original profile.")


def link(ws, profile, key, folder, notes, reviewed):
    with ws.lock:
        check(ws, profile)
        project = tracked(ws, profile, key)
        if (
            not project["roots"]
            or folder != project["roots"][0]
            or make_brief(project, ws.settings, notes) != reviewed
            or key in ws.settings.get("briefs", {})
        ):
            raise ValueError("The project changed. Reopen Sync and review the brief.")
        raw = reviewed.encode("utf8")
        path = Path(folder) / NAME
        _replace(path, raw, None)
        _save(ws, key, dict(path=str(path), notes=bool(notes), digest=digest(raw)))


def unlink(ws, profile, key):
    with ws.lock:
        check(ws, profile)
        if not key.startswith(profile + "/"):
            raise ValueError("Select a project in this profile.")
        _save(ws, key, None)


def refresh_links(ws, profile):
    """Called after a successful local scan. Never write over an external edit."""
    with ws.lock:
        links = ws.settings.get("briefs", {})
        if (
            not links
            or ws.deleting
            or ws.closing
            or ws.account_changed
            or ws.briefs_paused
            or profile != ws.settings["profile"]
            or profile not in ws.catalog
        ):
            return
        index = {p["key"]: p for p in indexed_rows(profile, ws.catalog[profile], ws.settings, ws.jobs)}
        for key, config in list(links.items()):
            if not key.startswith(profile + "/"):
                continue
            try:
                p = index.get(key)
                if not p or key in ws.settings["hiddenProjects"] or not p["roots"]:
                    raise ValueError("The project is unavailable or hidden. Brief updates paused.")
                path = Path(p["roots"][0]) / NAME
                if str(path) != config["path"] or read_file(path)[1] != config["digest"]:
                    raise ValueError(CHANGED)
                raw = make_brief(p, ws.settings, config["notes"]).encode("utf8")
                if digest(raw) != config["digest"]:
                    _replace(path, raw, config["digest"])
                    _save(ws, key, dict(config, digest=digest(raw)))
                ws.brief_errors.pop(key, None)
            except (ValueError, OSError) as exc:
                ws.brief_errors[key] = str(exc)


def import_edits(ws, profile, key, reviewed, text, source=None, expected=None, *, keep_link=False):
    """Import only the two reviewed editable fields. Never import settings, commands or queue authorization."""
    notes, steps = parse_brief(text)
    with ws.lock:
        check(ws, profile)
        project = tracked(ws, profile, key)
        if make_brief(project, ws.settings, True) != reviewed or ws.active:
            raise ValueError("The project changed or a task is running. Review the project again.")
        raw = _read_bytes(source) if source else None
        if source and (digest(raw) != expected or raw.decode("utf-8-sig") != text):
            raise ValueError(CHANGED)
        prior = ws.settings
        settings = deepcopy(prior)
        settings["checklists"][key] = steps
        if notes is not None:
            scope = key.removeprefix(profile + "/")
            prefs = settings.setdefault("chatLibrary", {}).setdefault(profile, {})
            values = prefs.setdefault("projects", {})
            if notes:
                values[scope] = notes
            else:
                values.pop(scope, None)
            if note_values(prior, profile, scope)[1] != notes:
                prefs.get("queueProjects", {}).pop(scope, None)
        active = settings.get("briefs", {}).get(key)
        own_file = active and source and active["path"] == str(source)
        backup = None
        if keep_link:
            if not own_file or not project["roots"] or Path(project["roots"][0]) / NAME != source:
                raise ValueError("The live link changed. Reopen Sync and review the brief again.")
            # Only a successful backup and an explicit review can acknowledge an external edit.
            # The next scan still verifies the digest before publishing the generated version.
            try:
                with tempfile.NamedTemporaryFile(
                    dir=source.parent, prefix="CUSTOM_CODEX.edited-", suffix=".md", delete=False
                ) as copy:
                    backup = Path(copy.name)
                    copy.write(raw)
                    copy.flush()
                    os.fsync(copy.fileno())
            except OSError:
                if backup:
                    backup.unlink(missing_ok=True)
                raise
            if digest(_read_bytes(backup)) != expected or digest(_read_bytes(source)) != expected:
                raise ValueError(CHANGED)
            active["digest"] = expected
        elif own_file:
            settings["briefs"].pop(key)
        ws.settings = settings
        try:
            ws.save()
        except Exception:
            ws.settings = prior
            raise
        ws.brief_errors.pop(key, None)
        ws.catalog_revision += 1
        ws.scan.set()
        return backup
