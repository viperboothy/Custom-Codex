"""Common native desktop components for Custom Codex."""
from datetime import datetime
import time

from appearance import paint
from PySide6.QtCore import Qt, QSize, QRect, QPoint
from PySide6.QtGui import QIcon, QPen
from PySide6.QtWidgets import (QComboBox, QDialog, QFrame, QListView, QStyledItemDelegate,
    QStyle, QStyleOptionComboBox, QStylePainter,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget)

from locations import ROOT
import context_menus

MINT = "#72e4c2"
BLUE = "#9abffa"
AMBER = "#f3c789"
MUTED = "#96a8bc"
TEXT = "#edf3f8"
RED = "#ff998e"
API_LABELS = {"never": "Codex only", "empty": "At 0%", "reserve": "At reserve", "api_only": "API only",
              "mixed": "Mixed", "": "—"}


def icon():
    return QIcon(str(ROOT / "icon.svg"))


def now_text(when):
    if not when:
        return "No date"
    try:
        dt = datetime.fromtimestamp(when)
        return dt.strftime("%d %b %Y, %H:%M")
    except (ValueError, OSError, OverflowError):
        return "Unknown date"


def relative(when):
    if not when:
        return "No activity"
    seconds = max(0, time.time() - when)
    if seconds < 60:
        return "Just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} hr ago"
    if seconds < 7 * 86400:
        return f"{int(seconds // 86400)} days ago" if seconds >= 172800 else "Yesterday"
    return now_text(when).split(",")[0]


def duration(minutes):
    if not minutes:
        return "Codex"
    if minutes % 10080 == 0:
        return "Weekly" if minutes == 10080 else f"{minutes // 10080} weeks"
    if minutes % 1440 == 0:
        return "Daily" if minutes == 1440 else f"{minutes // 1440} days"
    if minutes % 60 == 0:
        return f"{minutes // 60} hr"
    return f"{minutes} min"


def view_label(profile):
    return {"Codex CLI": "Codex", "Custom profile": "Custom"}.get(profile, profile)


def layout(parent=None, *, vertical=False, gap=8, pad=0):
    result = (QVBoxLayout if vertical else QHBoxLayout)(parent)
    result.setSpacing(gap)
    result.setContentsMargins(*pad if isinstance(pad, tuple) else (pad,) * 4)
    return result


def col(parent=None, **kwargs):
    return layout(parent, vertical=True, **kwargs)


def row(*items, gap=8):
    result = layout(gap=gap)
    for item in items:
        if isinstance(item, int):
            result.addStretch(item)
        elif isinstance(item, tuple):
            result.addWidget(*item)
        elif isinstance(item, QWidget):
            result.addWidget(item)
        else:
            result.addLayout(item)
    return result


def panel(name="card", gap=8, pad=16, vertical=True):
    widget = QFrame()
    widget.setObjectName(name)
    content = layout(widget, gap=gap, pad=pad, vertical=vertical)
    return widget, content


def label(text="", kind="body", *, wrap=False, selectable=False):
    widget = QLabel()
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setText(text)
    widget.setObjectName(kind)
    widget.setWordWrap(wrap)
    if wrap:
        widget.setMinimumWidth(1)
    if selectable:
        widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return widget


class StatusLink(QLabel):
    """A wrapping plain-text status that can be opened with a click, Enter or Space."""
    def __init__(self, kind="muted", *, wrap=False):
        super().__init__()
        self.setObjectName(kind)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(wrap)
        self.setMinimumWidth(1)
        self.set_action(None)

    def set_action(self, action):
        self.action = action
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if action else Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor if action else Qt.CursorShape.ArrowCursor)
        self.setAccessibleDescription("Open status with Enter or Space" if action else "")

    def mouseReleaseEvent(self, event):
        if self.action and event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            self.action()
        else:
            super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if self.action and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            if not event.isAutoRepeat():
                self.action()
        else:
            super().keyPressEvent(event)


def clipped(widget, value, tooltip=None):
    widget.setText(value)
    widget.setToolTip(tooltip or value)
    widget.setMinimumWidth(1)
    widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)


def button(title, action, kind="button", tip=""):
    widget = QPushButton(title)
    widget.setAutoDefault(False)
    widget.setObjectName(kind)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.clicked.connect(lambda _checked=False: action())
    if tip:
        widget.setToolTip(tip)
        widget.setAccessibleName(tip)
    return widget


def line(placeholder):
    control = QLineEdit()
    control.setPlaceholderText(placeholder)
    control.setAccessibleName(placeholder)
    control.setClearButtonEnabled(True)
    return control


DETAIL = int(Qt.ItemDataRole.UserRole) + 1


