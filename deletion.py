"""Explicit, account-scoped removal through Codex. Never operate on project files."""
from copy import deepcopy
from dataclasses import dataclass
import threading

from accounts import matches
from codex_bridge import Codex, RpcError, turn_still_open
from inventory import canonical, clean_text, indexed_rows, timestamp
import roadmap

STALE = "This selection changed. Refresh, review it and try again."
IN_USE = "This chat is still working or has pending messages. Wait for it to finish and refresh."
QUEUED = "This item has unfinished work in Queue. Finish or remove the linked task there first."
SOURCES = ['cli', 'vscode', 'exec', 'appServer', 'unknown', 'subAgent', 'subAgentReview',
           'subAgentCompact', 'subAgentThreadSpawn', 'subAgentOther']


@dataclass(frozen=True)
class Target:
    kind: str
    profile: str
    key: str
    name: str
    paths: tuple
    ident: str = ""
    roots: tuple = ()
    shared: tuple = ()
    updated: int = 0
    last: str = ""
    archived: bool = False

    @classmethod
    def project(cls, row):
        return cls(row['kind'], row['profile'], row['key'], row['name'], tuple(sorted(row['folders'])),
                   row.get('projectId', ''), tuple(row['roots']), tuple(sorted(row['shared'])),
                   row.get('projectVersion', 0))

    @classmethod
    def chat(cls, item):
        return cls('chat', item['profile'], item['id'], item['title'], (item.get('cwd') or '',),
                   item['id'], updated=timestamp(item['updated']), last=item.get('lastTurn', ''),
                   archived=bool(item.get('archived')))


def _guard(ws, target, children=()):
    """Recheck the selection against current state while holding the workspace lock."""
    profile = target.profile
    if ws.closing or ws.account_changed or not ws.owner or profile != ws.settings['profile']:
        raise ValueError("Switch to the matching signed-in profile first.")
    catalog = ws.catalog.get(profile, {})
    jobs = [j for j in ws.jobs if j['profile'] == profile]
    if ws.active and ws.active.job['profile'] == profile:
        jobs.append(ws.active.job)
    if target.kind == 'chat':
        item = next((t for t in catalog.get('threads', []) if t['id'] == target.ident), None)
        if not item or Target.chat(item) != target:
            raise ValueError(STALE)
        if item.get('active'):
            raise ValueError(IN_USE)
        ids = {target.ident, *children}
        linked = [j for j in jobs if j.get('thread') in ids]
    else:
        row = next((r for r in indexed_rows(profile, catalog, ws.settings, ws.jobs)
                    if r['key'] == target.key), None)
        if not row or Target.project(row) != target or (target.kind == 'folder' and not
                set(target.paths).intersection(ws.settings['addedProjects'].get(profile, []))):
            raise ValueError(STALE)
        if any(t.get('active') for t in row['threads']):
            raise ValueError(IN_USE)
        ids = {t['id'] for t in row['threads']}
        linked = [j for j in jobs if j.get('thread') in ids or j.get('continuous') == target.key
                  or j['folder'] in target.paths]
        linked.extend(j for j in ws.jobs if j.get("queueProject") == target.key)
        for source, mapping in ws.settings.get("linkedChatProjects", {}).items():
            ids = {tid for tid, key in mapping.items() if key == target.key}
            if not ids:
                continue
            if any(t.get("active") and t["id"] in ids for t in ws.catalog.get(source, {}).get("threads", [])):
                raise ValueError(IN_USE)
            linked.extend(j for j in ws.jobs if j["profile"] == source and j.get("thread") in ids)
    if any(j.get("boardTask") and roadmap.in_batch(ws.settings, j) for j in linked):
        raise ValueError("Review and finish or close the active batch in Projects → Roadmap first.")
    if any(j['state'] not in ('Done', 'Failed') for j in linked):
        raise ValueError(QUEUED)
    return {j['id'] for j in linked}


def check(ws, target):
    with ws.lock:
        if ws.deleting:
            raise ValueError("A deletion is already in progress.")
        return _guard(ws, target)


