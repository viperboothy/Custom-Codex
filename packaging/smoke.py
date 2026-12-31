"""Linux package smoke test. Launch an empty OS home twice without a system Codex on PATH."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time


def check(base):
    runner = base / "Custom Codex"
    expected = str(base / "Resources/runtime/bin/python3.12")
    with tempfile.TemporaryDirectory(prefix="custom-codex-clean-") as tmp:
        env = dict(os.environ)
        for k in list(env):
            if k.startswith(("CODEX", "OPENAI", "XDG_", "QT_", "PYTHON", "CUSTOM_CODEX")) or k in (
                "LD_LIBRARY_PATH", "WAYLAND_DISPLAY", "AT_SPI_BUS_ADDRESS"):
                env.pop(k)
        env.update(HOME=tmp, PATH="/usr/bin:/bin", QT_QPA_PLATFORM="xcb", XDG_RUNTIME_DIR=tmp,
                   XDG_CONFIG_HOME=tmp + "/.config", XDG_STATE_HOME=tmp + "/.local/state")
        def launch(*args):
            return subprocess.Popen([runner, *args], cwd=tmp, env=env, stderr=subprocess.PIPE, text=True)
        first = launch()
        try:
            lock = Path(tmp) / ".local/state/custom-codex/instance.lock"
            for _ in range(180):
                if first.poll() is not None:
                    raise RuntimeError(first.stderr.read())
                if lock.exists() and (Path(tmp) / ".codex").is_dir():
                    break
                time.sleep(.05)
            assert lock.exists(), "The app failed to acquire its user-scoped lock"
            assert os.path.samefile(expected, f"/proc/{first.pid}/exe")
            assert str(first.pid) == lock.read_text().splitlines()[0]
            assert (Path(tmp) / ".codex").is_dir()
            second = launch()
            try:
                _, error = second.communicate(timeout=12)
                assert second.returncode == 0, error
            finally:
                if second.poll() is None:
                    second.terminate()
                    second.wait()
            time.sleep(.6)
            assert first.poll() is None, "Second launch closed the original process"
            assert not (Path(tmp) / ".local/state/custom-codex/accounts").exists()
            assert not (Path(tmp) / ".codex/auth.json").exists()
            print("Verified empty sign-in, bundled Python and Codex, single instance and no saved account.")
        finally:
            if first.poll() is None:
                first.send_signal(signal.SIGTERM)
            try:
                _, error = first.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                first.kill()
                first.wait()
                raise
            if error:
                print(error[:1200])
        assert first.returncode == 0, first.returncode
        assert not lock.exists()
        print("Normal exit released the lock.")


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())
