"""Cross-compile small GUI launchers with Zig 0.14.1."""
import os
import shutil
import subprocess
import sys
from dependencies import HERE, CACHE, TARGETS

zig = os.environ.get("ZIG") or shutil.which("zig")
if not zig:
    raise SystemExit("Set ZIG to the path of the Zig compiler")
out = CACHE / "launchers"
out.mkdir(parents=True, exist_ok=True)
for target in sys.argv[1:] or TARGETS:
    system, arch = target.split("-")
    machine = "aarch64" if arch == "arm64" else "x86_64"
    abi = {"windows": "windows-gnu", "linux": "linux-musl", "macos": "macos.13.0"}[system]
    path = out / (target + (".exe" if system == "windows" else ""))
    flags = {"windows": ["-municode", "-Wl,--subsystem,windows", "windows.rc", "-luser32"],
             "linux": ["-static"], "macos": []}[system]
    cmd = [zig, "cc", "-target", machine + "-" + abi, "-Os", "-s", "launcher.c", *flags, "-o", str(path)]
    subprocess.run(cmd, cwd=HERE, check=True)
    print("Built", path.name, path.stat().st_size, flush=True)
