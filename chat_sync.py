"""Opt-in chat text handoff through a user's own private synced directory.

Use independent immutable revisions so two offline devices never overwrite one another.
Only user/assistant messages and a display title cross the device boundary.
"""
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4
import hashlib
import json
import os
import re
import tempfile
import threading
import time

from chat_context import edit_library, library, meta
from codex_bridge import daemon

MAX_RECORD = 4 * 1024 * 1024
ID = re.compile(r"[a-f0-9]{32}")
ROLES = ("You", "Codex", "You · Paid API", "ChatGPT")


def transcript(title, rows, kind="md"):
    if kind == "json":
        return json.dumps(dict(title=title, messages=[dict(role=r, text=t) for r, t in rows]),
                          ensure_ascii=False, indent=2) + "\n"
    return "# " + " ".join(title.split()) + "\n\n" + "\n\n".join(
        f"## {role}\n\n{text}" for role, text in rows) + "\n"


def _read(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("A synced revision is missing. Wait for the folder to finish syncing.")
    with path.open("rb") as f:
        data = f.read(MAX_RECORD + 1)
    if len(data) > MAX_RECORD:
        raise ValueError("This conversation exceeds the 4 MB sync limit.")
    return data


def _write(path, raw):
    if len(raw) > MAX_RECORD:
        raise ValueError("This conversation exceeds the 4 MB sync limit.")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".upload-", delete=False) as out:
            tmp = Path(out.name)
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        if path.exists() or path.is_symlink():
            raise ValueError("This revision already exists. Refresh and try again.")
        os.replace(tmp, path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


@dataclass(frozen=True)
class Snapshot:
    ident: str
    channel: str
    parent: str
    title: str
    saved: int
    rows: tuple

    def excerpt(self):
        content = transcript(self.title, self.rows)
        return content if len(content) <= 80000 else "[Recent excerpt]\n" + content[-79980:]


class Vault:
    def __init__(self, folder, account, password):
        from nacl import pwhash, secret, utils
        if not account or len(password) < 12 or len(password) > 512 or not password.strip():
            raise ValueError("Sign in and enter a private sync passphrase of 12 to 512 characters.")
        base = Path(folder)
        if not folder or not base.is_absolute() or not base.is_dir():
            raise ValueError("Choose an existing private folder synced between your computers.")
        self.folder = str(base.resolve(strict=True))
        scope = hashlib.sha256(("custom-codex-sync-v1:" + account).encode()).hexdigest()
        self.root = Path(self.folder) / ("Custom Codex chats " + scope[:24])
        self.root.mkdir(mode=0o700, exist_ok=True)
        if self.root.is_symlink() or self.root.resolve().parent != Path(self.folder):
            raise ValueError("Select a regular sync directory.")
        marker = self.root / "vault.ccv"
        exists = marker.exists()
        if not exists and next(self.root.glob("*.ccx"), None):
            raise ValueError("The folder is still syncing. Wait for vault.ccv before unlocking.")
        salt_size = pwhash.argon2id.SALTBYTES
        header = _read(marker) if exists else utils.random(salt_size)
        if len(header) < salt_size:
            raise ValueError("The sync folder header is incomplete.")
        salt = header[:salt_size]
        self.box = secret.SecretBox(pwhash.argon2id.kdf(secret.SecretBox.KEY_SIZE, password.encode("utf8"),
            salt, opslimit=pwhash.argon2id.OPSLIMIT_INTERACTIVE, memlimit=pwhash.argon2id.MEMLIMIT_INTERACTIVE))
        if exists:
            if self.decrypt(header[salt_size:]) != scope.encode():
                raise ValueError("This folder belongs to another account.")
        else:
            _write(marker, salt + self.box.encrypt(scope.encode()))
        self.header = _read(marker)
        self.id = hashlib.sha256(self.header).hexdigest()

    def decrypt(self, raw):
        from nacl.exceptions import CryptoError
        try:
            return self.box.decrypt(raw)
        except (CryptoError, ValueError):
            raise ValueError("Could not unlock the synced data. Check the passphrase and folder.") from None

    def check(self):
        if (self.root.is_symlink() or self.root.resolve().parent != Path(self.folder)
                or _read(self.root / "vault.ccv") != self.header):
            raise ValueError("The sync folder changed. Unlock it again.")

    def read(self, ident):
        if not isinstance(ident, str) or not ID.fullmatch(ident):
            raise ValueError("Invalid conversation revision.")
        self.check()
        raw = self.decrypt(_read(self.root / (ident + ".ccx")))
        try:
            item = json.loads(raw.decode("utf8"))
            values = item["rows"]
            valid = (item["ident"] == ident and ID.fullmatch(item["channel"]) and
                     (item["parent"] == "" or ID.fullmatch(item["parent"])) and item["parent"] != ident and
                     isinstance(item["title"], str) and len(item["title"]) <= 200 and
                     type(item["saved"]) is int and 0 < item["saved"] < 10**11 and
                     isinstance(values, list) and 0 < len(values) <= 20000 and
                     all(isinstance(x, list) and len(x) == 2 and x[0] in ROLES and isinstance(x[1], str)
                         for x in values))
            if valid:
                return Snapshot(ident, item["channel"], item["parent"], item["title"], item["saved"],
                                tuple((role, text) for role, text in values))
        except (ValueError, KeyError, TypeError, RecursionError):
            pass
        raise ValueError("This conversation revision is invalid.")

    def save(self, title, rows, parent=None):
        self.check()
        if not 0 < len(rows) <= 20000 or any(r not in ROLES for r, t in rows):
            raise ValueError("Only complete messages can be synced.")
        item = Snapshot(uuid4().hex, parent.channel if parent else uuid4().hex,
                        parent.ident if parent else "", title[:200], int(time.time()), tuple(rows))
        raw = json.dumps(vars(item), ensure_ascii=False).encode()
        _write(self.root / (item.ident + ".ccx"), self.box.encrypt(raw))
        return item

    def index(self):
        self.check()
        entries, parents = [], set()
        skipped = 0
        for p in self.root.glob("*.ccx"):
            try:
                item = self.read(p.stem)
            except (ValueError, OSError):
                skipped += 1
                continue
            entries.append((item.saved, item.ident, item.title, len(item.rows), item.channel))
            parents.add(item.parent)
        # Sibling leaves created while offline are both available for review.
        return sorted((e for e in entries if e[1] not in parents), reverse=True), skipped


class ChatSync:
    def __init__(self, ws):
        self.ws = ws
        self.serial = threading.Lock()
        self.lock()

    def lock(self):
        self.session = uuid4().hex
        self.vault = None
        self.profile = None
        self.status = ""
        self.active = set()

    def unlock(self, folder, password, profile, session=None):
        ws = self.ws
        if not ws.owner:
            raise ValueError("Sign in to sync conversations.")
        session = session or self.session
        vault = Vault(folder, ws.owner.key, password)
        with ws.lock:
            if session != self.session:
                raise ValueError("Sync was locked. Unlock it again.")
            def save(data):
                prefs = data.get("sync", {})
                if prefs.get("vault") != vault.id:
                    prefs = dict(links={}, vault=vault.id)
                prefs["folder"] = vault.folder
                data["sync"] = prefs
            edit_library(ws, profile, save)
            self.lock()
            self.vault, self.profile = vault, profile
            self.status = "Unlocked for this session"

    def linked(self, thread):
        prefs = library(self.ws.settings, self.profile).get("sync", {})
        return prefs.get("links", {}).get(thread, {}) if self.vault and prefs.get("vault") == self.vault.id else {}

    def forget(self):
        with self.ws.lock:
            edit_library(self.ws, self.ws.settings["profile"], lambda d: d.pop("sync", None))
            self.lock()

    def pause(self, thread):
        with self.ws.lock:
            self.active.discard(thread)
            self.status = "Paused for this conversation"

    def push(self, ident, auto=False):
        ws = self.ws
        with self.serial:
            with ws.lock:
                c, vault = ws.chat, self.vault
                if (not vault or self.profile != c.profile or c.ident != ident or not c.thread
                        or c.busy or c.loading or c.failed or c.cursor or c.external_active or c.queue_run()
                        or ws.closing or ws.account_changed):
                    raise ValueError("Unlock sync and load the whole conversation before syncing.")
                thread, profile = c.thread, c.profile
                origin = c.origin if isinstance(c.origin, Snapshot) else None
                link = self.linked(thread)
                title = meta(ws.settings, profile, thread).get("title", c.title)
                rows = tuple(c.messages)
                if auto and thread not in self.active:
                    return
            parent = vault.read(link["last"]) if link.get("last") else origin
            base = link.get("base") or (origin.ident if origin else "")
            if base and not origin:
                rows = vault.read(base).rows + rows
            with ws.lock:
                if (vault is not self.vault or ws.closing or ws.account_changed or ws.deleting
                        or ws.chat.ident != ident or (auto and thread not in self.active)):
                    raise ValueError("The chat or sync session changed. Try again.")
                if parent and parent.rows == rows and parent.title == title:
                    item = parent
                else:
                    item = vault.save(title, rows, parent)
                def bind(data):
                    data["sync"]["links"][thread] = dict(base=base, last=item.ident)
                edit_library(ws, profile, bind)
                self.active.add(thread)
                self.status = "Synced · " + title
                return item

    def completed(self, ident):
        ws = self.ws
        if (self.vault and ws.chat.ident == ident and ws.chat.thread in self.active and
                not ws.closing and not ws.account_changed):
            def send():
                try:
                    self.push(ident, auto=True)
                except Exception:
                    with ws.lock:
                        if self.vault:
                            self.status = "Could not sync. Load the full chat and sync again."
            daemon(send)
