"""Portable, reviewable Markdown for the local project board. Imported work is always proposed."""
import os
from pathlib import Path
import re
import tempfile

import inventory
import roadmap


FIRST_LINE = "# Custom Codex project roadmap"
MAX_BYTES = 8_000_000
BLOCKS = (("Details", "details"), ("Completion criteria", "criteria"), ("Restrictions", "restrictions"),
          ("Steps", "steps"), ("Implementation record", "implementation"), ("Verification record", "verification"))


def _block(title, text):
    return ["", "### " + title, *("> " + line for line in text.splitlines())]


def markdown(name, records):
    """Write explicit references within this file, never chat IDs, job IDs or machine paths."""
    lines = [FIRST_LINE, "", "Project · " + inventory.clean_text(name),
             "", "Imports start as proposals. Approvals, queue tasks and conversation links stay on this computer."]
    refs = {ident: str(i) for i, ident in enumerate(records, 1)}
    for ident, item in records.items():
        lines += ["", "## " + refs[ident] + " · " + item["title"], "",
                  "- Type: " + item["kind"], "- Priority: " + item["priority"],
                  "- Milestone: " + item["milestone"], "- Status: " + item["status"],
                  "- Prerequisites: " + ", ".join(refs[ref] for ref in item["dependencies"])]
        for heading, key in BLOCKS:
            value = roadmap.step_lines(item["steps"]) if key == "steps" else item.get(key)
            if value:
                lines.extend(_block(heading, value))
    return "\n".join(lines) + "\n"


def release_notes(name, records, milestone=None):
    """Draft from accepted items only. Keep unverified work clearly separate."""
    selected = [item for item in records.values() if milestone is None or item["milestone"] == milestone]
    lines = ["# " + inventory.clean_text(name) + " · Draft release notes"]
    if milestone:
        lines.extend(["", "Milestone · " + milestone])
    for title, status, bug in (("Changes", "Verified", False), ("Fixes", "Verified", True),
                               ("Awaiting verification", "Implemented", None)):
        items = [item for item in selected if item["status"] == status and
                 (bug is None or (item["kind"] == "Bug") == bug)]
        if items:
            lines.extend(["", "## " + title, ""])
            for item in items:
                prefix = item["milestone"] + " · " if milestone is None and item["milestone"] else ""
                lines.append("- " + prefix + item["title"])
    if not any(line.startswith("## ") for line in lines):
        lines += ["", "No implemented or verified items yet."]
    return "\n".join(lines) + "\n"


def _native(text):
    rows = []
    sections = {"### " + title: key for title, key in BLOCKS}
    values = {"Type": "kind", "Priority": "priority", "Milestone": "milestone"}
    block = None
    for line in text.splitlines():
        if line.startswith("## "):
            if len(rows) >= roadmap.MAX_ITEMS:
                raise ValueError(f"Import up to {roadmap.MAX_ITEMS} proposals at a time.")
            number, _, title = line[3:].partition(" · ")
            if number != str(len(rows) + 1) or not title:
                raise ValueError("Keep local roadmap headings numbered in their original order.")
            rows.append({"title": title})
            block = None
        elif not rows or not line:
            continue
        elif line in sections:
            block = sections[line]
        elif block and (line.startswith("> ") or line == ">"):
            content = rows[-1]
            if block not in ("implementation", "verification"):
                content[block] = (content.get(block, "") + "\n" if block in content else "") + line[2:]
                if len(content[block]) > roadmap.TEXT_FIELDS.get(block, roadmap.MAX_STEPS * 620):
                    raise ValueError("Keep roadmap sections within their original length limits.")
        elif line.startswith("- ") and not block:
            key, _, value = line[2:].partition(":")
            if key in values:
                rows[-1][values[key]] = value.strip()
            elif key == "Prerequisites" and value.strip():
                indexes = [i.strip() for i in value.split(",")]
                if len(indexes) > roadmap.MAX_ITEMS or any(not re.fullmatch(r"[0-9]{1,4}", i) for i in indexes):
                    raise ValueError("Enter comma-separated prerequisite numbers.")
                rows[-1]["references"] = [int(i) - 1 for i in indexes]
            elif key not in ("Prerequisites", "Status"):
                raise ValueError("Unknown roadmap field. Review the file first.")
        else:
            raise ValueError("Review the roadmap format. Use quoted lines for section contents.")
    return rows


def _plain(text):
    """Extract explicit checkboxes and numbered proposal tables outside code examples."""
    rows, fence, group, section = [], "", "", None
    for line in text.splitlines():
        if fence:
            if line.strip().startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
            continue
        if start := re.match(r"^\s*(`{3,}|~{3,})", line):
            fence = start[1]
            continue
        if line.startswith("## "):
            group = inventory.clean_text(line[3:], 65)
        if box := inventory.CHECKBOX.match(line):
            rows.append(dict(title=inventory.clean_text(box[2], 140), details=box[2].strip(), kind="Idea",
                             milestone=group))
            section = None
        elif line.startswith("|"):
            section = None
            parts = [p.strip() for p in line.strip("|").split("|")]
            if len(parts) >= 2 and re.fullmatch(r"[A-Za-z]{1,10}-?[0-9]+", parts[0]):
                rows.append(dict(title=inventory.clean_text(" · ".join(parts[:2]), 140), kind="Idea",
                                 details="\n".join(parts[2:]), milestone=group))
        elif proposal := re.match(r"^(?:### |\*\*)([A-Za-z]{1,10}-?[0-9]+ · .*?)(?:\*\*.*)?$", line):
            section = dict(title=inventory.clean_text(proposal[1], 140), kind="Idea", milestone=group,
                           details=line.partition(proposal[1])[2].removeprefix("**").strip(" —"))
            rows.append(section)
        elif line.startswith("#"):
            section = None
        elif section is not None:
            section["details"] += "\n" + line
            if len(section["details"]) > roadmap.TEXT_FIELDS["details"]:
                raise ValueError("A proposal contains too much text. Split the section into smaller items.")
        if len(rows) > roadmap.MAX_ITEMS:
            raise ValueError(f"Import up to {roadmap.MAX_ITEMS} proposals at a time.")
    return rows


def parse(text):
    if "\0" in text or len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError("Choose a UTF-8 Markdown file up to 8 MB.")
    rows = _native(text) if text.splitlines()[:1] == [FIRST_LINE] else _plain(text)
    if not rows:
        raise ValueError("Choose exported roadmap Markdown, a proposal table or a Markdown checklist.")
    for row in rows:
        roadmap.fields(row)
        if any(index < 0 or index >= len(rows) for index in row.get("references", ())):
            raise ValueError("The file refers to a missing prerequisite.")
    return rows


def read(path):
    path = Path(path)
    if path.suffix.lower() not in (".md", ".markdown", ".txt") or path.is_symlink() or not path.is_file():
        raise ValueError("Select a regular local Markdown or text file.")
    with path.open("rb") as src:
        raw = src.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Choose a file up to 8 MB.")
    return parse(raw.decode("utf-8-sig"))


def write(path, text):
    path = Path(path)
    if path.suffix.lower() not in (".md", ".markdown") or path.is_symlink():
        raise ValueError("Choose a regular Markdown file ending in .md or .markdown.")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
            tmp = Path(out.name)
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)
