"""Sign a portable code update with a local Ed25519 release key. Never package the seed."""
import argparse
import os
import sys

from nacl.signing import SigningKey
from stage import APP_FILES, EXTRAS, ROOT

sys.path.insert(0, str(ROOT))
from locations import VERSION, HOME

PRIVATE_KEY = HOME / ".config" / "custom-codex-publisher" / "release.ed25519"
PUBLIC_KEY = ROOT / "update_key.py"


def generate():
    PRIVATE_KEY.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if PUBLIC_KEY.exists() or PRIVATE_KEY.exists():
        raise ValueError("A signing key already exists. Key generation cancelled.")
    key = SigningKey.generate()
    fd = os.open(PRIVATE_KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(bytes(key))
    PUBLIC_KEY.write_text('"""Public verification key for desktop code updates."""\nVERIFY_KEY = "' +
                          bytes(key.verify_key).hex() + '"\n', encoding="utf8")
    print("Local release key created. Back it up privately. Only the verification key ships.")


def build(path):
    from update_key import VERIFY_KEY
    from updates import pack, unpack
    from release import validate_source
    if PRIVATE_KEY.is_symlink() or not PRIVATE_KEY.is_file():
        raise ValueError("Missing release key. Use --init only for a new publisher.")
    if os.name != "nt" and PRIVATE_KEY.stat().st_mode & 0o077:
        raise ValueError("The release key must be private to its owner.")
    key = SigningKey(PRIVATE_KEY.read_bytes())
    if bytes(key.verify_key).hex() != VERIFY_KEY:
        raise ValueError("The local key does not match this publisher.")
    names = APP_FILES + [name for items in EXTRAS.values() for name in items]
    files = {name: (ROOT/name).read_bytes() for name in sorted(names)}
    for name, data in files.items():
        validate_source(name, data)
    raw = pack(VERSION, files, key)
    assert unpack(raw)[0] == VERSION
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(raw)
    os.replace(tmp, path)
    print("Signed", path.name, len(raw), "bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--init", action="store_true")
    args = parser.parse_args()
    if args.init:
        generate()
    else:
        build(ROOT / "dist" / ("Custom-Codex-" + VERSION + "-Update.zip"))