class Choices(QStyledItemDelegate):
    """Keep long names and paths inside the menu, independently of the native Qt style."""
    def __init__(self, owner):
        super().__init__(owner)
        self.combo = owner

    def sizeHint(self, option, index):
        fm = option.fontMetrics
        detail = index.data(DETAIL)
        title = index.data(Qt.ItemDataRole.DisplayRole) or ""
        width = max(fm.horizontalAdvance(title), fm.horizontalAdvance(detail or ""))
        return QSize(min(self.combo.popup_limit(), width + 58), 52 if detail else 35)

    def paint(self, painter, option, index):
        painter.save()
        r = option.rect.adjusted(3, 1, -3, -1)
        painter.setClipRect(option.rect)
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        over = bool(option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver))
        checked = self.combo.currentIndex() == index.row()
        painter.setPen(Qt.PenStyle.NoPen)
        if over or checked:
            painter.setBrush(paint("#284741" if over else "#203539"))
            painter.drawRoundedRect(r, 5, 5)
        title = index.data(Qt.ItemDataRole.DisplayRole) or ""
        detail = index.data(DETAIL)
        text = r.adjusted(11, 0, -32, 0)
        alignment = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        font = option.font
        font.setPixelSize(13)
        if checked:
            font.setWeight(font.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(paint(MINT if checked else TEXT))
        area = QRect(text.left(), text.top()+5, text.width(), 20) if detail else text
        painter.drawText(area, alignment, painter.fontMetrics().elidedText(
            title, Qt.TextElideMode.ElideRight, area.width()))
        if detail:
            font.setWeight(font.Weight.Normal)
            font.setPixelSize(12)
            painter.setFont(font)
            painter.setPen(paint("#b8cbc9" if over or checked else "#a4b7cb"))
            area = QRect(text.left(), text.top()+25, text.width(), 19)
            painter.drawText(area, alignment, painter.fontMetrics().elidedText(
                detail, Qt.TextElideMode.ElideMiddle, area.width()))
        if checked:
            x, y = r.right()-17, r.center().y()
            painter.setPen(QPen(paint(MINT), 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(x-5, y, x-2, y+3)
            painter.drawLine(x-2, y+3, x+5, y-4)
        painter.restore()


class Combo(QComboBox):
    """One keyboard-accessible picker for short choices, chats and project folders."""
    def __init__(self, name, values=(), current=None):
        super().__init__()
        self.setAccessibleName(name)
        self._items = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        view = QListView(self)
        view.setObjectName("choices")
        view.setMouseTracking(True)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setVerticalScrollMode(QListView.ScrollMode.ScrollPerItem)
        view.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setView(view)
        self.setItemDelegate(Choices(self))
        view.clicked.connect(self.choose_tap)
        self.currentIndexChanged.connect(self.sync_tip)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(3)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.fill(values, current)

    def fill(self, values, current=None):
        rows = []
        for item in values:
            key, title, *extra = item if isinstance(item, tuple) else (item, item)
            rows.append((key, str(title), str(extra[0]) if extra else ""))
        blocked = self.blockSignals(True)
        if self._items != rows or self.count() != len(rows):
            if self.view().isVisible():
                self.hidePopup()
            self._items = rows
            self.clear()
            for key, title, detail in rows:
                self.addItem(title, key)
                n = self.count() - 1
                tip = title + ("\n" + detail if detail else "")
                self.setItemData(n, detail, DETAIL)
                self.setItemData(n, tip, Qt.ItemDataRole.ToolTipRole)
                self.setItemData(n, tip, Qt.ItemDataRole.AccessibleTextRole)
        self.setCurrentIndex(max(0, self.findData(current)))
        self.blockSignals(blocked)
        self.sync_tip()

    def sync_tip(self, *_):
        self.setToolTip(self.currentData(Qt.ItemDataRole.ToolTipRole) or self.currentText())

    def choose_tap(self, index):
        # A touch or direct click can arrive without a hover event. Qt then emits
        # QListView.clicked but leaves the popup open. Normal selections close it
        # before this signal and must not trigger a second change.
        if (not self.view().isVisible() or not index.isValid() or
                not (index.flags() & Qt.ItemFlag.ItemIsEnabled)):
            return
        row = index.row()
        text = self.itemText(row)
        self.hidePopup()
        self.setCurrentIndex(row)
        self.activated.emit(row)
        self.textActivated.emit(text)

    def select(self, key):
        self.setCurrentIndex(self.findData(key))

    def wheelEvent(self, event):
        event.ignore()

    def popup_limit(self):
        return min(545, self.screen().availableGeometry().width() - 28)

    def paintEvent(self, event):
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        title = opt.currentText
        opt.currentText = ""
        painter = QStylePainter(self)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, opt)
        painter.setFont(self.font())
        painter.setPen(paint(TEXT if self.isEnabled() else "#8ca0b5"))
        area = self.rect().adjusted(11, 0, -32, 0)
        text = painter.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, max(area.width(), 1))
        painter.drawText(area, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        painter.end()

    def showPopup(self):
        if not self.count():
            return
        screen = self.screen().availableGeometry().adjusted(6, 6, -6, -6)
        view = self.view()
        menu = view.window()
        # Calculate the menu size before Qt shows it. Compositors can position native
        # popups but should never need to fit the full length of a project path.
        top = self.mapToGlobal(QPoint(0, 0))
        below = screen.bottom() - top.y() - self.height()
        above = top.y() - screen.top()
        row_height = 52 if any(item[2] for item in self._items or []) else 35
        rows = max(1, min(8, (max(above, below) - 18) // row_height))
        self.setMaxVisibleItems(rows)
        content = view.sizeHintForColumn(0) + (21 if self.count() > rows else 11)
        width = min(screen.width(), max(self.width(), min(self.popup_limit(), max(166, content))))
        menu.setFixedWidth(width)
        super().showPopup()
        if menu.isVisible():
            x = top.x()
            # Wide descriptions on a right-hand control should extend inward.
            if x + menu.width() > self.window().frameGeometry().right() + 1:
                x += self.width() - menu.width()
            x = max(screen.left(), min(x, screen.right() - menu.width() + 1))
            y = top.y() + self.height() + 4
            if below < menu.height()+4 and above > below:
                y = top.y() - menu.height() - 4
            menu.move(x, max(screen.top(), min(y, screen.bottom() - menu.height() + 1)))


def text_area(placeholder="", *, read=False):
    view = QPlainTextEdit()
    view.setPlaceholderText(placeholder)
    view.setAccessibleName(placeholder or "Activity")
    view.setReadOnly(read)
    view.setTabChangesFocus(True)
    view.setMinimumHeight(60)
    if read:
        view.setObjectName("readout")
    return view


def update_output(view, text, end=False):
    if view.toPlainText() == text:
        return
    bar = view.verticalScrollBar()
    pos, follow = bar.value(), bar.maximum() <= bar.value() + 8
    view.setPlainText(text)
    bar.setValue(bar.maximum() if end and follow else pos)


def scroller(child):
    widget = QScrollArea()
    widget.setWidgetResizable(True)
    widget.setFrameShape(QFrame.Shape.NoFrame)
    widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    widget.setWidget(child)
    return widget


def separator():
    widget = QFrame()
    widget.setObjectName("separator")
    widget.setFixedHeight(1)
    return widget


def message(parent, title, text, confirm="", danger=False):
    box = QMessageBox(parent)
    box.setWindowTitle("Custom Codex")
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(title)
    box.setInformativeText(str(text))
    if confirm:
        ok = box.addButton(confirm, QMessageBox.ButtonRole.AcceptRole)
        ok.setObjectName("danger" if danger else "primary")
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() == ok
    box.setStandardButtons(QMessageBox.StandardButton.Ok)
    box.exec()
    return False


class Dialog(QDialog):
    def __init__(self, parent, title, width=490, action="Save"):
        super().__init__(parent)
        context_menus.dialog(self)
        self.setWindowTitle(title + " · Custom Codex")
        self.setWindowIcon(icon())
        self.setMinimumWidth(min(width, self.screen().availableGeometry().width() - 40))
        self.outer = col(self, pad=20, gap=14)
        self.outer.addWidget(label(title, "heading"))
        self.body = col(gap=10)
        self.outer.addLayout(self.body, 1)
        self.error = label("", "error", wrap=True)
        self.error.hide()
        self.outer.addWidget(self.error)
        self.actions = row(1)
        self.outer.addLayout(self.actions)
        if action:
            self.cancel_btn = button("Cancel", self.reject)
            self.save_btn = button(action, self.save, "primary")
            self.actions.addWidget(self.cancel_btn)
            self.actions.addWidget(self.save_btn)
        else:
            self.actions.addWidget(button("Close", self.accept))

    def showEvent(self, event):
        context_menus.lists(self)
        super().showEvent(event)

    def item_menu(self, view, *controls, noun="item"):
        context_menus.list_buttons(view, *controls, noun=noun)

    def field(self, title, editor):
        self.body.addWidget(label(title, "subhead"))
        self.body.addWidget(editor)
        return editor

    def hint(self, text):
        widget = label(text, "muted", wrap=True)
        self.body.addWidget(widget)
        return widget

    def save(self):
        try:
            if self.apply() is not False:
                self.accept()
        except (ValueError, OSError) as exc:
            self.error.setText(str(exc))
            self.error.show()


class ReadDialog(Dialog):
    def __init__(self, parent, title, content):
        super().__init__(parent, title, 570, action=None)
        self.text = text_area("Details", read=True)
        self.text.setPlainText(content)
        self.body.addWidget(self.text, 1)
        self.resize(640, min(565, self.screen().availableGeometry().height() - 70))
