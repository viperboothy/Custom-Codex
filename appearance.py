"""Desktop palette shared by the main window, custom painting and the preview controls."""

import json
import re

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QMenu

from locations import ROOT, STATE, atomic_json

FILE = STATE / "appearance.json"
OPTIONS = (("dark", "Dark"), ("light", "Light"), ("system", "Follow system"))
# Semantic groups from desktop.qss and the table, dropdown and chat delegates.
GROUPS = {
    "edf2f6": "0e131b 0e161f 182434 1b2837",
    "ffffff": "101720 141d28 151d28 161e29 141e2b",
    "f3f6fa": "202c3b 171f2a 192331 192432 1b2431 1b2938 1c2938 1b2736 0f1721",
    "d9e6ef": "2a3a4c 202e3f 202b39 2b3848 283849",
    "cbd7e2": "253241 273342 293341 293544 2a3645 2a3747 2b3849 283241",
    "afbfce": "304054 314458 344354 34475d 3b5066 334153 43556a 3b525f",
    "869dab": "36475b 4a637e 4b6075 53677d",
    "506d84": "58718c",
    "102638": "e3eef7 e4ebf2 ebf4ff e5ecf5 f0f5fa f3f8ff f4f9ff f7faff edf3f8",
    "213b50": "b7c9da c3d1e1 dde9f5 e0e9f2 e3ecf5 b3d0e7",
    "425c72": "91a5bb 96a8bc 9dafc2 a2b2c5 a4b7cb a7b9cf adc0d3 a4b8cb acbfd2 b8cbc9",
    "60758b": "6e8499 778899 7890a8 8ca0b5 8395ab",
    "d7f3ec": "1b3337 1b3033 1c3735 203539 20362e 203e3b 213838 213b3d 213e3e 233b41",
    "bde8df": "284741 294642 2b4846",
    "9ccfc2": "396253 407468 416864",
    "087864": "54ba9b 62c8ac 68cfbd 6ed9bc 72e4c2 76e4bf 74dcbf 91a5ba",
    "005d50": "77e6be 7ce6c6 81e8c8 81e8cb 84eccb 91f4d1 9ef5d6 a0ffe4 a6f5df a8ffe0 ebfff7 79e4c1 90dec8 80e7ca",
    "fefefe": "0b2620 12211e 102722",
    "bcecdf": "91e6cb",
    "fff3da": "302b24",
    "9e6a1d": "876943",
    "895303": "f7c783 ffd99a efc68c f3c789",
    "a62d35": "ff9d94 ffa69c ffaca1 ff998e",
    "ffe6eb": "342327 542d31 46272e",
    "c88187": "553138 9a4944",
    "245d9b": "9abffa 9fc9ff a9caff",
    "eaf4ff": "172a40",
    "deedff": "1c344f",
    "cce4ff": "22415e",
    "164a83": "c2dfff",
    "b2d6ff": "2c4f72",
}
LIGHT = {"#" + shade: "#" + target for target, group in GROUPS.items() for shade in group.split()}


def preference():
    try:
        value = json.loads(FILE.read_text(encoding="utf8")).get("theme")
        if value in dict(OPTIONS):
            return value
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return "dark"


def light():
    app = QApplication.instance()
    return bool(app and app.property("customLight"))


def paint(color):
    return QColor(LIGHT.get(color, color) if light() else color)


def markup(html):
    if not light():
        return html
    # Only replace the app's own CSS. A code block can legitimately contain these same colours.
    return re.sub(r'<[^>]+style="[^"]*"[^>]*>', lambda m: recolor(m.group()), html)


def recolor(css):
    return re.sub(r"#[0-9a-fA-F]{6}\b", lambda m: LIGHT.get(m.group().lower(), m.group()), css)


def apply(app, mode):
    enabled = mode == "light" or mode == "system" and app.styleHints().colorScheme() == Qt.ColorScheme.Light
    app.setProperty("customTheme", mode)
    app.setProperty("customLight", enabled)
    palette = app.style().standardPalette()
    for role, color in [
        ("Base", "#101720"),
        ("Window", "#0e131b"),
        ("Button", "#202c3b"),
        ("ButtonText", "#e5ecf5"),
        ("Text", "#e5ecf5"),
        ("WindowText", "#e5ecf5"),
        ("PlaceholderText", "#8395ab"),
        ("Highlight", "#74dcbf"),
        ("HighlightedText", "#102722"),
        ("Link", "#9fc9ff"),
        ("ToolTipBase", "#1b2938"),
        ("ToolTipText", "#f0f5fa"),
    ]:
        palette.setColor(getattr(QPalette.ColorRole, role), paint(color))
    app.setPalette(palette)
    css = (ROOT / "desktop.qss").read_text(encoding="utf8")
    if enabled:
        css = recolor(css)
        css += """
        QPushButton#primary:hover { background:#005d50; color:white; }
        QPushButton#primary:focus { border-color:#183a50; }
        QCheckBox::indicator:checked, QListWidget::indicator:checked { background:#76e4bf; border-color:#137962; }
        QWidget { selection-color:#15382e; }
        QMenu::item:selected {color:#094b42;}
        """
    for name in ["check.svg", "chevron.svg", "chevron-up.svg"]:
        css = css.replace("url(" + name + ")", 'url("' + (ROOT / name).as_posix() + '")')
    app.setStyleSheet(css)


def initialise(app):
    if not app.property("customThemeWatcher"):

        def changed(*_):
            if app.property("customTheme") == "system":
                apply(app, "system")

        def sync():
            saved = preference()
            if app.property("customSavedTheme") != saved:
                app.setProperty("customSavedTheme", saved)
                apply(app, saved)

        app.styleHints().colorSchemeChanged.connect(changed)
        # Preview windows run in their own process. Handle an atomic settings
        # replacement in either window, including the very first save.
        timer = QTimer(app)
        timer.timeout.connect(sync)
        timer.start(1400)
        app.setProperty("customThemeWatcher", True)
    saved = preference()
    app.setProperty("customSavedTheme", saved)
    apply(app, saved)


def set_mode(mode):
    if mode not in dict(OPTIONS):
        raise ValueError("Choose a theme.")
    try:
        atomic_json(FILE, {"theme": mode})
    except OSError:
        raise ValueError("Could not save your theme preference.") from None
    app = QApplication.instance()
    app.setProperty("customSavedTheme", mode)
    apply(app, mode)


def menu(parent):
    from ui_parts import message

    result = QMenu("Appearance", parent)

    def choose(mode):
        try:
            set_mode(mode)
        except ValueError as exc:
            message(parent, "Theme unavailable", str(exc))

    for key, caption in OPTIONS:
        action = result.addAction(caption)
        action.setCheckable(True)
        action.setChecked(key == QApplication.instance().property("customTheme"))
        action.triggered.connect(lambda _, mode=key: choose(mode))

    def sync():
        for (key, _), action in zip(OPTIONS, result.actions()):
            action.setChecked(key == QApplication.instance().property("customTheme"))

    result.aboutToShow.connect(sync)
    return result
