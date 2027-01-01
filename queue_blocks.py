"""Project sections for the queue. Only the presentation changes, never dispatch order."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

from PySide6.QtCore import QModelIndex, QRect, Qt, Signal
from PySide6.QtGui import QFont, QKeySequence, QPen
from PySide6.QtWidgets import QStyle, QStyleOptionViewItem

from appearance import paint
from locations import atomic_json
from project_table import Delegate, Records, Table, queue_cells
from task_stats import shared_label
from ui_parts import AMBER, BLUE, MINT, MUTED, TEXT, view_label


def view_key(value):
    return sha256(value.encode("utf8")).hexdigest()


def project_groups(jobs):
    """Resolve dashboard identities before filtering, including same-name projects."""
    identities = {}
    for job in jobs:
        project = job.get("queueOwner") or job.get("linkedProject") or job.get("queueProject") or ""
        if project:
            title = job.get("projectName") or "Project unavailable"
            context = job.get("projectProfile") or project.partition("/")[0]
        else:
            title, context = "No project", ""
        identities[project] = (title, context)
    counts = Counter(title.casefold() for title, _ in identities.values())
    labels = {}
    for key, (title, profile) in identities.items():
        labels[key] = title + ("  ·  " + profile if profile and counts[title.casefold()] > 1 else "")
    repeated = Counter(name.casefold() for name in labels.values())
    numbers = Counter()
    result = {}
    for key in sorted(labels):
        name = labels[key]
        if repeated[name.casefold()] > 1:
            numbers[name.casefold()] += 1
            name += "  ·  " + str(numbers[name.casefold()])
        result[key] = (view_key(key), name)
    return result


@dataclass(frozen=True)
class Heading:
    key: str
    name: str
    collapsed: bool
    count: int
    running: int
    needs: int
    upcoming: bool
    defaults: str = ""

    def details(self):
        parts = [f"{self.count} task" + ("s" if self.count != 1 else "")]
        if self.defaults:
            parts.insert(0,"Defaults · " + self.defaults)
        if self.running:
            parts.append(f"{self.running} running")
        if self.upcoming:
            parts.append("Up next")
        if self.needs:
            parts.append(f"Needs me  {self.needs}")
        return parts


class QueueRecords(Records):
    """Keep the filtered jobs intact. Only visual row numbers include headings."""

    def __init__(self, parent, projects=False):
        super().__init__(parent, projects)
        self.order, self.headings, self.positions = [], {}, {}
        self.selecting = False
        self.checked = set()
        self.eligible = set()

    def load(self, jobs, grouped, folded, upcoming):
        self.beginResetModel()
        self.rows = jobs
        self.cells = [queue_cells(j) for j in jobs]
        self.order, self.headings, self.positions = [], {}, {}
        if grouped:
            groups = defaultdict(list)
            for i, job in enumerate(jobs):
                groups[job["groupKey"]].append(i)
            for key, indices in groups.items():
                members = [jobs[i] for i in indices]
                self.headings[len(self.order)] = Heading(
                    key, members[0]["groupName"], key in folded, len(indices),
                    sum(j["state"] == "Running" for j in members),
                    sum(bool(j.get("needsMe")) for j in members),
                    any(j["id"] == upcoming for j in members),members[0].get("batchSummary",""))
                self.order.append(None)
                if key not in folded:
                    self.order.extend(indices)
        else:
            self.order = list(range(len(jobs)))
        self.positions = {jobs[i]["id"]: n for n, i in enumerate(self.order) if i is not None}
        self.eligible = {j["id"] for j in jobs if j["id"] in self.positions and not j.get("selectionHold")}
        self.checked.intersection_update(self.eligible)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.order)

    def source_row(self, row):
        return self.order[row]

    def data(self, index, role):
        h = self.headings.get(index.row())
        if not h:
            value = super().data(index, role)
            if self.selecting and index.isValid():
                job = self.record_at(index.row())
                if role == Qt.ItemDataRole.ToolTipRole:
                    selection = job.get("selectionHold") or "Click or press Space to select this task."
                    return selection + "\n" + value if value else selection
                if index.column() == 0:
                    checked = job["id"] in self.checked
                    if role == Qt.ItemDataRole.CheckStateRole and job["id"] in self.eligible:
                        return Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                    if role == Qt.ItemDataRole.AccessibleTextRole:
                        state = job.get("selectionHold") or ("Selected" if checked else "Not selected")
                        return state + " · " + value
                    if role == Qt.ItemDataRole.UserRole and job.get("selectionHold"):
                        return value[0], job["selectionHold"], MUTED
            if self.headings and value and role == Qt.ItemDataRole.UserRole and index.column() == 0:
                job = self.record_at(index.row())
                chat = job.get("chatName")
                detail = view_label(job["profile"])
                if label := shared_label(job):
                    detail = label + "  ·  " + detail
                if chat and chat.casefold() != job["title"].casefold():
                    detail += "  ·  Chat: " + " ".join(chat.splitlines())
                elif job.get("linkedChat"):
                    detail += "  ·  Open chat"
                elif job.get("linkedProject"):
                    detail += "  ·  Open project"
                return value[0], detail, value[2]
            return value
        if index.column() == 0 and role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole,
                                            Qt.ItemDataRole.ToolTipRole):
            title = " · ".join([h.name, *h.details(), "Collapsed" if h.collapsed else "Expanded"])
            if role != Qt.ItemDataRole.DisplayRole:
                return title + "\nClick or press Space to " + ("expand" if h.collapsed else "collapse") + (
                    ". Ctrl+Enter to " + ("select this block." if self.selecting else
                                         "review starting the whole block, including filtered tasks."))
            return title

    def block_action(self, key):
        if not self.selecting:
            return "Start block…"
        ids = {j["id"] for j in self.rows if j["groupKey"] == key and not j.get("selectionHold")}
        return "Clear block" if ids and ids <= self.checked else "Select block"


def block_button(rect):
    return QRect(rect.right() - 125, rect.center().y() - 14, 116, 29)


class BlockDelegate(Delegate):
    def paint(self, painter, option, index):
        h = index.model().headings.get(index.row())
        if not h:
            if index.model().selecting:
                option = QStyleOptionViewItem(option)
                if index.model().record_at(index.row())["id"] in index.model().checked:
                    option.state |= QStyle.StateFlag.State_Selected
                else:
                    option.state &= ~QStyle.StateFlag.State_Selected
            return super().paint(painter, option, index)
        rect = option.rect
        painter.save()
        painter.setClipRect(rect)
        hover = option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver)
        bg = ("#22415e" if hover else "#1c344f") if h.running else ("#1b3337" if hover else "#202c3b")
        painter.fillRect(rect, paint(bg))
        painter.fillRect(rect.left(), rect.bottom(), rect.width(), 1, paint("#344354"))
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        painter.setPen(QPen(paint(BLUE if h.running else MINT), 2))
        x, y = rect.left()+17, rect.center().y()
        if h.collapsed:
            painter.drawLine(x-2, y-4, x+2, y)
            painter.drawLine(x+2, y, x-2, y+4)
        else:
            painter.drawLine(x-4, y-2, x, y+2)
            painter.drawLine(x, y+2, x+4, y-2)
        font = QFont(option.font)
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        action = block_button(rect)
        painter.setPen(paint("#416864"))
        painter.setBrush(paint("#1b3337"))
        painter.drawRoundedRect(action, 6, 6)
        painter.setPen(paint(MINT))
        painter.drawText(action, Qt.AlignmentFlag.AlignCenter, index.model().block_action(h.key))
        end = action.left() - 16
        for text in reversed(h.details()):
            width = painter.fontMetrics().horizontalAdvance(text)
            if text.startswith("Defaults · ") and end - width < x + 190:
                # Leave room for the name on a scaled display. Full preferences remain in the tooltip.
                text = "Defaults · " + " · ".join(text.split(" · ")[-2:])
                width = painter.fontMetrics().horizontalAdvance(text)
            if end - width < x + (160 if text.startswith("Defaults · ") else 110):
                continue
            end -= width
            color = (BLUE if "running" in text else MINT if text == "Up next" or text.startswith("Defaults · ")
                     else AMBER if text.startswith("Needs me") else MUTED)
            painter.setPen(paint(color))
            painter.drawText(QRect(end, rect.top(), width+2, rect.height()), align, text)
            end -= 20
        font.setPixelSize(13)
        painter.setFont(font)
        painter.setPen(paint(TEXT))
        area = rect.adjusted(34, 0, end-rect.right(), 0)
        painter.drawText(area, align, painter.fontMetrics().elidedText(
            h.name, Qt.TextElideMode.ElideRight, max(0, area.width())))
        if option.state & QStyle.StateFlag.State_HasFocus:
            painter.setPen(paint(BLUE if h.running else MINT))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rect.adjusted(1, 1, -1, -2))
        painter.restore()


class QueueTable(Table):
    view_changed = Signal()
    start_block = Signal(object)

    def __init__(self, account_file):
        super().__init__(False, model=QueueRecords, delegate=BlockDelegate)
        self.grouped, self.folded = True, set()
        self.upcoming = ""
        self.anchor = None
        self._range = self._block_click = False
        account = Path(account_file)
        folder = account.parent.parent if account.parent.name == "accounts" else account.parent
        self.preferences = folder / "queue-views" / (view_key(account.name) + ".json")
        try:
            raw = json.loads(self.preferences.read_text(encoding="utf8"))
            if isinstance(raw, dict) and isinstance(raw.get("folded"), list):
                self.grouped = raw.get("grouped") is not False
                self.folded = {key for key in raw["folded"] if isinstance(key, str) and len(key) == 64}
        except (OSError, ValueError):
            pass

    @property
    def checked(self):
        return self.records.checked

    def set_selecting(self, active):
        if self.records.selecting == active:
            return
        self.records.selecting = active
        self.checked.clear()
        self.anchor = None
        self.selection_updated()

    def selection_updated(self):
        self.viewport().update()
        self.chosen.emit(self.current())

    def mark_all(self, active=True):
        self.set_selecting(True)
        self.anchor = None
        self.checked.clear()
        if active:
            self.checked.update(self.records.eligible)
        self.selection_updated()

    def mark(self, job, extend=False):
        ident = job["id"]
        if ident not in self.records.eligible:
            return
        positions = self.records.positions
        if extend and self.anchor in positions:
            first, last = sorted((positions[self.anchor], positions[ident]))
            self.checked.update(i for i in self.records.eligible if first <= positions[i] <= last)
        else:
            self.checked.symmetric_difference_update({ident})
            self.anchor = ident
        self.selection_updated()

    def activate_block(self, heading):
        if not self.records.selecting:
            self.start_block.emit(heading)
            return
        if heading.collapsed:
            self.folded.discard(heading.key)
            self.update_rows(self.records.rows, header=heading.key)
            self.save_view()
        ids = {j["id"] for j in self.records.rows if j["groupKey"] == heading.key
               and j["id"] in self.records.eligible}
        if ids <= self.checked:
            self.checked.difference_update(ids)
        else:
            self.checked.update(ids)
        self.anchor = None
        self.selection_updated()

    def save_view(self):
        try:
            atomic_json(self.preferences, {"grouped": self.grouped, "folded": sorted(self.folded)})
        except OSError:
            # View changes still work on a read-only disk.
            pass
        self.view_changed.emit()

    def set_grouped(self, enabled):
        self.grouped = enabled
        self.update_rows(self.records.rows, preserve_scroll=False)
        self.save_view()

    def fold_all(self, closed):
        keys = {h.key for h in self.records.headings.values()}
        self.folded = self.folded | keys if closed else self.folded - keys
        self.update_rows(self.records.rows, preserve_scroll=False)
        self.save_view()

    def toggle(self, n):
        h = self.records.headings.get(n)
        if not h:
            return
        top = self.rowViewportPosition(n)
        self.folded.symmetric_difference_update({h.key})
        self.update_rows(self.records.rows, header=h.key)
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() + self.rowViewportPosition(self.currentIndex().row()) - top)
        self.save_view()

    def mousePressEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        self._range = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        self._block_click = bool(event.button() == Qt.MouseButton.LeftButton and index.row() in self.records.headings and
                                 block_button(self.visualRect(index)).contains(event.position().toPoint()))
        if (event.button() == Qt.MouseButton.LeftButton and self.records.record_at(index.row())
                and not self.records.selecting and
                (self._range or event.modifiers() & Qt.KeyboardModifier.ControlModifier)):
            self.set_selecting(True)
            current = self.current()
            if current and self.currentIndex().row() != index.row():
                self.mark(current)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        try:
            super().mouseReleaseEvent(event)
        finally:
            self._range = self._block_click = False

    def hit(self, index):
        if h := self.records.headings.get(index.row()):
            if self._block_click:
                self.activate_block(h)
            else:
                self.toggle(index.row())
        elif self.records.selecting:
            if job := self.records.record_at(index.row()):
                self.mark(job, self._range)
        else:
            super().hit(index)

    def keyPressEvent(self, event):
        row = self.currentIndex().row()
        h = self.records.headings.get(row)
        if event.matches(QKeySequence.StandardKey.SelectAll):
            self.mark_all()
            return
        if self.records.selecting and event.key() == Qt.Key.Key_Escape:
            self.set_selecting(False)
            return
        if (h and event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return)
                and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.activate_block(h)
            return
        if h and event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            if h.collapsed == (event.key() == Qt.Key.Key_Right):
                self.toggle(row)
            return
        super().keyPressEvent(event)

    def reveal(self, ident):
        job = next((j for j in self.records.rows if j["id"] == ident), None)
        if not job:
            return False
        self.set_selecting(False)
        if self.grouped and job["groupKey"] in self.folded:
            self.folded.remove(job["groupKey"])
            self.update_rows(self.records.rows, prefer=ident)
            self.save_view()
        self.selectRow(self.records.positions[ident])
        self.scrollTo(self.currentIndex())
        return True

    def update_rows(self, rows, prefer=None, *, header=None, preserve_scroll=True):
        old_job = self.current() or {}
        old_header = self.records.headings.get(self.currentIndex().row())
        old_id = prefer or old_job.get("id")
        old_group = header or (old_header.key if old_header and not prefer else None)
        pos = self.verticalScrollBar().value()
        previous = set(self.records.headings)
        blocked = self.blockSignals(True)
        try:
            self.clearSpans()
            self.records.load(rows, self.grouped, self.folded, self.upcoming)
            if self.anchor not in self.records.eligible:
                self.anchor = None
            heads = self.records.headings
            self.verticalHeader().setDefaultSectionSize(54 if self.grouped else 67)
            for n in previous - heads.keys():
                if n < self.records.rowCount():
                    self.setRowHeight(n, self.verticalHeader().defaultSectionSize())
            for n in heads:
                self.setSpan(n, 0, 1, self.records.columnCount())
                self.setRowHeight(n, 37)
            if rows:
                target = self.records.positions.get(old_id)
                if target is None:
                    group = old_group or next((j["groupKey"] for j in rows if j["id"] == old_id), None)
                    target = next((n for n, h in heads.items() if h.key == group), None)
                if target is None:
                    target = next(iter(self.records.positions.values()), 0)
                self.selectRow(target)
                if preserve_scroll and not prefer:
                    self.verticalScrollBar().setValue(pos)
                else:
                    self.scrollTo(self.currentIndex())
        finally:
            self.blockSignals(blocked)
        self.chosen.emit(self.current())
