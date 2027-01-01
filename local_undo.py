"""Session-only undo for non-destructive changes. Never run restored work."""
from copy import deepcopy

from chat_context import meta, organize
from inventory import indexed_rows, assignment
from routing import PENDING
import shared_chat
from task_stats import durations

STALE = "The item has changed since that action. Review its current state."


class Undo:
    def __init__(self, page):
        self.page = page
        self.ws = page.ws
        self.history = []

    def add(self, label, action, thread=None):
        self.history.append((self.ws.settings["profile"], label, action, thread))
        del self.history[:-10]
        self.page.home.note(label + " · Tools → Undo last action")

    def forget(self, profile, threads):
        self.history[:] = [entry for entry in self.history if entry[0] != profile or entry[3] not in threads]

    def apply(self):
        ws = self.ws
        if not self.history:
            raise ValueError("There is no recent reversible action.")
        profile, label, fn, _ = self.history[-1]
        with ws.lock:
            if (ws.account_changed or ws.closing or ws.maintenance or ws.deleting
                    or profile != ws.settings["profile"]):
                raise ValueError("Wait for maintenance to finish or return to the original profile.")
            try:
                fn()
            except ValueError as exc:
                if str(exc) == STALE:
                    self.history.pop()
                raise
            self.history.pop()
        self.page.home.refresh()
        self.page.home.note("Undone · " + label)

    def draft(self):
        page = self.page
        key = page.last_draft
        text, files = page.prompt.toPlainText(), list(page.files)
        if not text and not files:
            return

        def restore():
            if page.last_draft != key or page.prompt.toPlainText() or page.files or self.ws.chat.busy:
                raise ValueError("Open the original conversation with an empty composer to recover this draft.")
            page.prompt.setPlainText(text)
            page.files = files
            page.files_changed()
            page.prompt.setFocus()
        self.add("Discarded draft", restore, key)

    def archived(self, profile, thread, value):
        def restore():
            if bool(meta(self.ws.settings, profile, thread).get("archived")) != value:
                raise ValueError(STALE)
            organize(self.ws, profile, thread, archived=not value)
        self.add("Archived chat" if value else "Restored chat", restore, thread)

    def assignment(self, profile, thread, job_id=None):
        """Remember only the local metadata. Never copy a whole job or an approval."""
        ws = self.ws
        with ws.lock:
            keys = ("threadProjects", "linkedChatProjects", "codexUnlinks")
            links = {key: ws.settings.get(key,{}).get(profile,{}).get(thread) for key in keys}
            job = next((j for j in ws.jobs if j["id"] == job_id), None)
            reference = (job.get("queueProject"), job["runs"]) if job else None
            selected = next((t for t in ws.catalog.get(profile, {}).get("threads", []) if t["id"] == thread), {})
            native = selected.get("nativeProject", selected.get("project")) or ""
            return links, reference, native

    def moved_chat(self, profile, thread, before, job_id=None):
        ws = self.ws
        expected = self.assignment(profile, thread, job_id)
        if before == expected:
            return
        def restore():
            if self.assignment(profile, thread, job_id) != expected:
                raise ValueError(STALE)
            if thread and (ws.chat.busy and ws.chat.thread == thread or
                    any(r.job.get("thread") == thread and r.job["profile"] == profile for r in ws.runs)):
                raise ValueError("Wait until this conversation is idle to undo the assignment.")
            links, reference, native = before
            job = next((j for j in ws.jobs if j["id"] == job_id), None)
            if shared_chat.reserved(ws, profile, thread) or (job and job.get("sharedChat") and job["state"] != "Done"):
                raise ValueError(STALE)
            if job_id and (not job or reference is None or job.get("thread") != thread or job.get("boardTask")):
                raise ValueError(STALE)
            if thread and not any(t["id"] == thread for t in ws.visible_threads()) and ws.chat.thread != thread:
                raise ValueError(STALE)
            original = ws.settings
            ws.settings = deepcopy(original)
            if thread:
                for field, value in links.items():
                    if value is None:
                        ws.settings.get(field,{}).get(profile,{}).pop(thread, None)
                    else:
                        ws.settings.setdefault(field,{}).setdefault(profile,{})[thread] = value
            def assign(value):
                if value is None:
                    job.pop("queueProject", None)
                else:
                    job["queueProject"] = value
            if job:
                assign(reference[0])
            try:
                ws.save()
            except Exception:
                ws.settings = original
                if job:
                    assign(expected[1][0])
                raise
            if thread:
                project = links["threadProjects"]
                project = native if project is None else project
                def reset(items):
                    return [dict(t, project=project) if t["id"] == thread else t for t in items]
                catalog = ws.catalog[profile]
                ws.catalog[profile] = dict(catalog, threads=reset(catalog["threads"]))
                ws.threads = reset(ws.threads)
                if ws.chat.thread == thread:
                    ws.chat.forget_payment()
                    rows = indexed_rows(profile, ws.catalog[profile], ws.settings, ws.jobs)
                    implied = next((assignment(row) for row in rows
                                    if any(t["id"] == thread for t in row["threads"])), project)
                    ws.chat.project = "" if links["linkedChatProjects"] else implied
            ws.publish_revision += 1
            ws.catalog_revision += 1
        self.add("Changed local assignment", restore, thread)

    def queue(self, operation, ident):
        ws = self.ws
        with ws.lock:
            before = [(j["id"], j["runs"]) for j in ws.jobs]
            job = next((j for j in ws.jobs if j["id"] == ident), None)
            removable = (job and job["state"] in (*PENDING, "Paused", "Staged") and
                         not job.get("boardTask") and job["profile"] == ws.settings["profile"])
            saved = deepcopy(job) if operation == "remove" and removable else None
            if saved and saved.pop("queuedAt", None):
                saved["waitingSeconds"] = durations(job)[1]
            ws.change(dict(op=operation, id=ident))
            after = [(j["id"], j["runs"]) for j in ws.jobs]
        if before != after and (saved or operation in ("up", "down")):
            def restore():
                if after != [(j["id"], j["runs"]) for j in ws.jobs]:
                    raise ValueError(STALE)
                old = list(ws.jobs)
                items = {j["id"]: j for j in ws.jobs}
                if saved:
                    if (saved.get("thread") and any(j.get("thread") == saved["thread"] and
                            j["profile"] == saved["profile"] and j["state"] not in ("Done", "Failed")
                            for j in ws.jobs)):
                        raise ValueError(STALE)
                    if saved.get("thread") and not any(t["id"] == saved["thread"] for t in ws.visible_threads()):
                        raise ValueError("The original chat is unavailable. Refresh it first.")
                    # Approval is required again for any start. Do not restore desktop access.
                    items[ident] = dict(saved, state="Paused", once=False, auto=False,
                                        pc=False, unattended=False, retryTests=False)
                restored = [items[i] for i, _ in before]
                try:
                    shared_chat.validate(restored)
                except ValueError:
                    raise ValueError(STALE) from None
                ws.jobs = restored
                try:
                    ws.save()
                except OSError:
                    ws.jobs = old
                    raise
                ws.refresh = True
                ws.wake.set()
            self.add("Removed task (undo restores paused)" if saved else "Reordered queue", restore,
                     saved.get("thread") if saved else None)
        self.page.home.refresh()
