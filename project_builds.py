"""Package reviewed local outputs. Immutable builds never overwrite a development tree."""
from pathlib import Path
import hashlib
import os
import shutil
import stat
import sys
import tempfile
import threading

import build_launcher as launcher
from locations import STATE, atomic_json

GUARD = threading.RLock()
MANIFEST = "custom-codex-preview.json"
LIMIT = 3 * 1024 ** 3
MAX_FILES = 12000
PRIVATE = {"auth.json","credentials.json","secrets.json","session.json","workspace.json","verified.zip",
           "release.ed25519","id_rsa","id_ed25519","vault.ccv","config.toml"}


def storage(folder):
    path = str(Path(folder).resolve())
    return STATE/"local-builds"/hashlib.sha256(os.fsencode(os.path.normcase(path))).hexdigest()[:28]


def regular(base, rel):
    p = base
    for part in launcher.safe_name(rel).parts:
        p = p/part
        if p.is_symlink() or getattr(p,"is_junction",lambda:False)():
            raise ValueError("Use a build without links or redirected folders.")
    if not p.resolve().is_relative_to(base):
        raise ValueError("Build files must be inside the selected output.")
    return p


def title(value):
    if not isinstance(value,str) or not value.strip() or len(value)>92 or not value.isprintable():
        raise ValueError("Use a short application name.")
    return value.strip()


def describe(folder, executable=None):
    project = Path(folder).resolve(strict=True)
    if not project.is_dir() or project==Path(project.anchor):
        raise ValueError("Choose a project folder.")
    if executable:
        file = Path(executable).absolute()
        if not file.is_relative_to(project) or file.parent==project:
            raise ValueError("Choose an executable in a dedicated build subfolder, such as dist/MyApp.")
        file = regular(project,file.relative_to(project).as_posix())
        if not file.is_file() or (os.name=='nt' and file.suffix.lower()!='.exe') or (
                os.name!='nt' and not os.access(file,os.X_OK)):
            raise ValueError("Choose a built, launchable program inside its own output folder.")
        if any(p.lower() in ('node_modules','venv','__pycache__') for p in file.relative_to(project).parts):
            raise ValueError("Choose the built app, outside dependency and cache directories.")
        return dict(kind="portable",name=title(file.stem),source=file.parent.relative_to(project).as_posix(),
                    entry=file.name)
    data = launcher.read_json(project/MANIFEST, 256*1024)
    if (data.get("format")!=1 or data.get("kind") not in ("python-demo","portable")
            or not isinstance(data.get("files"),list) or not 1<=len(data["files"])<=MAX_FILES):
        raise ValueError("The preview manifest needs a name, kind, source, entry and file list.")
    base = regular(project,data.get("source"))
    if not base.is_dir():
        raise ValueError("The declared output folder is unavailable.")
    title(data.get("name"))
    for name in data["files"]:
        launcher.safe_name(name)
    if data.get("entry") not in data["files"] or (data['kind']=='python-demo' and not data['entry'].endswith('.py')):
        raise ValueError("Include the correct entry point in the file list.")
    return {k:data[k] for k in ("name","kind","source","entry","files")}


def copy_output(base, dest, descriptor):
    hashes = {}
    seen = set()
    size = 0
    def iterate():
        if 'files' in descriptor:
            yield from descriptor['files']
            return
        def fail(error):
            raise error
        count = 0
        for directory, dirs, names in os.walk(base,onerror=fail):
            for d in dirs:
                count+=1
                if count>MAX_FILES or d in ('node_modules','__pycache__','venv'):
                    raise ValueError("Use a clean, self-contained application output directory.")
                regular(base,(Path(directory)/d).relative_to(base).as_posix())
            for name in names:
                yield (Path(directory)/name).relative_to(base).as_posix()
    for rel in iterate():
        src=regular(base,rel)
        if (src.name.lower() in PRIVATE or src.suffix.lower() in ('.pem','.key','.pfx','.p12','.env','.kdbx')
                or rel.casefold() in seen or len(seen)>=MAX_FILES):
            raise ValueError("The build includes a private, duplicate or unsupported file. Use a clean output.")
        seen.add(rel.casefold())
        before=src.stat()
        if not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or before.st_size+size>LIMIT:
            raise ValueError("Use regular files totalling at most 3 GiB.")
        target=dest/rel
        target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        sha=hashlib.sha256()
        with src.open("rb") as reader,target.open("xb") as writer:
            while block:=reader.read(1024*1024):
                size+=len(block)
                if size>LIMIT:
                    raise ValueError("This build is too large.")
                sha.update(block)
                writer.write(block)
        after=src.stat()
        if (before.st_ino,before.st_size,before.st_mtime_ns)!=(after.st_ino,after.st_size,after.st_mtime_ns):
            raise ValueError("A file changed during preparation. Build again when the project is idle.")
        target.chmod(0o700 if before.st_mode & 0o111 else 0o600)
        hashes[rel]=sha.hexdigest()
    entry=dest/descriptor['entry']
    if not entry.is_file() or (descriptor['kind']=='portable' and (
            (os.name=='nt' and entry.suffix.lower()!='.exe') or
            (os.name!='nt' and not os.access(entry,os.X_OK)))):
        raise ValueError("The build is missing a launchable program.")
    return hashes,size