def _chat_check(client, target):
    filters = dict(currentAccountOnly=True, modelProviders=[], sourceKinds=SOURCES)
    selected = list(client.pages('thread/list', **filters, archived=target.archived,
                                  includedThreadIds=[target.ident]))
    if len(selected) != 1 or selected[0]['id'] != target.ident:
        raise ValueError(STALE)
    children = {t['id']: archived for archived in (False, True)
                for t in client.pages('thread/list', **filters, archived=archived,
                                      ancestorThreadId=target.ident)}
    # Verify the main conversation last. An unloaded thread in a new client
    # may still have an open turn in the original Codex window.
    for ident in [*children, target.ident]:
        params = dict(threadId=ident)
        info = client.call('thread/read', params)['thread']
        page = client.call('thread/turns/list', dict(params, limit=1, sortDirection='desc',
                                                     itemsView='notLoaded'))['data']
        if info['status']['type'] == 'active' or (page and turn_still_open(page[0])):
            raise ValueError(IN_USE)
        # Codex rejects queue access on archived sessions. Verify the last
        # turn above and never unarchive a conversation just to delete it.
        if not children.get(ident, target.archived) and client.call('thread/queue/list', params)['data']:
            raise ValueError(IN_USE)
        if ident == target.ident:
            title = clean_text((info.get('name') or info.get('preview') or ident)[:170], 170)
            if (info['id'] != ident or canonical(info.get('cwd')) != target.paths[0]
                    or timestamp(info['updatedAt']) != target.updated or title != target.name
                    or (target.last and (not page or page[0]['id'] != target.last))):
                raise ValueError(STALE)
    return set(children)


def _project_check(client, target):
    data = client.call('project/read', dict(projectId=target.ident))['project']
    roots = tuple(dict.fromkeys(filter(None, (canonical(x.get('path')) for x in data['roots']))))
    if (data['id'] != target.ident or roots != target.roots or
            (clean_text(data['name']) or 'Untitled project') != target.name
            or timestamp(data.get('updatedAt')) != target.updated):
        raise ValueError(STALE)


def _forget_project(settings, target):
    profile = target.profile
    scope = target.key.removeprefix(profile + '/')
    library = settings.get('chatLibrary', {}).get(profile, {})
    for area in ('projects', 'queueProjects'):
        library.get(area, {}).pop(scope, None)
    assignments = settings.get('threadProjects', {}).get(profile, {})
    for thread, project in assignments.items():
        if project == (target.ident or scope):
            assignments[thread] = ''
    for mapping in settings.get('linkedChatProjects', {}).values():
        for thread, key in list(mapping.items()):
            if key == target.key:
                mapping.pop(thread)
    settings['hiddenProjects'] = [k for k in settings['hiddenProjects'] if k != target.key]
    settings['checklists'].pop(target.key, None)
    settings.get('batchDefaults', {}).pop(target.key, None)
    roadmap.forget_project(settings, target.key)
    settings.get('briefs', {}).pop(target.key, None)
    paths = set(target.paths) - set(target.shared)
    added = settings['addedProjects'].get(profile, [])
    # An explicitly added folder may also be the shared root of named projects.
    untrack = paths if target.kind == 'project' else set(target.roots)
    added[:] = [p for p in added if p not in untrack]
    policies = settings['projects'].get(profile, {})
    from project_spend import key as folder_key
    for path in paths:
        policies.pop(path, None)
        item = folder_key({"profile": profile, "folder": path})
        for area in ("releasePlans", "permissionPolicy"):
            settings.get(area, {}).pop(item, None)
    permissions = settings.get("commandPermissions", {})
    for digest, grant in list(permissions.items()):
        if grant.get("profile") == profile and grant.get("folder") in paths:
            del permissions[digest]
    used = {p for rules in settings['projects'].values() for p in rules}
    used.update(p for folders in settings['addedProjects'].values() for p in folders)
    settings['folders'] = [p for p in settings['folders'] if p not in paths or p in used]


