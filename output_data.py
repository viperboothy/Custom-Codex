"""Inert, bounded local documents for the Chat preview pane."""
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from xml.etree import ElementTree
import csv
import math
import re
import stat

from attachments import IMAGES, MAX_SIZE, MAX_TEXT, extract, image_bytes
from local_health import local_path
from web_preview import stable_read

OFFICE = {".docx", ".xlsx", ".pptx", ".pdf"}
HTML = {".html", ".htm"}
SUPPORTED = ("Local outputs (*.md *.txt *.html *.htm *.svg *.csv *.tsv *.xlsx *.docx *.pptx *.pdf "
             "*.png *.jpg *.jpeg *.webp *.bmp *.gif *.json *.py *.js *.css);;All files (*)")


@dataclass(frozen=True)
class Output:
    name: str
    kind: str
    raw: bytes
    pages: tuple
    note: str = ""
    path: Path | None = None


def read_output(path):
    path = local_path(path)
    if path.resolve() != path or not stat.S_ISREG((meta := path.stat()).st_mode):
        raise ValueError("Use a regular local output file.")
    if not 0 < meta.st_size <= MAX_SIZE:
        raise ValueError("Choose a non-empty output up to 12 MB.")
    return prepare(path.name, stable_read(path, meta), path)


def image_svg(data):
    """Accept geometry, text, gradients and local markers. Never load linked resources."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer
    from attachments import encode_image
    if len(data) > 1500000 or re.search(rb"<!DOCTYPE|<!ENTITY|\x00|<\?xml-stylesheet", data, re.I):
        raise ValueError("Choose a small, self-contained SVG without external declarations.")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        raise ValueError("This drawing is not valid SVG.") from None
    allowed = {"svg", "g", "title", "desc", "path", "text", "tspan", "rect", "ellipse", "circle",
               "polyline", "polygon", "line", "defs", "marker", "linearGradient", "radialGradient",
               "stop", "clipPath"}
    if root.tag.split("}")[-1] != "svg":
        raise ValueError("Expected an SVG drawing.")
    for i, node in enumerate(root.iter()):
        if i > 9000 or node.tag.split("}")[-1] not in allowed:
            raise ValueError("Use a static SVG with text and paths or choose a PNG export.")
        for name, value in node.attrib.items():
            attr = name.split("}")[-1].casefold()
            if (attr.startswith("on") or attr in {"href", "src", "base"} or
                    re.search(r"(?:javascript:|data:|file:|@import|url\s*\(\s*(?!#[\w.-]+\)))", value, re.I)):
                raise ValueError("Linked or active SVG content is unavailable in preview.")
    svg = QSvgRenderer(data)
    size = svg.defaultSize()
    if not svg.isValid() or size.isEmpty() or svg.animated():
        raise ValueError("Choose a static SVG with a valid size or view box.")
    size.scale(1900, 1500, Qt.AspectRatioMode.KeepAspectRatio)
    img = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    try:
        svg.render(painter)
    finally:
        painter.end()
    return encode_image(img)


def check_table(rows):
    columns = max((len(r) for r in rows), default=0)
    if not columns or columns > 256 or len(rows) > 4000 or columns * len(rows) > 40000:
        raise ValueError("Choose a sheet with up to 4,000 rows, 256 columns and 40,000 cells.")


def prepare(name, data, path=None):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_SIZE:
        raise ValueError("Choose a non-empty output up to 12 MB.")
    suffix = Path(name).suffix.lower()
    note = ""
    if suffix in IMAGES or suffix == ".svg":
        kind = "image"
        png = image_svg(data) if suffix == ".svg" else image_bytes(data)
        pages = (("Image", png),)
    elif suffix in OFFICE:
        pages = tuple(extract(data, suffix, sections=True))
        kind = {".xlsx": "sheet", ".pptx": "slides"}.get(suffix, "document")
        note = ("Values only · cached results, no formula evaluation" if kind == "sheet" else
                "Text preview · layout, media and embedded objects are omitted")
    else:
        value = extract(data, suffix)
        if suffix in (".csv", ".tsv"):
            try:
                rows = list(csv.reader(StringIO(value), delimiter="\t" if suffix == ".tsv" else ",", strict=True))
            except csv.Error:
                raise ValueError("Use a valid CSV or TSV file.") from None
            pages = (("Sheet", rows),)
            kind = "sheet"
        else:
            kind = "prototype" if suffix in HTML else "markdown" if suffix in (".md",".markdown") else "text"
            pages = (("Source", value),)
            if kind == "prototype":
                note = "Source only · Start preview to run this page locally"
    if kind == "sheet":
        for _, rows in pages:
            check_table(rows)
    return Output(name, kind, data, pages, note, path)


def message_output(value):
    """Preview selected source or a single fenced output. Mixed replies remain Markdown."""
    if len(value) > MAX_TEXT:
        raise ValueError("Select at most 80,000 characters to preview.")
    match = re.fullmatch(r"\s*\x60{3}(\w+)\s*\n(.*?)\n\x60{3}\s*", value, re.S)
    kind = "md"
    if match:
        kind = match[1].lower()
        if kind not in {"svg", "html", "csv", "tsv", "md", "markdown", "txt", "py", "js", "json", "css"}:
            kind = "txt"
        value = match[2]
    elif value.lstrip().lower().startswith(("<html", "<!doctype html")):
        kind = "html"
    elif value.lstrip().lower().startswith("<svg"):
        kind = "svg"
    return prepare("Message." + kind, value.encode("utf8"))


def csv_export(rows):
    """Export the visible values without turning text cells into active formulas."""
    buf = StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    for row in rows:
        converted = []
        for value in row:
            if value.lstrip().startswith(("=", "+", "-", "@")) and number(value) is None:
                value = "'" + value
            converted.append(value)
        writer.writerow(converted)
    return buf.getvalue().encode("utf-8-sig")


def number(cell):
    try:
        n = float(cell.strip())
    except (ValueError, AttributeError):
        return None
    return n if math.isfinite(n) and abs(n) < 1e100 else None


def series(rows):
    """Offer only columns that have actual numeric data, preserving sign and missing values."""
    if not rows:
        return []
    result = []
    for i in range(max(map(len, rows))):
        column = [row[i] if i < len(row) else "" for row in rows]
        has_title = number(column[0]) is None
        pairs = []
        for j, (row, y) in enumerate(zip(rows, column)):
            if (n := number(y)) is not None:
                key = row[0] if i and row and row[0].strip() else str(j + int(not has_title))
                pairs.append((key[:100], n))
        if pairs:
            result.append((column[0][:55] if has_title and column[0] else f"Column {i+1}", pairs))
    return result
