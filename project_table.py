"""Native, keyboard-accessible virtual table for project and queue rows."""
from appearance import paint
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QRect, Qt, Signal
from PySide6.QtGui import QPen
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QStyle, QStyledItemDelegate, QTableView

from routing import FALLBACKS, PAID_RULES, task_payment
from task_stats import display_status, shared_label, task_complete
from ui_parts import MINT, BLUE, AMBER, MUTED, TEXT, RED, API_LABELS, now_text, relative, view_label

COLORS = {"Completed": MINT, "Partially completed": AMBER, "Awaiting testing": AMBER,
          "Awaiting approval": AMBER, "Turn finished": BLUE, "Work left": AMBER, "High": AMBER, "Normal": BLUE, "Low": MUTED, "mixed": AMBER, "Done": MINT,
          "Running": MINT, "Ready": MINT, "Review": AMBER, "Failed": RED, "Waiting": AMBER,
          "Interrupted": AMBER, "Limit reached": AMBER, "In progress": MINT, "Blocked": RED,
          "Goals complete": MINT, "Queue complete": MINT, "Checklist complete": MINT}


def completed_queue(r):
    jobs = r.get("jobs", ())
    return len(jobs) if all(map(task_complete, jobs)) else 0


def project_progress(r):
    """Show task progress alongside independent file checks. Keep active plans and checklists."""
    count = r.get("progress")
    jobs = r.get("jobs", ())
    if r.get("archivedJobs") or (jobs and (not count or count[2] in ("Project file", "Project files", "Queue tasks"))):
        return sum(map(task_complete, jobs)), len(jobs), "Queue tasks"
    return count


def file_checks(r):
    count = r.get("progress")
    if count and count[2].startswith("Project file") and (r.get("jobs") or r.get("archivedJobs")):
        done, total, _ = count
        return f"File checks · {done}/{total} · {total-done} open"
    return ""


def progress_percent(done, total):
    if not total:
        return "0%"
    # Rounded percentages near the finish line must not imply completion.
    return "100%" if done == total else f"{min(99, round(100 * done / total))}%"


def project_cells(r):
    count = project_progress(r)
    subtitle = view_label(r["profile"]) + "  ·  " + relative(r["updated"])
    priority = r["priority"]
    pay = r["fallback"]
    checklist = r.get("checklistStatus")
    status = "Chat in progress" if r.get("directChat") else r["status"]
    if checklist and checklist != "Completed":
        status = checklist
    progress = status
    color = COLORS.get(status, TEXT)
    if count and count[2] == "Queue tasks":
        done, total, _ = count
        caption = ("Ready for new tasks" if not total else
                   "1 task complete" if done == total == 1 else f"{done}/{total} tasks complete")
        subtitle = view_label(r["profile"]) + "  ·  " + caption
        progress = "Tasks · " + progress_percent(done, total)
        color = MINT if total and done == total else TEXT
        if not total and not r.get("inProgress"):
            status = f'{len(r["archivedJobs"])} archived'
        if checklist and checklist != "Completed":
            status = "Checks · " + checklist
    elif count:
        if total := completed_queue(r):
            subtitle = view_label(r["profile"]) + "  ·  " + (
                "1 task complete" if total == 1 else f"{total}/{total} tasks complete")
        unit = {
            "My checklist": "items", "Task plan": "steps", "Latest reply": "items",
            "Codex goals": "goals"}.get(count[2], "")
        progress = f"{count[0]} of {count[1]} " + (unit.rstrip("s") if count[1] == 1 else unit)
        if count[2].startswith("Project file"):
            progress = f"{progress_percent(*count[:2])} · {count[0]}/{count[1]}"
    return [(r["name"], subtitle, TEXT), (progress, status if count else r["next"],
            color), (priority.capitalize() or "—", "", COLORS.get(priority, MUTED)),
            (API_LABELS[pay], "", AMBER if pay in (*PAID_RULES, "mixed") else MUTED)]


