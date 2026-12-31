"""Delegate sign-in and logout to Codex. No passwords or auth files handled here."""
from dataclasses import dataclass
import hashlib
import json
import queue
import threading
import time
from urllib.parse import urlsplit

from codex_bridge import Codex, RpcError, daemon
from locations import PROFILES, STATE, atomic_json


@dataclass(frozen=True)
class Identity:
    key: str
    email: str
    plan: str
    workspace: str


def identity(response):
    account = response.get("account") or {}
    if account.get("type") != "chatgpt":
        return None
    email = account.get("email") or ""
    user = response.get("userId") or email.strip().casefold()
    if not user:
        raise RpcError("Codex could not confirm the account. Sign in again.")
    scope = (response.get("workspaceRouting") or {}).get("chatgptAccountId") or account.get("workspaceName") or ""
    key = hashlib.sha256(json.dumps([user, scope], ensure_ascii=True).encode()).hexdigest()
    return Identity(key, email, account.get("planType") or "ChatGPT", account.get("workspaceName") or "")


def matches(client, owner):
    actual = identity(client.account())
    return bool(actual and actual.key == owner.key)


def previous():
    try:
        data = json.loads((STATE / "session.json").read_text(encoding="utf8"))
        if data.get("profile") in PROFILES:
            return data["profile"], data.get("account")
    except (OSError, ValueError, AttributeError):
        pass
    return next(iter(PROFILES)), None


def remember(profile, owner):
    # This is the last workspace choice. It does not authorize a session.
    atomic_json(STATE / "session.json", {"profile": profile, "account": owner.key if owner else None})


def login_link(url):
    p = urlsplit(url)
    if (p.scheme != "https" or p.username or p.password or p.port not in (None, 443)
            or p.hostname not in ("auth.openai.com", "auth0.openai.com", "chatgpt.com", "platform.openai.com")):
        raise RpcError("Codex did not return an OpenAI sign-in page. Try again.")
    return url


class SignIn:
    """One operation per client, with explicit cancellation and no persistent OAuth state."""
    def __init__(self, profile, action, emit, expected=None):
        self.profile, self.action, self.emit, self.expected = profile, action, emit, expected
        self.cancelled = threading.Event()
        self.client = None

    def start(self):
        self.thread = daemon(self.run)
        return self

    def cancel(self):
        self.cancelled.set()

    def report(self, event, **kwargs):
        if not self.cancelled.is_set():
            self.emit(self, event, kwargs)

    def authorize(self, client):
        mode = "chatgptDeviceCode" if self.action == "device" else "chatgpt"
        response = client.call("account/login/start", {"type": mode})
        token = response["loginId"]
        completed = False
        try:
            if response.get("type") != mode:
                raise RpcError("Unexpected sign-in response from Codex.")
            url = login_link(response.get("authUrl") or response["verificationUrl"])
            self.report("authorize", url=url, code=response.get("userCode", ""))
            deadline = time.monotonic() + 600
            while not self.cancelled.is_set() and time.monotonic() < deadline:
                try:
                    message = client.events.get(timeout=0.3)
                except queue.Empty:
                    continue
                if message is None:
                    raise RpcError("Codex disconnected. Try signing in again.")
                args = message.get("params", {})
                if message.get("method") != "account/login/completed" or args.get("loginId") != token:
                    continue
                completed = True
                if args.get("success") is not True:
                    raise RpcError("Sign-in did not finish. Try again or choose another sign-in method.")
                return
            raise RpcError("Sign-in expired. Please try again.")
        finally:
            if not completed:
                try:
                    client.call("account/login/cancel", {"loginId": token}, timeout=3)
                except Exception:
                    pass

    def run(self):
        client = None
        try:
            client = self.client = Codex(self.profile)
            client.initialize()
            if self.cancelled.is_set():
                return
            if self.action in ("browser", "device"):
                self.authorize(client)
            elif self.action == "logout":
                if self.expected is None or not matches(client, self.expected):
                    raise RpcError("The account changed. Check the current sign-in before signing out.")
                if not self.cancelled.is_set():
                    client.call("account/logout", {})
            data = client.account()
            result = identity(data)
            if self.action in ("browser", "device") and not result:
                raise RpcError("Could not confirm your ChatGPT sign-in. Check your profile.")
            self.report("checked", owner=result, other=bool(data.get("account")) and result is None)
        except Exception as exc:
            # Authentication errors can contain callback URLs. Never log or display them.
            if self.action in ("browser", "device"):
                reason = ("Could not complete sign-in. Try the browser option or check that device "
                          "code login is allowed for your account.")
            elif self.action == "logout":
                reason = "Could not confirm sign-out. Check this Codex profile before continuing."
            elif isinstance(exc, FileNotFoundError):
                reason = "Could not find Codex. Extract the complete download and reopen the app."
            else:
                reason = "Could not connect to the local Codex profile. Try again."
            self.report("error", reason=reason)
        finally:
            if client:
                client.close()
            self.client = None
