"""Opt-in, local delivery of the single USD figure displayed on OpenAI Billing.

The desktop never fetches a private website endpoint. The browser proves the
pairing on every delivery. The only state a report can change is a dated
display value for this account and profile. No scheduler operations live here.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import tempfile
import threading
import time

from api_usage import BILLING_URL, credit_snapshot
from locations import ROOT, atomic_json

PORT = 47371
ADDRESS = f"127.0.0.1:{PORT}"
LOCAL = "http://" + ADDRESS + "/custom-codex-credit/"
TAB_URL = BILLING_URL + "#custom-codex-credit"
SETUP_TIME = 15 * 60
FRESH = 20 * 60
INTERVAL = 15 * 60
CHECK_TIMEOUT = 75
FIGURE = re.compile(r"-?(?:0|[1-9][0-9]{0,13})")
READERS = ("firefox", "chromium")
PAUSES = {
    "interrupted": "The last check didn't finish. Check sign-in and the reader in your browser.",
    "launch": "Could not open the reader. Check your default browser.",
    "account": "The organization changed. Check the account in the sync tab.",
    "missing": "Could not confirm a single USD balance. Check sign-in and Billing.",
    "menu": "The organization label is hidden. Expand the Billing sidebar.",
    "busy": "The check tab was in use. Finish in your browser before retrying.",
    "stuck": "The browser kept the check tab open. Close it and check the reader.",
    "paused": "You paused the reader.",
}
FLAGS = {
    "confirm": "Check the organization and choose Use this balance in the Billing tab.",
    "missing": "No single USD credit balance found. Check sign-in and the Billing overview.",
    "account": "The account label changed. Check the organization in the Billing tab.",
    "menu": "Open the Billing sidebar so the account label is visible.",
    "busy": "Waiting for you to finish using the Billing tab.",
    "paused": "The Billing tab paused. Open the sync tab to resume.",
    "ready": "Connected to OpenAI Billing.",
}
NAME = "Custom Codex Credit"
HEX = re.compile("[a-f0-9]{64}")


def export_extension(directory):
    """Keep the unpacked Chrome/Edge extension outside upgradeable app files."""
    dest = Path(directory) / NAME
    if dest.is_symlink() or dest.parent.is_symlink():
        raise OSError("Choose a regular folder for the browser extension.")
    dest.mkdir(mode=0o700, exist_ok=True, parents=True)
    for src, out in (("credit_manifest.json", "manifest.json"), ("credit_worker.js", "credit_worker.js"),
                     ("credit_reader.user.js", "credit_reader.user.js")):
        file = dest / out
        if file.is_symlink():
            raise OSError("Choose a regular folder for the browser extension.")
        with tempfile.TemporaryDirectory(dir=dest) as staging:
            replacement = Path(staging) / out
            shutil.copyfile(ROOT / src, replacement)
            os.replace(replacement, file)
    return dest


def proof(key, text):
    return hmac.digest(bytes.fromhex(key), text.encode("ascii"), "sha256").hex()


def valid_hex(s):
    return isinstance(s, str) and bool(HEX.fullmatch(s))


class Receiver(BaseHTTPRequestHandler):
    """No redirects, cookies, broad origins, directory serving or request logs."""
    def log_message(self, *args):
        pass

    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def respond(self, status, data=b"", mime="application/json"):
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; "
                         "script-src 'self'; connect-src 'self'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def host_ok(self):
        return self.headers.get_all("Host") == [self.server.address] and self.client_address[0] == "127.0.0.1"

    def do_GET(self):
        files = {"/custom-codex-credit/setup": ("credit_setup.html", "text/html"),
                 "/custom-codex-credit/guide.js": ("credit_setup.js", "text/javascript"),
                 "/custom-codex-credit/reader.user.js": ("credit_reader.user.js", "text/javascript")}
        if (not self.host_ok() or self.path not in files or
                not self.server.link.setting_up(self.server, self.path.endswith("/reader.user.js"))):
            return self.respond(404)
        name, kind = files[self.path]
        self.respond(200, (ROOT / name).read_bytes(), kind)

    def do_POST(self):
        origin = self.headers.get("Origin", "")
        guide = self.path == "/custom-codex-credit/guide"
        if (not self.host_ok() or (not guide and self.path != "/custom-codex-credit/message")
                or (guide and self.headers.get_all("Origin") != ["http://" + self.server.address])
                or self.headers.get("X-Custom-Codex") != "credit-1"
                or self.headers.get_content_type() != "application/json"
                or self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1
                or (origin not in ("", "null", "http://" + self.server.address, "https://platform.openai.com")
                    and not re.fullmatch(r"(?:chrome|moz)-extension://[a-z0-9-]+", origin))):
            return self.respond(403)
        try:
            n = int(self.headers["Content-Length"])
            if not 0 < n <= 512:
                return self.respond(400)
            packet = json.loads(self.rfile.read(n).decode("ascii"))
            if type(packet) is not dict:
                return self.respond(400)
            reply = (self.server.link.guide(self.server, packet) if guide else
                     self.server.link.receive(self.server, packet))
        except (ValueError, OSError, RecursionError):
            return self.respond(400)
        if reply is None:
            return self.respond(403)
        self.respond(200, json.dumps(reply, separators=(",", ":")).encode("ascii"))


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        self.slots = threading.BoundedSemaphore(8)
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request, client_address):
        # Browsers can preconnect and leave one socket idle while using another.
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, *args):
        # Never echo browser payloads or allow a broken connection to stop the reader.
        pass


class CreditLink:
    def __init__(self, workspace, port=PORT):
        self.ws = workspace
        self.port = port
        self.server = None
        self.key = self.ticket = self.problem = self.status = ""
        self.scope = self.profile = ""
        self.expires = self.seen = self.last = 0
        self.refresh = False
        self.detected = False
        self.pending = {}
        self.install_until = self.deadline = 0
        self.check_id = self.completed_id = ""

    @property
    def options(self):
        return self.ws.settings.get("creditOptions", {}).get(self.scope, {})

    def _replace_options(self, options):
        """Persist only preferences and a fail-closed pause reason, never a check identifier."""
        items = self.ws.settings.setdefault("creditOptions", {})
        old = items.get(self.scope)
        items[self.scope] = options
        try:
            self.ws.save()
        except OSError:
            if old is None:
                items.pop(self.scope, None)
            else:
                items[self.scope] = old
            raise

    def configure(self, option, enabled):
        with self.ws.lock:
            if not self.key or not self._active(self.server):
                raise ValueError("Connect the browser for this profile first.")
            if option not in ("auto", "estimate") or type(enabled) is not bool:
                raise ValueError("Unknown credit option.")
            settings = dict(self.options, **{option: enabled})
            if option == "auto":
                if enabled and self.check_id:
                    raise ValueError("A check is already running.")
                settings.pop("pendingAuto", None)
                # An existing pairing may still have an older reader. Remember
                # the choice, but don't try to open a tab it cannot close.
                if enabled and settings.get("reader") not in READERS:
                    settings.update(auto=False, pendingAuto=True)
                settings.pop("paused", None)
            self._replace_options(settings)
            if option == "auto":
                self.check_id = self.completed_id = ""
                self.refresh = bool(settings.get("pendingAuto"))

    def _next(self, now):
        entry = self.ws.settings.get("credits", {}).get(self.profile, {})
        when = entry.get("saved", 0)
        return when + INTERVAL if 0 < when <= now and not self.refresh else now

    def _expire(self):
        if self.check_id and time.monotonic() >= self.deadline:
            # The pause is already on disk. A restart, crash, missing extension
            # or redirect to sign-in must not spawn more tabs.
            self.check_id = ""

    def _claim(self, reader):
        """Reserve exactly one temporary visit. A Chrome worker polls, Firefox uses the OS opener."""
        self._expire()
        opt = self.options
        now = time.time()
        if (self.problem or not self.key or not self._active(self.server) or not opt.get("auto")
                or opt.get("reader") != reader or opt.get("paused") or self.check_id
                or self._next(now) > now):
            return ""
        # A regular sync tab already reloads itself on this interval. Avoid
        # duplicate scheduled visits or touching a tab where someone is busy.
        if self.seen and 0 <= now - self.seen <= 155 and (not self.refresh or self.status != "ready"):
            return ""
        self._replace_options(dict(opt, paused="interrupted"))
        self.deadline = time.monotonic() + CHECK_TIMEOUT
        self.check_id = secrets.token_hex(32)
        self.completed_id = ""
        return self.check_id

    def tick(self, opener):
        """UI thread only. Never launch a browser unless explicitly enabled for this pairing."""
        with self.ws.lock:
            try:
                token = self._claim("firefox")
                if token and not opener(TAB_URL + "-" + token):
                    self.check_id = ""
                    self._replace_options(dict(self.options, paused="launch"))
            except OSError:
                self.problem = "Could not save credit settings. Check available disk space."
                self.check_id = ""

    def _path(self):
        return self.ws.file.parent.parent / "credit-links" / (self.scope + ".json")

    def _active(self, server):
        return bool(server and self.server is server and not self.ws.closing
                    and not self.ws.account_changed and self.ws.settings["profile"] == self.profile)

    def _listen(self):
        if self.server:
            return
        try:
            server = LocalServer(("127.0.0.1", self.port), Receiver)
        except OSError:
            self.problem = "Local browser connection unavailable. Close other copies and retry."
            raise ValueError(self.problem) from None
        self.problem = ""
        self.server = server
        server.address = "127.0.0.1:" + str(server.server_port)
        server.link = self
        server.timeout = .4

        def run():
            try:
                while self.server is server:
                    try:
                        server.handle_request()
                    except (OSError, ValueError):
                        break
                    if self.ticket and time.monotonic() >= self.expires:
                        with self.ws.lock:
                            if self.server is server and self.ticket and time.monotonic() >= self.expires:
                                self.close()
                                self.problem = "Setup expired. Choose Set up reader to try again."
            finally:
                server.server_close()
        threading.Thread(target=run, daemon=True).start()

    def restore(self):
        if not self.ws.owner or self.ws.closing or self.ws.account_changed:
            return
        self.profile = self.ws.settings["profile"]
        self.scope = self.ws._scope()
        if not self.ws.settings.get("creditLinks", {}).get(self.scope):
            return
        try:
            key = json.loads(self._path().read_text(encoding="utf8"))["key"]
            if not valid_hex(key):
                raise ValueError
        except FileNotFoundError:
            return
        except (ValueError, TypeError, KeyError, OSError):
            self.problem = "Reconnect your browser to restore credit updates."
            return
        self.key = key
        self.refresh = not self.options.get("auto")
        try:
            self._listen()
        except ValueError:
            pass

    def begin(self):
        with self.ws.lock:
            if not self.ws.owner or self.ws.closing or self.ws.account_changed:
                raise ValueError("Connect your Codex profile first.")
            if self.key:
                raise ValueError("Disconnect the existing browser first.")
            self.profile = self.ws.settings["profile"]
            self.scope = self.ws._scope()
            self._listen()
            if not self.ticket or time.monotonic() >= self.expires:
                self.ticket = secrets.token_hex(32)
                self.detected = False
                self.expires = time.monotonic() + SETUP_TIME
            return "http://" + self.server.address + "/custom-codex-credit/setup#" + self.ticket

    def installer(self):
        """An existing pairing can upgrade the local userscript in place."""
        with self.ws.lock:
            if not self.key:
                self.begin()
            else:
                self._listen()
                if not self._active(self.server):
                    raise ValueError("Reconnect your Codex profile first.")
                self.install_until = time.monotonic() + SETUP_TIME
            return "http://" + self.server.address + "/custom-codex-credit/reader.user.js"

    def setting_up(self, server, script=False):
        with self.ws.lock:
            now = time.monotonic()
            return self._active(server) and ((bool(self.ticket) and now < self.expires) or
                                             (script and bool(self.key) and now < self.install_until))

    def guide(self, server, packet):
        """Setup only. No arbitrary paths, pairing, or account data in this response."""
        with self.ws.lock:
            if (not self.setting_up(server) or set(packet) != {"action", "ticket"}
                    or not valid_hex(packet["ticket"]) or not hmac.compare_digest(packet["ticket"], self.ticket)):
                return None
            if packet["action"] == "extension":
                return {"folder": str(export_extension(self.ws.file.parent.parent / "browser"))}
            if packet["action"] == "detected":
                self.detected = True
            elif packet["action"] != "check":
                return None
            return {"expiresIn": max(0, int(self.expires - time.monotonic()))}

    def close(self, forget=False):
        with self.ws.lock:
            server, self.server = self.server, None
            self.key = self.ticket = self.status = self.problem = ""
            self.seen = self.last = 0
            self.pending.clear()
            self.check_id = self.completed_id = ""
            self.install_until = self.deadline = 0
            self.refresh = False
            self.detected = False
            if server:
                server.server_close()
            if forget and self.scope:
                # Only restore explicitly enabled links. A file left behind by
                # a failed cleanup must never re-enable a disconnected browser.
                self.ws.settings.get("creditLinks", {}).pop(self.scope, None)
                self.ws.settings.get("creditOptions", {}).pop(self.scope, None)
                try:
                    self._path().unlink(missing_ok=True)
                except OSError:
                    self.problem = "Disconnected. Could not remove the old local pairing file."

    def disconnect(self):
        with self.ws.lock:
            self.close(forget=True)
            self.ws.save()

    def request(self, retry=False):
        with self.ws.lock:
            if self.key:
                self._listen()
                if retry and self.options.get("paused") and not self.check_id:
                    self.configure("auto", True)
                self.refresh = True

    def snapshot(self):
        with self.ws.lock:
            self._expire()
            now = time.time()
            options = self.options if self.key else {}
            auto = bool(options.get("auto") and options.get("reader") in READERS)
            pending = bool(options.get("pendingAuto") and not auto)
            paused = auto and not self.check_id and bool(options.get("paused"))
            due = self._next(now)
            recent = bool(self.seen and 0 <= now - self.seen <= 155)
            if self.problem:
                message = self.problem
            elif self.ticket:
                remaining = max(1, int((self.expires - time.monotonic() + 59) // 60))
                message = (("Reader detected. " if self.detected else "") + "Match code " + self.ticket[:6].upper() +
                           " in your browser. Setup expires in " + str(remaining) + " min.")
            elif self.key:
                if self.check_id:
                    message = "Reading Billing in a temporary tab…"
                elif paused:
                    message = "Checks paused. " + PAUSES.get(options["paused"], PAUSES["interrupted"])
                elif recent and self.status in FLAGS and self.status != "ready":
                    message = FLAGS[self.status]
                elif pending:
                    message = "Temporary checks pending. Open the sync tab with the updated reader to finish."
                elif auto:
                    if due > now:
                        mins = max(1, int((due - now + 59) // 60))
                        message = f"You can close Billing. Next check in about {mins} min."
                    elif options.get("reader") == "chromium":
                        message = "Waiting for the Chrome or Edge reader. Keep the browser running. It checks in each minute."
                    else:
                        message = "Waiting to open a temporary Billing tab…"
                elif not recent:
                    message = ("Billing is closed. Open the sync tab for a fresh reading." if options.get("estimate")
                               else "Open the sync tab for a fresh reading or choose automatic updates below.")
                elif self.refresh and self.status == "ready":
                    message = "Update requested. Waiting for a fresh page."
                elif self.status == "ready" and not 0 <= now - self.last < FRESH:
                    message = "The last reading is old. Request a refresh or reopen the sync tab."
                else:
                    message = FLAGS.get(self.status, "Connecting…")
            else:
                message = ""
            live = bool(self.key and self.status == "ready" and (recent or (auto and not paused))
                        and self.last and 0 <= now - self.last < FRESH and not self.problem)
            return dict(paired=bool(self.key), setup=bool(self.ticket), live=live, message=message,
                        reader=options.get("reader", ""), auto=auto, pendingAuto=pending, paused=paused,
                        checking=bool(self.check_id), estimate=bool(options.get("estimate")),
                        detected=bool(self.ticket and self.detected))

    def _reading(self, value, stamp, reader="", temporary=False):
        entries = self.ws.settings.setdefault("credits", {})
        prior = entries.get(self.profile)
        entry = credit_snapshot(int(value), self.ws.api.snapshot(0), stamp)
        entry["source"] = "billing"
        if "baseline" in entry and "admin" not in self.ws.saved_keys:
            entry["session"] = self.ws.credit_session
        entries[self.profile] = entry
        try:
            if reader:
                options = dict(self.options, reader=reader)
                if reader != self.options.get("reader"):
                    options.pop("auto", None)
                if options.pop("pendingAuto", False) and reader in READERS:
                    options["auto"] = True
                if temporary or not options.get("auto"):
                    options.pop("paused", None)
                self._replace_options(options)
            else:
                self.ws.save()
        except OSError:
            if prior:
                entries[self.profile] = prior
            else:
                entries.pop(self.profile, None)
            raise
        self.last, self.status, self.refresh = stamp, "ready", False
        self.seen = 0 if temporary else stamp

    def _visit(self, nonce, value, stamp):
        """An authenticated, single-use report for a specific app-requested visit."""
        self._expire()
        parts = value.split(":")
        if not self.options.get("auto") or len(parts) != 3 or not valid_hex(parts[1]):
            return None
        reader, token, result = parts
        if reader != self.options.get("reader"):
            return None
        if result == "stuck" and token == self.completed_id and time.monotonic() < self.deadline + 10:
            self._replace_options(dict(self.options, paused="stuck"))
            self.completed_id = ""
            return {"ok": True}
        if token != self.check_id:
            return None
        if result == "begin":
            return {"ok": True, "finish": proof(self.key, "finish:" + nonce + ":" + value)}
        if FIGURE.fullmatch(result):
            self._reading(result, stamp, reader, temporary=True)
        elif result in ("busy", "menu", "account", "missing"):
            self._replace_options(dict(self.options, paused=result))
            self.status = result
        else:
            return None
        self.completed_id, self.check_id = self.check_id, ""
        return {"ok": True, "finish": proof(self.key, "finish:" + nonce + ":" + value)}

    def receive(self, server, packet):
        with self.ws.lock:
            if not self._active(server):
                return None
            now = time.monotonic()
            if self.ticket:
                if (set(packet) != {"ticket"} or not valid_hex(packet["ticket"]) or now >= self.expires
                        or not hmac.compare_digest(self.ticket, packet["ticket"])):
                    return None
                # A per-profile, push-only local pairing value. No OpenAI key or site session.
                key = secrets.token_hex(32)
                atomic_json(self._path(), {"key": key})
                links = self.ws.settings.setdefault("creditLinks", {})
                self.ws.settings.get("creditOptions", {}).pop(self.scope, None)
                links[self.scope] = True
                try:
                    self.ws.save()
                except OSError:
                    links.pop(self.scope, None)
                    self._path().unlink(missing_ok=True)
                    raise
                self.key, self.ticket = key, ""
                return {"key": key}
            if not self.key:
                return None
            if set(packet) == {"challenge"} and valid_hex(packet["challenge"]):
                self.pending = {k:v for k,v in self.pending.items() if v > now}
                if len(self.pending) >= 24:
                    return None
                nonce = secrets.token_hex(32)
                self.pending[nonce] = now + 20
                command = "refresh" if self.refresh else "check"
                signed = "app:" + packet["challenge"] + ":" + nonce + ":" + command
                return dict(nonce=nonce, command=command, proof=proof(self.key, signed), version=2)
            if set(packet) != {"nonce", "value", "proof"}:
                return None
            nonce, value, sig = packet["nonce"], packet["value"], packet["proof"]
            if not (valid_hex(nonce) and valid_hex(sig) and isinstance(value, str) and value.isascii()
                    and self.pending.get(nonce, 0) > now
                    and hmac.compare_digest(sig, proof(self.key, "tab:" + nonce + ":" + value))):
                return None
            self.pending.pop(nonce)
            stamp = time.time()
            if value == "background":
                token = self._claim("chromium")
                return {"ok": True, "id": token, "proof": proof(self.key, "open:" + nonce + ":" + token)}
            if value.count(":") == 2:
                return self._visit(nonce, value, stamp)
            reader, _, amount = value.rpartition(":")
            if FIGURE.fullmatch(amount) and (value == amount or reader in READERS):
                if self.check_id:
                    return None
                if self.last and 0 <= stamp - self.last < 2:
                    return None
                self._reading(amount, stamp, reader)
            elif value in FLAGS:
                if value in ("paused", "account") and not self.check_id:
                    if self.options.get("auto"):
                        self._replace_options(dict(self.options, paused=value))
                    elif self.options.get("pendingAuto"):
                        # A pause or changed account cancels unfinished opt-in.
                        options = dict(self.options)
                        options.pop("pendingAuto")
                        self._replace_options(options)
                self.status = value
                self.seen = stamp
            else:
                return None
            return {"ok": True}
