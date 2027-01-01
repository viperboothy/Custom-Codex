"""Resolve the GTK and accessibility bindings supplied by the Linux desktop."""
from pathlib import Path


def require(name, version):
    import gi
    try:
        gi.require_version(name, version)
    except ValueError:
        # The desktop development runtime mounts the host typelibs separately.
        path = Path('/run/host/usr/lib/girepository-1.0')
        if not (path / f'{name}-{version}.typelib').is_file():
            raise
        gi.require_version('GIRepository', '2.0')
        from gi.repository import GIRepository
        GIRepository.Repository.prepend_search_path(str(path))
        gi.require_version(name, version)


def system_keyboard():
    """Keep the two XKB libraries from the same OS release on X11.

    Older launchers always put their fallback X11 extensions first. On a
    system with a newer XKB core, mixing the fallback X11 keyboard extension
    with the OS core can crash Qt while opening its very first window.
    """
    import ctypes
    import platform
    machine=platform.machine()
    triplet={"x86_64":"x86_64-linux-gnu","aarch64":"aarch64-linux-gnu"}.get(machine,"")
    for path in (Path("/usr/lib")/triplet,Path("/usr/lib64"),Path("/usr/lib")):
        extension=path/"libxkbcommon-x11.so.0"
        if extension.is_file() and (path/"libxkbcommon.so.0").is_file():
            try:
                return ctypes.CDLL(str(extension))
            except OSError:
                continue
    return None
