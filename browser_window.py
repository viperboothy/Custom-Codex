"""Interactive native browser preview running outside the account and queue processes."""

import os
import sys
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QCheckBox, QFileDialog, QMainWindow, QWidget

import appearance
from browser_engine import Browser
from locations import APP_NAME
from project_history import saved_steps, verify_page
from ui_parts import (
    Combo,
    button,
    clipped,
    col,
    icon,
    label,
    message,
    panel,
    row,
    text_area,
)
from web_preview import SIZES, Site, passed, report_text
from web_reports import Interactions, ReportHistory


class Preview(QMainWindow):
    checked = Signal(object)
    parent_closed = Signal()

    def __init__(self, app, folder, choice, store, *, watch_parent=True):
        super().__init__()
        app.setApplicationName(APP_NAME + " Preview")
        app.setStyle("Fusion")
        appearance.initialise(app)
        self.setWindowIcon(icon())
        self.setWindowTitle("Browser preview  ·  " + Path(folder).name + "  ·  Custom Codex")
        self.folder, self.choice, self.store = folder, choice, Path(store)
        self.view = None
        self.busy = self.cancelled = self.closing = False
        self.hold = ""
        self.lock = threading.RLock()
        self.web_process = None
        self.parent_closed.connect(self.close)
        self.checked.connect(self.finish)
        shell = QWidget()
        self.setCentralWidget(shell)
        body = col(shell, pad=14, gap=10)
        self.head = label("", "muted", selectable=True)
        self.head.setMinimumWidth(72)
        self.pick = button("Open page…", self.choose, "compact")
        self.reload = button("Reload", self.load, "compact")
        self.auto = QCheckBox("Live reload")
        self.auto.setChecked(True)
        self.theme = button("Theme", lambda: None, "compact")
        self.theme.setMenu(appearance.menu(self.theme))
        body.addLayout(
            row(
                label("Browser preview", "brand"),
                (self.head, 1),
                self.auto,
                self.pick,
                self.reload,
                self.theme,
            )
        )
        self.sizes = Combo("Screen size", [(i, f"{n}    {w} × {h}") for i, (n, w, h) in enumerate(SIZES)])
        self.sizes.setFixedWidth(210)
        self.sizes.currentIndexChanged.connect(self.fit)
        self.scale = label("", "tag")
        self.back = button("Back", lambda: self.view.back(), "compact")
        self.back.setEnabled(False)
        self.tests = button("Edit test…", self.edit, "compact")
        self.history = button("Compare", self.compare, "compact")
        self.capture = button("Save view…", self.save_view, "compact")
        self.verify = button("Verify all sizes", self.verify_all, "primary")
        body.addLayout(
            row(self.back, self.sizes, self.scale, 1, self.capture, self.tests, self.history, self.verify)
        )
        self.canvas, self.stage = panel("inset", gap=0, pad=0)
        self.stage.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.canvas.setMinimumSize(300, 160)
        body.addWidget(self.canvas, 1)
        self.status = label("", "muted", selectable=True)
        self.status.setMinimumWidth(10)
        self.notes = button("Results", self.toggle_report, "link")
        self.notes.setEnabled(False)
        body.addLayout(row((self.status, 1), self.notes))
        self.result = text_area("Verification results", read=True)
        self.result.setFixedHeight(138)
        self.result.hide()
        body.addWidget(self.result)
        self.bound = QTimer(self)
        self.bound.setInterval(1200)
        self.bound.timeout.connect(self.refresh)
        self.bound.start()
        self.resize(
            min(1230, self.screen().availableGeometry().width() - 42),
            min(875, self.screen().availableGeometry().height() - 65),
        )
        self.load()
        if watch_parent:

            def watch():
                try:
                    while os.read(sys.stdin.fileno(), 64):
                        pass
                    self.parent_closed.emit()
                except (RuntimeError, OSError):
                    pass

            threading.Thread(target=watch, daemon=True).start()

    def check(self):
        if self.cancelled:
            raise ValueError("Verification stopped.")

    def notice(self, text, kind="muted"):
        self.status.setObjectName(kind)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        clipped(self.status, text)

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Open project page", str(self.folder), "HTML (*.html *.htm)"
        )
        if not path:
            return
        try:
            name = Path(path).relative_to(self.folder).as_posix()
            Site(self.folder, name)
        except (OSError, ValueError):
            message(
                self, "Cannot open this file", "Select a regular HTML file in the current project folder."
            )
            return
        self.choice = name
        self.load()

    def load(self):
        if self.busy or self.closing:
            return
        try:
            site = Site(self.folder, self.choice)
        except (ValueError, OSError) as exc:
            self.notice(str(exc), "error")
            return
        if self.view:
            self.stage.removeWidget(self.view)
            self.view.dispose()
        self.site = site
        self.view = view = Browser(site, self.canvas)
        self.stage.addWidget(view, 0, Qt.AlignmentFlag.AlignCenter)
        self.auto.setEnabled(not site.server)
        self.notes.setEnabled(False)
        self.result.hide()
        self.back.setEnabled(False)
        self.notice("Opening the local page…")
        clipped(self.head, Path(self.folder).name + "  /  " + site.entry)
        view.loadFinished.connect(lambda ok: self.loaded(view, ok))
        view.tab.renderProcessTerminated.connect(
            lambda *_: self.notice("The renderer stopped. Select Reload.", "error")
        )
        view.show()
        self.fit()
        view.begin()

    def loaded(self, view, ok):
        if self.view != view or self.closing:
            return
        self.back.setEnabled(view.history().canGoBack())
        if not ok:
            self.notice("Page unavailable or navigation blocked. Reload the selected start page.", "error")
        elif not self.busy:
            if view.findings.errors:
                self.notice(view.findings.errors[0] + "  ·  Verify all sizes for details.", "error")
            else:
                scope = "Local server" if self.site.server else "Local files only"
                skipped = "  ·  Some requests skipped" if view.findings.warnings else ""
                self.notice(
                    f"{scope}  ·  Verify checks the start page  ·  {len(saved_steps(self.store))} saved steps"
                    + skipped
                )

    def refresh(self):
        if not self.view or self.busy or self.closing:
            return
        if self.auto.isEnabled() and self.auto.isChecked() and self.site.changed():
            self.load()

    def fit(self, *_):
        if not self.view:
            return
        _, w, h = SIZES[self.sizes.currentIndex()]
        scale = max(0.25, min(1, (self.canvas.width() - 4) / w, (self.canvas.height() - 4) / h))
        self.view.setFixedSize(round(w * scale), round(h * scale))
        self.view.setZoomFactor(scale)
        self.scale.setText(f"{round(scale * 100)}%")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QTimer.singleShot(0, self, self.fit)

    def save_view(self):
        dest, _ = QFileDialog.getSaveFileName(self, "Save current view", "preview.png", "PNG image (*.png)")
        if dest and not self.view.grab().save(dest, "PNG"):
            self.notice("Could not save the preview picture.", "error")

    def edit(self):
        try:
            if Interactions(self, self.store).exec():
                self.notice("Saved test updated. Choose Verify all sizes to run it.", "positive")
        except (ValueError, OSError) as exc:
            self.notice(str(exc), "error")

    def compare(self):
        ReportHistory(self, self.store).exec()

    def toggle_report(self):
        self.result.setVisible(not self.result.isVisible())
        self.notes.setText("Hide results" if self.result.isVisible() else "Results")
        QTimer.singleShot(0, self, self.fit)

    def verify_all(self):
        if self.busy:
            return
        self.busy = True
        for w in (self.verify, self.tests, self.pick, self.reload):
            w.setEnabled(False)
        self.verify.setText("Checking…")
        self.notice("Rendering desktop, tablet and phone in separate private sessions…")
        self.notes.setEnabled(False)
        self.result.hide()
        QTimer.singleShot(0, self, self.fit)
        entry = self.site.entry

        def work():
            try:
                data = verify_page(self.store, self.folder, entry, owner=self)
            except (OSError, ValueError) as exc:
                data = str(exc)
            except Exception:
                data = "The browser could not finish these checks."
            if not self.cancelled:
                self.checked.emit(data)

        threading.Thread(target=work, daemon=True).start()

    def finish(self, result):
        if self.closing:
            return
        self.busy = False
        for w in (self.verify, self.tests, self.pick, self.reload):
            w.setEnabled(True)
        self.verify.setText("Verify all sizes")
        if isinstance(result, str):
            self.notice(result, "error")
            return
        ok = passed(result)
        count = len({w for s in result["sizes"] for w in s["warnings"]})
        tag = ("Passed local checks" if ok else "Needs review") + "  ·  3 screen sizes"
        if count:
            tag += f"  ·  {count} " + ("note" if count == 1 else "notes")
        self.notice(tag, "positive" if ok else "error")
        self.notes.setEnabled(True)
        self.result.setPlainText(report_text(result))
        self.toggle_report()

    def closeEvent(self, event):
        self.closing = True
        with self.lock:
            self.cancelled = True
            if self.web_process:
                self.web_process.kill()
        if self.view:
            self.view.dispose()
            self.view = None
        self.bound.stop()
        super().closeEvent(event)
        QTimer.singleShot(80, QApplication.instance().quit)
