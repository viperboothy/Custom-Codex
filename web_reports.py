"""Local interaction editor and side-by-side browser check history."""

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QListWidget,
    QSizePolicy,
    QWidget,
)

from project_history import put_steps, reports, saved_steps
from ui_parts import (
    Combo,
    Dialog,
    button,
    col,
    label,
    line,
    message,
    now_text,
    row,
    text_area,
)
from web_preview import SIZES, STEPS, passed, report_text, test_steps


class Interactions(Dialog):
    def __init__(self, parent, store):
        super().__init__(parent, "Saved interaction test", 620, "Save test")
        self.store = store
        self.steps = saved_steps(store)
        self.hint(
            "These actions run in order at each size when you verify this folder. Use CSS selectors that "
            "match one element. Use fictional text only. Never enter a key, password or private information."
        )
        self.items = QListWidget()
        self.items.setAccessibleName("Interaction test steps")
        self.items.setMinimumHeight(110)
        self.body.addWidget(self.items, 1)
        self.action = Combo("Test action", list(STEPS.items()))
        self.selector = line("CSS selector, e.g. #menu")
        self.text = line("Expected text or sample input")
        self.body.addLayout(row((self.action, 2), (self.selector, 3)))
        self.body.addWidget(self.text)
        self.action.currentIndexChanged.connect(self.fields)
        self.items.currentRowChanged.connect(self.edit)
        self.update = button("Update", lambda: self.add(True))
        self.up = button("Up", lambda: self.move(-1), "compact")
        self.down = button("Down", lambda: self.move(1), "compact")
        self.remove = button("Remove", self.delete, "remove")
        self.item_menu(self.items, self.update, self.up, self.down, self.remove)
        self.body.addLayout(
            row(button("Add step", lambda: self.add(False)), self.update, 1, self.up, self.down, self.remove)
        )
        self.hint(
            "Example  ·  Click #menu-toggle, then check that #menu is visible. Use Update after editing a step. "
            "Test data stays in the local account. Saving an empty list removes the test."
        )
        self.draw(-1)
        self.resize(650, min(550, self.screen().availableGeometry().height() - 55))

    def fields(self, *_):
        action = self.action.currentData()
        self.selector.setEnabled(action not in ("tab", "enter"))
        self.text.setVisible(action in ("fill", "contains"))

    def draw(self, index):
        self.items.blockSignals(True)
        self.items.clear()
        for i, step in enumerate(self.steps):
            suffix = ("  ·  " + step["value"]) if step["value"] else ""
            self.items.addItem(f"{i + 1}.   {STEPS[step['action']]}   {step['selector']}" + suffix)
        self.items.setCurrentRow(index)
        self.items.blockSignals(False)
        self.edit(index)

    def edit(self, index):
        selected = 0 <= index < len(self.steps)
        if selected:
            step = self.steps[index]
            self.action.select(step["action"])
            self.selector.setText(step["selector"])
            self.text.setText(step["value"])
        self.fields()
        self.update.setEnabled(selected)
        self.remove.setEnabled(selected)
        self.up.setEnabled(index > 0)
        self.down.setEnabled(selected and index < len(self.steps) - 1)

    def move(self, direction):
        i = self.items.currentRow()
        j = i + direction
        if 0 <= i < len(self.steps) and 0 <= j < len(self.steps):
            self.steps[i], self.steps[j] = self.steps[j], self.steps[i]
            self.draw(j)

    def delete(self):
        index = self.items.currentRow()
        if index >= 0:
            del self.steps[index]
            self.draw(min(index, len(self.steps) - 1))

    def add(self, replace):
        steps = list(self.steps)
        item = dict(action=self.action.currentData(), selector=self.selector.text(), value=self.text.text())
        index = self.items.currentRow() if replace else len(steps)
        steps[index : index + 1] = [item]
        try:
            self.steps = test_steps(steps)
        except ValueError as exc:
            self.error.setText(str(exc))
            self.error.show()
            return
        self.error.hide()
        self.draw(index)

    def apply(self):
        if (
            not self.steps
            and (self.selector.text().strip() or self.text.text().strip())
            and self.items.count() == 0
        ):
            if not message(
                self,
                "Save without any test steps?",
                "Select Add step before saving to include this input.",
                "Save empty test",
            ):
                return False
        put_steps(self.store, self.steps)


class ReportHistory(Dialog):
    def __init__(self, parent, store):
        super().__init__(parent, "Browser history", 700, action=None)
        self.store = store
        self.entries = {str(p): data for p, data in reports(store) if data.get("sizes")}
        self.size_box = Combo("Compare screen size", [(n.lower(), f"{n}   {w} × {h}") for n, w, h in SIZES])
        self.size_box.setMinimumWidth(207)
        self.body.addLayout(row(label("Compare two checks", "subhead"), 1, self.size_box))
        choices = [
            (
                path,
                now_text(report["time"]) + "  ·  " + report["label"],
                report["entry"] + "  ·  " + ("Passed" if passed(report) else "Needs review"),
            )
            for path, report in self.entries.items()
        ]
        self.sides = []
        columns = row(gap=14)
        for i in (0, 1):
            pane = QWidget()
            layout = col(pane)
            select = Combo("Earlier check" if i == 0 else "Latest check", choices or [("", "No checks yet")])
            if not i and len(choices) > 1:
                select.setCurrentIndex(1)
            layout.addWidget(select)
            image = label("Run a browser check to save a view.", "muted", wrap=True)
            image.setMinimumSize(100, 105)
            image.setAlignment(Qt.AlignmentFlag.AlignCenter)
            image.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
            layout.addWidget(image, 3)
            output = text_area("Browser check results", read=True)
            layout.addWidget(output, 2)
            layout.addLayout(
                row(
                    button(
                        "Copy report",
                        lambda w=output: QApplication.clipboard().setText(w.toPlainText()),
                        "link",
                    ),
                    1,
                    button("Save PNG…", lambda box=select: self.save_picture(box), "link"),
                )
            )
            columns.addWidget(pane, 1)
            select.currentIndexChanged.connect(self.show_reports)
            self.sides.append((select, image, output))
        self.body.addLayout(columns, 1)
        self.hint(
            "The latest 12 checks in this folder are kept locally. Pictures show the initial view before interactions."
        )
        self.size_box.currentIndexChanged.connect(self.show_reports)
        area = self.screen().availableGeometry()
        self.resize(min(1100, area.width() - 60), min(750, area.height() - 65))
        self.show_reports()

    def picture(self, combo):
        path = combo.currentData()
        if path in self.entries:
            return Path(path) / (self.size_box.currentData() + ".png")
        return None

    def show_reports(self, *_):
        for combo, image, out in self.sides:
            file = self.picture(combo)
            if file:
                out.setPlainText(report_text(self.entries[combo.currentData()]))
                pix = QPixmap(str(file))
                if not pix.isNull():
                    image.setPixmap(
                        pix.scaled(
                            image.size(),
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                    )
                else:
                    image.setText("Picture no longer available.")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QTimer.singleShot(40, self, self.show_reports)

    def save_picture(self, combo):
        src = self.picture(combo)
        if not src:
            return
        dest, _ = QFileDialog.getSaveFileName(self, "Export screenshot", src.name, "PNG image (*.png)")
        if dest and not QPixmap(str(src)).save(dest, "PNG"):
            message(self, "Unable to save", "Choose a writable location.")
