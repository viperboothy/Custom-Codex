"""Explicit local Codex metadata operations. Never resume a thread just to sync it."""

from copy import deepcopy
from uuid import uuid4

from accounts import matches
from chat_context import edit_library, library, meta
from codex_bridge import Codex, RpcError, daemon
from inventory import assignment, canonical, indexed_rows
from project_setup import create_named

STALE = "The profile or selection changed. Refresh and review it again."


def guard_profile(ws, profile):
    if (
        ws.closing
        or ws.deleting
        or ws.account_changed
        or ws.settings["profile"] != profile
        or profile not in ws.catalog
        or ws.media
        or ws.active
    ):
        raise ValueError("Wait for active work to finish and check the selected account and profile.")


def tracked(ws, profile, key):
    rows = indexed_rows(profile, ws.catalog[profile], ws.settings, ws.jobs)
    row = next((p for p in rows if p["key"] == key and assignment(p)), None)
    if not row or key in ws.settings["hiddenProjects"]:
        raise ValueError(STALE)
    return row


def linkable(project):
    return [
        t
        for t in project["threads"]
        if t.get("profile", project["profile"]) == project["profile"] and not t.get("archived")
        and not t.get("active") and not t.get("nativeProject", t.get("project"))
    ]


def link_folder(ws, project, request_id=None):
    """Promote a tracked folder without copying files, duplicating tasks or changing paid rules."""
    profile, old = project["profile"], project["key"]
    scope = assignment(project)
    if not project.get("tracked") or len(project["roots"]) != 1:
        raise ValueError("Select an added folder to link.")
    folder = project["roots"][0]
    threads = linkable(project)
    linked = {t["id"] for t in threads}

    def check():
        guard_profile(ws, profile)
        current = tracked(ws, profile, old)
        if (
            assignment(current) != scope
            or current["roots"] != [folder]
            or linkable(current) != threads
            or any(t.get("active") for t in current["threads"])
        ):
            raise ValueError(STALE)

    def commit(data):
        check()
        ident = data["id"]
        key = profile + "/project/" + ident
        next_scope = "project/" + ident
        settings = deepcopy(ws.settings)
        added = settings["addedProjects"][profile]
        added.remove(folder)
        if old in settings["checklists"]:
            settings["checklists"][key] = settings["checklists"].pop(old)
        if old in settings.get("roadmaps", {}):
            settings["roadmaps"][key] = settings["roadmaps"].pop(old)
        if old in settings.get("batchDefaults", {}):
            settings["batchDefaults"][key] = settings["batchDefaults"].pop(old)
        if old in settings.get("briefs", {}):
            settings["briefs"][key] = settings["briefs"].pop(old)
        prefs = settings.get("chatLibrary", {}).get(profile, {})
        for field in ("projects", "queueProjects"):
            entries = prefs.get(field, {})
            if scope in entries:
                entries[next_scope] = entries.pop(scope)
        overrides = settings["threadProjects"].get(profile, {})
        for thread, ref in list(overrides.items()):
            if ref == scope:
                if thread in linked:
                    overrides.pop(thread)
                else:
                    overrides[thread] = ident
        for mapping in settings.get("linkedChatProjects", {}).values():
            for thread, target in list(mapping.items()):
                if target == old:
                    mapping[thread] = key
        jobs = deepcopy(ws.jobs)
        for j in jobs:
            if j.get("queueProject") == old:
                j["queueProject"] = key
            if j.get("sharedChat", {}).get("project") == old:
                j["sharedChat"]["project"] = key
                # A paused shared conversation still needs its reviewed local assignment.
                if j["thread"] and j["state"] != "Done":
                    overrides[j["thread"]] = ident
            if j["profile"] != profile:
                continue
            if j.get("continuous") == old:
                j["continuous"] = key
            if j["folder"] == folder and not j["thread"] and not j.get("projectId"):
                j["projectId"] = ident
        catalog = ws.catalog[profile]
        updated = []
        for t in catalog["threads"]:
            if t["id"] in linked:
                t = dict(t, project=ident, nativeProject=ident)
            elif t.get("project") == scope:
                t = dict(t, project=ident)
            updated.append(t)
        previous = ws.settings, ws.jobs
        ws.settings, ws.jobs = settings, jobs
        try:
            ws.save()
        except Exception:
            ws.settings, ws.jobs = previous
            raise
        ws.catalog[profile] = dict(catalog, projects=[data, *catalog["projects"]], threads=updated)
        ws.threads = [t for t in updated if not t.get("archived") and t.get("cwd")]
        if ws.chat.project == scope or ws.chat.thread in linked:
            ws.chat.project = ident
            ws.chat.forget_payment()
        ws.catalog_revision += 1
        ws.catalog_epoch += 1
        ws.scan.set()
        return key

    return create_named(
        ws, profile, project["name"], folder, request_id or str(uuid4()), check, commit, threads=threads
    )


def pending_edits(ws, profile, thread):
    if not thread:
        return {}
    changes = {}
    title = meta(ws.settings, profile, thread).get("title")
    if title:
        changes["name"] = title
    mapping = ws.settings["threadProjects"].get(profile, {})
    if thread in mapping:
        changes["projectId"] = mapping[thread]
    return changes


