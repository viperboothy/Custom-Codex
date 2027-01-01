"""Local support tools. Reports are always previewed and saved by the user."""
from io import BytesIO
import json
import re
import zipfile

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QCheckBox, QFileDialog, QListWidget, QScrollArea, QWidget

from attachments import bounded_file, image_bytes
from chat_tools_ui import TaskDialog, save_bytes
from local_health import application_details, diagnose, local_inputs, local_path
from locations import ROOT, VERSION
from ui_parts import (Combo, Dialog, ReadDialog, button, col, label, line, message,
                      row, scroller, text_area)


def notes():
    try:
        data = json.loads((ROOT / "release_notes.json").read_text(encoding="utf8"))
        if (data["version"] == VERSION and isinstance(data["highlights"], list)
                and isinstance(data["details"], list)):
            return "\n\n".join(data["highlights"]), "\n\n".join(data["details"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return "The local release notes are unavailable for this version.", ""


class WhatsNew(Dialog):
    def __init__(self, home):
        super().__init__(home, "What’s new in " + VERSION, 555, action=None)
        highlight, details = notes()
        self.overview = text_area("Highlights", read=True)
        self.overview.setPlainText(highlight)
        self.body.addWidget(self.overview)
        if details:
            self.actions.insertWidget(0, button("Full release notes", lambda: ReadDialog(
                self, "Release notes · " + VERSION, details).exec(), "link"))
        self.resize(580, min(420, self.screen().availableGeometry().height() - 60))


class Diagnostics(TaskDialog):
    def __init__(self, home, select=False):
        # The read-only dialog's Close button accepts the window. Selection
        # needs a distinct Cancel action so only Include checks grants consent.
        super().__init__(home, "Application health", 590, "Include checks" if select else None)
        self.resize(655, min(604, self.screen().availableGeometry().height() - 58))
        self.result = None
        self.hint("Checks this computer and existing status readings. No sign-in, model or network requests are made.")
        self.summary = label("Reading local status…", "positive", wrap=True)
        self.body.addWidget(self.summary)
        self.checks = QListWidget()
        self.checks.setAccessibleName("Application checks and next steps")
        self.checks.setWordWrap(True)
        self.checks.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body.addWidget(self.checks, 1)
        self.hint("The JSON export contains the results above and version information. "
                  "No usernames, paths, chat content, project names or credentials are included.")
        self.again = button("Run again", self.run, "compact")
        self.export = button("Export JSON…", self.export_report, "compact")
        self.item_menu(self.checks, self.again, self.export)
        for index, widget in enumerate((self.again, self.export)):
            self.actions.insertWidget(index, widget)
        if select:
            self.report = self.save_btn
        else:
            self.report = button("Report a bug…", self.new_report, "primary")
            self.actions.insertWidget(2, self.report)
        self.run()

    def apply(self):
        return bool(self.result and not self.working)

    def run(self):
        inputs = local_inputs(self.home)
        self.result = None
        self.summary.setText("Reading local status…")
        self.checks.clear()
        self.work(lambda: diagnose(**inputs), self.show_results)

    def set_busy(self, busy):
        self.again.setEnabled(not busy)
        self.export.setEnabled(bool(self.result))
        self.report.setEnabled(bool(self.result))
        if not busy and not self.result:
            self.summary.setText("No results yet. Run again to retry.")

    def show_results(self, result):
        self.result = result
        rows = result["checks"]
        count = sum(r["status"] == "Review" for r in rows)
        self.summary.setText(f"{len(rows)} checks   ·   {count} to review" +
                             ("   ·   Codex CLI " + result["cli"] if result["cli"] else ""))
        for item in rows:
            self.checks.addItem(f"{item['name']}   ·   {item['status']}\n{item['detail']}")
        self.set_busy(False)

    def export_report(self):
        if self.result:
            data = json.dumps(dict(**application_details(), **self.result), indent=2)
            path, _ = QFileDialog.getSaveFileName(self, "Save local diagnostics",
                                                  "Custom Codex health.json", "JSON (*.json)")
            if path:
                try:
                    save_bytes(local_path(path), (data + "\n").encode())
                except (ValueError, OSError) as exc:
                    self.fail(exc)

    def new_report(self):
        if self.result:
            self.home.dialog(Report, False, self.result)


def image_preview(parent, data):
    box = Dialog(parent, "Review screenshot", 545, action=None)
    view = QScrollArea()
    widget = label()
    image = QPixmap()
    image.loadFromData(data, "PNG")
    widget.setPixmap(image)
    view.setWidget(widget)
    box.body.addWidget(view)
    geometry = box.screen().availableGeometry()
    box.resize(min(955, geometry.width() - 70), min(675, geometry.height() - 80))
    box.exec()
    box.deleteLater()


def public_text(text):
    """Catch common accidental pastes. Users always review the final text and image."""
    text = re.sub(r"(?i)\bsk-[a-z0-9_-]{6,}", "[key removed]", text)
    text = re.sub(r"(?i)\bBearer\s+\S+", "[token removed]", text)
    return text


class ReviewReport(Dialog):
    def __init__(self, parent, text, screenshot):
        super().__init__(parent, "Review report", 580, action="Save locally…")
        self.resize(645, min(565, self.screen().availableGeometry().height() - 60))
        self.screenshot = screenshot
        self.hint("Edit the report before saving. Check for private content in text and images. "
                  "This app never uploads or submits the report.")
        self.editor = text_area("Editable Markdown")
        self.editor.setPlainText(text)
        self.body.addWidget(self.editor, 1)
        if screenshot:
            self.include_image = QCheckBox("Include screenshot.png in ZIP")
            self.include_image.setChecked(True)
            self.body.addLayout(row(self.include_image, 1, button("View screenshot…", lambda:
                                    image_preview(self, self.screenshot), "compact")))
        self.hint("For a private report, keep the saved file on this device. If you choose to paste "
                  "this Markdown into a GitHub issue, the report may be public. Never post secrets.")

    def apply(self):
        text = self.editor.toPlainText().strip()
        if not text or len(text) > 100_000:
            raise ValueError("Use between 1 and 100,000 characters.")
        if public_text(text) != text:
            raise ValueError("Remove possible keys or bearer tokens before exporting.")
        raw = (text + "\n").encode("utf8")
        image = self.screenshot and self.include_image.isChecked()
        ext, types = (".zip", "Report and screenshot (*.zip)") if image else (".md", "Markdown (*.md)")
        dest, _ = QFileDialog.getSaveFileName(self, "Save report", "Custom Codex report" + ext, types)
        if not dest:
            return False
        if image:
            out = BytesIO()
            with zipfile.ZipFile(out, "w") as z:
                z.writestr("report.md", raw)
                z.writestr("screenshot.png", self.screenshot)
            raw = out.getvalue()
        save_bytes(local_path(dest), raw)


class Report(Dialog):
    def __init__(self, home, feature=False, diagnostics=None):
        super().__init__(home, "Suggest a feature" if feature else "Report a bug", 590, action="Preview report…")
        self.home, self.feature, self.diagnostics = home, feature, diagnostics
        self.screenshot = None
        self.resize(655, min(690, self.screen().availableGeometry().height() - 60))
        self.hint("Create a local, editable Markdown report. No data is shared. Leave out names, paths, keys and code.")
        page = QWidget()
        body = col(page, gap=9, pad=(0, 0, 10, 0))
        self.body.addWidget(scroller(page), 1)
        self.title = line("Short title")
        self.title.setMaxLength(160)
        self.category = Combo("Category", ["General", "Chat", "Projects", "Queue", "Activity",
                                          "Usage and billing", "Desktop tools", "Sync", "Updates", "Settings"])
        body.addLayout(row((self.title, 2), (self.category, 1)))
        self.description = text_area("What would this help you do?" if feature else "What went wrong?")
        self.description.setMaximumHeight(180 if feature else 90)
        body.addWidget(self.description)
        if not feature:
            self.frequency = Combo("Frequency", ["Unknown", "Once", "Occasionally", "Often", "Every time"])
            body.addLayout(row(label("How often does it happen?", "subhead"), 1, (self.frequency, 1)))
            self.steps = text_area("Steps to reproduce")
            self.steps.setMaximumHeight(90)
            body.addWidget(self.steps)
            self.expected = text_area("Expected result")
            self.actual = text_area("Actual result")
            for editor in self.expected, self.actual:
                editor.setMaximumHeight(80)
            body.addLayout(row((self.expected, 1), (self.actual, 1)))
        body.addWidget(label("Optional information", "subhead"))
        self.system = QCheckBox("Include application, system, display and version details")
        body.addWidget(self.system)
        self.checks = QCheckBox("Include sanitised health checks")
        self.checks.setChecked(bool(diagnostics))
        self.checks.clicked.connect(self.toggle_checks)
        body.addWidget(self.checks)
        self.photo = label("No screenshot selected", "muted")
        self.view_image = button("Review", lambda: image_preview(self, self.screenshot), "link")
        self.remove_image = button("Remove", lambda: self.update_image(None), "remove")
        body.addLayout(row(button("Attach screenshot…", self.choose, "compact"), (self.photo, 1),
                           self.view_image, self.remove_image))
        self.update_image(None)
        body.addWidget(label("Choose a screenshot yourself. The preview strips file metadata. "
                             "Anything visible in the image stays visible.", "muted", wrap=True))
        body.addStretch(1)

    def toggle_checks(self, enabled):
        if enabled and self.diagnostics is None:
            chooser = Diagnostics(self.home, True)
            if chooser.exec() and chooser.result:
                self.diagnostics = chooser.result
            chooser.deleteLater()
            self.checks.setChecked(bool(self.diagnostics))

    def choose(self):
        dest, _ = QFileDialog.getOpenFileName(self, "Select screenshot", "",
                                               "Image (*.png *.jpg *.jpeg *.webp *.bmp)")
        if dest:
            try:
                self.update_image(image_bytes(bounded_file(local_path(dest))))
            except (OSError, ValueError):
                message(self, "Cannot attach screenshot", "Use a still image up to 12 MB and 36 megapixels.")

    def update_image(self, data):
        self.screenshot = data
        self.view_image.setVisible(bool(data))
        self.remove_image.setVisible(bool(data))
        self.photo.setText(f"PNG   ·   {len(data) / 1024:,.0f} KB" if data else "No screenshot selected")

    def markdown(self):
        title = self.title.text().strip()
        desc = self.description.toPlainText().strip()
        if not title or not desc:
            raise ValueError("Add a title and a description to preview the report.")
        sections = ["# " + ("Feature request" if self.feature else "Bug") + " — " + title,
                    "Category — " + self.category.currentText(), desc]
        if not self.feature:
            sections.append("Frequency — " + self.frequency.currentText())
            for heading, editor in (("Steps to reproduce", self.steps), ("Expected", self.expected),
                                    ("Actual", self.actual)):
                value = editor.toPlainText().strip()
                if value:
                    sections.append("## " + heading + "\n\n" + value)
        if self.system.isChecked():
            screen = self.screen()
            dims = screen.size()
            details = application_details()
            details["display"] = f"{dims.width()} × {dims.height()} logical pixels, scale {screen.devicePixelRatio():g}"
            if self.diagnostics and self.diagnostics.get("cli"):
                details["Codex CLI"] = self.diagnostics["cli"]
            sections.append("## Environment\n\n" + "\n".join(f"- {k} — {v}" for k, v in details.items()))
        if self.checks.isChecked() and self.diagnostics:
            sections.append("## Local checks\n\n" + "\n".join(
                f"- {c['name']} — {c['status']} · {c['detail']}" for c in self.diagnostics["checks"]))
        content = "\n\n".join(sections)
        if len(content) > 100_000:
            raise ValueError("Shorten the report to 100,000 characters or less.")
        return public_text(content)

    def apply(self):
        preview = ReviewReport(self, self.markdown(), self.screenshot)
        saved = preview.exec()
        preview.deleteLater()
        if not saved:
            return False
        self.home.note("Report saved locally.")
