"""Transcript navigation. Keep viewport intent independent of Qt's asynchronous layout."""
from bisect import bisect_right
import re

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QTextCursor, QKeySequence, QShortcut
from PySide6.QtWidgets import QTextBrowser, QTextEdit, QWidget

from ui_parts import Combo, button, label, line, row, relative
from task_stats import stamp


def timestamp(value, mode):
    if mode == "off" or not isinstance(value, (float, int)) or value <= 0:
        return ""
    try:
        return relative(value) if mode == "relative" else stamp(value)
    except (ValueError, OverflowError, OSError):
        return ""


def shortcut(widget, keys, action):
    key = QShortcut(QKeySequence(keys), widget, activated=action)
    key.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
    return key


class Transcript(QTextBrowser):
    def __init__(self):
        super().__init__()
        self.jump = button("↓ Latest", self.latest, "compact", "Jump to latest message")
        self.jump.setParent(self.viewport())
        self.jump.hide()
        self.unread = False
        self.updating = False
        self.pinned = True
        self.tail = QTimer(self)
        self.tail.setSingleShot(True)
        self.tail.timeout.connect(self.settle)
        bar = self.verticalScrollBar()
        bar.valueChanged.connect(self.moved)
        bar.rangeChanged.connect(self.changed_range)
        bar.actionTriggered.connect(self.cancel_follow)
        bar.sliderPressed.connect(self.cancel_follow)
        self.starts = []
        self.roles = []
        self.revision = 0
        self.live_anchor = None

    def at_bottom(self):
        bar = self.verticalScrollBar()
        return bar.maximum() - bar.value() <= 16

    def cancel_follow(self, *_):
        self.pinned = False
        self.tail.stop()

    def moved(self, *_):
        if self.updating:
            return
        # A deliberate scroll before the deferred layout pass must win.
        if not self.at_bottom():
            self.cancel_follow()
        else:
            self.pinned = True
        self.show_jump()

    def changed_range(self, *_):
        # Qt can shrink and grow the range several times when applying a
        # theme or a different DPI, long after the first layout pass.
        if not self.updating and self.pinned:
            self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())
        if not self.updating:
            self.show_jump()

    def show_jump(self):
        if self.at_bottom():
            self.unread = False
            self.jump.hide()
            return
        self.jump.setText("↓ New messages" if self.unread else "↓ Latest")
        self.jump.adjustSize()
        self.jump.move(max(0, self.viewport().width() - self.jump.width() - 12),
                       max(0, self.viewport().height() - self.jump.height() - 9))
        self.jump.show()
        self.jump.raise_()

    def latest(self):
        # setHtml may update the vertical range again when scrollbars appear,
        # the tab is exposed, or other controls finish resizing.
        self.pinned = True
        self.tail.start(0)
        self.settle()

    def settle(self):
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())
        self.show_jump()

    def resizeEvent(self, event):
        if not hasattr(self, "tail"):
            return super().resizeEvent(event)
        follow = self.at_bottom() or self.tail.isActive()
        super().resizeEvent(event)
        if not self.updating:
            if follow:
                self.latest()
            else:
                self.show_jump()

    def index_messages(self, roles, *, streaming=False, live_anchor=None):
        # Only the renderer supplies named anchors. Plain message text, even a
        # line containing just "Codex", must never create a message boundary.
        self.roles = roles
        self.live_anchor = live_anchor
        if not streaming:
            self.revision += 1
            self.starts = None
        elif self.starts is not None:
            # A streaming edit replaces only the last paragraph group.
            cut = bisect_right(self.starts, live_anchor - 1)
            del self.starts[cut:]
            self.collect(self.document().findBlock(live_anchor + int(bool(live_anchor))))

    def collect(self, block):
        while block.isValid():
            frag = block.begin().fragment()
            if frag.isValid() and "cc-message" in frag.charFormat().anchorNames():
                self.starts.append(block.position())
            block = block.next()

    def boundaries(self):
        if self.starts is None:
            self.starts = []
            self.collect(self.document().begin())
        return self.starts

    def message_index(self, pos):
        return bisect_right(self.boundaries(), pos) - 1


