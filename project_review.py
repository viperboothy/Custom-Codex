"""Local project evidence. Model turn state and project completion are different facts."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import tomllib
import warnings

from locations import STATE
from project_history import contents, scan, SECRET
from web_preview import root_path

PARTIAL = "Partially completed"
TESTING = "Awaiting testing"
APPROVAL = "Awaiting approval"
BLOCKED = "Blocked"
DONE = "Completed"
REVIEW = (PARTIAL,TESTING,APPROVAL,BLOCKED)
MAX_TEXT = 512*1024
MAX_ITEMS = 500
MAX_CANDIDATES = 12
LIST = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\[([xX ])\]\s+(.+)$")
FENCE = re.compile(r"^\s*(\x60{3,}|~{3,})")
MARK = re.compile(r"(?i)^(?:roadmap|progress|checklist|to[-_ ]?do|tasks?|plan|milestones?|development|readme)"
                  r"(?:[ _.+-][a-z0-9_. +\-]{0,70})?\.(?:md|txt)$")
OWNER = re.compile(r"\b(?:approv\w*|owner|permission|consent|licen[cs]\w*|publish\w*|distribut\w*|signing|"
                   r"production|administrator|privileged|independent review|authori[sz]\w*|operator|deploy\w*)\b",re.I)
HANDS = re.compile(r"\b(?:manual(?:ly)?|hand[s-]+on|physical|hardware|native|on[- ]device|actual|real|"
                   r"reboot|cold boot|steamOS|USB|LCD|DIMMs?|GPU|AM[45]|BIOS|PWM|sensor|controller|"
                   r"calibrat\w*|firmware|device response|gaming|games?|gamepad|test centre|acceptance|operator|"
                   r"supervis\w*|smoke test|awaiting test\w*|pending test\w*)\b",re.I)
BLOCK = re.compile(r"(?i)\b(?:blocked(?:\s+(?:on|by|until|pending))?|on hold|cannot proceed|do not start)\b")
SUMMARY = re.compile(r"(?im)^(?:#{1,5}\s*)?(?:(?:release|project|work|build|status)\s*(?::|is|remains|=)?\s*)?"
                     r"(blocked|on hold|awaiting (?:approval|testing)|pending (?:approval|testing))\b")


@dataclass(frozen=True)
class Item:
    step: str
    done: bool
    gate: str = ""
    line: int = 0


@dataclass(frozen=True)
class Record:
    name: str
    items: tuple = ()
    digest: str = ""
    gate: str = ""
    issue: str = ""
    context: str = ""

    @property
    def pending(self):
        return tuple(i for i in self.items if not i.done)

    @property
    def status(self):
        if self.issue or self.gate==BLOCKED:
            return BLOCKED
        if self.gate:
            return self.gate
        pending = self.pending
        if not pending:
            return DONE if self.items else ""
        if all(i.gate for i in pending):
            if any(i.gate==BLOCKED for i in pending):
                return BLOCKED
            return APPROVAL if any(i.gate==APPROVAL for i in pending) else TESTING
        return PARTIAL if len(pending)<len(self.items) else "Work left"


def gate(text):
    if BLOCK.search(text):
        return BLOCKED
    if OWNER.search(text):
        return APPROVAL
    if HANDS.search(text):
        return TESTING
    return ""


def read_list(name,raw):
    if len(raw)>MAX_TEXT or b"\0" in raw or SECRET.search(raw):
        raise ValueError("Checklist is too large, binary or private.")
    text = raw.decode("utf-8-sig")
    items, header, section, fence, comment = [], [], "", "", False
    for number,line in enumerate(text.splitlines(),1):
        boundary = FENCE.match(line)
        if fence:
            if boundary and boundary[1].startswith(fence) and not line[boundary.end():].strip():
                fence=""
            continue
        if boundary:
            fence=boundary[1]
            continue
        if comment:
            if "-->" in line:
                comment=False
            continue
        if "<!--" in line:
            comment="-->" not in line.split("<!--",1)[1]
            line=line.split("<!--",1)[0]
        if line.lstrip().startswith("#"):
            section = line.lstrip("# \t")[:180]
        m = LIST.fullmatch(line)
        if m:
            step = " ".join(m[2].split())
            if not step:
                continue
            if not step.isprintable() or len(items)>=MAX_ITEMS or len(step)>1800:
                raise ValueError("Large or unreadable checklist. Review it in the project.")
            done=m[1].lower()=="x"
            mark=gate(section+" "+step)
            if len(step)>500:
                mark=BLOCKED
            items.append(Item(step,done,"" if done else mark,number))
        elif not items and len(header)<20 and line.strip():
            header.append(line.replace("*","").strip())
    # Treat an explicit current status as evidence. Dates in an old work log are not current status.
    headings = re.sub(r"(?<=\.)\s+", "\n", "\n".join(header))
    match = SUMMARY.search(headings)
    status=gate(match[1]) if match else ""
    context = " ".join(headings[match.start():].split("\n", 1)[0].lstrip("# ").split())[:240] if match else ""
    return Record(name,tuple(items),hashlib.sha256(raw).hexdigest(),status,
                  context=context if context.isprintable() else "")


def precedence(name):
    stem=name.rsplit(".",1)[0].lower()
    return (next((i for i,s in enumerate(("progress","checklist","todo","to-do","to_do","tasks","roadmap",
                                         "plan","milestone","development","readme")) if s in stem),12),stem)


def inspect_folder(folder):
    """Read one authoritative checklist with a deterministic preference for progress records."""
    try:
        root=root_path(folder)
        if root.is_relative_to(STATE.resolve()):
            return Record("")
        names=[]
        with os.scandir(root) as listing:
            for n,entry in enumerate(listing):
                if n>=8000:
                    return Record("",issue="Large folder. Review the project checklist manually.")
                if MARK.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
                    names.append(entry.name)
        for name in sorted(names,key=precedence)[:MAX_CANDIDATES]:
            try:
                if (root/name).stat().st_size>MAX_TEXT:
                    raise ValueError
                value = contents(root,name)
                if value is None:
                    continue
                record=read_list(name,value[0])
                if record.items or record.gate:
                    return record
            except (ValueError,OSError,UnicodeError):
                if precedence(name)[0]<9:
                    return Record(name,issue="Checklist unavailable or excluded. Review the project file.")
        return Record("")
    except (ValueError,RuntimeError,OSError):
        return Record("",issue="Project folder is unavailable.")


def tracked_record(project=None, job=None):
    """Use explicit evidence when a folder lacks a readable file checklist."""
    candidates=[]
    if project and project.get("manual"):
        candidates.append(("My checklist",project["manual"]))
    if job:
        candidates.extend([("Task plan",job.get("plan")),("Approved work",job.get("approved"))])
    for label,steps in candidates:
        if steps:
            return Record(label,tuple(Item(s["step"],s["status"]=="completed",gate(s["step"])) for s in steps))
    for label,steps in (project or {}).get("evidence",()):
        if label in ("Task plan","Latest reply","Codex goals") and steps:
            return Record(label,tuple(Item(t,d,gate(t)) for t,d in steps))
    return Record("")


def summaries(p, reports):
    """Attach file evidence to a new dashboard row. Never change queued jobs or saved checklists."""
    records={f:reports[f] for f in dict.fromkeys(p["folders"]) if f in reports and reports[f].status}
    p["diskReviews"]=records
    if not records:
        if (not p.get("inProgress") and not any(j["state"]!="Done" for j in p["jobs"])
                and p["status"] in ("To do","Checklist complete","Queue complete","Goals complete")):
            known=tracked_record(p)
            if known.status and known.status!="Work left":
                p["status"]=PARTIAL if known.status==DONE and p["remaining"] else known.status
        return
    statuses={rec.status for rec in records.values()}
    status = next((s for s in (BLOCKED,PARTIAL,"Work left",APPROVAL,TESTING) if s in statuses), DONE)
    p["checklistStatus"] = status
    p["checklistDetail"] = ""
    done=total=0
    pending=[]
    extra=[]
    for folder,rec in records.items():
        tag = (Path(folder).name+" / " if len(records)>1 else "")+rec.name
        issue = rec.issue or rec.context or rec.gate
        if issue:
            pending.append(" · ".join(filter(None,(tag, issue))))
        if rec.status == status and not p["checklistDetail"]:
            specific = issue or next((i.step for i in rec.pending if i.gate == status), "")
            if specific:
                p["checklistDetail"] = " · ".join(filter(None, (tag, specific)))
        if rec.items:
            entries=[(i.step,i.done) for i in rec.items]
            extra.append((tag,entries))
            pending.extend(i.step for i in rec.pending)
            done+=len(entries)-len(rec.pending)
            total+=len(entries)
    if total:
        offset=int(bool(p["manual"]))
        p["evidence"][offset:offset]=extra
        if not p["manual"] or all(i["status"]=="completed" for i in p["manual"]):
            p["progress"]=(done,total,"Project file" if len(extra)==1 else "Project files")
    p["remaining"]=list(dict.fromkeys([*pending,*p["remaining"]]))
    if p["remaining"]:
        p["next"]=(p["checklistDetail"] or p["remaining"][0])[:220]
    if p.get("inProgress") or any(j["state"]!="Done" for j in p["jobs"]):
        return
    if p["status"] in ("Failed","Interrupted","Limit reached","Blocked","Review"):
        return
    p["status"]=PARTIAL if status == DONE and p["remaining"] else status


def turn_outcome(job, record=None):
    """Compatibility for finished-turn callers. A project record never certifies a task."""
    from task_stats import task_status
    return task_status(job)[0] if job["state"] == "Done" else ""


@dataclass(frozen=True)
class Verification:
    report: str
    failed: bool
    snapshot: str


def verify_files(folder):
    """Parse source and count visible tests without importing or running any project code."""
    root=root_path(folder)
    files,skipped=scan(root,STATE/"local-builds")
    checked=tests=0
    errors=[]
    digest=hashlib.sha256()
    for name,(data,mode) in sorted(files.items()):
        digest.update(hashlib.sha256(name.encode("utf8")).digest()+hashlib.sha256(data).digest())
        path=Path(name)
        ext=path.suffix.lower()
        if ext in (".py",".json",".toml"):
            checked+=1
            try:
                if ext==".py":
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore",SyntaxWarning)
                        compile(data,name,"exec",dont_inherit=True)
                elif ext==".json":
                    json.loads(data)
                else:
                    tomllib.loads(data.decode("utf-8-sig"))
            except (SyntaxError,ValueError,OverflowError,RecursionError,UnicodeError):
                errors.append(name)
        if re.search(r"(^test[_\-.]|[_.-](test|spec)\.)",path.name,re.I):
            tests+=1
    lines = [f"{len(files)} source files read  ·  {skipped} files or folders excluded",
             f"{checked} Python, JSON or TOML files parsed  ·  {len(errors)} errors",
             f"{tests} possible test files  ·  Tests have not run in this check."]
    lines.extend("Could not parse "+name for name in errors[:12])
    if not files:
        lines.append("No supported source files were available.")
    lines.append("These checks cannot prove project completion or replace manual testing.")
    return Verification("\n".join(lines),bool(errors or not files),digest.hexdigest())


def test_args(command, folder):
    from task_control import validate_test
    validate_test(command)
    parts=shlex.split(command)
    tool=parts[0]
    if tool!=Path(tool).name or "\\" in tool or "/" in tool:
        raise ValueError("Choose an installed test runner by name.")
    binary=shutil.which(tool)
    root=root_path(folder)
    if not binary and tool in ("python","python3"):
        binary=sys.executable
        if os.name=="nt":
            binary=str(Path(binary).with_name("python.exe"))
    if (not binary or not Path(binary).is_absolute() or Path(binary).resolve().is_relative_to(root)
            or Path(binary).suffix.lower() in (".bat",".cmd")):
        raise ValueError("Use an installed executable outside the project. Shell scripts need a separate review.")
    return [binary,*parts[1:]]


def run_tests(folder, command, timeout=300):
    """Run only the reviewed command. Untrusted test code requires explicit user consent."""
    args=test_args(command,folder)
    keep={"PATH","LANG","SYSTEMROOT","WINDIR","TMP","TEMP","PATHEXT","PROGRAMFILES","COMSPEC","LC_ALL"}
    env={k:v for k,v in os.environ.items() if k.upper() in keep}
    env.update(PYTHONDONTWRITEBYTECODE="1",PYTHONNOUSERSITE="1",CI="1")
    with tempfile.TemporaryDirectory() as tmp:
        env.update(HOME=tmp,USERPROFILE=tmp,XDG_CONFIG_HOME=tmp,XDG_DATA_HOME=tmp,XDG_CACHE_HOME=tmp)
        try:
            proc=subprocess.Popen(args,cwd=folder,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT,shell=False,start_new_session=os.name!="nt",
                                  creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0)
        except OSError:
            raise ValueError("Could not launch this test runner.") from None
        tail=bytearray()
        def consume():
            with proc.stdout as stream:
                while chunk:=stream.read(16384):
                    tail.extend(chunk)
                    del tail[:-65536]
        reader=threading.Thread(target=consume,daemon=True)
        reader.start()
        try:
            status=proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name=="nt":
                proc.kill()
            else:
                try:
                    os.killpg(proc.pid,signal.SIGKILL)
                except ProcessLookupError:
                    pass
            proc.wait()
            reader.join(2)
            raise ValueError("Test runner timed out. Check the project before retrying.") from None
        reader.join(2)
        if reader.is_alive():
            raise ValueError("A background process is still using the test output. Review it separately.")
        counts=re.findall(rb"(?m)^Ran (\d{1,9}) tests? in ",bytes(tail))
        count=int(counts[-1]) if counts else None
        passed=status==0 and count!=0
        text=("Test command succeeded" if passed else "Test run unconfirmed" if status==0 else "Test command failed")
        text+=f"  ·  exit {status}"
        if count is not None:
            text+=f"  ·  {count} test"+("" if count==1 else "s")
        return passed,text
