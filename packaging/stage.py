"""Assemble a relocatable app from an explicit public source list and hash-locked runtime files."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import json
import plistlib
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from dependencies import HERE, CACHE, LOCK, TARGETS, cached, valid
from notices import SOURCES, WEB_NOTICES, browser_notices

ROOT = HERE.parent
STAGE = CACHE / "stage"
APP_FILES = """queue_blocks.py queue_selection.py shared_chat.py queue_settings.py queue_policy.py approval_policy.py approval_ui.py task_control.py task_panel.py task_stats.py task_limits.py
software_updates.py software_ui.py project_review.py review_ui.py project_builds.py build_launcher.py builds_ui.py
system_usage.py monitor_ui.py recovery.py recovery_ui.py release_plan.py
web_preview.py browser_engine.py browser_probe.js browser_step.js
browser_surface.py output_data.py outputs_ui.py prototype_ui.py
chat_state.py transcript_ui.py local_undo.py message_tools.py local_context.py context_ui.py
live_control.py live_ui.py side_session.py side_chat.py
local_health.py notifications_ui.py support_ui.py research_ui.py release_notes.json
roadmap.py roadmap_files.py roadmap_ui.py roadmap_work.py queue_agents.py context_menus.py
batch_defaults.py batch_ui.py task_archive.py archive_ui.py status_ui.py
appearance.py browser_window.py check_controls.py dev_server.py project_health.py project_history.py project_spend.py run_checks.py web_reports.py
sync_center.py handoff.py project_brief.py local_sync.py project_setup.py project_wizard.py attachments.py chat_context.py chat_sync.py chat_tools_ui.py media_api.py media_ui.py speech.py
updates.py updates_ui.py github_updates.py update_key.py chat_ui.py conversation.py credit_link.py credit_manifest.json credit_worker.js credit_reader.user.js credit_setup.html credit_setup.js
accounts.py api_usage.py app.py application.py codex_bridge.py dashboard.py deletion.py delete_ui.py models.py model_ui.py
desktop.py desktop.qss home.py inventory.py locations.py project_table.py routing.py settings_ui.py
secure_store.py shortcuts.py signin_ui.py tasks_ui.py ui_parts.py workspace.py icon.svg chevron.svg chevron-up.svg check.svg""".split()
EXTRAS = {"windows": ["win_controls.py", "snip.py"], "macos": ["controls.js"], "linux": ["linux_ui.py"]}
QT_MODULES = {"Core", "Gui", "Widgets", "Network", "Svg", "DBus", "OpenGL", "PrintSupport",
              "WaylandClient", "WlShellIntegration", "XcbQpa", "WebEngineCore", "WebEngineWidgets", "Qml", "QmlMeta",
              "QmlModels", "QmlWorkerScript", "Positioning", "Quick", "QuickWidgets", "WebChannel"}
PLUGIN_DIRS = {"platforms", "imageformats", "iconengines", "styles", "platforminputcontexts",
               "wayland-shell-integration", "wayland-decoration-client", "wayland-graphics-integration-client",
               "xcbglintegrations", "platformthemes", "generic", "tls", "networkinformation"}
SIMPLE = ("QtCore.", "QtGui.", "QtWidgets.", "QtNetwork.", "QtSvg.", "QtDBus.", "QtWebEngineCore.", "QtWebEngineWidgets.", "QtPrintSupport.", "QtWebChannel.")


def input_file(pair):
    url, digest = pair
    path = cached(url)
    if not path.is_file() or not valid(path, digest):
        raise ValueError(f"Missing or incorrect build file {path.name}. Run dependencies.py.")
    return path


def keep_wheel(name):
    parts = name.split("/")
    if "__pycache__" in parts or name.endswith((".pyc", ".pyo")):
        return False
    if not name.startswith("PySide6/"):
        return not name.startswith(("comtypes/test/", "comtypes/tools/codegenerator/test"))
    if name in ("PySide6/QtWebEngineProcess.exe", "PySide6/Qt/libexec/QtWebEngineProcess"):
        return True
    if name.startswith(("PySide6/resources/", "PySide6/Qt/resources/")):
        return ".debug." not in name and parts[-1].endswith((".pak", "icudtl.dat", ".bin"))
    if "qtwebengine_locales" in parts:
        return parts[-1] == "en-US.pak"
    if "plugins" in parts:
        i = parts.index("plugins")
        return (i + 1 < len(parts) and parts[i + 1] in PLUGIN_DIRS and
                not any(item in name for item in ("vnc", "eglfs", "qpdf", "qvkkhrdisplay", "linuxfb",
                                                   "compositor", "qminimal", "qmltooling", "virtualkeyboard")))
    if name.startswith("PySide6/Qt/lib/"):
        lib = parts[3]
        return (lib.startswith("libicu") or any(lib in (f"libQt6{x}.so.6", f"Qt{x}.framework")
                                                for x in QT_MODULES))
    if len(parts) == 2:
        file = parts[-1]
        if file.startswith("Qt6"):
            return file[3:].split(".")[0] in QT_MODULES
        if file.endswith(".dll"):
            return not file.startswith(("pyside6qml", "opengl32sw", "avcodec", "avformat", "avutil", "swresample", "swscale"))
        return (file.startswith(("libpyside6.", *SIMPLE)) and not file.endswith(".pyi")) or file.endswith(".py")
    return name.startswith(("PySide6/support/", "PySide6/scripts/__init__"))


def wheel_extract(path, dest):
    with zipfile.ZipFile(path) as wheel:
        for item in wheel.infolist():
            if item.is_dir() or not keep_wheel(item.filename):
                continue
            extracted = Path(wheel.extract(item, dest))
            if item.external_attr >> 16 & 0o111:
                extracted.chmod(0o755)


def python_tree(source, dest):
    with tarfile.open(source, "r:gz") as archive:
        for member in archive:
            parts = Path(member.name).parts
            if (len(parts) <= 1 or parts[0] != "python" or parts[1] in ("include", "share", "tcl", "Tools",
                    "Scripts", "Libs", "libs") or any(folder in parts for folder in (
                    "site-packages", "ensurepip", "idlelib", "turtledemo", "test", "tkinter", "__pycache__"))
                    or parts[-1].endswith((".a", ".pyc", ".pyo", ".lib", ".pdb"))):
                continue
            if parts[1] == "bin" and parts[-1] not in ("python", "python3", "python3.12"):
                continue
            member.name = str(Path(*parts[1:]))
            if member.islnk():
                member.linkname = member.linkname.removeprefix("python/")
            if member.issym() and not (dest / member.name).parent.exists():
                (dest / member.name).parent.mkdir(parents=True, exist_ok=True)
            archive.extract(member, dest, filter="data")


def codex_tree(source, dest):
    with tarfile.open(source, "r:gz") as package:
        for member in package:
            parts = Path(member.name).parts
            if not member.isfile() or parts[:2] != ("package", "vendor") or "voice" in parts:
                continue
            member.name = str(Path(*parts[3:]))
            package.extract(member, dest, filter="data")
            if not member.name.endswith(".json"):
                (dest / member.name).chmod(0o755)


def xcb_libraries(target, dest, notices):
    dest.mkdir(exist_ok=True)
    table = json.loads((HERE / "xcb.lock.json").read_text(encoding="utf8"))
    with tempfile.TemporaryDirectory() as tmp:
        for name, entry in table[target].items():
            deb = input_file(entry)
            subprocess.run(["dpkg-deb", "-x", str(deb), tmp], check=True)
            license_path = Path(tmp) / "usr/share/doc" / name / "copyright"
            shutil.copyfile(license_path, notices / (name + ".txt"))
        for file in Path(tmp, "usr/lib").glob("*/*.so.*"):
            if file.is_symlink():
                shutil.copyfile(file.resolve(), dest / file.name)
                (dest / file.name).chmod(0o755)


def keyring_library(target, res, notices):
    """Use this library only if the system's libsecret is absent."""
    entry = json.loads((HERE / "libsecret.lock.json").read_text())[target]
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["dpkg-deb", "-x", str(input_file(entry)), tmp], check=True)
        library, = Path(tmp, "usr/lib").glob("*/libsecret-1.so.0")
        dest = res / "keyring"
        dest.mkdir(exist_ok=True)
        shutil.copyfile(library, dest / library.name)
        shutil.copyfile(Path(tmp, "usr/share/doc/libsecret-1-0/copyright"), notices / "libsecret.txt")
    sources = json.loads(SOURCES.read_text())["source"]
    with tarfile.open(input_file(sources["libsecret_0.21.4.orig.tar.xz"])) as src:
        with src.extractfile("libsecret-0.21.4/COPYING") as license_text:
            (notices / "libsecret-LGPL-2.1.txt").write_bytes(license_text.read())


