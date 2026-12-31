#!/usr/bin/env python3
"""Custom Codex native desktop entry point."""
import os
from importlib.util import find_spec
import sys

from locations import BUNDLE, LINUX, WINDOWS, xdg


def main():
    os.umask(0o077)
    if not BUNDLE and find_spec("PySide6") is None:
        # Development checkout on Linux with the private, installed runtime.
        launch = xdg("DATA", ".local/share") / "custom-codex/Custom Codex"
        if LINUX and launch.is_file() and os.access(launch, os.X_OK):
            os.execv(launch, [str(launch), *sys.argv[1:]])
        raise SystemExit("Use the extracted Custom Codex launcher or install PySide6-Essentials 6.10.3.")
    if WINDOWS:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CustomCodex.Desktop")
    if BUNDLE:
        from updates import boot
        boot()
    from application import run
    return run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
