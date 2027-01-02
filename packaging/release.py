"""Create the six user downloads and a private-data-free source bundle."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
from pathlib import Path
import os
import re
import stat
import tarfile
import zipfile

from dependencies import TARGETS, HERE, CODEX
from stage import APP_FILES, EXTRAS, ROOT, resources, app_folder, input_file
from notices import SOURCES

VERSION = "4.0.0"
# The credit reader has its own version. Its code and permissions are unchanged in this release.
READER_VERSION = "3.0.5"
PREFIX = f"Custom-Codex-{VERSION}-"
OUTPUT = ROOT / "dist"
PREVIEWS = ["speed.png", "linked-chat.png", "dashboard.png", "dashboard-light.png", "welcome.png", "chat.png", "queue.png", "blocks.png", "new-task.png", "needs-me.png", "schedule.png", "settings.png", "account.png", "monitor.png", "limits.png", "live-chat.png", "github.png", "completion.png", "builds.png", "programs.png"]
TESTS = ["test_speed.py", "test_speed_ui.py", "test_queue_blocks.py","test_queue_policy.py","test_shared_chat.py","test_software_updates.py","test_project_review.py","test_builds.py","test_version303.py","test_github_updates.py", "test_task_limits.py", "test_live_tasks.py", "test_queue_projects.py", "test_progress_indicators.py", "test_release.py", "test_browser.py", "test_project_tools.py", "test_app_sync.py", "test_project_setup.py", "test_native.py", "test_features.py", "test_chat_tools.py", "test_inventory.py", "test_transport.py", "test_workspace.py", "test_pc.py",
         "test_allowance.py", "test_credit_link.py", "test_credit_reader.cjs", "test_deletion.py", "test_models.py",
         "test_context4.py", "test_conversation4.py", "test_local_centre.py", "test_outputs.py",
         "test_research_ui.py", "test_roadmap.py", "test_roadmap_transport.py", "test_roadmap_ui.py",
         "test_side_chat.py", "test_turn_control.py", "test_task_move.py", "test_queue_agents.py", "test_batch_defaults.py",
         "test_task_archive.py", "test_status_links.py",
         "test_context_menus.py"]
BUILD = """app.manifest compile.py CustomCodex.icns CustomCodex.ico dependencies.py icons.py launcher.c flite.lock.json sign_update.py
notices.lock.json notices.py release.py runtime.lock.json smoke.py stage.py windows.rc xcb.lock.json libsecret.lock.json
verify.py download_page.py previews.py local_preview.py""".split() + ["Read me.txt", "Third party.txt"]
home = Path.home()
if home.parts[-3:] == (".local", "share", "chatgpt-home"):
    home = home.parents[2]
DENIED = [str(home).encode()] if len(home.parts) >= 3 else [str(ROOT).encode()]
PRIVATE_NAMES = {"auth.json", "workspace.json", "session.json", ".env", "config.toml", "auth.json.bak",
                 "state_5.sqlite", "history.jsonl", "instance.lock", "release.ed25519", "vault.ccv", "verified.zip"}


def label(target):
    osname, arch = target.split("-")
    return {"macos": "macOS", "linux": "Linux", "windows": "Windows"}[osname] + "-" + arch


def filename(target):
    return PREFIX + label(target) + (".tar.gz" if target.startswith("linux") else ".zip")


def refresh_notes():
    """Keep the offline About screen in sync with the local Markdown guide."""
    path = ROOT / "release_notes.json"
    guide = (ROOT / f"RELEASE_NOTES_{VERSION}.md").read_text(encoding="utf8")
    data = json.loads(path.read_text(encoding="utf8"))
    lines = []
    for line in guide.splitlines():
        if line.startswith("| ---"):
            continue
        if line.startswith("| "):
            line = "  —  ".join(cell.strip() for cell in line.strip("|").split("|"))
        line = re.sub(r"^#{1,3} ", "", line).replace("**", "").replace("`", "")
        lines.append("• " + line[2:] if line.startswith("- ") else line)
    data.update(version=VERSION, details="\n".join(lines).strip().split("\n\n"))
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def hash_file(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def validate_source(file, data):
    if any(t in data for t in DENIED) or re.search(rb"sk-(?:proj-|admin-)?[A-Za-z0-9_-]{36,}", data):
        raise ValueError("Private marker in " + str(file))


def validate_stage(target):
    base, res = app_folder(target), resources(target)
    relative_files = set(APP_FILES + EXTRAS[target.split("-")[0]])
    assert {f.name for f in (res / "app").iterdir()} == relative_files
    for filename in relative_files:
        f = res / "app" / filename
        assert f.read_bytes() == (ROOT / filename).read_bytes(), f"Refresh {filename} in {target} first"
        validate_source(f, f.read_bytes())
    for file in base.rglob("*"):
        if file.is_symlink():
            assert file.resolve(strict=True).is_relative_to(base)
        assert file.name not in PRIVATE_NAMES, file
        assert file.suffix not in (".pyc", ".sqlite", ".db", ".log", ".jsonl"), file
        if file.is_file() and file.stat().st_size < 2_000_000 and file.suffix in (
                ".py", ".md", ".txt", ".js", ".html", ".json", ".qss", ".xml", ".plist", ".svg"):
            validate_source(file, file.read_bytes())
    manifest = json.loads((res / "codex/codex-package.json").read_text(encoding="utf8"))
    assert manifest["version"] == CODEX
    assert manifest["target"].startswith("aarch64" if target.endswith("arm64") else "x86_64")
    if target.startswith("macos"):
        assert (base / "Contents/Info.plist").is_file()
        assert (res / "Read me.txt").is_file()
    else:
        assert (base / "Read me.txt").is_file()


def add_zip(z, file, name):
    if file.is_symlink():
        item = zipfile.ZipInfo(name)
        item.create_system = 3
        item.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(item, os.readlink(file))
    elif file.is_file():
        info = zipfile.ZipInfo(name)
        info.create_system = 3
        info.external_attr = (stat.S_IFREG | (0o755 if os.access(file, os.X_OK) else 0o644)) << 16
        info.compress_type = zipfile.ZIP_DEFLATED
        info._compresslevel = 6
        import shutil
        with file.open("rb") as src, z.open(info, "w") as dst:
            shutil.copyfileobj(src, dst, 262144)


def create(target):
    validate_stage(target)
    root = app_folder(target)
    path = OUTPUT / filename(target)
    partial = path.with_suffix(path.suffix + ".part")
    if target.startswith("linux"):
        def public(member):
            member.uid = member.gid = 0
            member.uname = member.gname = ""
            member.mode = 0o755 if (member.isdir() or member.mode & 0o111) else 0o644
            member.mtime = 0
            return member
        with tarfile.open(partial, "w:gz", compresslevel=6) as tar:
            tar.add(root, arcname=root.name, filter=public)
    else:
        with zipfile.ZipFile(partial, "w") as z:
            for f in sorted(root.rglob("*")):
                add_zip(z, f, str(f.relative_to(root.parent).as_posix()))
    os.replace(partial, path)
    print("Built", path.name, path.stat().st_size, flush=True)


def companion():
    with zipfile.ZipFile(OUTPUT / (PREFIX + "Qt-sources.zip"), "w", compression=zipfile.ZIP_STORED) as z:
        for name, data in json.loads(SOURCES.read_text(encoding="utf8"))["source"].items():
            z.write(input_file(data), name)
        z.write(SOURCES, SOURCES.name)
        z.write(HERE / "Third party.txt", "Third party.txt")
    paths = [ROOT / name for name in APP_FILES + TESTS + ["README.md", f"RELEASE_NOTES_{VERSION}.md"]]
    paths += [ROOT / name for entries in EXTRAS.values() for name in entries]
    paths += [HERE / name for name in BUILD]
    paths += [HERE / name for name in PREVIEWS]
    with zipfile.ZipFile(OUTPUT / (PREFIX + "Source.zip"), "w") as z:
        for f in sorted(paths):
            validate_source(f, f.read_bytes())
            add_zip(z, f, "Custom Codex/" + f.relative_to(ROOT).as_posix())


def checksums():
    paths = sorted(p for p in OUTPUT.glob(PREFIX + "*") if p.suffix in (".zip", ".gz"))
    (OUTPUT / "SHA256SUMS.txt").write_text("".join(f"{hash_file(p)}  {p.name}\n" for p in paths), encoding="utf8")


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("targets", nargs="*")
    args.add_argument("--companions", action="store_true")
    args.add_argument("--check-only", action="store_true")
    args.add_argument("--notes-only", action="store_true",
                      help="Refresh the offline release notes from the versioned Markdown guide and exit.")
    opt = args.parse_args()
    if opt.notes_only:
        refresh_notes()
        raise SystemExit
    OUTPUT.mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = [pool.submit(validate_stage if opt.check_only else create, target) for target in
                 opt.targets or ([] if opt.companions else TARGETS)]
        for future in as_completed(tasks):
            future.result()
    if not opt.check_only:
        if not opt.targets or opt.companions:
            companion()
            from download_page import make_page
            make_page()
        checksums()
