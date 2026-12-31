"""Interactive Windows selection. Only the rectangle the user releases is returned."""
from PySide6.QtCore import QBuffer, QIODevice, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QApplication, QWidget


class Picker(QWidget):
    def __init__(self, screen):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool)
        self.image = screen.grabWindow(0)
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.origin = None
        self.selection = QRect()
        self.chosen = b""

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            QApplication.quit()
            return
        self.origin = event.position().toPoint()
        self.selection = QRect()

    def mouseMoveEvent(self, event):
        if self.origin is not None:
            self.selection = QRect(self.origin, event.position().toPoint()).normalized().intersected(self.rect())
            self.update()

    def mouseReleaseEvent(self, event):
        self.mouseMoveEvent(event)
        if self.selection.width() > 4 and self.selection.height() > 4:
            ratio = self.image.devicePixelRatio()
            crop = QRect(self.selection.topLeft() * ratio, self.selection.size() * ratio)
            buffer = QBuffer()
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            if self.image.copy(crop).save(buffer, "PNG"):
                self.chosen = bytes(buffer.data())
        QApplication.quit()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            QApplication.quit()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self.image)
        painter.fillRect(self.rect(), QColor(4, 10, 18, 135))
        if not self.selection.isEmpty():
            painter.setClipRect(self.selection)
            painter.drawPixmap(0, 0, self.image)
            painter.setClipping(False)
            painter.setPen(QPen(QColor("#7fe3c5"), 2))
            painter.drawRect(self.selection)
        else:
            painter.setPen(QColor("white"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                             "Drag over the area to send to Codex. Press Esc to cancel.")
        painter.end()


def select_region():
    app = QApplication([])
    windows = [Picker(screen) for screen in app.screens()]
    for window in windows:
        window.show()
    QTimer.singleShot(85000, app.quit)
    app.exec()
    for window in windows:
        if window.chosen:
            return window.chosen
    raise ValueError("Screenshot cancelled.")
