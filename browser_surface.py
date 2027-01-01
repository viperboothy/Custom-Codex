"""Offscreen interactive view for one approved local HTML document.

This module runs only inside the existing restricted browser subprocess. Input
is scoped to its own widget. There is no system input, socket or browser bridge.
"""
import hashlib
import json
import os
import struct
import sys
import threading

from PySide6.QtCore import Qt, QTimer, QBuffer, QIODevice, QObject, Signal, QEvent, QPointF, QPoint
from PySide6.QtGui import QKeyEvent, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication
from web_preview import Site, server_url

KEYS = {"Enter": Qt.Key.Key_Return, "Tab": Qt.Key.Key_Tab, "Backspace": Qt.Key.Key_Backspace,
        "Left": Qt.Key.Key_Left, "Right": Qt.Key.Key_Right, "Up": Qt.Key.Key_Up,
        "Down": Qt.Key.Key_Down, "Space": Qt.Key.Key_Space}


class PreviewSite(Site):
    def __init__(self, folder, name, digest):
        if server_url(name):
            raise ValueError("Choose a local HTML document.")
        super().__init__(folder, name)
        self.digest = digest

    def read(self, rel):
        mime, data = super().read(rel)
        if rel == self.home and hashlib.sha256(data).hexdigest() != self.digest:
            raise ValueError("The document changed before it could be opened.")
        return mime, data


class Surface(QObject):
    request = Signal(object)
    stop = Signal()

    def __init__(self, app, browser, config):
        super().__init__()
        self.app = app
        self.view = browser(PreviewSite(*config))
        self.loaded = False
        self.finished = False
        self.request.connect(self.handle)
        self.stop.connect(self.close)
        self.view.resize(490, 420)
        self.view.loadStarted.connect(self.begin)
        self.view.loadFinished.connect(self.ready)
        self.view.tab.renderProcessTerminated.connect(lambda *_: self.close())
        self.view.show()
        self.view.setFocus()
        self.view.begin()
        threading.Thread(target=self.read, daemon=True).start()

    def begin(self):
        self.loaded = False

    def ready(self, success):
        if not success:
            return self.close()
        self.loaded = True

    def close(self):
        if not self.finished:
            self.finished = True
            self.view.dispose()
            QTimer.singleShot(40, self.app.quit)

    def read(self):
        # A single in-flight request. EOF always closes the isolated renderer.
        try:
            while line := sys.stdin.buffer.readline(65536):
                self.request.emit(json.loads(line))
        except (ValueError, OSError, RuntimeError):
            pass
        self.stop.emit()

    def handle(self, request):
        if self.finished:
            return
        try:
            width, height, events = request
            if not (280 <= width <= 1200 and 175 <= height <= 900 and len(events) <= 50):
                return self.close()
            resized = self.view.width() != width or self.view.height() != height
            if resized:
                self.view.resize(width, height)
            if self.loaded:
                for event in events:
                    self.dispatch(*event)
            QTimer.singleShot(65 if resized or events else 10, self.frame)
        except (TypeError, ValueError, IndexError):
            self.close()

    def dispatch(self, action, x, y, arg):
        target = self.view.focusProxy() or self.view
        mods = Qt.KeyboardModifier.NoModifier
        no = Qt.MouseButton.NoButton
        left = Qt.MouseButton.LeftButton
        pos = QPointF(int(x), int(y))
        if action == "click" and self.view.rect().contains(pos.toPoint()):
            for phase in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
                ev = QMouseEvent(phase, pos, pos, left, left if phase == QEvent.Type.MouseButtonPress else no, mods)
                QApplication.sendEvent(target, ev)
        elif action == "scroll":
            QApplication.sendEvent(target, QWheelEvent(pos, pos, QPoint(), QPoint(0, max(-960, min(960, int(arg)))),
                                                        no, mods, Qt.ScrollPhase.ScrollUpdate, False))
        elif action == "key" and (arg in KEYS or (len(arg) == 1 and arg.isprintable())):
            key = KEYS.get(arg, Qt.Key.Key_unknown)
            text = arg if len(arg) == 1 else {"Enter": "\r", "Tab":"\t", "Space":" "}.get(arg, "")
            for phase in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                QApplication.sendEvent(target, QKeyEvent(phase, key, mods, text))

    def frame(self):
        if self.finished:
            return
        data = QBuffer()
        if self.loaded:
            data.open(QIODevice.OpenModeFlag.WriteOnly)
            if not self.view.grab().save(data, "PNG"):
                return self.close()
            data.close()
        flags = int(bool(self.view.findings.errors or self.view.findings.warnings))
        payload = bytes(data.data())
        try:
            sys.stdout.buffer.write(struct.pack(">BI", flags, len(payload)) + payload)
            sys.stdout.buffer.flush()
        except OSError:
            self.close()
