"""Explicit, local-only development server launches. No shell, project install or model-supplied command."""

import os
import shutil
import signal
import socket
import subprocess
import threading
from pathlib import Path

from locations import WINDOWS, child_options
from web_preview import browser_env, root_path, server_url

PROGRAMS = {
    "Vite": "node_modules/vite/bin/vite.js",
    "Next.js": "node_modules/next/dist/bin/next",
    "Create React App": "node_modules/react-scripts/scripts/start.js",
}


def origin(port):
    value = f"http://127.0.0.1:{port}"
    if not server_url(value):
        raise ValueError("Pick a local port between 1024 and 65535, excluding the credit reader.")
    return value


def command(folder, engine, port):
    root = root_path(folder)
    origin(port)
    if engine not in PROGRAMS:
        raise ValueError("Choose a supported development server.")
    script = root / PROGRAMS[engine]
    if not script.is_file() or not script.resolve().is_relative_to(root):
        raise ValueError(
            f"{engine} is not installed in this folder. Use a running server or select an installed project."
        )
    node = shutil.which("node.exe" if WINDOWS else "node")
    if not node or Path(node).resolve().is_relative_to(root):
        raise ValueError("Install Node.js on your computer or use a server you already started.")
    args = [node, str(script)]
    if engine == "Vite":
        args += ["--host", "127.0.0.1", "--port", str(port), "--strictPort"]
    elif engine == "Next.js":
        args += ["dev", "--hostname", "127.0.0.1", "--port", str(port)]
    return args


def available(port):
    origin(port)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


class Server:
    def __init__(self, folder, engine, port, approved):
        args = command(folder, engine, port)
        if args != approved or available(port):
            raise ValueError("The command changed or the port is in use. Review the server again.")
        env = browser_env()
        env.update(
            HOST="127.0.0.1",
            PORT=str(port),
            BROWSER="none",
            CI="true",
            NEXT_TELEMETRY_DISABLED="1",
            NO_UPDATE_NOTIFIER="1",
        )
        self.proc = subprocess.Popen(
            args,
            cwd=folder,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **child_options(),
        )
        self.port = port
        self.closing = False

    def close(self):
        if self.closing:
            return
        self.closing = True

        def stop():
            try:
                if WINDOWS and self.proc.poll() is None:
                    subprocess.run(
                        [
                            str(Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"),
                            "/T",
                            "/F",
                            "/PID",
                            str(self.proc.pid),
                        ],
                        timeout=6,
                        **child_options(),
                        capture_output=True,
                    )
                elif not WINDOWS:
                    os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(3)
            except (OSError, subprocess.TimeoutExpired):
                if self.proc.poll() is None:
                    if WINDOWS:
                        self.proc.kill()
                    else:
                        try:
                            os.killpg(self.proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    self.proc.wait()

        threading.Thread(target=stop).start()