def prepare(folder, descriptor):
    """Create a separate local build. Never run a repository-defined build command."""
    with GUARD:
        project = Path(folder).resolve(strict=True)
        root = storage(project)
        source = regular(project,descriptor.get("source"))
        entry = regular(source,descriptor.get('entry'))
        if (not source.is_dir() or not entry.is_file() or root.resolve().is_relative_to(source)
                or descriptor!=describe(project, None if 'files' in descriptor else entry)):
            raise ValueError("Project output changed. Review the file selection again.")
        if root.is_symlink() or root.parent.is_symlink():
            raise ValueError("Local build storage cannot be a link.")
        root.mkdir(mode=0o700,parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            path=Path(tmp)/"build"
            files=path/"files"
            files.mkdir(parents=True)
            hashes,size=copy_output(source,files,descriptor)
            record=dict(name=title(descriptor['name']),kind=descriptor['kind'],entry=descriptor['entry'],
                        hashes=hashes,size=size,source=descriptor['source'])
            version=launcher.revision(record)
            atomic_json(path/"build.json",record)
            if not (root/version).exists():
                path.rename(root/version)
            launcher.checked(root,version)
            state=launcher.pointers(root)
            state['prepared']=version
            atomic_json(root/"versions.json",state)
        return version,record


def activate(folder, expected, rollback=False):
    with GUARD:
        root=storage(folder)
        state=launcher.pointers(root)
        key='previous' if rollback else 'prepared'
        if state!=expected or not state.get(key):
            raise ValueError("The selected build changed. Review it again.")
        target=state[key]
        record,entry=launcher.checked(root,target)
        current=state.get('current')
        if current==target:
            raise ValueError("That build is already installed.")
        if current:
            state['previous']=current
        state['current']=target
        # Install a fixed, reviewable launcher separately from all project files.
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            boot=Path(tmp)/'launch.py'
            shutil.copyfile(launcher.__file__,boot)
            boot.chmod(0o600)
            os.replace(boot,root/'launch.py')
        atomic_json(root/"versions.json",state)
        return record


def describe_versions(folder):
    root=storage(folder)
    state=launcher.pointers(root)
    records={}
    for key,version in state.items():
        path=root/version/'build.json'
        if root.is_symlink() or path.parent.is_symlink():
            raise ValueError("Invalid local version folder.")
        record=launcher.read_json(path,8*1024*1024)
        if version!=launcher.revision(record):
            raise ValueError("A build record has changed.")
        records[key]=record
    return state,records


def linux_shortcut(folder, path):
    root=storage(folder)
    record,entry=launcher.checked(root, launcher.pointers(root).get("current"))
    def quote(p):
        return '"' + str(p).replace('\\','\\\\').replace('"','\\"').replace('$','\\$').replace('`','\\`').replace('%','%%') + '"'
    if any(not str(p).isprintable() for p in (sys.executable,root)):
        raise ValueError("Use paths without line breaks for shortcuts.")
    name=title(record['name']).replace(chr(92),chr(92)*2)
    icon=entry.parent/"icon.svg"
    command=quote(sys.executable)+" -I -B "+quote(root/'launch.py')
    data=("[Desktop Entry]\nVersion=1.0\nType=Application\nName="+name+"\nComment=Local testing build managed by Custom Codex\n"
          "Exec="+command+"\nIcon="+(str(icon) if icon.is_file() else "applications-development")+
          "\nTerminal=false\nStartupNotify=false\nCategories=Development;\nX-CustomCodex-Project="+root.name+"\n")
    path=Path(path)
    if path.is_symlink() or (path.exists() and ("X-CustomCodex-Project="+root.name+"\n") not in path.read_text()):
        raise ValueError("Choose a new shortcut name to preserve your existing launcher.")
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        f=Path(tmp)/'item.desktop'
        f.write_text(data)
        f.chmod(0o700)
        os.replace(f,path)
    return path
