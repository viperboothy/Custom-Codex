"""Frame and widget input for local, isolated HTML prototypes beside Chat."""
from pathlib import Path
import hashlib
import json
import struct
import tempfile
import time

from PySide6.QtCore import QObject, Qt, QTimer, QProcess, QProcessEnvironment, Signal, QRect
from PySide6.QtGui import QPainter, QImage
from PySide6.QtWidgets import QWidget

from locations import HOME
from web_preview import browser_command, browser_env, engine_available, HELP, start_page


def asset_directory(page, output):
    """Only project HTML may use local siblings. Other documents get a one-file directory."""
    if output.path and page.ws.chat.folder:
        folder = Path(page.ws.chat.folder)
        parent = output.path.parent
        if (parent.is_relative_to(folder) and folder not in (Path.home(), HOME, folder.parent)
                and folder.is_absolute() and folder.resolve() == folder and
                not any(p.startswith(".") for p in parent.relative_to(folder).parts)):
            return parent
    return None


class Renderer(QObject):
    stopping = Signal()
    frame = Signal(object, bool)
    ended = Signal(str)

    def __init__(self, page, output, assets):
        super().__init__(page.home)
        if not engine_available():
            raise ValueError(HELP)
        self.ws = page.ws
        self.private = None
        if assets:
            folder = str(assets)
            name = start_page(folder, output.path.name)
        else:
            self.private = tempfile.TemporaryDirectory(prefix="codex-document-", ignore_cleanup_errors=True)
            folder = self.private.name
            name = "index.html"
            (Path(folder) / name).write_bytes(output.raw)
        self.pending = []
        self.payload = bytearray()
        self.closed = self.done = False
        self.outstanding = 0
        self.start_time = time.monotonic()
        self.loaded = False
        self.problem = ""
        self.proc = QProcess(self)
        env = QProcessEnvironment()
        for k, v in browser_env(check=True).items():
            env.insert(k, v)
        self.proc.setProcessEnvironment(env)
        self.proc.setStandardErrorFile(QProcess.nullDevice())
        self.proc.readyReadStandardOutput.connect(self.receive)
        self.proc.finished.connect(self.finish)
        self.proc.errorOccurred.connect(self.failed)
        self.stopping.connect(self.stop)
        self.force = QTimer(self)
        self.force.setSingleShot(True)
        self.force.timeout.connect(self.proc.kill)
        self.watch = QTimer(self)
        self.watch.timeout.connect(self.check)
        self.watch.start(1000)
        with self.ws.lock:
            if self.ws.closing or self.ws.account_changed:
                raise ValueError("Reconnect to the original profile to start this preview.")
            self.ws.previews.add(self)
        cmd = browser_command("surface")
        self.proc.start(cmd[0], cmd[1:])
        self.write([folder, name, hashlib.sha256(output.raw).hexdigest()])

    def write(self, value):
        self.proc.write(json.dumps(value, ensure_ascii=True).encode() + b"\n")

    def request(self, width, height):
        if self.closed or self.outstanding:
            return
        self.outstanding = time.monotonic()
        self.write([min(max(280, width), 1200), min(max(175,height), 900), self.pending])
        self.pending = []

    def receive(self):
        self.payload.extend(bytes(self.proc.readAllStandardOutput()))
        if self.closed or len(self.payload) < 5:
            return
        warnings, size = struct.unpack(">BI", self.payload[:5])
        if size > 6_000_000 or warnings > 1:
            self.problem = "The browser returned an invalid preview."
            return self.stop()
        if len(self.payload) < size + 5:
            return
        data = bytes(self.payload[5:5 + size])
        del self.payload[:5 + size]
        self.outstanding = 0
        if data:
            image = QImage.fromData(data, "PNG")
            if image.isNull():
                self.problem = "This frame could not be displayed."
                return self.stop()
            self.loaded = True
            self.frame.emit(image, bool(warnings))

    def close(self):
        if not self.done:
            self.stopping.emit()

    def check(self):
        if ((self.outstanding and time.monotonic() - self.outstanding > 15) or
                (not self.loaded and time.monotonic() - self.start_time > 25)):
            self.problem = "The prototype took too long to respond."
            self.stop()

    def stop(self):
        if not self.closed:
            self.closed = True
            self.watch.stop()
            self.proc.closeWriteChannel()
            self.force.start(2000)

    def failed(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.finish()

    def finish(self, *_):
        if self.done:
            return
        self.done = True
        self.force.stop()
        self.watch.stop()
        if not self.closed:
            self.problem = "The local preview closed. Check the file and the browser sandbox."
        self.closed = True
        with self.ws.lock:
            self.ws.previews.discard(self)
        if self.private:
            self.private.cleanup()
        self.ended.emit(self.problem)
        self.deleteLater()


class Prototype(QWidget):
    status = Signal(str)
    closed = Signal(str)

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.setAccessibleName("Local prototype. Select controls and type directly into this preview.")
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumSize(145,65)
        self.renderer = None
        self.image = QImage()
        self.pulse = QTimer(self)
        self.pulse.setInterval(180)
        self.pulse.timeout.connect(self.tick)

    def start(self, output, assets):
        self.stop()
        renderer = self.renderer = Renderer(self.page, output, assets)
        renderer.frame.connect(self.display)
        renderer.ended.connect(self.finished)
        self.pulse.start()
        self.tick()

    def tick(self):
        if self.renderer and self.isVisible() and not self.window().isMinimized():
            self.renderer.request(self.width(), self.height())

    def display(self, image, warnings):
        if self.sender() is not self.renderer:
            return
        self.image = image
        self.update()
        self.status.emit("Local preview · some resources were blocked or failed" if warnings else
                         "Local preview · click or type · use sample data only")

    def stop(self):
        if self.renderer:
            renderer, self.renderer = self.renderer, None
            renderer.close()
        self.pulse.stop()
        self.image = QImage()
        self.update()

    def finished(self, reason):
        if self.sender() is self.renderer:
            self.stop()
            self.closed.emit(reason)

    def area(self):
        size = self.image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        rect = QRect(0, 0, size.width(), size.height())
        rect.moveCenter(self.rect().center())
        return rect

    def paintEvent(self, _):
        if not self.image.isNull():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(self.area(), self.image)
            painter.end()

    def send(self, action, value="", pos=None):
        renderer = self.renderer
        if not renderer or self.image.isNull() or renderer.closed:
            return
        if len(renderer.pending) >= 50:
            self.status.emit("Wait for the preview to catch up, then try again.")
            return
        area = self.area()
        pos = pos.toPoint() if pos else area.center()
        if not area.contains(pos):
            return
        x = (pos.x()-area.x()) * self.image.width() // max(1, area.width())
        y = (pos.y()-area.y()) * self.image.height() // max(1, area.height())
        renderer.pending.append([action, x, y, value])
        self.tick()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus()
            self.send("click", pos=event.position())

    def wheelEvent(self, event):
        self.send("scroll", event.angleDelta().y(), event.position())

    def keyPressEvent(self, event):
        keys = {Qt.Key.Key_Left: "Left", Qt.Key.Key_Right: "Right", Qt.Key.Key_Up: "Up",
                Qt.Key.Key_Down: "Down", Qt.Key.Key_Enter: "Enter", Qt.Key.Key_Return: "Enter",
                Qt.Key.Key_Backspace: "Backspace", Qt.Key.Key_Space:"Space"}
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier |
                                Qt.KeyboardModifier.AltModifier):
            return super().keyPressEvent(event)
        key = keys.get(event.key(), event.text())
        if key in keys.values() or len(key) == 1 and key.isprintable():
            self.send("key", key)
        else:
            super().keyPressEvent(event)
