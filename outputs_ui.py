"""Reviewed previews, entirely local exports, and HTML interaction beside Chat."""
from pathlib import Path
from html import escape

from PySide6.QtCore import (QAbstractTableModel, QByteArray, QBuffer, QIODevice, QModelIndex,
                            QRectF, QSize, Qt, Signal)
from PySide6.QtGui import (QColor, QFont, QImage, QPainter, QPdfWriter, QPen, QPixmap, QTextDocument)
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QLabel, QMenu, QScrollArea, QSizePolicy,
                               QStackedWidget, QTableView, QTextBrowser, QWidget)

from attachments import encode_image
from chat_tools_ui import save_bytes
from codex_bridge import daemon
from local_health import local_path
from locations import HOME
from output_data import SUPPORTED, csv_export, read_output, message_output, series
from prototype_ui import Prototype, asset_directory
from ui_parts import Combo, button, clipped, col, label, layout, message, row


class LocalDocument(QTextDocument):
    """Prevent Markdown from requesting external or local images and stylesheets."""
    def loadResource(self, kind, url):
        return QByteArray()


def pdf_text(text):
    target = QBuffer()
    target.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QPdfWriter(target)
    writer.setCreator("Custom Codex")
    document = LocalDocument()
    font = QFont("sans-serif")
    font.setPointSize(11)
    document.setDefaultFont(font)
    document.setPlainText(text)
    document.print_(writer)
    del writer
    target.close()
    data = bytes(target.data())
    if not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
        raise ValueError("Could not finish the PDF.")
    return data


class SheetModel(QAbstractTableModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.reset([])

    def reset(self, values):
        self.beginResetModel()
        self.rows = values
        self.columns = max(map(len, values), default=0)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return len(self.rows) if not parent.isValid() else 0

    def columnCount(self, parent=QModelIndex()):
        return self.columns if not parent.isValid() else 0

    def data(self, index, role):
        if index.isValid() and role == Qt.ItemDataRole.DisplayRole:
            cells = self.rows[index.row()]
            if index.column() < len(cells):
                return cells[index.column()]

    def headerData(self, section, orientation, role):
        if role == Qt.ItemDataRole.DisplayRole:
            if orientation == Qt.Orientation.Vertical:
                return str(section+1)
            title, i = "", section+1
            while i:
                i, r = divmod(i-1, 26)
                title = chr(65+r) + title
            return title


def chart_image(title, pairs):
    """Signed values with a visible zero line. Missing values are omitted."""
    image = QImage(1040, 630, QImage.Format.Format_RGB32)
    image.fill(QColor("#f7fbff"))
    pen = QPainter(image)
    try:
        pen.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont("sans-serif")
        font.setPixelSize(30)
        font.setBold(True)
        pen.setFont(font)
        pen.setPen(QColor("#102c44"))
        pen.drawText(48, 54, pen.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, 950))
        font.setBold(False)
        font.setPixelSize(18)
        pen.setFont(font)
        start, top, height = 127, 105, 396
        width = 866
        lo = min(0.0, min(y for _,y in pairs))
        hi = max(0.0, max(y for _,y in pairs))
        span = hi-lo or 1
        def vertical(y):
            return round(top + (1-(y-lo)/span)*height)
        for i in range(5):
            value = lo + span * (i/4)
            y = vertical(value)
            pen.setPen(QPen(QColor("#ccdce9"), 1))
            pen.drawLine(start, y, start+width, y)
            pen.setPen(QColor("#31546d"))
            pen.drawText(QRectF(5, y-13, start-18, 26), Qt.AlignmentFlag.AlignRight |
                         Qt.AlignmentFlag.AlignVCenter, f"{value:.4g}")
        baseline = vertical(0)
        pen.setPen(QPen(QColor("#7493ab"), 2))
        pen.drawLine(start, baseline, start+width, baseline)
        dx = width / len(pairs)
        marks = max(1, (len(pairs) + 6) // 7)
        for i,(name, value) in enumerate(pairs):
            x = start + (i+.5)*dx
            y = vertical(value)
            color = QColor("#097d74" if value >= 0 else "#b0444d")
            if value:
                pen.fillRect(QRectF(x - min(41, dx*.38), min(y, baseline), max(1,min(82, dx*.76)),
                                    max(1,abs(baseline-y))), color)
            if i % marks == 0:
                pen.setPen(QColor("#243e51"))
                x = min(start + width-50, max(start+44, x))
                text = pen.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, 111)
                pen.drawText(QRectF(x-56, 514, 112, 36), Qt.AlignmentFlag.AlignCenter, text)
                if len(pairs) <= 7:
                    pen.setPen(color)
                    pen.drawText(QRectF(x-56, 552, 112, 26), Qt.AlignmentFlag.AlignCenter, f"{value:.4g}")
        pen.setPen(QColor("#516d86"))
        pen.drawText(48, 608, f"{len(pairs):,} numeric values  ·  Empty and nonnumeric cells omitted")
    finally:
        pen.end()
    return image


