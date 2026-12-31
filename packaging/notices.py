"""Prepare license texts and the companion Qt source archives."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from urllib.request import urlopen

from dependencies import HERE, CACHE, QT, CODEX, download

SOURCES = HERE / "notices.lock.json"
WEB_SOURCE = f"qtwebengine-everywhere-src-{QT}.tar.xz"
WEB_NOTICES = "QtWebEngine-third-party.txt"
TEXTS = {
    "Chromium-LICENSE.txt": "https://raw.githubusercontent.com/qt/qtwebengine-chromium/134-based/chromium/LICENSE",
    "Codex-LICENSE.txt": f"https://raw.githubusercontent.com/openai/codex/rust-v{CODEX}/LICENSE",
    "Codex-NOTICE.txt": f"https://raw.githubusercontent.com/openai/codex/rust-v{CODEX}/NOTICE",
    "Qt-LGPL-3.0.txt": f"https://raw.githubusercontent.com/qt/qtbase/v{QT}/LICENSES/LGPL-3.0-only.txt",
    "Qt-GPL-3.0.txt": f"https://raw.githubusercontent.com/qt/qtbase/v{QT}/LICENSES/GPL-3.0-only.txt",
    "ripgrep-LICENSE-MIT.txt": "https://raw.githubusercontent.com/BurntSushi/ripgrep/15.1.0/LICENSE-MIT",
    "bubblewrap-COPYING.txt": "https://raw.githubusercontent.com/containers/bubblewrap/v0.11.0/COPYING",
}
BASE = f"https://download.qt.io/archive/qt/6.10/{QT}/submodules/"
ARCHIVES = [BASE + f"{module}-everywhere-src-{QT}.tar.xz" for module in
            ["qtbase", "qtwayland", "qtsvg", "qtimageformats", "qtwebengine", "qtwebchannel", "qtdeclarative", "qtpositioning"]]
ARCHIVES.append(f"https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-{QT}-src/pyside-setup-everywhere-src-{QT}.tar.xz")


def refresh():
    out = {"text": {}, "source": {}}
    # Ubuntu's source package must match the pinned fallback shared library.
    if SOURCES.exists():
        out["source"].update({k:v for k,v in json.loads(SOURCES.read_text())["source"].items()
                              if k.startswith(("libsecret_", "gcc-12_"))})
        out["browser"] = json.loads(SOURCES.read_text())["browser"]
    for name, url in TEXTS.items():
        with urlopen(url, timeout=30) as request:
            data = request.read()
        if len(data) < 80 or b"<html" in data.lower():
            raise ValueError(url)
        out["text"][name] = [url, "sha256:" + hashlib.sha256(data).hexdigest()]
    for url in ARCHIVES:
        with urlopen(url + ".sha256", timeout=30) as response:
            expected = response.read().split()[0].decode()
        out["source"][url.rsplit("/", 1)[-1]] = [url, "sha256:" + expected]
    SOURCES.write_text(json.dumps(out, sort_keys=True, indent=2) + "\n", encoding="utf8")


def fetch(item):
    name, (url, digest) = item
    target = download(url, digest)
    print(name, target.stat().st_size, flush=True)


def browser_notices():
    """Copy upstream license and attribution files without extracting any source tree."""
    spec = json.loads(SOURCES.read_text(encoding="utf8"))["source"][WEB_SOURCE]
    return CACHE / (spec[1].split(":")[-1] + "-" + WEB_NOTICES)


def collect_notices(docs):
    out = browser_notices()
    if out.is_file() and out.stat().st_size > 250000:
        return
    path = download(*docs["source"][WEB_SOURCE])
    names = ("license", "licence", "licenses", "copying", "notice", "notices", "copyright",
             "license-mit", "license-apache", "license-bsd", "patents", "copying.lib")
    included = 0
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=CACHE, delete=False) as dest, tarfile.open(path, "r|xz") as src:
            tmp = Path(dest.name)
            dest.write(f"Attributions from {WEB_SOURCE}\nThe source release also contains tools, tests "
                       "and optional libraries. The set used by a build varies by platform.\n".encode())
            for item in src:
                src.members.clear()
                name = item.name.rsplit("/", 1)[-1].lower()
                if not item.isfile() or not 0 < item.size <= 1024 * 1024:
                    continue
                if name.removesuffix(".txt").removesuffix(".md") not in names and "/LICENSES/" not in item.name:
                    continue
                data = src.extractfile(item).read()
                if b"\0" in data:
                    continue
                try:
                    data.decode("utf8")
                except UnicodeDecodeError:
                    data = data.decode("latin1").encode("utf8")
                dest.write(b"\n\n" + b"-"*76 + b"\n" + item.name.encode("utf8") + b"\n\n" + data)
                included += 1
        if included < 100:
            raise ValueError("Unexpected Qt WebEngine source layout")
        os.replace(tmp, out)
        print("Collected", included, "upstream attribution files", flush=True)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    CACHE.mkdir(parents=True, exist_ok=True)
    if "--refresh" in sys.argv:
        refresh()
    docs = json.loads(SOURCES.read_text(encoding="utf8"))
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(fetch, list(docs["text"].items()) + list(docs["source"].items()) + list(docs["browser"].items())))
    collect_notices(docs)
