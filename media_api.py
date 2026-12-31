"""One explicitly approved image or transcription request, isolated from queue routing."""
from dataclasses import dataclass
from http.client import HTTPSConnection, HTTPException
from uuid import uuid4
import base64
import json
import threading

from accounts import matches
from api_usage import verified_context
from attachments import MAX_SIZE, image_bytes
from codex_bridge import Codex
from routing import chat_rule

IMAGE_MODELS = ("gpt-image-2.5-flare", "gpt-image-2.5-sunburst")
TRANSCRIBE = "gpt-transcribe"
QUALITIES = ("low", "medium", "high")
MAX_REPLY = 24 * 1024 * 1024
AUDIO = {"wav": "audio/wav", "mp3": "audio/mpeg", "m4a": "audio/mp4",
         "webm": "audio/webm", "mp4": "audio/mp4"}


@dataclass(frozen=True)
class Media:
    model: str
    prompt: str = ""
    data: bytes = b""
    extension: str = "png"
    quality: str = "medium"

    def validate(self):
        if not isinstance(self.data, bytes) or len(self.data) > MAX_SIZE:
            raise ValueError("Choose a file up to 12 MB.")
        if self.model == TRANSCRIBE:
            if not self.data or self.extension not in AUDIO or self.prompt:
                raise ValueError("Record a voice message or select a supported audio file.")
        elif (self.model not in IMAGE_MODELS or not 1 <= len(self.prompt.strip()) <= 4000
              or self.extension != "png" or self.quality not in QUALITIES):
            raise ValueError("Choose an image model and enter a prompt of up to 4,000 characters.")

    def body(self):
        self.validate()
        if self.model == TRANSCRIBE:
            marker = "----CustomCodex" + uuid4().hex
            header = (f'--{marker}\r\nContent-Disposition: form-data; name="model"\r\n\r\n{self.model}\r\n'
                      f'--{marker}\r\nContent-Disposition: form-data; name="file"; filename="voice.{self.extension}"'
                      f'\r\nContent-Type: {AUDIO[self.extension]}\r\n\r\n')
            body = header.encode() + self.data + f"\r\n--{marker}--\r\n".encode()
            return "/v1/audio/transcriptions", "multipart/form-data; boundary=" + marker, body
        fields = dict(model=self.model, prompt=self.prompt.strip(), quality=self.quality,
                      size="1024x1024", output_format="png", n=1)
        endpoint = "/v1/images/generations"
        if self.data:
            endpoint = "/v1/images/edits"
            fields["images"] = [dict(image_url="data:image/png;base64," + base64.b64encode(self.data).decode("ascii"))]
        return endpoint, "application/json", json.dumps(fields).encode()

    def decode(self, raw):
        try:
            result = json.loads(raw)
            if self.model == TRANSCRIBE:
                text = result["text"]
                if isinstance(text, str) and text.strip() and len(text) <= 30000:
                    return text.strip()
            else:
                data = base64.b64decode(result["data"][0]["b64_json"], validate=True)
                return image_bytes(data)
        except (TypeError, ValueError, KeyError, IndexError, RecursionError):
            pass
        raise ValueError("The API response could not be read. Check usage before retrying.")


class PaidMedia:
    """Snapshot policy before confirmation. Recheck after sign-in and immediately before transmission."""
    def __init__(self, ws, ident, spec):
        self.ws, self.ident, self.spec = ws, ident, spec
        self.stopped = threading.Event()
        self.conn = None
        self.sent = self.approved = False
        spec.validate()
        with ws.lock:
            self.policy = self.check()

    def check(self):
        ws = self.ws
        if self.stopped.is_set() or ws.closing or ws.account_changed or not ws.owner:
            raise ValueError("Reconnect to your signed-in profile.")
        if ws.deleting or ws.active or ws.chat.busy or ws.chat.loading or ws.media not in (None, self):
            raise ValueError("Wait for the active request to finish.")
        if ws.chat.ident != self.ident or ws.chat.held():
            raise ValueError("Select an available chat or start a new one.")
        profile, folder = ws.chat.profile, ws.chat_folder(self.ident)
        job = dict(direct=True, profile=profile, folder=folder, payment="api", pc=False, media=True)
        route = ws.route(job)
        if route.source != "api":
            raise ValueError(route.reason + (". Open API → Manage to set up a project key."
                                            if "key" in route.reason.lower() else ""))
        return (ws.owner.key, profile, folder, ws.key_revision, ws.settings["budget"],
                chat_rule(ws.settings, profile, folder, ws.scratch()))

    def summary(self):
        spec = self.spec
        if spec.model == TRANSCRIBE:
            action = f"Transcribe one {spec.extension.upper()} recording ({len(spec.data)/1024:,.0f} KB)."
        else:
            action = ("Edit the selected image" if spec.data else "Generate one image")
            action += f"  ·  1024 × 1024  ·  {spec.quality} quality\n\n{spec.prompt[:320]}"
        return (action + "\n\nModel   " + spec.model + "\nFolder   " + self.policy[2] +
                "\n\nThis sends the selected input to OpenAI and charges your API project key. "
                "It is separate from your Chat allowance choice. Cost reports can lag and this request "
                "may exceed your remaining budget. Nothing else will be sent automatically.")

    def approve(self):
        with self.ws.lock:
            if self.approved or self.check() != self.policy:
                raise ValueError("Payment settings changed. Review the request again.")
            self.approved = True
            self.ws.media = self

    def cancel(self):
        self.stopped.set()
        if self.conn:
            try:
                self.conn.close()
            except OSError:
                pass

    def run(self):
        ws = self.ws
        try:
            with ws.lock:
                if not self.approved or self.sent or ws.media is not self or self.policy != self.check():
                    raise ValueError("Approval expired. Review the request again.")
            client = Codex(self.policy[1])
            try:
                client.initialize()
                if not matches(client, ws.owner):
                    ws.lose_account(self.policy[1])
                    raise ValueError("The signed-in account changed.")
            finally:
                client.close()
            path, kind, body = self.spec.body()
            self.conn = HTTPSConnection("api.openai.com", context=verified_context(), timeout=150)
            with ws.lock:
                if ws.media is not self or self.sent or self.check() != self.policy:
                    raise ValueError("The account or billing settings changed. Review the request again.")
                headers = {"Authorization": "Bearer " + ws._project_key, "Content-Type": kind, "Accept": "application/json"}
                self.sent = True
            if self.stopped.is_set():
                raise ValueError("Request stopped.")
            self.conn.request("POST", path, body=body, headers=headers)
            response = self.conn.getresponse()
            if response.status != 200:
                reason = {400: "The service did not accept this input or model.",
                          401: "The project key was rejected.", 403: "This project cannot use that model.",
                          404: "The selected model is unavailable.", 429: "API limit reached."}
                raise ValueError(reason.get(response.status, "The service could not complete the request.") +
                                 " Check API access and usage before retrying.")
            raw = response.read(MAX_REPLY + 1)
            if self.stopped.is_set() or len(raw) > MAX_REPLY:
                raise ValueError("The request stopped or the reply was too large. Check usage before retrying.")
            return self.spec.decode(raw)
        except (OSError, HTTPException):
            raise ValueError("The connection ended. Check API usage before retrying. No automatic retry was made.") from None
        finally:
            if self.conn:
                self.conn.close()
            with ws.lock:
                if ws.media is self:
                    ws.media = None
                    if self.sent and not (ws.closing or ws.account_changed) and ws.key_revision == self.policy[3]:
                        ws.refresh_paid_usage()
                    ws.wake.set()
