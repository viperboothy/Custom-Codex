"""Project and chat billing rules. A key alone never authorizes paid work."""
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import time

PRIORITIES = ('High', 'Normal', 'Low')
FOLDER_OPTIONS = (
    ('never', 'Codex only', 'Keep your reserve. Never charge the API.'),
    ('empty', 'Paid API at 0%', 'Switch when Codex confirms the allowance is exhausted.'),
    ('reserve', 'Paid API at my reserve', 'Switch at or below your reserve, including checklists.'),
    ('api_only', 'Paid API only', 'Use the API for every turn in this folder.'),
)
FALLBACKS = {key: title for key, title, _ in FOLDER_OPTIONS}
PAID_RULES = ('empty', 'reserve', 'api_only')
DIRECT_PAID = ('api', 'api_only')
DEFAULT_RULE = {'priority': 'Normal', 'fallback': 'never'}
DEFAULT_API_MODEL = 'gpt-5.4-mini'
PENDING = ('Queued', 'Waiting', 'Ready')


def project_rule(settings, profile, folder):
    return settings.get('projects', {}).get(profile, {}).get(folder, DEFAULT_RULE)


def chat_rule(settings, profile, folder, personal_folder):
    """The private, no-project chat can propose a charge without enabling queued work."""
    rules = settings.get('projects', {}).get(profile, {})
    if personal_folder and folder == personal_folder and folder not in rules:
        return 'empty'
    return project_rule(settings, profile, folder)['fallback']


def task_payment(job):
    # Older checklists were reviewed with an explicit promise of included usage only.
    return job.get('payment', 'legacy' if job.get('continuous') else 'project')


def checklist_billing(fallback, reserve):
    """Explain the two folder fallback options at the current reserve."""
    if fallback == 'reserve' and reserve:
        threshold = f'At or below your {reserve}% reserve, the checklist can switch to the paid API.'
    else:
        threshold = ('The checklist waits at your reserve and can switch to the paid API at confirmed 0%.'
                     if reserve else 'The checklist can switch to the paid API at confirmed 0%.')
    return threshold + ' The next turn uses Codex again when all windows are above your reserve.'


def permits_fallback(fallback, status):
    return (status == 'empty' and fallback in ('empty', 'reserve') or
            status == 'reserved' and fallback == 'reserve')


def api_only(job, settings):
    """An explicit paid choice never falls back to included usage, even on key errors."""
    if job.get('direct'):
        if job.get('payment') in DIRECT_PAID:
            return True
        if job.get('payment') != 'auto':
            return False
    elif task_payment(job) == 'legacy':
        return False
    elif task_payment(job) == 'api_only':
        return True
    return project_rule(settings, job['profile'], job['folder'])['fallback'] == 'api_only'


def sort_group(job):
    if job['state'] == 'Running':
        return 0
    if job['state'] in PENDING:
        return 1
    return 3 if job['state'] == 'Done' else 2


def priority_of(job, settings):
    return job.get("taskPriority") or project_rule(settings, job['profile'], job['folder'])['priority']


def ordered(jobs, settings):
    def key(job):
        return sort_group(job), PRIORITIES.index(priority_of(job, settings))
    # Stable sort retains manual queue order within a priority.
    return sorted(jobs, key=key)


def balance(limits):
    if not limits or not limits.get('windows'):
        return None
    values = [w.get('left') for w in limits['windows']]
    if any(type(n) not in (int, float) or not 0 <= n <= 100 for n in values):
        return None
    return min(values)


def allowance(limits, reserve):
    left = balance(limits)
    if left is None:
        return 'unknown'
    if limits.get('exhausted') is True:
        return 'empty' if left == 0 and limits.get('allowed') is False else 'blocked'
    if limits.get('allowed') is not True or left == 0:
        return 'blocked'
    return 'reserved' if left <= reserve else 'available'


def current_costs(report, now):
    stamp = report.get('checked', 0)
    if not report.get('connected') or report.get('error') or not stamp:
        return False
    if now < stamp or now - stamp >= 900:
        return False
    month = datetime.fromtimestamp(now, timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return stamp >= month.timestamp() and math.isfinite(report.get('spent', math.nan))


@dataclass(frozen=True)
class Route:
    source: str
    reason: str


def choose(job, settings, limits, key_ready, report, desktop_access, now=None, *, personal_folder=None):
    """Determine eligibility, independently of queue position or the Run once flag."""
    now = time.time() if now is None else now
    if job['profile'] != settings['profile']:
        return Route('', 'Other profile')
    if job['pc'] and not desktop_access:
        return Route('', 'Needs desktop access')
    if job.get('direct'):
        mode = job.get('payment', 'codex')
        fallback = chat_rule(settings, job['profile'], job['folder'], personal_folder)
        if mode == 'codex':
            if fallback == 'api_only':
                return Route('', 'This folder is Paid API only. Check Folder rules.')
            if allowance(limits, 0) == 'available':
                return Route('codex', 'Included Codex usage')
            return Route('', 'Included Codex usage is unavailable. Check Details before resending.')
        if mode != 'auto' and mode not in DIRECT_PAID:
            return Route('', 'Select the allowance for this message.')
    else:
        fallback = project_rule(settings, job['profile'], job['folder'])['fallback']
        mode = task_payment(job)
        if mode not in ('project', 'legacy', 'api_only'):
            return Route('', 'Review the task allowance')
        if mode == 'legacy' and fallback == 'api_only':
            return Route('', 'Review payment for this Codex-only task in Task settings')
    if api_only(job, settings):
        # DirectRun still needs one-turn approval. A pinned task must have
        # permission for this exact folder at dispatch and again before sending.
        return paid_route(job, settings, key_ready, report, now, fallback)
    status = allowance(limits, settings['reserve'])
    if status == 'unknown':
        return Route('', 'Checking allowance')
    if status == 'blocked':
        return Route('', 'Codex unavailable')
    if status == 'available':
        if job.get('after', 0) > now:
            return Route('', 'Waiting to retry')
        return Route('codex', 'Codex ready')
    if mode == 'legacy':
        return Route('', 'Waiting for included Codex allowance above reserve')
    if status == 'reserved' and not permits_fallback(fallback, status):
        return Route('', f"Keeping {settings['reserve']}% for you")
    return paid_route(job, settings, key_ready, report, now, fallback)


def paid_route(job, settings, key_ready, report, now, fallback):
    if fallback not in PAID_RULES:
        if not job.get('direct') and task_payment(job) == 'api_only':
            return Route('', 'Paid API only · needs folder permission')
        return Route('', 'This folder is Codex only. Check Folder rules.' if job.get('direct')
                     else 'Waiting for allowance')
    if not key_ready:
        return Route('', 'Needs API project key')
    if report.get('connected') is True and report.get('busy') is True:
        return Route('', 'Checking API allowance')
    if report.get('awaitingLimit') is True:
        return Route('', 'Waiting for the organization API limit')
    if settings['budget'] or 'orgLimit' in report:
        if not report.get('connected'):
            return Route('', 'Connect cost reporting')
        if not current_costs(report, now):
            return Route('', 'Waiting for current costs')
        if report.get('enforcing') or ('orgLimit' in report and report['spent'] >= report['orgLimit']):
            return Route('', 'Organization API limit reached')
        if settings['budget'] and report['spent'] >= settings['budget']:
            return Route('', 'API budget reached')
    return Route('api', 'Paid API ready')

