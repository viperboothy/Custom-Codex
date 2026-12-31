"""Image generation, image editing, microphone input and local speech controls."""
from pathlib import Path
import threading
import time
from PySide6.QtCore import Qt, QTimer, QObject, Signal
from PySide6.QtGui import QPixmap, QTextCursor
from PySide6.QtWidgets import QCheckBox, QFileDialog

from attachments import Attachment, bounded_file, image_bytes
from chat_tools_ui import TaskDialog, save_bytes
from codex_bridge import daemon
from locations import HOME
from media_api import Media, PaidMedia, IMAGE_MODELS, TRANSCRIBE, QUALITIES
from speech import Recorder, MAX_SECONDS, speak, play
from ui_parts import Combo, button, label, message, row, text_area


class Speaker(QObject):
    finished = Signal(object, str)

    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.stopper = None
        self.enabled = False
        self.finished.connect(self.done)
        self.shutdown = lambda: self.stop()
        page.destroyed.connect(self.shutdown)

    def stop(self, reset=True):
        if self.stopper:
            self.stopper.set()
        self.stopper = None
        if reset:
            self.enabled = False

    def start(self, text="", audio=None):
        self.stop(False)
        self.stopper = event = threading.Event()
        def run():
            reason = ""
            try:
                if audio is not None:
                    play(audio, event)
                else:
                    speak(text, event)
            except Exception:
                reason = "Could not play audio. Check your system voice and sound output."
            try:
                self.finished.emit(event, reason)
            except RuntimeError:
                pass
        daemon(run)

    def done(self, event, reason):
        if event is self.stopper:
            self.stopper = None
            if reason and not self.page.ws.closing:
                self.page.home.note(reason)


class MediaDialog(TaskDialog):
    def __init__(self, home, title):
        super().__init__(home, title, 590)
        self.request = None
        self.page = home.chat

    def submit(self, spec, done):
        if self.working:
            return
        try:
            request = PaidMedia(self.ws, self.ident, spec)
            if not message(self, "Use the paid API once?", request.summary(), "Confirm paid request"):
                return
            request.approve()
            self.request = request
            self.work(request.run, done)
        except (OSError, ValueError) as exc:
            self.fail(exc)

    def dispose(self, *_):
        if self.working and self.request:
            self.request.cancel()
        super().dispose()


