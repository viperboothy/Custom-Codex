"""Take a bounded in-memory snapshot. Never follow a path supplied by a model or a document."""
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile
import re
import json
import subprocess
import sys

MAX_FILES = 8
MAX_SIZE = 12 * 1024 * 1024
MAX_TOTAL = 24 * 1024 * 1024
MAX_TEXT = 80000
IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
FILE_TYPES = ("Documents and images (*.pdf *.docx *.pptx *.xlsx *.txt *.md *.csv *.json *.py *.js "
              "*.html *.png *.jpg *.jpeg *.webp *.bmp *.gif);;All files (*)")


@dataclass(frozen=True, slots=True)
class Attachment:
    name: str
    text: str = ""
    image: bytes = b""

    @property
    def size(self):
        return len(self.image) or len(self.text.encode("utf8"))

    @property
    def detail(self):
        if self.image:
            return f"Image  ·  {self.size / 1024:,.0f} KB"
        return f"Text  ·  {len(self.text):,} characters"


def validate(items):
    if len(items) > MAX_FILES:
        raise ValueError("Attach up to eight files per message.")
    for a in items:
        if (not isinstance(a, Attachment) or not a.name or len(a.name) > 160 or
                any(c in a.name for c in "\r\n\x00") or bool(a.text) == bool(a.image) or a.size > MAX_SIZE):
            raise ValueError("Choose a readable file up to 12 MB.")
    if sum(a.size for a in items) > MAX_TOTAL or sum(len(a.text) for a in items) > MAX_TEXT:
        raise ValueError("Use up to 24 MB and 80,000 text characters in total. Choose fewer files or a shorter excerpt.")
    return tuple(items)


def bounded_file(path):
    path = Path(path)
    if not path.is_file() or path.stat().st_size > MAX_SIZE:
        raise ValueError("Choose a regular file up to 12 MB.")
    with path.open("rb") as f:
        data = f.read(MAX_SIZE + 1)
    if not data or len(data) > MAX_SIZE:
        raise ValueError("Choose a non-empty file up to 12 MB.")
    return data


def encode_image(image):
    from PySide6.QtCore import QByteArray, QBuffer, QIODevice, Qt
    from PySide6.QtGui import QImage
    if image.isNull() or image.width() * image.height() > 36000000:
        raise ValueError("Choose a valid image up to 36 megapixels.")
    if max(image.width(), image.height()) > 3072:
        image = image.scaled(3072, 3072, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    # Rebuild from pixels only. Do not forward EXIF, location tags or embedded text.
    pixels = image.convertToFormat(QImage.Format.Format_RGBA8888)
    clean = QImage(pixels.constBits(), pixels.width(), pixels.height(), pixels.bytesPerLine(), pixels.format())
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not clean.save(buffer, "PNG"):
        raise ValueError("Could not prepare the image.")
    buffer.close()
    if len(data) > MAX_SIZE:
        raise ValueError("The converted PNG exceeds 12 MB. Choose a smaller image.")
    return bytes(data)


def image_bytes(data):
    from PySide6.QtCore import QByteArray, QBuffer, QIODevice
    from PySide6.QtGui import QImageReader
    buf = QBuffer()
    buf.setData(QByteArray(data))
    buf.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buf)
    reader.setAutoTransform(True)
    dims = reader.size()
    if (bytes(reader.format()).lower() not in (b"jpeg", b"png", b"webp", b"bmp", b"gif")
            or not dims.isValid() or dims.width() * dims.height() > 36000000):
        raise ValueError("Choose a PNG, JPEG, WebP, BMP or GIF up to 36 megapixels.")
    if reader.supportsAnimation() and reader.imageCount() != 1:
        raise ValueError("Choose a still frame from this animation.")
    return encode_image(reader.read())


