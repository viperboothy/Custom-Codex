"""Integrity, CPU, resource and privacy checks against the actual shipped archives."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import plistlib
import stat
import struct
import subprocess
import tarfile
import zipfile

from dependencies import CODEX, TARGETS
from notices import SOURCES
from release import (OUTPUT, PREFIX, PRIVATE_NAMES, APP_FILES, EXTRAS, VERSION, READER_VERSION, filename,
                     hash_file, validate_source)
from stage import ROOT, app_folder, resources


def arch(data, system):
    if system == "windows":
        assert data[:2] == b"MZ"
        offset = struct.unpack_from("<I", data, 60)[0]
        assert data[offset:offset+4] == b"PE\0\0"
        return {{0x8664:"x64", 0xaa64:"arm64"}[struct.unpack_from("<H", data, offset + 4)[0]]}
    if system == "linux":
        assert data[:4] == b"\x7fELF"
        return {{62:"x64",183:"arm64"}[struct.unpack_from("<H", data, 18)[0]]}
    cpu = {0x01000007:"x64", 0x0100000c:"arm64"}
    if data[:4] == b"\xca\xfe\xba\xbe":
        return {cpu[struct.unpack_from(">I", data, 8 + n * 20)[0]] for n in range(struct.unpack_from(">I", data, 4)[0])}
    assert data[:4] == b"\xcf\xfa\xed\xfe"
    return {cpu[struct.unpack_from("<I", data, 4)[0]]}


def read_entry(path, stream, size, mode, target, compare, seen):
    rel = PurePosixPath(path)
    root = app_folder(target)
    assert rel.parts[0] == root.name and ".." not in rel.parts and not rel.is_absolute()
    assert rel.name not in PRIVATE_NAMES and path not in seen
    assert not str(rel).endswith((".pyc", ".sqlite", ".log", ".jsonl"))
    prefix = stream.read(4096)
    digest = hashlib.sha256(prefix)
    total = len(prefix)
    rest = []
    while block := stream.read(256 * 1024):
        digest.update(block)
        total += len(block)
        if size <= 2_000_000:
            rest.append(block)
    assert total == size
    if size <= 2_000_000 and rel.suffix.lower() in (".py", ".js", ".html", ".svg", ".txt", ".md", ".plist", ".qss", ".json"):
        validate_source(path, prefix + b"".join(rest))
    if compare:
        assert digest.hexdigest() == hash_file(root.parent / rel), path
    seen[path] = (mode, prefix)


def verify_browser(seen, target, resources, site):
    system, cpu = target.split("-")
    binaries = []
    if target == "windows-arm64":
        cpu = "x64"
        preview = resources + "preview-runtime/"
        binaries.append(preview + "python.exe")
        site = preview + "Lib/site-packages/"
    qt = site + "PySide6/"
    if system == "windows":
        bindings = ".pyd"
        bundle = qt + "resources/"
        locale = qt + "translations/"
        binaries += [qt + "QtWebEngineProcess.exe", qt + "Qt6WebEngineCore.dll", qt + "Qt6WebEngineWidgets.dll"]
    elif system == "linux":
        bindings = ".abi3.so"
        bundle = qt + "Qt/resources/"
        locale = qt + "Qt/translations/"
        binaries.append(qt + "Qt/libexec/QtWebEngineProcess")
        binaries.extend(qt + "Qt/lib/libQt6" + name + ".so.6" for name in
                        ("WebEngineWidgets", "WebEngineCore", "WlShellIntegration", "WebChannel", "Quick", "Positioning"))
        if cpu == "x64":
            binaries.append(resources + "x11/libatomic.so.1")
            assert resources + "Notices/libatomic.txt" in seen
        else:
            for lib in ("libminizip", "libsnappy"):
                binaries.append(resources + "x11/" + lib + ".so.1")
                assert resources + "Notices/" + lib + ".txt" in seen
    else:
        bindings = ".abi3.so"
        framework = qt + "Qt/lib/QtWebEngineCore.framework/"
        bundle = locale = framework + "Resources/"
        binaries += [framework + "Helpers/QtWebEngineProcess.app/Contents/MacOS/QtWebEngineProcess",
                     framework + "Versions/A/QtWebEngineCore",
                     qt + "Qt/lib/QtWebEngineWidgets.framework/Versions/A/QtWebEngineWidgets"]
    binaries.extend(qt + name + bindings for name in ("QtWebEngineWidgets", "QtWebEngineCore", "QtWebChannel", "QtPrintSupport"))
    for file in binaries:
        mode, raw = seen[file]
        assert cpu in arch(raw, system), (file, target)
        if file.endswith("/QtWebEngineProcess"):
            assert mode & 0o111, file
    snapshot = (".arm64" if cpu == "arm64" else ".x86_64") if system == "macos" else ""
    for name in ("icudtl.dat", "qtwebengine_resources.pak", "qtwebengine_resources_100p.pak",
                 "qtwebengine_resources_200p.pak", "v8_context_snapshot" + snapshot + ".bin"):
        assert bundle + name in seen, (name, target)
    assert locale + "qtwebengine_locales/en-US.pak" in seen
    assert resources + "Notices/Chromium-LICENSE.txt" in seen
    assert resources + "Notices/QtWebEngine-third-party.txt" in seen


def verify(target, compare):
    package = OUTPUT / filename(target)
    seen, links = {}, {}
    system, cpu = target.split("-")
    if system == "linux":
        with tarfile.open(package) as tar:
            for member in tar:
                assert member.uid == member.gid == 0
                if member.issym():
                    links[member.name] = member.linkname
                elif member.isfile():
                    with tar.extractfile(member) as content:
                        read_entry(member.name, content, member.size, member.mode, target, compare, seen)
                else:
                    assert member.isdir()
    else:
        with zipfile.ZipFile(package) as z:
            for item in z.infolist():
                mode = item.external_attr >> 16
                if stat.S_ISLNK(mode):
                    links[item.filename] = z.read(item.filename).decode()
                else:
                    with z.open(item) as content:
                        read_entry(item.filename, content, item.file_size, mode, target, compare, seen)
    for name, dest in links.items():
        assert not PurePosixPath(dest).is_absolute()
        assert ".." not in PurePosixPath(dest).parts
        assert name.startswith(app_folder(target).name + "/")
    if compare:
        root = app_folder(target)
        expected = {str(f.relative_to(root.parent).as_posix()) for f in root.rglob("*") if f.is_file() or f.is_symlink()}
        assert set(seen) | set(links) == expected, target
    root = "Custom Codex.app/Contents/" if system == "macos" else "Custom Codex/"
    resources = root + "Resources/"
    main = {"linux":"Custom Codex","windows":"Custom Codex.exe","macos":"MacOS/Custom Codex"}[system]
    if system == "macos":
        metadata = plistlib.loads(seen[root + "Info.plist"][1])
        assert metadata["CFBundleExecutable"] == "Custom Codex" and metadata["CFBundlePackageType"] == "APPL"
        assert metadata["CFBundleVersion"] == metadata["CFBundleShortVersionString"] == VERSION
        assert metadata.get("NSMicrophoneUsageDescription")
        assert resources + "CustomCodex.icns" in seen
    runtime = resources + "runtime/"
    site = runtime + ("Lib/" if system == "windows" else "lib/python3.12/") + "site-packages/"
    plugin = {"linux": "Qt/plugins/platforms/libqxcb.so", "windows":"plugins/platforms/qwindows.dll",
              "macos": "Qt/plugins/platforms/libqcocoa.dylib"}[system]
    tools = [root + main, runtime + ("pythonw.exe" if system == "windows" else "bin/python3.12"),
             resources + "codex/bin/codex" + (".exe" if system == "windows" else ""),
             site + "PySide6/" + plugin]
    if system == "windows":
        tools += [runtime + "python.exe", resources + "codex/codex-resources/codex-command-runner.exe",
                  resources + "codex/codex-resources/codex-windows-sandbox-setup.exe"]
    if system == "linux":
        tools += [site + "PySide6/Qt/plugins/platforms/libqwayland.so", resources + "codex/codex-resources/bwrap"]
        assert cpu in arch(seen[resources + "keyring/libsecret-1.so.0"][1], system)
        assert resources + "Notices/libsecret-LGPL-2.1.txt" in seen
        assert resources + "Notices/flite.txt" in seen
        for name in ("", "_cmulex", "_usenglish", "_cmu_us_slt"):
            assert cpu in arch(seen[resources + "speech/libflite" + name + ".so.1"][1], system)
    for path in tools:
        mode, raw = seen[path]
        if system != "windows" and not path.endswith((".so", ".dylib")):
            assert mode & 0o111, path
        else:
            assert mode & 0o444, path
        assert cpu in arch(raw, system), path
    assert site + "certifi/cacert.pem" in seen
    for name in ("nacl/signing.py", "nacl/secret.py", "miniaudio.py", "pypdf/__init__.py"):
        assert site + name in seen
    for lib in ("_cffi_backend", "_miniaudio", "nacl/_sodium"):
        found = [p for p in seen if p.startswith(site + lib + ".") and p.endswith((".so", ".pyd"))]
        assert len(found) == 1 and cpu in arch(seen[found[0]][1], system), (lib, target, found)
    assert json.loads(seen[resources + "codex/codex-package.json"][1])["version"] == CODEX
    assert resources + "Notices/Codex-NOTICE.txt" in seen
    assert resources + "Notices/Qt-LGPL-3.0.txt" in seen
    verify_browser(seen, target, resources, site)
    names = {path.removeprefix(resources + "app/") for path in seen if path.startswith(resources + "app/")}
    assert names == set(APP_FILES + EXTRAS[system])
    app = resources + "app/"
    assert f'VERSION = "{VERSION}"'.encode() in seen[app + "locations.py"][1]
    ext = json.loads(seen[app + "credit_manifest.json"][1])
    assert ext["version"] == READER_VERSION
    assert ext["background"]["service_worker"] in names
    for entry in ext["content_scripts"]:
        for script in entry["js"]:
            assert script in names
            metadata = [row.split() for row in seen[app + script][1].splitlines() if row.startswith(b"// @version ")]
            assert metadata == [[b"//", b"@version", READER_VERSION.encode()]]
    print(f"{target} verified, {len(seen)} files and {len(links)} links", flush=True)


def checksums():
    files = (OUTPUT / "SHA256SUMS.txt").read_text(encoding="utf8").splitlines()
    for line in files:
        digest, name = line.split("  ", 1)
        assert Path(name).name == name and hash_file(OUTPUT / name) == digest, name
    print(f"Verified {len(files)} checksums", flush=True)


def companions():
    expected = json.loads(SOURCES.read_text(encoding="utf8"))["source"]
    with zipfile.ZipFile(OUTPUT / (PREFIX + "Qt-sources.zip")) as z:
        assert len(z.infolist()) == len(expected) + 2
        assert z.read(SOURCES.name) == SOURCES.read_bytes()
        assert z.read("Third party.txt") == (SOURCES.parent / "Third party.txt").read_bytes()
        for name, (_, pinned) in expected.items():
            with z.open(name) as stream:
                assert "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest() == pinned, name
        print(f"Verified {len(expected)} source archives and third-party notices", flush=True)
    path = OUTPUT / (PREFIX + "Source.zip")
    with zipfile.ZipFile(path) as z:
        names = set()
        for name in z.namelist():
            p = PurePosixPath(name)
            assert p.parts[0] == "Custom Codex" and ".." not in p.parts and p.name not in PRIVATE_NAMES
            rel = p.relative_to("Custom Codex").as_posix()
            assert rel not in names
            raw = z.read(name)
            validate_source(name, raw)
            assert raw == (ROOT / rel).read_bytes(), rel
            names.add(rel)
        assert set(APP_FILES).issubset(names)
    patch = OUTPUT / (PREFIX + "Update.zip")
    if patch.exists():
        # Verify with the same hash-locked PyNaCl runtime shipped in the Linux download.
        python = resources("linux-x64") / "runtime/bin/python3"
        command = ("from pathlib import Path;from updates import unpack;import sys,json;"
                   "v,files=unpack(Path(sys.argv[1]).read_bytes());"
                   "assert v==sys.argv[2] and set(files)==set(json.loads(sys.argv[3]));"
                   "assert all(Path(n).read_bytes()==b for n,b in files.items())")
        entries = APP_FILES + [n for extra in EXTRAS.values() for n in extra]
        subprocess.run([python, "-E", "-s", "-B", "-c", command, str(patch), VERSION, json.dumps(entries)],
                       cwd=ROOT, check=True, env={k:v for k,v in os.environ.items() if not k.startswith("PYTHON")})
        print("Verified signed update and exact source contents", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--compare", action="store_true", help="Compare each byte against the build staging tree")
    parser.add_argument("targets", nargs="*")
    args = parser.parse_args()
    checksums()
    if args.compare and not args.targets:
        companions()
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda t: verify(t, args.compare), args.targets or TARGETS))