class ImageView(QScrollArea):
    def __init__(self):
        super().__init__()
        self.canvas = QLabel()
        self.canvas.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWidget(self.canvas)
        self.image = QImage()
        self.factor = 1

    def present(self, image):
        self.image = image
        self.factor = 1
        self.fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def fit(self):
        if self.image.isNull():
            self.canvas.clear()
            return
        size = self.image.size().scaled(self.viewport().size(), Qt.AspectRatioMode.KeepAspectRatio)
        size = (size * self.factor).boundedTo(QSize(4400,4400))
        pix = QPixmap.fromImage(self.image).scaled(size, Qt.AspectRatioMode.KeepAspectRatio,
                                                    Qt.TransformationMode.SmoothTransformation)
        self.canvas.setPixmap(pix)
        self.canvas.resize(pix.size())


def choose_output(page):
    file, _ = QFileDialog.getOpenFileName(page, "Preview an output beside Chat",
                                           page.ws.chat.folder or str(HOME), SUPPORTED)
    if file:
        pane(page).open_file(file)


def pane(page):
    if not hasattr(page, "output_pane"):
        page.output_pane = OutputPane(page)
        page.panes.addWidget(page.output_pane)
    return page.output_pane


def preview_text(page, text):
    pane(page).prepare(lambda: message_output(text))