def _office(data, suffix, *, sections=False):
    def tag(node):
        return node.tag.rsplit("}", 1)[-1]

    patterns = {".docx": r"word/document\.xml", ".pptx": r"ppt/slides/slide\d+\.xml",
                ".xlsx": r"xl/(sharedStrings|worksheets/sheet\d+)\.xml"}
    output, strings = [], []
    pages = []
    cell_count = 0
    total = 0
    with ZipFile(BytesIO(data)) as archive:
        members = [i for i in archive.infolist() if re.fullmatch(patterns[suffix], i.filename)]
        if len(members) > 240 or sum(i.file_size for i in members) > 10 * 1024 * 1024:
            raise ValueError("This Office document is too large. Export a shorter excerpt.")
        for entry in sorted(members, key=lambda i: (len(i.filename), i.filename)):
            raw = archive.read(entry)
            if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw or b"\x00" in raw:
                raise ValueError("This document uses unsupported XML.")
            root = ElementTree.fromstring(raw)
            if suffix == ".xlsx":
                if entry.filename.endswith("sharedStrings.xml"):
                    strings = ["".join(si.itertext()) for si in root]
                    continue
                output.append(entry.filename.split("/")[-1].split(".")[0])
                sheet = []
                for row in root.iter():
                    if tag(row) == "row":
                        cells = []
                        for c in row:
                            if tag(c) != "c":
                                continue
                            if sections and (match := re.fullmatch(r"([A-Z]{1,3})[0-9]+", c.get("r", ""))):
                                target = 0
                                for char in match[1]:
                                    target = target * 26 + ord(char) - 64
                                if target > 256:
                                    raise ValueError("Choose a narrower spreadsheet.")
                                cells.extend([""] * max(0, target - len(cells) - 1))
                            val = "".join(t.text or "" for t in c.iter() if tag(t) in ("v", "t"))
                            if c.get("t") == "s" and val.isdigit() and int(val) < len(strings):
                                val = strings[int(val)]
                            cells.append(val)
                            total += len(val) + 1
                            if total > MAX_TEXT:
                                raise ValueError("Choose a smaller spreadsheet.")
                        output.append("\t".join(cells))
                        if sections:
                            cell_count += len(cells) + 1
                            if cell_count > 40000:
                                raise ValueError("Choose a smaller spreadsheet.")
                            sheet.append(cells)
                if sections:
                    pages.append((entry.filename.split("/")[-1].split(".")[0], sheet))
            else:
                part = ["".join(t.text or "" for t in p.iter() if tag(t) == "t")
                        for p in root.iter() if tag(p) == "p"]
                output.extend(part)
                if sections:
                    title = entry.filename.rsplit("/", 1)[-1].split(".")[0]
                    pages.append((title, "\n".join(part)))
    return pages if sections else "\n".join(output)


def _pdf(data, *, sections=False):
    # PDFs have potentially large compressed streams. Limit work in an isolated subprocess.
    if sys.platform.startswith("linux"):
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (600 * 1024**2, 600 * 1024**2))
    import pypdf
    reader = pypdf.PdfReader(BytesIO(data), strict=False)
    if reader.is_encrypted or len(reader.pages) > 240:
        raise ValueError
    parts = []
    for page in reader.pages:
        parts.append(page.extract_text())
        if sum(map(len, parts)) > MAX_TEXT:
            raise ValueError
    return [(f"Page {i}", value) for i, value in enumerate(parts, 1)] if sections else "\n".join(parts)


def extract(data, suffix, *, sections=False):
    if suffix in (".pdf", ".docx", ".pptx", ".xlsx"):
        from locations import child_options, python_command
        try:
            result = subprocess.run([*python_command(), "-I", str(Path(__file__).resolve()), suffix,
                                     "sections" if sections else "text"],
                         input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
                         check=True, **child_options())
            value = result.stdout.decode("utf8")
            if sections:
                pages = json.loads(value)
                if not any(body for _, body in pages):
                    raise ValueError("The document has no readable text. For scanned pages, choose images.")
                return pages
        except (subprocess.SubprocessError, UnicodeError, OSError):
            raise ValueError("Could not extract this document. Use an unlocked file with up to 80,000 "
                             "characters or attach an image of the relevant page.") from None
    else:
        try:
            encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
            value = data.decode(encoding)
        except UnicodeError:
            raise ValueError("Use a text file, Office document, PDF or supported image.") from None
    if not value.strip() or "\x00" in value:
        raise ValueError("No readable text found. For a scanned PDF, attach an image of the page.")
    if len(value) > MAX_TEXT:
        raise ValueError("Use a document of up to 80,000 characters. No text was sent.")
    return value


def read_file(path):
    path = Path(path)
    data = bounded_file(path)
    name = " ".join(path.name.split())[:160]
    suffix = path.suffix.lower()
    if suffix in IMAGES:
        return Attachment(name, image=image_bytes(data))
    return Attachment(name, text=extract(data, suffix))


if __name__ == "__main__":
    suffix = sys.argv[1]
    data = sys.stdin.buffer.read(MAX_SIZE + 1)
    if not 0 < len(data) <= MAX_SIZE:
        sys.exit(1)
    sections = sys.argv[2:] == ["sections"]
    value = _pdf(data, sections=sections) if suffix == ".pdf" else _office(data, suffix, sections=sections)
    text = json.dumps(value, ensure_ascii=False) if sections else value
    if len(text) > (320000 if sections else MAX_TEXT):
        sys.exit(1)
    sys.stdout.buffer.write(text.encode("utf8"))
