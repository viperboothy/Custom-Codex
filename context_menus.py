"""Context actions scoped to Custom Codex windows and their item views."""
from PySide6.QtCore import QEvent, QObject, QPersistentModelIndex, Qt
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtWidgets import (QApplication, QAbstractItemView, QCheckBox, QComboBox, QLabel,
                               QLineEdit, QListWidget, QMenu, QPlainTextEdit, QTabWidget, QTextEdit)
from shiboken6 import isValid


class Menu(QMenu):
    """Use the live controls, including their confirmations and disabled states."""
    def __init__(self, parent, current=lambda: True):
        super().__init__(parent)
        self.current = current

    def entry(self, title, callback, enabled=True):
        def invoke():
            if self.current():
                callback()
        action = self.addAction(title, invoke)
        action.setEnabled(enabled)
        return action

    def link(self, control, title=None):
        if not control.isVisible():
            return
        caption = control.text()
        checked = control.isChecked()
        def click():
            if (isValid(control) and control.isVisible() and control.isEnabled()
                    and control.text() == caption and control.isChecked() == checked):
                control.click()
        return self.entry(title or caption, click, control.isEnabled())

    def buttons(self, *controls):
        for control in controls:
            self.link(control)

    def copy(self, title, text):
        if text:
            self.entry(title, lambda: QApplication.clipboard().setText(text))

    def section(self, title):
        child = Menu(self, self.current)
        child.setTitle(title)
        self.addMenu(child)
        return child

    def open_at(self, point):
        if self.isEmpty():
            self.deleteLater()
            return
        self.aboutToHide.connect(self.deleteLater)
        self.popup(point)


def navigation(home, menu):
    pages = menu.section("Go to")
    for n in (3, 1, 0, 2):
        pages.link(home.nav.button(n))
    pages.addSeparator()
    pages.buttons(home.monitor_btn, home.notifications, home.approval_btn)
    menu.buttons(home.refresh_btn, home.prefs)


def page_menu(home, menu, target):
    page = home.pages.currentWidget()
    menu.current = lambda: home.pages.currentWidget() is page and not home.ws.closing
    if page is home.queue:
        menu.link(page.enabled, "New task")
        menu.buttons(page.select_tasks, page.schedule)
        menu.entry("Collapse all blocks", lambda: page.table.fold_all(True), page.table.grouped)
        menu.entry("Expand all blocks", lambda: page.table.fold_all(False), page.table.grouped)
    elif page is home.dashboard:
        menu.link(page.wizard, "New project")
        menu.buttons(page.add, page.new)
        menu.entry("Search projects", page.search.setFocus)
    elif page is home.activity:
        menu.entry("Find in activity", page.search.setFocus)
        menu.buttons(page.latest, page.jump)
        menu.entry("All activity", lambda: page.which.select(""))
    elif page is home.chat:
        menu.link(page.new, "New chat")
        menu.buttons(page.toggle_list, page.find_btn, page.copy_reply, page.focus)
    if isinstance(target, QLabel):
        menu.copy("Copy text", target.text())
    menu.addSeparator()
    navigation(home, menu)


def dialog_menu(window, menu, target):
    if isinstance(target, QCheckBox):
        menu.link(target, "Uncheck" if target.isChecked() else "Check")
    if isinstance(target, QLabel):
        menu.copy("Copy text", target.text())
    if hasattr(window, "sections") and isinstance(window.sections, QListWidget):
        settings_menu(window, menu)
    for tabs in window.findChildren(QTabWidget):
        if tabs.isVisible() and tabs.count() > 1:
            choices = menu.section("Go to tab")
            for i in range(tabs.count()):
                if tabs.isTabVisible(i):
                    choices.entry(tabs.tabText(i), lambda n=i, group=tabs: group.setCurrentIndex(n), tabs.isTabEnabled(i))
    if getattr(window, "error", None) and window.error.isVisible():
        menu.copy("Copy error", window.error.text())
    if hasattr(window, "cancel_btn"):
        menu.link(window.cancel_btn)
    else:
        menu.entry("Close", window.close)


def settings_menu(window, menu):
    menu.entry("Find a setting", window.search.setFocus)
    categories = menu.section("Go to category")
    for row in range(window.sections.count()):
        item = window.sections.item(row)
        if not item.isHidden():
            categories.entry(item.text().replace("&","&&"), lambda n=row: window.sections.setCurrentRow(n))
    if window.search.text():
        menu.entry("Clear search", window.search.clear)