def enable_sharing(ws, profile, enabled):
    with ws.lock:
        edit_library(ws, profile, lambda data: data.update(shareEdits=bool(enabled)))
        ws.publish_revision += 1


def native_version(item):
    return (item["cwd"], item["updated"], item["title"], item.get("nativeProject", item.get("project")) or "")


def share_edit(ws, profile, thread, field, report):
    """Publish just this UI change if enabled. Never sweep up pre-existing local labels."""
    with ws.lock:
        if (
            field not in ("name", "projectId")
            or profile != ws.settings["profile"]
            or not library(ws.settings, profile).get("shareEdits")
        ):
            return False
        changes = pending_edits(ws, profile, thread)
        if field not in changes:
            return False
        item = next((t for t in ws.threads if t["id"] == thread), None)
        if not item or (field == "projectId" and changes[field].startswith("folder/")):
            return False
        expected = {field: changes[field]}
        revision = (ws.publish_revision, native_version(item))

    def run():
        try:
            publish_chat(ws, profile, thread, expected, automatic=revision)
            status = "Chat updated in " + profile
        except (ValueError, OSError, RuntimeError):
            status = "Saved locally. Review this chat in Sync before updating Codex."
        try:
            report(profile, status)
        except RuntimeError:
            pass  # The workspace was closed.

    daemon(run)
    return True


def publish_chat(ws, profile, thread, expected, *, automatic=None):
    with ws.publish_lock:
        _publish_chat(ws, profile, thread, expected, automatic)


def _publish_chat(ws, profile, thread, expected, automatic):
    """Push the reviewed local name and explicit assignment, and let later native edits win."""

    def check():
        guard_profile(ws, profile)
        pending = pending_edits(ws, profile, thread)
        if not expected or (not automatic and expected != pending):
            raise ValueError(STALE)
        item = next((t for t in ws.threads if t["id"] == thread), None)
        if not item or item.get("active") or item.get("archived"):
            raise ValueError("Refresh and select a saved, idle chat.")
        if automatic and (
            not library(ws.settings, profile).get("shareEdits")
            or automatic != (ws.publish_revision, native_version(item))
            or any(pending.get(k) != v for k, v in expected.items())
        ):
            raise ValueError(STALE)
        if any(
            j["profile"] == profile and j["thread"] == thread and j["state"] not in ("Done", "Failed")
            for j in ws.jobs
        ):
            raise ValueError("Wait for the linked queue task to finish before updating Codex.")
        if expected.get("projectId", "").startswith("folder/"):
            raise ValueError("Link the added folder to Codex first.")
        if expected.get("projectId"):
            tracked(ws, profile, profile + "/project/" + expected["projectId"])
        return item

    with ws.lock:
        item = check()
    client = None
    try:
        client = Codex(profile)
        client.initialize(inventory=True)
        if ws.owner and not matches(client, ws.owner):
            raise ValueError(STALE)
        found = next((t for t in client.threads() if t["id"] == thread), None)
        if (
            not found
            or found["active"]
            or canonical(found["cwd"]) != item["cwd"]
            or found["updated"] != item["updated"]
            or found["title"].split() != item["title"].split()
            or (found.get("project") or "") != (item.get("nativeProject", item.get("project")) or "")
        ):
            raise ValueError("The conversation changed in Codex. Refresh and review the new version first.")
        with ws.lock:
            if check() != item:
                raise ValueError(STALE)
        if "projectId" in expected:
            new = expected["projectId"]
            result = client.call("thread/metadata/update", dict(threadId=thread, projectId=new))["thread"]
            if result["id"] != thread or (result.get("projectId") or "") != new:
                raise ValueError("Codex could not confirm the project. Refresh before trying again.")
        if "name" in expected:
            client.call("thread/name/set", dict(threadId=thread, name=expected["name"]))
        with ws.lock:
            check()
            previous = ws.settings
            ws.settings = deepcopy(previous)
            if "name" in expected:
                ws.settings["chatLibrary"][profile]["chats"][thread].pop("title", None)
            if "projectId" in expected:
                ws.settings["threadProjects"][profile].pop(thread, None)
                ws.settings.get("codexUnlinks", {}).get(profile, {}).pop(thread, None)
            if "projectId" in expected and not expected["projectId"]:
                # An explicit unlink still suppresses automatic matching by working folder.
                ws.settings.setdefault("codexUnlinks", {}).setdefault(profile, {})[thread] = True
            try:
                ws.save()
            except Exception:
                ws.settings = previous
                raise

            def change(t):
                if t["id"] != thread:
                    return t
                t = dict(t)
                if "name" in expected:
                    t["title"] = expected["name"]
                if "projectId" in expected:
                    t["project"] = t["nativeProject"] = expected["projectId"]
                return t

            catalog = ws.catalog[profile]
            ws.catalog[profile] = dict(catalog, threads=[change(t) for t in catalog["threads"]])
            ws.threads = [change(t) for t in ws.threads]
            if ws.chat.thread == thread and "name" in expected:
                ws.chat.title = expected["name"]
            ws.catalog_revision += 1
            ws.catalog_epoch += 1
    except (RpcError, OSError, KeyError, TypeError):
        raise ValueError("Codex could not confirm all edits. Refresh before trying again.") from None
    finally:
        if client:
            client.close()
        ws.scan.set()
