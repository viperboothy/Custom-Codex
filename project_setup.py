"""Create named Codex projects and commit their local setup with one workspace save."""

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import os
import re
from uuid import uuid4

from accounts import matches
from codex_bridge import Codex, RpcError
from inventory import canonical, clean_text
from routing import FALLBACKS, PRIORITIES, project_rule
from workspace import project_folder


def destination(name, directory, create):
    name = name.strip()
    if not name or len(name) > 90 or not name.isprintable():
        raise ValueError("Enter a project name of up to 90 characters.")
    if create and (
        name in (".", "..")
        or re.search(r'[<>:"/\\|?*]', name)
        or name.endswith(".")
        or re.fullmatch(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", name)
    ):
        raise ValueError("Use a single folder name without slashes, reserved names or special path characters.")
    path = Path(directory.strip()).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("Choose an existing location using Browse.")
    path = path.resolve()
    if create:
        path = path / name
        if path.exists() or path.is_symlink():
            raise ValueError("That folder already exists. Choose Use existing folder or change the name.")
    else:
        path = Path(project_folder(path))
    return str(path)


def steps_from_text(text):
    items = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        item = re.fullmatch(r"(?:[-*+] |\d+[.)] )?\[([xX ])\]\s*(.*)", line)
        step = (item[2] if item else line).strip()
        if len(items) == 200 or not 1 <= len(step) <= 500 or "\x00" in step:
            raise ValueError("Use up to 200 checklist items, each containing 1–500 characters.")
        items.append(dict(step=step, status="completed" if item and item[1].lower() == "x" else "pending"))
    return items


def check_roots(projects, folder):
    for project in projects:
        if any(
            os.path.normcase(canonical(root.get("path"))) == os.path.normcase(folder)
            for root in project.get("roots", [])
        ):
            raise ValueError(
                "This folder already belongs to “"
                + clean_text(project["name"], 90)
                + "”. Open it in Projects or choose a different folder."
            )


def review_state(ws, profile, folder):
    settings = ws.settings
    rule = project_rule(settings, profile, folder)
    return (
        rule["priority"],
        rule["fallback"],
        settings["reserve"],
        settings["enabled"],
        settings["apiModel"],
        settings["budget"],
        ws.key_revision,
    )


@dataclass(frozen=True)
class ProjectPlan:
    profile: str
    name: str
    folder: str
    create_folder: bool
    priority: str = "Normal"
    fallback: str = "never"
    chat: bool = True
    draft: str = ""
    checklist: str = ""
    queue: str = "none"
    prompt: str = ""
    model: str = ""
    effort: str = ""
    webCheck: str = ""
    checkpoint: bool = False
    limitPercent: int = 0
    limitTokens: int = 0
    limitUSD: float = 0
    speed: str = ""

    def validate(self, ws, expected, *, created=False):
        if (
            ws.closing
            or ws.account_changed
            or self.profile != ws.settings["profile"]
            or self.profile not in ws.catalog
        ):
            raise ValueError("The active profile changed. Reopen New project.")
        if ws.deleting or (self.chat and (ws.chat.busy or ws.media)):
            raise ValueError("Finish the active reply, media request or deletion before opening a new chat.")
        if expected != review_state(ws, self.profile, self.folder):
            raise ValueError("Queue or billing settings changed. Go back and review the project again.")
        base = Path(self.folder).parent if self.create_folder else self.folder
        if not created:
            if destination(self.name, str(base), self.create_folder) != self.folder:
                raise ValueError("The project location changed. Choose the folder again.")
        elif project_folder(self.folder) != self.folder:
            raise ValueError("The project folder moved. Refresh Projects.")
        if self.folder == ws.scratch():
            raise ValueError("Choose a project folder outside the personal chat folder.")
        check_roots(ws.catalog[self.profile]["projects"], self.folder)
        if self.folder in ws.settings.get("addedProjects", {}).get(self.profile, []):
            raise ValueError(
                "This is already an added project. Choose it in Projects or use Sync to link it to Codex."
            )
        if any(
            j["profile"] == self.profile and j["folder"] == self.folder and j["state"] not in ("Done", "Failed")
            for j in ws.jobs
        ):
            raise ValueError(
                "This folder has pending queue work. Choose another folder or finish those tasks first."
            )
        if self.priority not in PRIORITIES or self.fallback not in FALLBACKS:
            raise ValueError("Choose priority and folder allowance.")
        if self.queue not in ("none", "manual", "auto", "continuous"):
            raise ValueError("Choose when the first task should run.")
        if len(self.draft) > 30000 or "\x00" in self.draft:
            raise ValueError("Use up to 30,000 characters for the chat draft.")
        steps = steps_from_text(self.checklist)
        if self.queue == "continuous" and not any(i["status"] == "pending" for i in steps):
            raise ValueError("Go back to Chat & checklist and add at least one unfinished item.")
        if self.queue != "none":
            from run_checks import options
            import task_limits
            task_limits.values(vars(self))
            options(self.webCheck,self.checkpoint)
            if not 1 <= len(self.prompt.strip()) <= 30000 or "\x00" in self.prompt:
                raise ValueError("Enter a queue task of up to 30,000 characters.")
            if self.fallback != "api_only":
                ws.model_choice(self.model, self.effort, self.speed)
        return steps


def _publish(ws, plan, data, expected):
    """The scheduler must see either all of the approved local changes or none."""
    profile, folder = plan.profile, plan.folder
    steps = plan.validate(ws, expected, created=True)
    old = ws.settings, ws.jobs, ws.events, ws.catalog[profile], ws.refresh
    ws.settings, ws.jobs, ws.events = deepcopy(ws.settings), list(ws.jobs), list(ws.events)
    key = profile + "/project/" + data["id"]
    job = None
    try:
        catalog = ws.catalog[profile]
        ws.catalog[profile] = dict(catalog, projects=[data, *catalog["projects"]])
        ws.set_project(profile, folder, plan.priority, plan.fallback, record=False)
        if steps:
            ws.settings["checklists"][key] = steps
        if plan.queue != "none":
            job = ws.prepare_job(
                dict(
                    profile=profile,
                    folder=folder,
                    projectKey=key,
                    queueProject=key,
                    limitPercent=plan.limitPercent, limitTokens=plan.limitTokens, limitUSD=plan.limitUSD,
                    title=plan.name,
                    prompt=plan.prompt,
                    auto=plan.queue != "manual",
                    pc=False, webCheck=plan.webCheck, checkpoint=plan.checkpoint,
                    model=plan.model,
                    effort=plan.effort,
                    speed=plan.speed,
                    payment="project",
                    continuous=key if plan.queue == "continuous" else None,
                    approved=steps,
                )
            )
            ws.jobs.append(job)
        ws.record(job, "Queued" if job else "Project created", job["prompt"] if job else plan.name)
    except Exception:
        ws.settings, ws.jobs, ws.events, ws.catalog[profile], ws.refresh = old
        raise
    ws.catalog_epoch += 1
    ws.catalog_revision += 1
    ws.scan.set()
    ws.wake.set()
    return key, job["id"] if job else ""


def create_named(ws, profile, name, folder, request_id, guard, commit, *, create_folder=False, threads=()):
    """Recheck identity and roots against the actual client. Never run a model to create a project."""
    client = None
    made = None
    requested = False
    try:
        with ws.lock:
            guard()
        client = Codex(profile)
        client.initialize(inventory=True)
        if ws.owner and not matches(client, ws.owner):
            raise ValueError("Codex is signed in to a different account. Reconnect before creating a project.")
        check_roots(client.projects(), folder)
        if threads:
            available = {t["id"]: t for t in client.threads()}
            for thread in threads:
                item = available.get(thread["id"])
                if (
                    not item
                    or item["active"]
                    or item.get("project")
                    or canonical(item["cwd"]) != thread["cwd"]
                    or item["updated"] != thread["updated"]
                ):
                    raise ValueError(
                        "The selected chats changed or belong to another project. Refresh before linking."
                    )
        with ws.lock:
            guard()
            path = Path(folder)
            if create_folder:
                path.mkdir(mode=0o700)
                made = path.stat()
            if project_folder(folder) != folder:
                raise ValueError("The folder changed. Select its location again.")
        requested = True
        params = dict(name=name, roots=[dict(path=folder)], idempotencyKey=request_id)
        if threads:
            params["threads"] = [t["id"] for t in threads]
        project = client.call("project/import" if threads else "project/create", params)["project"]
        if (
            not isinstance(project.get("id"), str)
            or not project["id"]
            or project["id"].startswith("folder/")
            or [canonical(r.get("path")) for r in project["roots"]] != [folder]
            or clean_text(name) != clean_text(project["name"])
        ):
            raise ValueError("The returned project differs from the reviewed folder.")
        if ws.owner and not matches(client, ws.owner):
            raise ValueError("The Codex account changed during setup.")
        with ws.lock:
            return commit(project)
    except (OSError, RpcError, KeyError, ValueError, TypeError, RuntimeError) as exc:
        if requested:
            ws.scan.set()
            raise ValueError(
                "Codex may have created the project. No new queue task or folder permissions were saved. "
                "Refresh Projects before retrying. " + (str(exc) if isinstance(exc, ValueError) else "")
            ) from None
        if isinstance(exc, ValueError):
            raise
        raise ValueError(
            "Could not open the selected folder or Codex profile. Check access and refresh Projects."
        ) from None
    finally:
        if made and not requested:
            try:
                if not path.is_symlink() and os.path.samestat(path.stat(), made):
                    path.rmdir()  # Only our own still-empty directory.
            except OSError:
                pass
        if client:
            client.close()


def create_project(ws, plan, expected, request_id=None):
    return create_named(
        ws,
        plan.profile,
        plan.name,
        plan.folder,
        request_id or str(uuid4()),
        lambda: plan.validate(ws, expected),
        lambda data: _publish(ws, plan, data, expected),
        create_folder=plan.create_folder,
    )
