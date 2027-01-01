"""Public GitHub Releases and local update preferences.

A patched install still boots with the original updates.py. Keep discovery in
this updatable module and use the original verifier for every candidate.
"""
from dataclasses import dataclass
import hashlib
from http.client import HTTPSConnection, HTTPException
import json
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

from api_usage import verified_context
from locations import VERSION, atomic_json
import updates

DEFAULT_REPO = "viperboothy/Custom-Codex"
CHANNELS = ("stable", "prerelease")
REPO = re.compile(r"([A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?)/([A-Za-z0-9_.-]{1,100})")
TAG = re.compile(r"v?((?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2})")
CDN = ("release-assets.githubusercontent.com", "objects.githubusercontent.com",
       "github-releases.githubusercontent.com")
INDEX_LIMIT = 6 * 1024 * 1024


def repo_name(value):
    """Only owner/repository survives. Never save arbitrary URLs or login details."""
    error = "Enter a public GitHub repository as owner/repository or its HTTPS GitHub URL."
    if not isinstance(value, str):
        raise ValueError(error)
    item = value.strip().rstrip("/")
    if item.lower().startswith("https://github.com/"):
        item = item[len("https://github.com/"):]
        parts = item.split("/")
        if parts[2:] in (["releases"], ["releases", "latest"]):
            item = "/".join(parts[:2])
    item = item.removesuffix(".git")
    match = REPO.fullmatch(item)
    if not match or match[2] in (".", "..") or match[2].endswith(".git") or "--" in match[1]:
        raise ValueError(error)
    return item


@dataclass(frozen=True)
class Source:
    mode: str = "folder"
    folder: str = ""
    repo: str = ""
    channel: str = "stable"
    auto: bool = False
    prepare: bool = False

    def save(self, client):
        if self.mode not in ("folder", "github") or self.channel not in CHANNELS:
            raise ValueError("Choose a valid update source and release channel.")
        github = self.mode == "github"
        repo = repo_name(self.repo) if github else ""
        if not github and self.folder and (not Path(self.folder).is_absolute() or not Path(self.folder).is_dir()):
            raise ValueError("Choose an existing update folder.")
        if not github and self.auto and not self.folder:
            raise ValueError("Select a folder containing signed updates.")
        # A pre-GitHub build understands 'folder' and 'auto' only. It must
        # never check a different source after a rollback or runtime change.
        path = str(Path(self.folder).resolve()) if self.folder and not github else ""
        atomic_json(client.prefs, dict(source=self.mode, folder=path, repo=repo, channel=self.channel,
                    auto=not github and self.auto, githubAuto=github and self.auto,
                    githubPrepare=github and self.auto and self.prepare))


def settings(client):
    try:
        row = json.loads(client.prefs.read_text(encoding="utf8"))
        if not isinstance(row, dict):
            return Source()
        source = row.get("source", "folder")
        if source == "github":
            channel = row.get("channel", "stable")
            if channel not in CHANNELS:
                return Source()
            auto = row.get("githubAuto") is True
            return Source(mode=source, repo=repo_name(row.get("repo")), channel=channel,
                          auto=auto, prepare=auto and row.get("githubPrepare") is True)
        if source == "folder":
            path, auto = client.settings()
            return Source(folder=path, auto=auto)
    except (OSError, ValueError, RecursionError):
        pass
    return Source()


def _request(url, limit, *, metadata=False):
    """Unauthenticated HTTPS GET. Never pass account data, keys, cookies or response bodies to the UI."""
    deadline = time.monotonic() + 40
    context = verified_context()
    headers = {"User-Agent": "Custom-Codex-Updater/" + VERSION, "Accept-Encoding": "identity",
               "Accept": "application/vnd.github+json" if metadata else "application/octet-stream"}
    for attempt in range(4):
        if (not isinstance(url, str) or len(url) > 16384 or not url.isascii()
                or any(not 32 < ord(c) < 127 for c in url)):
            raise ValueError("Unexpected GitHub download address.")
        address = urlsplit(url)
        allowed = ("api.github.com",) if metadata else (CDN if attempt else ("github.com",))
        if address.scheme != "https" or address.netloc not in allowed or address.fragment or not address.path:
            raise ValueError("Unexpected GitHub redirect. No update was prepared.")
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            conn = HTTPSConnection(address.netloc, timeout=min(12, remaining), context=context)
            try:
                target = address.path + ("?" + address.query if address.query else "")
                conn.request("GET", target, headers=headers)
                with conn.getresponse() as response:
                    if response.status in (301, 302, 303, 307, 308):
                        if metadata:
                            raise ValueError("GitHub redirected this repository. Check the owner and repository name.")
                        url = response.getheader("Location")
                        continue
                    if response.status == 404:
                        raise ValueError("GitHub could not find the public repository. Check its name and visibility."
                                         if metadata else "The signed update is unavailable. Check for releases again.")
                    if response.status in (403, 429):
                        raise ValueError("GitHub has limited access. Try again later.")
                    if response.status != 200:
                        raise ValueError(f"GitHub returned HTTP {response.status}. Try again later.")
                    length = response.getheader("Content-Length")
                    if length is not None and (not re.fullmatch(r"[0-9]{1,12}", length) or int(length) > limit):
                        raise ValueError("GitHub returned an unexpected file size.")
                    if response.getheader("Content-Encoding", "identity").lower() != "identity":
                        raise ValueError("GitHub returned an unexpected transfer format.")
                    data = bytearray()
                    while True:
                        if time.monotonic() >= deadline:
                            raise TimeoutError
                        block = response.read1(min(65536, limit + 1 - len(data)))
                        if not block:
                            break
                        data.extend(block)
                        if len(data) > limit:
                            raise ValueError("GitHub returned more data than expected.")
                    if length is not None and len(data) != int(length):
                        raise ValueError("The GitHub download was incomplete. Try again.")
                    return bytes(data)
            finally:
                conn.close()
        except (OSError, HTTPException):
            raise ValueError("Could not reach GitHub. Check your connection and try again.") from None
    raise ValueError("GitHub redirected the download too many times.")