def _commit(ws, target, children, finished):
    """Replace snapshots, so an old UI view cannot see partially applied changes."""
    profile = target.profile
    previous = ws.settings, ws.jobs, ws.events
    catalog = ws.catalog.get(profile)
    if target.kind == 'chat':
        ws.settings = deepcopy(ws.settings)
        ids = {target.ident, *children}
        ws.deleted_chat_ids = frozenset(ids)
        roadmap.forget_chats(ws.settings, profile, ids)
        assignments = ws.settings.get('threadProjects', {}).get(profile, {})
        for thread in ids:
            assignments.pop(thread, None)
            ws.settings.get('linkedChatProjects', {}).get(profile, {}).pop(thread, None)
            ws.settings.get("codexUnlinks", {}).get(profile, {}).pop(thread, None)
            library = ws.settings.get('chatLibrary', {}).get(profile, {})
            library.get('chats', {}).pop(thread, None)
            library.get('sync', {}).get('links', {}).pop(thread, None)
        prefs = ws.settings.get("chatLibrary", {}).get(profile, {})
        if "bookmarks" in prefs:
            prefs["bookmarks"] = [b for b in prefs["bookmarks"] if b.get("thread") not in ids]
        ws.jobs = [j for j in ws.jobs if j['id'] not in finished]
        ws.events = [e for e in ws.events if e['job'] not in finished]
        if ws.chat.profile == profile and ws.chat.thread in ids:
            ws.chat.reset()
        if catalog:
            catalog = dict(catalog, threads=[t for t in catalog['threads'] if t['id'] not in ids])
    else:
        ws.settings = deepcopy(ws.settings)
        _forget_project(ws.settings, target)
        # A dashboard link can belong to another connected profile. Keep its
        # completed tasks and chats, but never inherit a re-created folder link.
        ws.jobs = [dict(j, queueProject="") if j.get("queueProject") == target.key else j
                   for j in ws.jobs]
        if catalog:
            reference = target.ident or target.key.removeprefix(profile + '/')
            catalog = dict(catalog, projects=[p for p in catalog['projects'] if p['id'] != target.ident],
                           threads=[dict(t, project=None) if t.get('project') == reference else t
                                    for t in catalog['threads']])
    warning = ""
    try:
        ws.save()
    except OSError:
        if target.kind == 'folder':
            ws.settings, ws.jobs, ws.events = previous
            raise ValueError("Could not save the change. Check local storage.") from None
        warning = "Codex deleted the item, but local settings could not be saved. Check local storage."
    if target.kind == "chat":
        # The chat is already gone. Drop its local drafts even if saving
        # unrelated queue settings failed.
        from chat_state import forget_threads
        try:
            forget_threads(ws, profile, ids)
        except OSError:
            warning = "Codex deleted the chat, but local data could not be cleared. Check local storage."
    if target.kind != 'chat' and ws.chat.profile == profile and ws.chat.project == (
            target.ident or target.key.removeprefix(profile + '/')):
        ws.chat.project = ''
    if catalog:
        ws.catalog[profile] = catalog
        ws.threads = [t for t in catalog['threads'] if not t.get('archived') and t['cwd']]
    ws.catalog_revision += 1
    return warning


def delete(ws, target, confirmed=None):
    """Only called on explicit confirmation. Never retry a destructive request."""
    with ws.lock:
        finished = check(ws, target)
        if confirmed is not None and finished != confirmed:
            raise ValueError("Linked tasks changed. Review the queue before deleting.")
        ws.deleting = threading.current_thread()
    client = None
    sent = False
    children = set()
    try:
        client = Codex(target.profile)
        client.initialize(inventory=True)
        if not matches(client, ws.owner):
            raise ValueError("The signed-in Codex account changed. Reconnect first.")
        if target.kind == 'chat':
            children = _chat_check(client, target)
        elif target.kind == 'project':
            _project_check(client, target)
        elif target.kind != 'folder':
            raise ValueError(STALE)
        if not matches(client, ws.owner):
            raise ValueError("The signed-in Codex account changed. Reconnect first.")
        with ws.lock:
            if _guard(ws, target, children) != finished:
                raise ValueError("Linked tasks changed. Review the queue before deleting.")
            if target.kind == 'folder':
                return _commit(ws, target, children, finished)
        sent = True
        params = {'threadId' if target.kind == 'chat' else 'projectId': target.ident}
        client.call('thread/delete' if target.kind == 'chat' else 'project/delete', params)
        with ws.lock:
            return _commit(ws, target, children, finished)
    except (RpcError, OSError, KeyError, TypeError, IndexError):
        if sent:
            raise ValueError("Codex did not confirm deletion. Refresh and check the list before trying again.") from None
        raise ValueError("Could not verify this item in Codex. Refresh and try again. Nothing was deleted.") from None
    finally:
        with ws.lock:
            ws.deleting = None
            ws.catalog_epoch += 1
            ws.scan.set()
            ws.wake.set()
        if client:
            client.close()
