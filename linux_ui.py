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