def voice_libraries(target, res, notices):
    entry = json.loads((HERE / "flite.lock.json").read_text())[target]
    dest = res / "speech"
    dest.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["dpkg-deb", "-x", str(input_file(entry)), tmp], check=True)
        for suffix in ("", "_usenglish", "_cmulex", "_cmu_us_slt"):
            lib, = Path(tmp, "usr/lib").glob("*/libflite" + suffix + ".so.1")
            shutil.copyfile(lib, dest / lib.name)
        shutil.copyfile(Path(tmp, "usr/share/doc/libflite1/copyright"), notices / "flite.txt")


def app_folder(target):
    return STAGE / target / ("Custom Codex.app" if target.startswith("macos") else "Custom Codex")


def resources(target):
    return app_folder(target) / ("Contents/Resources" if target.startswith("macos") else "Resources")


def copy_app(target, destination):
    destination.mkdir(parents=True, exist_ok=True)
    system = target.split("-")[0]
    for filename in APP_FILES + EXTRAS[system]:
        shutil.copyfile(ROOT / filename, destination / filename)


def stage(target, update=False):
    system = target.split("-")[0]
    root = app_folder(target)
    res = resources(target)
    if root.exists() and not update:
        shutil.rmtree(root)
    res.mkdir(parents=True, exist_ok=True)
    copy_app(target, res / "app")
    if (HERE / "Read me.txt").is_file():
        shutil.copyfile(HERE / "Read me.txt", res / "Read me.txt" if system == "macos" else root / "Read me.txt")
    executable = CACHE / "launchers" / (target + (".exe" if system == "windows" else ""))
    if system == "macos":
        contents = root / "Contents"
        exe = contents / "MacOS/Custom Codex"
        exe.parent.mkdir(exist_ok=True)
        info = dict(CFBundleName="Custom Codex", CFBundleDisplayName="Custom Codex",
                    CFBundleExecutable=exe.name, CFBundleIdentifier="local.customcodex.desktop",
                    CFBundleVersion="4.0.0", CFBundleShortVersionString="4.0.0",
                    CFBundlePackageType="APPL", CFBundleIconFile="CustomCodex.icns",
                    NSHighResolutionCapable=True, LSMinimumSystemVersion="13.0",
                    NSMicrophoneUsageDescription="Record a message only when you select Record in Chat.",
                    NSAppleEventsUsageDescription="Inspect selected apps and activate controls only when you approve.",
                    NSScreenCaptureUsageDescription="Share a screenshot area you choose with Codex.")
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))
        shutil.copyfile(HERE / "CustomCodex.icns", res / "CustomCodex.icns")
    else:
        exe = root / ("Custom Codex.exe" if system == "windows" else "Custom Codex")
    shutil.copyfile(executable, exe)
    exe.chmod(0o755)
    notices = res / "Notices"
    notices.mkdir(exist_ok=True)
    for name, pair in json.loads(SOURCES.read_text(encoding="utf8"))["text"].items():
        shutil.copyfile(input_file(pair), notices / name)
    shutil.copyfile(browser_notices(), notices / WEB_NOTICES)
    if (HERE / "Third party.txt").is_file():
        shutil.copyfile(HERE / "Third party.txt", notices / "Third party.txt")
    if system == "linux":
        keyring_library(target, res, notices)
        voice_libraries(target, res, notices)
    if system == "linux":
        browser = json.loads(SOURCES.read_text(encoding="utf8"))["browser"]
        if target == "linux-x64":
            packages = ("libatomic1", "gcc-12-base")
            arch = "x86_64"
            libraries = [("libatomic.so.1", "gcc-12-base", "libatomic.txt")]
        else:
            packages = ("libminizip1t64", "libsnappy1v5")
            arch = "aarch64"
            libraries = [("libminizip.so.1", "libminizip1t64", "libminizip.txt"),
                         ("libsnappy.so.1", "libsnappy1v5", "libsnappy.txt")]
        with tempfile.TemporaryDirectory() as temp:
            for name in packages:
                subprocess.run(["dpkg-deb", "-x", str(input_file(browser[name])), temp], check=True)
            libs = Path(temp, "usr/lib/" + arch + "-linux-gnu")
            (res / "x11").mkdir(exist_ok=True)
            for name, package, notice in libraries:
                shutil.copyfile(libs / name, res / "x11" / name)
                shutil.copyfile(Path(temp) / "usr/share/doc" / package / "copyright", notices / notice)
    if not update and target == "windows-arm64":
        # Native ARM Qt for Windows lacks WebEngine. Only the browser uses x64 emulation.
        lock = json.loads(LOCK.read_text(encoding="utf8"))["windows-x64"]
        secondary = res / "preview-runtime"
        python_tree(input_file(lock["python"]), secondary)
        for key in ("shiboken6", "PySide6-Essentials", "PySide6-Addons"):
            wheel_extract(input_file(lock[key]), secondary / "Lib/site-packages")
    if not update:
        lock = json.loads(LOCK.read_text(encoding="utf8"))[target]
        deps = {name: input_file(pair) for name, pair in lock.items()}
        python_tree(deps.pop("python"), res / "runtime")
        codex_tree(deps.pop("codex"), res / "codex")
        site = res / "runtime" / ("Lib/site-packages" if system == "windows" else "lib/python3.12/site-packages")
        site.mkdir(parents=True, exist_ok=True)
        for wheel in deps.values():
            wheel_extract(wheel, site)
        if system == "linux":
            xcb_libraries(target, res / "x11", notices)
        if system == "macos":
            for framework in (site / "PySide6/Qt/lib").glob("*.framework"):
                (framework / "Versions/Current").symlink_to("A", target_is_directory=True)
                (framework / framework.stem).symlink_to("Versions/Current/" + framework.stem)
    print("Staged", target, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("targets", nargs="*")
    parser.add_argument("--update", action="store_true", help="Copy app files into already prepared runtimes")
    options = parser.parse_args()
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(stage, t, options.update) for t in options.targets or TARGETS]
        for result in as_completed(futures):
            result.result()