@dataclass(frozen=True)
class Result:
    release: str = ""
    data: bytes = b""
    notes: str = ""
    message: str = ""


def _latest(repo, channel, current):
    raw = _request(f"https://api.github.com/repos/{repo}/releases?per_page=100", INDEX_LIMIT, metadata=True)
    try:
        rows = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError("GitHub returned unreadable release information.") from None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("GitHub returned unexpected release information.")
    candidates = []
    for row in rows:
        tag = row.get("tag_name")
        if (row.get("draft") is not False or type(row.get("prerelease")) is not bool
                or (channel == "stable" and row["prerelease"]) or not isinstance(tag, str)):
            continue
        match = TAG.fullmatch(tag)
        if match and updates.version(match[1]) > updates.version(current):
            candidates.append((updates.version(match[1]), row))
    if not candidates:
        return None
    highest = max(v for v, _ in candidates)
    newest = [row for v, row in candidates if v == highest]
    if len(newest) != 1:
        raise ValueError("More than one GitHub release has the same version. Check the release tags.")
    return newest[0]


def check(client, source, *, notify_only=False):
    if source.mode == "folder":
        release, data = client.check(source.folder)
        return Result(release, data, message="No newer compatible update in this folder.")
    if source.mode != "github" or source.channel not in CHANNELS:
        raise ValueError("Choose a valid update source and release channel.")
    repo = repo_name(source.repo)
    row = _latest(repo, source.channel, client.current)
    if not row:
        channel = "stable " if source.channel == "stable" else ""
        return Result(message=f"No newer {channel}release was found on GitHub.")
    tag = row["tag_name"]
    number = tag.removeprefix("v")
    try:
        prepared = client.staged()
    except ValueError:
        prepared = ""  # A verified download can replace a damaged local copy.
    if prepared and updates.version(prepared) >= updates.version(number):
        return Result(message=f"Version {prepared} is already prepared. Quit and reopen the app to use it.")
    name = f"Custom-Codex-{number}-Update.zip"
    assets = row.get("assets")
    if not isinstance(assets, list):
        raise ValueError("GitHub did not return the release files. Try again later.")
    matches = [a for a in assets if isinstance(a, dict) and a.get("name") == name]
    if len(matches) != 1 or matches[0].get("state") != "uploaded":
        raise ValueError(f"Release {tag} needs one uploaded {name}. Check later or use a full download.")
    size = matches[0].get("size")
    if type(size) is not int or not 0 < size <= updates.LIMIT:
        raise ValueError("The GitHub update has an invalid size. Use a verified full download.")
    digest = matches[0].get("digest")
    if digest is not None and (not isinstance(digest, str) or not re.fullmatch("sha256:[0-9a-f]{64}", digest)):
        raise ValueError("GitHub did not provide a valid file checksum.")
    notes = row.get("body")
    notes = notes.strip()[:4000] if isinstance(notes, str) else ""
    if notify_only:
        return Result(number, notes=notes)
    # Construct this address from validated components. The release metadata
    # cannot select arbitrary destinations or a different release asset.
    raw = _request(f"https://github.com/{repo}/releases/download/{tag}/{name}", size)
    if len(raw) != size or (digest and digest != "sha256:" + hashlib.sha256(raw).hexdigest()):
        raise ValueError("The GitHub update did not match its size or checksum. Nothing changed.")
    signed, _ = updates.unpack(raw)
    if signed != number:
        raise ValueError("The signed version does not match the GitHub release. Nothing changed.")
    return Result(signed, raw, notes)
