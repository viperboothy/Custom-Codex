"""Refresh or download the pinned, verified runtime for each portable build."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from urllib.parse import urlsplit, unquote
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
LOCK = HERE / "runtime.lock.json"
CACHE = Path(os.environ.get("CC_BUILD_CACHE", Path.home() / ".cache" / "custom-codex-build"))
PYTHON = "3.12.16"
STANDALONE = "20261215"
QT = "6.10.3"
CODEX = "0.180.0"
TARGETS = {
    "linux-x64": ("x86_64-unknown-linux-gnu", "manylinux_2_34_x86_64", "linux-x64"),
    "linux-arm64": ("aarch64-unknown-linux-gnu", "manylinux_2_39_aarch64", "linux-arm64"),
    "windows-x64": ("x86_64-pc-windows-msvc", "win_amd64", "win32-x64"),
    "windows-arm64": ("aarch64-pc-windows-msvc", "win_arm64", "win32-arm64"),
    "macos-arm64": ("aarch64-apple-darwin", "universal2", "darwin-arm64"),
    "macos-x64": ("x86_64-apple-darwin", "universal2", "darwin-x64"),
}


def metadata(url):
    with urlopen(Request(url, headers={"User-Agent": "custom-codex-build"}), timeout=60) as response:
        return json.load(response)


CHAT_WHEELS = {"cffi": "2.1.1", "pycparser": "3.12", "PyNaCl": "1.6.2",
               "pypdf": "7.4.2", "miniaudio": "1.73"}


def chat_wheels(table):
    for pkg, version in CHAT_WHEELS.items():
        files = metadata(f"https://pypi.org/pypi/{pkg}/{version}/json")["urls"]
        for target, (_, tag, _) in TARGETS.items():
            osname, arch = target.split("-")
            cpu = "x86_64" if arch == "x64" else ("aarch64" if osname == "linux" else "arm64")
            def matches(name, osname=osname, tag=tag, cpu=cpu):
                if name.endswith("-py3-none-any.whl"):
                    return True
                if "-cp312-cp312-" not in name and "-cp38-abi3-" not in name:
                    return False
                if osname == "windows":
                    return name.endswith("-" + tag + ".whl")
                if osname == "macos":
                    return "macosx" in name and (cpu in name or "universal2" in name)
                return "manylinux" in name and cpu in name
            f = next(f for f in files if matches(f["filename"]))
            table[target][pkg] = [f["url"], "sha256:" + f["digests"]["sha256"]]


def refresh():
    release = metadata("https://api.github.com/repos/astral-sh/python-build-standalone/releases/tags/" + STANDALONE)
    wheels = {pkg: metadata(f"https://pypi.org/pypi/{pkg}/{QT}/json")["urls"]
              for pkg in ("PySide6-Essentials", "PySide6-Addons", "shiboken6")}
    cert = next(f for f in metadata("https://pypi.org/pypi/certifi/json")["urls"] if f["filename"].endswith(".whl"))
    automation = next(f for f in metadata("https://pypi.org/pypi/comtypes/1.5.1/json")["urls"]
                      if f["filename"].endswith(".whl"))
    table = {}
    for system, (triple, tag, npm) in TARGETS.items():
        py = next(a for a in release["assets"] if a["name"] ==
                  f"cpython-{PYTHON}+{STANDALONE}-{triple}-install_only_stripped.tar.gz")
        binary = metadata(f"https://registry.npmjs.org/@openai/codex/{CODEX}-{npm}")["dist"]
        algo, data = binary["integrity"].split("-", 1)
        row = {
            "python": [py["browser_download_url"], py["digest"]],
            "codex": [binary["tarball"], algo + ":" + base64.b64decode(data).hex()],
            "certifi": [cert["url"], "sha256:" + cert["digests"]["sha256"]]
        }
        for pkg, files in wheels.items():
            if pkg == "PySide6-Addons" and system == "windows-arm64":
                continue
            f = next(f for f in files if tag in f["filename"])
            row[pkg] = [f["url"], "sha256:" + f["digests"]["sha256"]]
        if system.startswith("windows-"):
            row["comtypes"] = [automation["url"], "sha256:" + automation["digests"]["sha256"]]
        table[system] = row
    chat_wheels(table)
    LOCK.write_text(json.dumps(table, indent=2, sort_keys=True) + "\n", encoding="utf8")


def cached(url):
    return CACHE / ("Chromium-LICENSE" if "/qtwebengine-chromium/" in url else unquote(urlsplit(url).path.split("/")[-1]))


def valid(path, digest):
    algorithm, expected = digest.split(":")
    with path.open("rb") as f:
        return hashlib.file_digest(f, algorithm).hexdigest() == expected


def download(url, digest):
    dest = cached(url)
    if dest.exists() and valid(dest, digest):
        return dest
    for attempt in range(3):
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=CACHE, delete=False) as f:
                tmp = Path(f.name)
                with urlopen(Request(url, headers={"User-Agent": "custom-codex-build"}), timeout=180) as response:
                    shutil.copyfileobj(response, f, 1024 * 256)
            if not valid(tmp, digest):
                raise ValueError(f"Hash mismatch in {dest.name}, received {tmp.stat().st_size} bytes")
            os.replace(tmp, dest)
            return dest
        except (OSError, ValueError):
            if attempt == 2:
                raise
            time.sleep(1 + attempt)
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("targets", nargs="*")
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    if args.refresh:
        refresh()
    CACHE.mkdir(parents=True, exist_ok=True)
    table = json.loads(LOCK.read_text(encoding="utf8"))
    selected = list(args.targets or TARGETS)
    if "windows-arm64" in selected:
        selected.append("windows-x64")
    needed = {url: digest for name in selected for url, digest in table[name].values()}
    linux = json.loads((HERE / "xcb.lock.json").read_text(encoding="utf8"))
    secret = json.loads((HERE / "libsecret.lock.json").read_text(encoding="utf8"))
    voices = json.loads((HERE / "flite.lock.json").read_text(encoding="utf8"))
    needed.update(dict(voices[name] for name in args.targets or TARGETS if name in voices))
    needed.update(dict(secret[name] for name in args.targets or TARGETS if name in secret))
    needed.update({url: digest for name in args.targets or TARGETS
                   for url, digest in linux.get(name, {}).values()})
    failed = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {pool.submit(download, url, digest): url for url, digest in needed.items()}
        for future in as_completed(futures):
            try:
                path = future.result()
                print("Verified", path.name, path.stat().st_size, flush=True)
            except Exception as exc:
                print("Failed", cached(futures[future]).name, exc, flush=True)
                failed.append(str(exc))
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