def queue_cells(job):
    rule = job["rule"]
    payment = task_payment(job)
    policy = rule["fallback"]
    if payment == "legacy":
        policy = "never"
    elif payment == "api_only":
        policy = "api_only"
    status = job["state"]
    source = ("Paid API" if job.get("source") == "api" else "Codex") if status == "Running" else job["reason"]
    if job.get("chatHold"):
        source = "Original chat active" if "finish" in job["chatHold"] else "Check original chat"
    elif job.get("waitForRelease"):
        source = "Open in Codex"
    if status == "Staged":
        status, source = "Queued", "Awaiting manual start"
    elif job.get("waitReason") and status in ("Queued", "Waiting", "Ready"):
        source = job["waitReason"]
        if status == "Ready":
            status = "Waiting"
    if status == "Running" and job.get("waitingSince"):
        source = "Waiting for approval"
    if status == "Running" and job.get("question"):
        source = "Question pending"
    detail = view_label(job["profile"])
    priority = job.get("nextSettings", {}).get("taskPriority", job.get("taskPriority")) or job.get(
        "folderPriority", rule["priority"])
    subtitle = job.get("linked") or detail
    if label := shared_label(job):
        subtitle = label + "  ·  " + subtitle
    hints = []
    if job.get("linkedChat"):
        hints.append("Open chat")
    if job.get("linkedProject"):
        hints.append("Open project")
    if hints:
        subtitle += "\n" + " / ".join(hints) + "  ·  " + detail
    display, evidence = display_status(job)
    if display != job["state"]:
        status = display
    if job.get("turnClock"):
        subtitle = job["turnClock"] + "  ·  " + subtitle
    return [(job["title"], subtitle, TEXT),
            (status, source if status in ("Running", "Queued", "Waiting", "Ready") else
             evidence or f"{job['runs']} run" + ("s" if job["runs"] != 1 else ""), COLORS.get(status, TEXT)),
            ("Locked", "Manual review", AMBER) if job.get("ownerHold") else
            ("Manual", API_LABELS[policy], BLUE) if job["state"] == "Staged" else
            ("Auto" if job["auto"] else "Manual", API_LABELS[policy], MINT if job["auto"] else BLUE),
            (priority, "", COLORS.get(priority, MUTED))]


class Records(QAbstractTableModel):
    def __init__(self, parent, projects=True):
        super().__init__(parent)
        self.projects = projects
        self.headers = ["Project", "Progress", "Priority", "Paid API"] if projects else ["Task", "Status", "Start", "Priority"]
        self.rows, self.cells = [], []

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.cells = [(project_cells if self.projects else queue_cells)(r) for r in rows]
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, direction, role):
        if direction == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.headers[section]

    def source_row(self, row):
        return row

    def record_at(self, row):
        if 0 <= row < self.rowCount():
            pos = self.source_row(row)
            if pos is not None:
                return self.rows[pos]

    def in_progress(self, row):
        data = self.record_at(row)
        if data is None:
            return False
        return data.get("inProgress", False) if self.projects else data["state"] == "Running"

    def data(self, index, role):
        if not index.isValid() or not 0 <= index.row() < self.rowCount():
            return None
        pos = self.source_row(index.row())
        if pos is None:
            return None
        r = self.rows[pos]
        col = index.column()
        first, second, color = self.cells[pos][col]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            lead = ""
            if role == Qt.ItemDataRole.AccessibleTextRole and col == 0 and self.in_progress(index.row()):
                lead = "In progress · "
            if role == Qt.ItemDataRole.AccessibleTextRole and col == 1 and not getattr(self, "selecting", False):
                lead = "Open status · "
            return lead + first + (" · " + second if second else "")
        if role == Qt.ItemDataRole.ToolTipRole:
            if not self.projects:
                if col == 3 and r.get("canPrioritize"):
                    return "Change this task’s next priority · Folder default " + r["folderPriority"]
                status, detail = display_status(r)
                hint = "Open task status  ·  Enter or Space" if col == 1 and not getattr(self, "selecting", False) else ""
                return "\n".join(filter(None, (hint, r["title"], " · ".join(filter(None,(status, detail))),
                                 shared_label(r), self.cells[pos][0][1], r["folder"],
                                 r.get("waitReason") or (r["reason"] if r["state"] != "Done" else ""),
                                 r.get("waitDetail") if status != "Blocked" else "", r.get("timeDetail"))))
            if col == 0:
                return "\n".join([r["name"], now_text(r["updated"]), *r["folders"]])
            if col == 1:
                count = project_progress(r)
                return "\n".join(dict.fromkeys(filter(None, (
                    "Open project status  ·  Enter or Space",
                    f"{count[2]} · {count[0]}/{count[1]}" if count else "", file_checks(r), r.get("checklistStatus"),
                    r.get("checklistDetail"), r["status"], r["next"]))))
            if col == 2:
                return "Change priority for this project"
            return FALLBACKS.get(r["fallback"], "Review folder permissions") + "\nClick to change"
        if role == Qt.ItemDataRole.UserRole:
            return first, second, color


class Delegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        data = index.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        first, second, color = data
        project = index.model().projects
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        rect = option.rect
        painter.save()
        painter.setClipRect(rect)
        active = index.model().in_progress(index.row())
        if active:
            background = "#22415e" if selected else "#1c344f" if hovered else "#172a40"
        else:
            background = "#1b3337" if selected else "#1b2837" if hovered else "#141d28"
        painter.fillRect(rect, paint(background))
        painter.fillRect(rect.left(), rect.bottom(), rect.width(), 1, paint("#273342"))
        if (selected or active) and index.column() == 0:
            painter.fillRect(rect.left(), rect.top(), 4 if active else 3, rect.height() - 1,
                             paint(BLUE if active else MINT))
        f = option.font
        align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter

        def draw(value, color, area, size, bold=False):
            f.setPixelSize(size)
            f.setWeight(f.Weight.DemiBold if bold else f.Weight.Normal)
            painter.setFont(f)
            painter.setPen(paint(color))
            painter.drawText(area, align, painter.fontMetrics().elidedText(value, Qt.TextElideMode.ElideRight,
                                                                            max(1, area.width())))

        x, y, w = rect.left() + 11, rect.center().y(), rect.width() - 19
        if index.column() == 1 and not getattr(index.model(), "selecting", False):
            painter.setRenderHint(painter.RenderHint.Antialiasing)
            painter.setPen(QPen(paint(MINT if hovered else MUTED), 1.7))
            end = rect.right() - 9
            painter.drawLine(end - 4, y - 4, end, y)
            painter.drawLine(end, y, end - 4, y + 4)
            w -= 11
        if index.column() == 0 and (mark := index.data(Qt.ItemDataRole.CheckStateRole)) is not None:
            painter.setRenderHint(painter.RenderHint.Antialiasing)
            checked = mark == Qt.CheckState.Checked
            painter.setPen(QPen(paint(MINT if checked else MUTED), 1.5))
            painter.setBrush(paint("#1b3337") if checked else Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRect(x, y - 9, 18, 18), 4, 4)
            if checked:
                painter.setPen(QPen(paint(MINT), 2.3))
                painter.drawLine(x+4, y, x+8, y+4)
                painter.drawLine(x+8, y+4, x+15, y-4)
            x, w = x + 28, w - 28
        if active and index.column() == 1:
            # Keep the status readable beside a project count or the current billing source.
            painter.setRenderHint(painter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(paint("#2c4f72"))
            badge = QRect(x - 2, y - 23, min(w + 3, 104), 23)
            painter.drawRoundedRect(badge, 6, 6)
            painter.setBrush(paint("#c2dfff"))
            painter.drawEllipse(badge.left() + 8, badge.top() + 8, 7, 7)
            draw("In progress" if project else "Running", "#c2dfff", badge.adjusted(21, 0, -3, 0), 12, True)
            detail = second
            if project:
                row = index.model().record_at(index.row())
                count = project_progress(row)
                detail = first if count else "Chat active"
                if row.get("checklistStatus") and row["checklistStatus"] != "Completed":
                    if count and count[2] == "Queue tasks":
                        detail = "Checks · " + row["checklistStatus"]
                    else:
                        detail = row["checklistStatus"]
                        if count:
                            detail += f" · {count[0]}/{count[1]}"
            draw(detail, color if project else MUTED, QRect(x, y + 2, w, 20), 11)
        elif (project and index.column() in (2, 3)) or (
                not project and index.column() == 3 and not getattr(index.model(), "selecting", False)
                and index.model().record_at(index.row()).get("canPrioritize")):
            box = QRect(x - 6, y - 14, w + 6, 29)
            painter.setRenderHint(painter.RenderHint.Antialiasing)
            painter.setPen(paint("#3b525f" if selected else "#334153"))
            painter.setBrush(paint("#233b41" if selected else "#1b2736"))
            painter.drawRoundedRect(box, 6, 6)
            draw(first, color, QRect(x + 1, y - 12, w - 16, 25), 12, True)
            if first != "—":
                pos = box.right() - 11
                painter.setPen(QPen(paint(MUTED), 1.4))
                painter.drawLine(pos - 3, y - 1, pos, y + 2)
                painter.drawLine(pos, y + 2, pos + 3, y - 1)
        elif not project and index.column() == 0 and "\n" in second:
            context, actions = second.split("\n", 1)
            draw(first, color, QRect(x, y - 29, w, 20), 13, True)
            draw(context, MUTED, QRect(x, y - 9, w, 18), 11)
            draw(actions, MINT, QRect(x, y + 9, w, 18), 11)
        else:
            draw(first, color, QRect(x, y - 20, w, 21), 13, True)
            draw(second, MUTED, QRect(x, y + 2, w, 20), 11)
        if option.state & QStyle.StateFlag.State_HasFocus:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(paint("#416864"))
            painter.drawRect(rect.adjusted(1, 1, -1, -2))
        painter.restore()


class Table(QTableView):
    chosen = Signal(object)
    click_cell = Signal(object, int)

    def __init__(self, projects=True, *, model=Records, delegate=Delegate):
        super().__init__()
        self.projects = projects
        self.setAccessibleName("Projects" if projects else "Task queue")
        self.records = model(self, projects)
        self.setModel(self.records)
        self.setItemDelegate(delegate(self))
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(61 if projects else 67)
        header = self.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setMinimumSectionSize(48)
        header.setHighlightSections(False)
        self.setColumnWidth(1, 148)
        self.setColumnWidth(2, 101)
        if projects:
            self.setColumnWidth(3, 116)
        self.clicked.connect(self.hit)
        self.selectionModel().currentRowChanged.connect(lambda *_: self.chosen.emit(self.current()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = self.viewport().width()
        self.setColumnWidth(1, max(123, min(204, int(width * (0.27 if self.projects else 0.32)))))
        if self.projects:
            self.setColumnWidth(2, 100 if width >= 635 else 90)
            self.setColumnWidth(3, 123 if width >= 635 else 110)
        else:
            self.setColumnWidth(1, max(175, min(480, int(width * .35))))
            self.setColumnWidth(2, 133 if width > 850 else 104)
            self.setColumnWidth(3, 115 if width > 850 else 96)

    def mouseMoveEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        link = (index.isValid() and index.column() == 1 and self.records.record_at(index.row()) is not None
                and not getattr(self.records, "selecting", False))
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if link else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def hit(self, index):
        if index.isValid() and (record := self.records.record_at(index.row())):
            self.click_cell.emit(record, index.column())

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return, Qt.Key.Key_Space):
            self.hit(self.currentIndex())
        else:
            super().keyPressEvent(event)

    def current(self):
        return self.records.record_at(self.currentIndex().row())

    def update_rows(self, rows, prefer=None):
        key = "key" if self.projects else "id"
        old = prefer or (self.current() or {}).get(key)
        pos = self.verticalScrollBar().value()
        self.blockSignals(True)
        self.records.set_rows(rows)
        if rows:
            index = next((i for i, r in enumerate(rows) if r[key] == old), 0)
            self.selectRow(index)
            if not prefer:
                self.verticalScrollBar().setValue(pos)
        self.blockSignals(False)
        self.chosen.emit(self.current())