def list_menu(view, menu, index, *, noun="item"):
    """Only expose the check control when the native row really has one."""
    item = QPersistentModelIndex(index)
    state = item.data(Qt.ItemDataRole.CheckStateRole)
    usable = (item.flags() & Qt.ItemFlag.ItemIsEnabled and item.flags() & Qt.ItemFlag.ItemIsUserCheckable)
    if state is not None and usable and view.isEnabled():
        checked = Qt.CheckState(state) == Qt.CheckState.Checked
        def toggle():
            if item.isValid() and item.data(Qt.ItemDataRole.CheckStateRole) == state and view.isEnabled():
                row = view.item(item.row())
                if row.flags() & Qt.ItemFlag.ItemIsEnabled and row.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                    row.setCheckState(Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked)
        menu.entry(("Deselect " if checked else "Select ") + noun, toggle)
    menu.copy("Copy text", item.data())


def list_buttons(view, *controls, noun="item"):
    def show(menu, index):
        list_menu(view, menu, index, noun=noun)
        menu.addSeparator()
        menu.buttons(*controls)
    bind(view, show)


def readout(view, actions):
    """Extend Qt's native text selection menu without replacing its copy handling."""
    def popup(point):
        menu = view.createStandardContextMenu(point)
        menu.setParent(view, menu.windowFlags())
        menu.addSeparator()
        actions(menu)
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(view.viewport().mapToGlobal(point))
    view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    view.customContextMenuRequested.connect(popup)


class _Actions(QObject):
    """Only handle registered surfaces. Editors, web content and native dialogs stay independent."""
    def __init__(self, widget, build):
        super().__init__(widget)
        self.widget, self.build = widget, build
        self.view = isinstance(widget, QAbstractItemView)
        widget.installEventFilter(self)
        if self.view:
            widget.viewport().installEventFilter(self)

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.Type.KeyPress and (
                (event.key() == Qt.Key.Key_F10 and event.modifiers() == Qt.KeyboardModifier.ShiftModifier) or
                (event.key() == Qt.Key.Key_Menu and not event.modifiers())):
            target = self.widget if self.view else self.widget.focusWidget() or self.widget
            if isinstance(target, (QAbstractItemView, QPlainTextEdit, QTextEdit)):
                target = target.viewport()
            pos = target.rect().center()
            QApplication.sendEvent(target, QContextMenuEvent(QContextMenuEvent.Reason.Keyboard, pos,
                                                             target.mapToGlobal(pos)))
            return True
        if kind != QEvent.Type.ContextMenu:
            return False
        keyboard = event.reason() == QContextMenuEvent.Reason.Keyboard
        point = event.globalPos()
        if self.view:
            view = self.widget
            viewport = view.viewport()
            index = view.currentIndex() if keyboard else view.indexAt(viewport.mapFromGlobal(point))
            if not index.isValid():
                parent = view.parentWidget()
                while parent and not hasattr(parent, "_codex_menu"):
                    parent = parent.parentWidget()
                if parent:
                    parent._codex_menu.background(view, viewport.mapToGlobal(viewport.rect().center()) if keyboard else point)
                return True
            if keyboard:
                view.scrollTo(index)
                point = viewport.mapToGlobal(view.visualRect(index).center())
            if not view.isEnabled():
                return True
            if not index.flags() & Qt.ItemFlag.ItemIsEnabled:
                return True
            if view.currentIndex().row() != index.row():
                view.setCurrentIndex(index)
            if view.currentIndex().row() != index.row():
                return True
            pin = QPersistentModelIndex(index)
            menu = Menu(view, lambda: pin.isValid() and view.currentIndex().row() == pin.row())
            self.build(menu, index)
            menu.open_at(point)
        else:
            target = self.widget.focusWidget() if keyboard else self.widget.childAt(self.widget.mapFromGlobal(point))
            target = target or self.widget
            if keyboard:
                point = target.mapToGlobal(target.rect().center())
            self.background(target, point)
        event.accept()
        return True

    def background(self, target, point):
        if isinstance(target, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return
        menu = Menu(self.widget)
        if isinstance(target, QComboBox) and not target.isEditable():
            menu.entry("Show choices", target.showPopup, target.isEnabled())
            menu.copy("Copy selection", target.currentText())
            menu.addSeparator()
        self.build(menu, target)
        menu.open_at(point)


def bind(widget, build):
    widget._codex_menu = _Actions(widget, build)


def dialog(window):
    bind(window, lambda menu, target: dialog_menu(window, menu, target))


def lists(window):
    for view in window.findChildren(QListWidget):
        if (view.window() is window and not hasattr(view, "_codex_menu")
                and view.contextMenuPolicy() == Qt.ContextMenuPolicy.DefaultContextMenu):
            bind(view, lambda menu, index, widget=view: list_menu(widget, menu, index))