class Images(MediaDialog):
    def __init__(self, home):
        super().__init__(home, "Create or edit an image")
        self.hint("Paid API · Review each request before sending. Only the prompt and selected image are sent.")
        self.model = Combo("Image model", [(IMAGE_MODELS[0], "Flare", "Everyday images"),
                                            (IMAGE_MODELS[1], "Sunburst", "Detailed edits")])
        self.quality = Combo("Image quality", [(q, q.title()) for q in QUALITIES], "medium")
        self.body.addLayout(row(label("Model", "subhead"), (self.model, 2), label("Quality", "subhead"),
                                (self.quality, 1)))
        self.prompt = text_area("Describe an image or tell me what to change in the original…")
        self.prompt.setMaximumHeight(92)
        self.body.addWidget(self.prompt)
        self.prompt.textChanged.connect(self.update_controls)
        self.pick = button("Choose image…", self.choose, "compact")
        self.remove = button("Clear", self.clear, "link")
        self.source = Combo("Source image")
        self.source.currentIndexChanged.connect(self.select)
        self.body.addLayout(row((self.source, 1), self.pick, self.remove))
        self.preview = label("Add an image to edit it, or start with a prompt.", "muted")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumHeight(130)
        self.body.addWidget(self.preview, 1)
        self.status = self.hint("PNG  ·  1024 × 1024  ·  A project key and paid folder access are required.")
        self.create = button("Review generation…", self.generate, "primary")
        self.attach = button("Attach", self.attach_result, "compact")
        self.edit = button("Edit result", self.edit_result, "compact")
        self.download = button("Save PNG…", self.save_image, "compact")
        self.actions.insertWidget(0, self.download)
        self.actions.insertWidget(1, self.attach)
        self.actions.insertWidget(2, self.edit)
        self.actions.addWidget(self.create)
        self.result = b""
        self.inputs = [f for f in self.page.files if f.image]
        self.populate()
        self.resize(620, min(self.screen().availableGeometry().height() - 40, 635))

    def populate(self, selected=-1):
        self.source.fill([(-1, "Create a new image")] +
                         [(i, f.name) for i, f in enumerate(self.inputs)], selected)
        self.select()

    def select(self, *_):
        index = self.source.currentData()
        self.original = self.inputs[index].image if index is not None and index >= 0 else b""
        self.result = b""
        self.render(self.original)
        self.update_controls()

    def render(self, data):
        if not data:
            self.preview.setText("Add an image to edit it, or start with a prompt.")
            return
        pm = QPixmap()
        pm.loadFromData(data)
        self.preview.setPixmap(pm.scaled(505, min(240, max(133, self.screen().availableGeometry().height()-475)),
                                         Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(self, "Image to edit", str(HOME),
                                              "Images (*.png *.jpg *.jpeg *.webp *.bmp)")
        if not path:
            return
        try:
            self.add_input(Path(path).name, image_bytes(bounded_file(path)))
        except (ValueError, OSError) as exc:
            self.fail(exc)

    def add_input(self, name, value):
        self.inputs = (self.inputs + [Attachment(name, image=value)])[-8:]
        self.populate(len(self.inputs) - 1)

    def clear(self):
        self.populate()

    def set_busy(self, busy):
        for widget in (self.source, self.model, self.prompt, self.quality, self.pick):
            widget.setEnabled(not busy)
        self.status.setText("Waiting for the API. Closing stops local work. A submitted request may still be billed."
                            if busy else "PNG  ·  1024 × 1024  ·  Paid API")
        self.update_controls()

    def update_controls(self):
        self.create.setText("Review edit…" if self.original else "Review generation…")
        self.create.setEnabled(not self.working and bool(self.prompt.toPlainText().strip()))
        self.remove.setEnabled(not self.working and bool(self.original or self.result))
        for widget in (self.download, self.attach, self.edit):
            widget.setEnabled(bool(self.result) and not self.working)

    def generate(self):
        spec = Media(self.model.currentData(), self.prompt.toPlainText(), self.original,
                     quality=self.quality.currentData())
        self.submit(spec, self.ready)

    def ready(self, data):
        self.result = data
        self.render(data)
        self.status.setText("Image ready · Save or attach it before closing. Edit result uses this image as the source.")
        self.update_controls()

    def attach_result(self):
        try:
            self.page.add_files([Attachment("Generated image.png", image=self.result)])
            self.accept()
        except ValueError as exc:
            self.fail(exc)

    def edit_result(self):
        self.add_input("Generated image.png", self.result)
        self.prompt.clear()
        self.prompt.setFocus()

    def save_image(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save image", str(HOME / "Generated image.png"), "PNG (*.png)")
        if not path:
            return
        if not path.lower().endswith(".png"):
            path += ".png"
            if Path(path).exists() and not message(self, "Replace this file?", path, "Replace", True):
                return
        try:
            save_bytes(path, self.result)
            self.status.setText("Saved " + Path(path).name)
        except (ValueError, OSError) as exc:
            self.fail(exc)


class Voice(MediaDialog):
    def __init__(self, home):
        super().__init__(home, "Voice")
        self.speaker = self.page.speaker
        self.recorder = Recorder()
        self.audio = b""
        self.ext = "wav"
        self.started = None
        self.hint("Record up to two minutes locally or import an audio file. Transcription uses the paid API "
                  "only after confirmation. Review the text in Chat before you send it.")
        self.record_btn = button("Record", self.toggle, "primary")
        self.pick = button("Import audio…", self.choose, "compact")
        self.listen = button("Play recording", self.replay, "compact")
        self.discard = button("Clear", self.clear, "link")
        self.body.addLayout(row(self.record_btn, self.pick, self.listen, self.discard, 1))
        self.status = self.hint("Microphone off · No audio selected")
        self.transcribe = button("Review paid transcription…", self.transcription)
        self.body.addLayout(row(self.transcribe, 1))
        self.body.addWidget(label("Spoken replies", "subhead"))
        self.auto = QCheckBox("Read new replies aloud in this conversation")
        self.auto.setChecked(self.speaker.enabled)
        self.auto.toggled.connect(self.auto_reply)
        self.body.addWidget(self.auto)
        self.hint("This is a synthetic voice on your computer. No API charge for playback. "
                  "Automatic reading turns off when you switch chats or stop all.")
        self.latest = next((text for who, text in reversed(self.ws.chat.messages) if who == "Codex"), "")
        self.read = button("Read last reply", lambda: self.speaker.start(self.latest), "compact")
        self.stop = button("Stop playback", lambda: self.speaker.stop(False), "compact")
        self.body.addLayout(row(self.read, self.stop, 1))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(200)
        self.speaker.finished.connect(self.played)
        self.update_controls()

    def auto_reply(self, checked):
        self.speaker.enabled = checked

    def played(self, event, reason):
        if reason and not self.disposed:
            self.fail(reason)

    def tick(self):
        if self.started is not None:
            elapsed = int(time.monotonic() - self.started)
            self.status.setText(f"Recording  ·  {elapsed//60}:{elapsed%60:02d} of 2:00  ·  Microphone on")
            if elapsed >= MAX_SECONDS:
                self.toggle()
        self.stop.setEnabled(bool(self.speaker.stopper))

    def dispose(self, *_):
        self.timer.stop()
        self.recorder.close()
        self.recorder.audio.clear()
        self.audio = b""
        super().dispose()

    def set_busy(self, busy):
        self.status.setText("Transcribing… A submitted request can still be billed if you close this dialog."
                            if busy else "Microphone off")
        self.update_controls()

    def update_controls(self):
        active = self.started is not None
        self.record_btn.setEnabled(not self.working)
        self.record_btn.setText("Finish recording" if active else "Record")
        self.pick.setEnabled(not active and not self.working)
        self.read.setEnabled(bool(self.latest) and not active)
        for widget in (self.listen, self.discard, self.transcribe):
            widget.setEnabled(not active and not self.working and bool(self.audio))

    def toggle(self):
        self.error.hide()
        try:
            if self.started is None:
                self.speaker.stop(False)
                self.recorder.start()
                self.started = time.monotonic()
                self.audio = b""
                self.tick()
            else:
                self.started = None
                self.status.setText("Microphone off")
                self.audio, self.ext = self.recorder.finish(), "wav"
                self.status.setText(f"Recording ready  ·  {len(self.audio)/32000:.1f} seconds  ·  Microphone off")
        except ValueError as exc:
            self.started = None
            self.fail(exc)
        self.update_controls()

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import recording", str(HOME), "Audio (*.wav *.mp3 *.m4a *.mp4 *.webm)")
        if not path:
            return
        try:
            self.audio = bounded_file(path)
            self.ext = Path(path).suffix.lower()[1:]
            self.status.setText(f"{Path(path).name}  ·  {len(self.audio)/1024:,.0f} KB  ·  Microphone off")
        except (ValueError, OSError) as exc:
            self.fail(exc)
        self.update_controls()

    def clear(self):
        self.speaker.stop(False)
        self.audio = b""
        self.status.setText("Microphone off · No audio selected")
        self.update_controls()

    def replay(self):
        if self.ext not in ("wav", "mp3"):
            self.fail("Local preview supports WAV and MP3. Other formats can still be transcribed.")
            return
        self.speaker.start(audio=self.audio)

    def transcription(self):
        self.speaker.stop(False)
        self.submit(Media(TRANSCRIBE, data=self.audio, extension=self.ext), self.ready)

    def ready(self, text):
        prompt = self.page.prompt
        prompt.moveCursor(QTextCursor.MoveOperation.End)
        prompt.insertPlainText(("\n" if prompt.toPlainText() else "") + text)
        self.accept()
        self.home.note("Transcription added to the draft. Review before sending.")
