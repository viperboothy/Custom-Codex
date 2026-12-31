"""Convert the project's vector logo into native bundle icon formats."""
from io import BytesIO
from pathlib import Path
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
from PIL import Image

here = Path(__file__).resolve().parent
svg = QSvgRenderer(str(here.parent / "icon.svg"))
img = QImage(1024, 1024, QImage.Format.Format_ARGB32)
img.fill(0)
paint = QPainter(img)
svg.render(paint)
paint.end()
buf = QBuffer()
buf.open(QIODevice.OpenModeFlag.WriteOnly)
img.save(buf, "PNG")
pixels = Image.open(BytesIO(bytes(buf.data())))
pixels.save(here / "CustomCodex.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
pixels.save(here / "CustomCodex.icns")
