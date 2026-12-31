"""Read selected conversation exports offline. Never extract files or import executable actions."""

from dataclasses import dataclass
import json
from pathlib import Path
import re
import zipfile

from chat_sync import transcript
from inventory import clean_text, timestamp

PART = re.compile(r"conversations(?:[-_ ]?\d+)?\.json", re.I)
MAX_PART = 160 * 1024 * 1024
MAX_TOTAL = 512 * 1024 * 1024
MAX_TEXT = 4 * 1024 * 1024


def scrub(text):
    return re.sub(r"\bsk-(?:proj-|admin-)?[A-Za-z0-9_-]{12,}", "[key removed]", text)


@dataclass(frozen=True)
class Imported:
    title: str
    rows: tuple
    saved: int = 0

    def excerpt(self):
        text = transcript(self.title, self.rows)
        return text if len(text) <= 80000 else "[Recent excerpt]\n" + text[-79980:]


def branches(item):
    """Walk only the active branch. Never expose hidden setup, developer instructions or tools."""
    mapping = item.get("mapping")
    if isinstance(mapping, dict):
        current = item.get("current_node")
        if not current:
            leaves = [key for key, n in mapping.items() if isinstance(n, dict) and not n.get("children")]
            if len(leaves) != 1:
                raise ValueError("Unable to identify the active branch.")
            current = leaves[0]
        seen, branch = set(), []
        while current:
            if not isinstance(current, str) or current in seen or current not in mapping or len(seen) >= 50000:
                raise ValueError("Invalid message history.")
            seen.add(current)
            node = mapping[current]
            if not isinstance(node, dict):
                raise ValueError("Invalid message history.")
            if node.get("message"):
                branch.append(node["message"])
            current = node.get("parent")
        return reversed(branch)
    return item.get("messages") or []


def imported(item):
    texts = []
    size = 0
    for msg in branches(item):
        if not isinstance(msg, dict):
            continue
        role = (msg.get("author") or {}).get("role", msg.get("role"))
        if (
            role not in ("user", "assistant", "You", "You · Paid API", "Codex", "ChatGPT")
            or (msg.get("metadata") or {}).get("is_visually_hidden_from_conversation")
            or msg.get("recipient") not in ("all", None)
            or msg.get("channel") in ("analysis", "commentary")
        ):
            continue
        content = msg.get("content", msg.get("text"))
        if isinstance(content, dict):
            if content.get("content_type") not in ("text", "multimodal_text", None):
                continue
            parts = content.get("parts", [])
            content = "\n".join(p for p in parts if isinstance(p, str)) if isinstance(parts, list) else ""
        if not isinstance(content, str) or not content.strip():
            continue
        size += len(content)
        if size > MAX_TEXT or len(texts) >= 20000:
            raise ValueError("Conversation too large to preview.")
        texts.append(
            ("You" if role in ("You", "You · Paid API", "user") else "ChatGPT", scrub(content.strip()))
        )
    if not texts:
        raise ValueError("No visible message text.")
    title = scrub(clean_text(item.get("title") or texts[0][1], 160) or "ChatGPT conversation")
    return Imported(title, tuple(texts), timestamp(item.get("update_time") or item.get("create_time")))


def _parts(path):
    if path.suffix.lower() != ".zip":
        with path.open("rb") as file:
            yield file.read(MAX_PART + 1)
        return
    with zipfile.ZipFile(path) as archive:
        names = [i for i in archive.infolist() if PART.fullmatch(Path(i.filename).name) and not i.is_dir()]
        if not names:
            raise ValueError("No conversations JSON files found in this ZIP.")
        if len(names) > 200 or sum(n.file_size for n in names) > MAX_TOTAL:
            raise ValueError("Select individual numbered conversations JSON files from this export.")
        for member in names:
            with archive.open(member) as file:
                yield file.read(MAX_PART + 1)


def read_export(filename):
    results, skipped = {}, 0
    try:
        location = Path(filename)
        if not location.is_file() or location.is_symlink() or location.suffix.lower() not in (".zip", ".json"):
            raise ValueError("Choose a regular ZIP or JSON export. If the file moved, open its new location.")
        for raw in _parts(location):
            if len(raw) > MAX_PART:
                raise ValueError("This conversation file exceeds 160 MB. Choose a smaller JSON part.")
            data = json.loads(raw.decode("utf-8-sig"))
            if isinstance(data, dict):
                data = data.get("conversations", [data])
            if not isinstance(data, list):
                raise ValueError("Choose a ChatGPT export or an exported Custom Codex conversation.")
            for item in data:
                try:
                    value = imported(item)
                    key = item.get("conversation_id") or item.get("id") or (value.title, value.rows)
                    if key not in results or value.saved >= results[key].saved:
                        results[key] = value
                except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
                    skipped += 1
    except (OSError, UnicodeError, zipfile.BadZipFile, RuntimeError, json.JSONDecodeError, EOFError):
        raise ValueError(
            "Could not read this export. Choose a valid ChatGPT ZIP or conversations JSON file."
        ) from None
    if not results:
        raise ValueError("No readable conversations found. Choose an export with visible message text.")
    return sorted(results.values(), key=lambda row: -row.saved), skipped


def conversation_text(chat):
    if chat.busy or chat.loading or chat.failed or chat.cursor:
        raise ValueError("Finish the reply and load the whole conversation in Chat before exporting it.")
    if not chat.messages:
        raise ValueError("Open a saved conversation first.")
    return scrub(transcript(chat.title, chat.messages))