class OutputPane(QWidget):
    received = Signal(int, object)

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.output = None
        self.pending = 0
        self.choices = []
        self.received.connect(self.ready)
        self.setObjectName("inset")
        self.setMinimumSize(270, 110)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        box = col(self, gap=3, pad=3)
        self.title = label("", "subhead")
        self.open = button("Open…", lambda: choose_output(page), "compact", "Open a different output")
        self.export = button("Save ▾", self.save_menu, "compact", "Save a copy or export the preview")
        self.dismiss = button("×", self.close_pane, "compact", "Close preview")
        box.addLayout(row((self.title, 1), self.open, self.export, self.dismiss, gap=4))
        self.options = QWidget()
        controls = layout(self.options, gap=4)
        self.section = Combo("Page, slide or sheet", [])
        self.section.currentIndexChanged.connect(self.show_section)
        self.chart = Combo("Table or numeric chart", [])
        self.chart.currentIndexChanged.connect(self.show_series)
        self.interactive = button("Start preview", self.toggle_live, "compact")
        self.source = button("Source", self.switch_markdown, "compact")
        self.plus = button("+", lambda: self.zoom(1), "compact", "Zoom in")
        self.minus = button("−", lambda: self.zoom(-1), "compact", "Zoom out")
        for control in self.section, self.chart, self.interactive, self.source:
            controls.addWidget(control, 1)
        controls.addStretch(1)
        controls.addWidget(self.minus)
        controls.addWidget(self.plus)
        box.addWidget(self.options)
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.text = QTextBrowser()
        self.document = LocalDocument(self.text)
        self.text.setDocument(self.document)
        self.text.setOpenExternalLinks(False)
        self.text.setOpenLinks(False)
        self.text.setAcceptDrops(False)
        self.text.setAccessibleName("Reviewed output")
        self.grid = QTableView()
        self.model = SheetModel(self.grid)
        self.grid.setModel(self.model)
        self.grid.setAccessibleName("Spreadsheet values")
        self.grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.grid.setWordWrap(False)
        self.grid.horizontalHeader().setDefaultSectionSize(125)
        self.image = ImageView()
        self.live = Prototype(page)
        self.live.status.connect(self.note)
        self.live.closed.connect(self.source_only)
        for widget in self.text, self.grid, self.image, self.live:
            widget.setMinimumSize(1,1)
            self.stack.addWidget(widget)
        box.addWidget(self.stack, 1)
        self.info = label("", "small")
        box.addWidget(self.info)
        self.hide()

    def note(self, text):
        clipped(self.info, text)
        self.info.setVisible(bool(text))

    def clear_output(self):
        self.output = None
        self.choices = []
        self.live.stop()
        self.model.reset([])
        self.text.clear()
        self.image.present(QImage())
        self.options.hide()
        self.export.setEnabled(False)
        self.stack.setCurrentWidget(self.text)
        self.note("")

    def close_pane(self):
        self.pending += 1
        self.clear_output()
        self.hide()
        self.page.sidebar()

    def open_file(self, filename):
        self.prepare(lambda: read_output(filename))

    def prepare(self, fn):
        self.pending += 1
        ticket = self.pending
        self.scope = self.page.ident, self.page.profile
        self.clear_output()
        clipped(self.title, "Reading…")
        show = self.isHidden()
        self.show()
        if show:
            self.page.sidebar()
            width = self.page.panes.width()
            chat = max(min(628, width-305), int(width*.53))
            self.page.panes.setSizes([chat, width-chat-9])
        def run():
            try:
                result = fn()
            except (ValueError, OSError) as exc:
                result = str(exc)
            except Exception:
                result = "Could not display this file. Try a smaller plain-text export."
            try:
                self.received.emit(ticket, result)
            except RuntimeError:
                pass
        daemon(run)

    def ready(self, ticket, result):
        if ticket != self.pending:
            return
        ws = self.page.ws
        if self.scope != (ws.chat.ident, ws.chat.profile) or ws.closing or ws.account_changed:
            self.close_pane()
            return
        if isinstance(result, str):
            clipped(self.title, "Unavailable")
            self.text.setPlainText(result)
            return
        self.output = result
        self.export.setEnabled(True)
        clipped(self.title, result.name)
        self.options.show()
        self.interactive.setVisible(result.kind == "prototype")
        self.interactive.setText("Start preview")
        self.chart.setVisible(result.kind == "sheet")
        self.source.setVisible(result.kind == "markdown")
        self.source.setText("Source")
        self.section.setVisible(len(result.pages) > 1)
        self.section.fill([(i, title) for i, (title, _) in enumerate(result.pages)], 0)
        self.show_section()

    def show_section(self, *_):
        if not self.output:
            return
        title, value = self.output.pages[self.section.currentData()]
        self.note(self.output.note)
        self.text.setFont(self.font())
        kind = self.output.kind
        if kind == "image":
            self.show_image(QImage.fromData(value, "PNG"))
        elif kind == "sheet":
            self.model.reset(value)
            self.choices = series(value)
            self.chart.fill([(-1, "Table")] + [(n, "Chart · " + title)
                            for n,(title, _) in enumerate(self.choices)], -1)
            self.chart.setVisible(bool(self.choices))
            self.show_series()
        else:
            self.display(self.text)
            if kind == "markdown" and self.source.text() == "Source":
                mode = QTextDocument.MarkdownFeature
                self.document.setMarkdown(value, mode.MarkdownDialectGitHub | mode.MarkdownNoHTML)
            elif kind == "slides":
                heading, _, body = value.partition("\n")
                self.document.setHtml("<h2>" + escape(heading or title) + "</h2><p>" +
                                      escape(body).replace("\n","<br>") + "</p>")
            else:
                self.text.setPlainText(value or "No extractable text on this page.")

    def switch_markdown(self):
        self.source.setText("Rendered" if self.source.text() == "Source" else "Source")
        self.show_section()

    def display(self, widget):
        self.stack.setCurrentWidget(widget)
        for control in self.plus, self.minus:
            control.setVisible(widget in (self.image, self.text))

    def show_series(self, *_):
        i = self.chart.currentData()
        if i is not None and 0 <= i < len(self.choices):
            self.show_image(chart_image(*self.choices[i]))
            self.note("Chart · first column supplies labels where available")
        else:
            self.display(self.grid)
            if self.output:
                self.note(self.output.note or ("Values only · choose a numeric column for a chart"
                                               if self.choices else "Values only · no numeric data to chart"))

    def show_image(self, image):
        self.display(self.image)
        self.image.present(image)

    def zoom(self, delta):
        if self.stack.currentWidget() == self.image:
            self.image.factor = max(.3, min(5, self.image.factor * 1.35**delta))
            self.image.fit()
        elif delta > 0:
            self.text.zoomIn(2)
        else:
            self.text.zoomOut(2)

    def source_only(self, note=""):
        if self.output:
            self.live.stop()
            self.interactive.setText("Start preview")
            self.display(self.text)
            self.note(note or self.output.note)

    def toggle_live(self):
        if self.live.renderer:
            self.source_only()
            return
        output = self.output
        if not output:
            return
        assets = asset_directory(self.page, output)
        detail = ("The page can read permitted web assets inside " + str(assets) + "." if assets else
                  "Only this HTML snapshot is available. Other files are excluded.")
        if (not message(self, "Run this local HTML and JavaScript in an isolated preview?",
                        detail + "\nExternal requests and downloads are blocked. Use sample data only.",
                        "Start preview") or self.output is not output):
            return
        self.display(self.live)
        self.interactive.setText("Stop preview")
        self.note("Starting isolated browser…")
        try:
            self.live.start(output, assets)
        except (OSError, ValueError) as exc:
            self.source_only(str(exc))

    def save_menu(self):
        if not self.output:
            return
        menu = QMenu(self)
        menu.addAction("Save original copy…", lambda: self.export_as("copy"))
        view = self.stack.currentWidget()
        if view == self.image or view == self.live and not self.live.image.isNull():
            menu.addAction("Export current view as PNG…", lambda: self.export_as("png"))
        if self.output.kind == "sheet":
            menu.addAction("Export sheet values as CSV…", lambda: self.export_as("csv"))
        if view == self.text:
            menu.addAction("Export text…", lambda: self.export_as("txt"))
            menu.addAction("Export text as PDF…", lambda: self.export_as("pdf"))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.export.mapToGlobal(self.export.rect().bottomLeft()))

    def export_data(self, kind):
        if kind == "copy":
            return self.output.raw
        if kind == "png":
            if self.stack.currentWidget() not in (self.image, self.live):
                raise ValueError("Select an image or chart first.")
            return encode_image(self.stack.currentWidget().image)
        if kind == "csv":
            return csv_export(self.model.rows)
        if self.output.kind in ("document", "slides"):
            text = "\n\n".join(title + "\n" + value for title, value in self.output.pages)
        else:
            text = self.text.toPlainText()
        if kind == "pdf":
            return pdf_text(text)
        return text.encode("utf8")

    def export_as(self, kind):
        if not self.output:
            return
        name = Path(self.output.name)
        ext = name.suffix.lower() if kind == "copy" else "." + kind
        if ext in (".bat", ".cmd", ".exe", ".com", ".app", ".lnk", ".desktop", ".url",
                   ".ps1", ".vbs", ".reg", ".msi", ".pif", ".scr", ".command") or not ext:
            ext = ".txt"
        try:
            data = self.export_data(kind)
            target, _ = QFileDialog.getSaveFileName(self, "Save locally", str(HOME / (name.stem + "-copy" + ext)),
                                                     "Output (*" + ext + ")")
            if target:
                path = local_path(target)
                if not path.suffix:
                    path = path.with_suffix(ext)
                    if path.exists() or path.is_symlink():
                        raise ValueError("That output already exists. Choose another name.")
                if path.suffix.lower() != ext:
                    raise ValueError("Choose a destination ending in " + ext + ".")
                save_bytes(path, data)
                self.note("Saved locally · " + path.name)
        except (OSError, ValueError) as exc:
            message(self, "Could not save the output", exc)
