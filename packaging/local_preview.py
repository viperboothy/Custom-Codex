"""Build *local tests only* from the project's known 3.0.6 desktop runtimes.

No downloads, installation, update package, release index or signing. The
unchanged native launchers are carried forward. For a public build, start from
the locked dependencies and recompile the native resources instead.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
import argparse
import os
import plistlib
import shutil
import stat
import tarfile
import zipfile

from dependencies import TARGETS, HERE
import stage
import release
import verify

BASE = "3.0.6"
RUNTIMES = {
    "linux-arm64":   "a900c26ccc37f0a207207fed1e4f7626887c7d3308508775fff0d9e0d3e77608",
    "linux-x64":     "e308e10bc2ad47daf336b798ba27bddd6b8ad683d2d1b79887f19aadeefaf4d5",
    "macos-arm64":   "5bdca87b2b7ddb47fa2649573c3f9f26883810324e6b24dd05b6a4ab0daca21d",
    "macos-x64":     "ab15228876381f5881fe6c95a1d53d06cd939e92a8fe4ed6577da1f9c9ca6802",
    "windows-arm64": "838f141c903a40c4b96f2145aa63a8c098dcedba93c7602e73ed431bf45b2d25",
    "windows-x64":   "e229d46554b4b6895931281be241ea7eb58677952a22fd2ed00944c45e78bd2e",
}


def unpack_zip(src, folder):
    """Preserve the bundled framework links. Never extract through a link."""
    links = {}
    with zipfile.ZipFile(src) as archive:
        for item in archive.infolist():
            rel = PurePosixPath(item.filename)
            if rel.is_absolute() or ".." in rel.parts or "\\" in item.filename:
                raise ValueError("Unexpected package path")
            dest = folder / rel
            mode = item.external_attr >> 16
            if item.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            if stat.S_ISLNK(mode):
                target = archive.read(item).decode()
                if PurePosixPath(target).is_absolute() or ".." in PurePosixPath(target).parts:
                    raise ValueError("Unexpected framework link")
                links[dest] = target
            else:
                with archive.open(item) as data, dest.open("xb") as file:
                    shutil.copyfileobj(data, file, 262144)
                dest.chmod(0o755 if mode & 0o111 else 0o644)
    for dest, target in links.items():
        dest.symlink_to(target)


def assemble(target):
    filename = release.filename(target).replace(release.PREFIX, "Custom-Codex-" + BASE + "-")
    path = stage.ROOT / "dist" / filename
    root = stage.app_folder(target)
    res = stage.resources(target)
    root.parent.mkdir(parents=True)
    with path.open("rb") as src:
        import hashlib
        if hashlib.file_digest(src, "sha256").hexdigest() != RUNTIMES[target]:
            raise ValueError("Unexpected runtime digest for " + filename)
        print("Base archive verified", filename, flush=True)
        src.seek(0)
        if target.startswith("linux"):
            with tarfile.open(fileobj=src, mode="r:gz") as archive:
                archive.extractall(root.parent, filter="data")
        else:
            unpack_zip(src, root.parent)
    # Only entries in stage.APP_FILES and the matching platform extras are
    # allowed into the new app directory. Leave the rest of the runtime intact.
    (res / "app").rename(root.parent / "previous-payload")
    stage.copy_app(target, res / "app")
    mac = target.startswith("macos")
    if mac:
        path = root / "Contents/Info.plist"
        info = plistlib.loads(path.read_bytes())
        info.update(CFBundleVersion=release.VERSION, CFBundleShortVersionString=release.VERSION)
        path.write_bytes(plistlib.dumps(info))
    (res if mac else root).joinpath("Read me.txt").write_bytes((HERE / "Read me.txt").read_bytes())
    (res / "Notices/Third party.txt").write_bytes((HERE / "Third party.txt").read_bytes())
    release.create(target)
    verify.verify(target, compare=True)


def build(targets, name, workers=2):
    if not __debug__:
        raise RuntimeError("Archive integrity checks must be enabled.")
    if (not name or name in (".", "..", "dist") or any(ch in name for ch in "/\\:") or
            len(set(targets)) != len(targets) or not set(targets) <= set(TARGETS)):
        raise ValueError("Choose a fresh local output name and valid targets.")
    parent = stage.ROOT / "output"
    if parent.is_symlink():
        raise ValueError("Use an ordinary local output folder.")
    dest = parent / name
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    release.OUTPUT = verify.OUTPUT = dest
    with TemporaryDirectory(prefix="cc-local-stage-") as folder:
        stage.STAGE = Path(folder)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(assemble, targets))
    release.checksums()
    print("Local previews and checksums ready in", dest, flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("targets", nargs="*", help="Platform names such as linux-x64. Default is all six.")
    parser.add_argument("--name", default=release.VERSION + "-preview", help="New subfolder under output")
    options = parser.parse_args()
    build(options.targets or list(TARGETS), options.name)