class FindMessages(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page, self.log = page, page.log
        self.query = line("Find in this conversation")
        self.author = Combo("Speaker", [("", "Anyone"), ("You", "You"), ("Codex", "Codex")])
        self.author.setFixedWidth(105)
        self.count = label("", "small")
        self.prev = button("↑", lambda: self.move_match(-1), "compact", "Previous match")
        self.next = button("↓", lambda: self.move_match(1), "compact", "Next match")
        self.history = button("Search older", self.older, "link", "Load and search one more page")
        self.close_btn = button("×", self.finish, "link", "Close search (Esc)")
        self.setLayout(row((self.query, 1), self.author, self.count, self.prev, self.next,
                           self.history, self.close_btn, gap=5))
        self.matches = []
        self.position = -1
        self.cache = None
        self.fixed_count = 0
        self.more_requested = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.update_results)
        self.query.textChanged.connect(lambda: self.timer.start(100))
        self.author.currentIndexChanged.connect(self.update_results)
        self.query.returnPressed.connect(lambda: self.move_match(1))
        shortcut(self, "Shift+Return", lambda: self.move_match(-1))
        shortcut(self, "Esc", self.finish)
        self.hide()

    def begin(self):
        self.show()
        self.query.setFocus()
        self.query.selectAll()
        self.update_results()

    def finish(self):
        focused = not self.isHidden()
        self.timer.stop()
        self.hide()
        self.log.setExtraSelections([])
        self.matches = []
        self.cache = None
        self.more_requested = False
        if focused:
            self.page.prompt.setFocus()

    def older(self):
        self.more_requested = True
        self.page.more()

    def transcript_changed(self, chat):
        if self.isHidden():
            return
        self.history.setVisible(bool(chat["older"]) and not chat["busy"])
        self.history.setEnabled(not chat["loading"])
        if not chat["loading"]:
            navigate, self.more_requested = self.more_requested, False
            self.update_results(navigate=navigate)

    def update_results(self, *_, navigate=True):
        if self.isHidden():
            return
        self.timer.stop()
        chat = self.page.home.state["chat"]
        self.history.setVisible(bool(chat["older"]) and not chat["busy"])
        self.history.setEnabled(not chat["loading"])
        text = self.query.text()
        author = self.author.currentData()
        key = self.log.revision, text, author
        # Match literal text in the rendered body, skipping the speaker and time.
        # QTextCursor uses UTF-16 units. Python regex offsets count Unicode scalars.
        reuse = self.cache == key and self.log.live_anchor is not None
        if reuse:
            del self.matches[self.fixed_count:]
        else:
            self.matches = []
            self.fixed_count = 0
        self.cache = key
        if text:
            doc = self.log.document()
            starts = self.log.boundaries()
            pattern = re.compile(re.escape(text), re.IGNORECASE)
            cursor = QTextCursor(doc)
            first = max(0, len(starts)-1) if reuse else 0
            for i in range(first, min(len(starts), len(self.log.roles))):
                if self.log.live_anchor is not None and i == len(starts)-1:
                    self.fixed_count = len(self.matches)
                if not self.log.roles[i].startswith(author):
                    continue
                block = doc.findBlock(starts[i]).next()
                end = starts[i+1]-1 if i + 1 < len(starts) else doc.characterCount()-1
                if not block.isValid() or block.position() >= end:
                    continue
                base = block.position()
                cursor.setPosition(base)
                cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
                value = cursor.selectedText()
                extra = [m.start() for m in re.finditer("[\U00010000-\U0010ffff]",value)] if end-base != len(value) else []
                for hit in pattern.finditer(value):
                    a, b = hit.span()
                    self.matches.append((base + a + bisect_right(extra,a-1), base + b + bisect_right(extra,b-1)))
        self.position = (0 if navigate else max(0, self.position)) if self.matches else -1
        self.move_match(0, navigate)

    def move_match(self, delta, navigate=True):
        if self.timer.isActive():
            self.update_results()
            return
        size = len(self.matches)
        self.prev.setEnabled(size > 1)
        self.next.setEnabled(size > 1)
        if not size:
            self.log.setExtraSelections([])
            self.count.setText("No matches" if self.query.text() else "")
            return
        self.position = (self.position + delta) % size
        self.count.setText(f"{self.position+1} / {size}")
        # Bound extra text formats for large logs while keeping every match navigable.
        highlights = []
        for i in range(max(0, self.position - 125), min(size, self.position + 126)):
            first, last = self.matches[i]
            sel = QTextEdit.ExtraSelection()
            cur = QTextCursor(self.log.document())
            cur.setPosition(first)
            cur.setPosition(last, QTextCursor.MoveMode.KeepAnchor)
            sel.cursor = cur
            sel.format.setBackground(QColor("#f9cf7d" if i == self.position else "#b6d8ff"))
            sel.format.setForeground(QColor("#132031"))
            highlights.append(sel)
            if navigate and i == self.position:
                self.log.cancel_follow()
                self.log.setTextCursor(cur)
                self.log.ensureCursorVisible()
        self.log.setExtraSelections(highlights)
