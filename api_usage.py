"""Read organization spending and limits. All billing operations are GETs."""
from datetime import datetime, timezone
from decimal import Decimal
from http.client import HTTPSConnection, HTTPException
import json
import math
import os
import re
import ssl
import threading
import time
from urllib.parse import quote, urlencode
from models import valid_id
from routing import current_costs

BILLING_URL = "https://platform.openai.com/settings/organization/billing/overview"
USAGE_URL = "https://platform.openai.com/usage"


class BillingError(ValueError):
    """Messages composed locally. Never show an HTTP response body or request headers."""


def verified_context():
    """Load bundled roots as well as the OS trust store in a relocatable runtime."""
    context = ssl.create_default_context()
    try:
        import certifi
    except ImportError:
        pass
    else:
        context.load_verify_locations(cafile=certifi.where())
    return context


def inspect_model(key, model):
    """Explicit, read-only model lookup. Never return raw headers, exceptions or response text."""
    conn = None
    try:
        conn = HTTPSConnection("api.openai.com", timeout=12, context=verified_context())
        conn.request("GET", "/v1/models/" + quote(model, safe=""),
                     headers={"Authorization": "Bearer " + key, "Accept": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            return {401: "rejected", 403: "restricted", 404: "missing",
                    429: "limited"}.get(response.status, "unavailable")
        raw = response.read(65537)
        if len(raw) <= 65536:
            item = json.loads(raw)
            if isinstance(item, dict) and item.get("object") == "model" and item.get("id"):
                return "verified"
    except (OSError, ValueError, HTTPException, RecursionError):
        pass
    finally:
        if conn:
            conn.close()
    return "unavailable"


def available_models(key):
    """Read only the public model IDs returned for this project key."""
    conn = None
    try:
        conn = HTTPSConnection("api.openai.com", timeout=12, context=verified_context())
        ids, seen = set(), set()
        path = "/v1/models"
        for _ in range(10):
            conn.request("GET", path, headers={"Authorization":"Bearer " + key,
                                               "Accept":"application/json"})
            response = conn.getresponse()
            if response.status != 200:
                return {401:"rejected", 403:"restricted", 429:"limited"}.get(response.status, "unavailable")
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                return "unavailable"
            data = json.loads(raw)
            if not isinstance(data, dict) or not isinstance(data.get("data"), list):
                return "unavailable"
            ids.update(m["id"] for m in data["data"] if isinstance(m, dict) and
                       m.get("object") == "model" and valid_id(m.get("id")))
            if not data.get("has_more"):
                return sorted(ids, key=str.casefold)
            cursor = data.get("last_id")
            if not valid_id(cursor) or cursor in seen:
                return "unavailable"
            seen.add(cursor)
            path = "/v1/models?" + urlencode({"after":cursor})
        return "unavailable"
    except (OSError, ValueError, HTTPException, RecursionError):
        return "unavailable"
    finally:
        if conn:
            conn.close()


def _billing_get(key, path):
    conn = HTTPSConnection('api.openai.com', timeout=15, context=verified_context())
    try:
        conn.request('GET', '/v1/organization/' + path, headers={'Authorization': 'Bearer ' + key})
        response = conn.getresponse()
        if response.status in (401, 403):
            raise BillingError('Check your organization Admin API key and billing permissions.')
        if response.status == 404 and path == 'spend_limit':
            return None
        if response.status != 200:
            raise BillingError(f'Billing lookup returned HTTP {response.status}.')
        raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise BillingError('The billing response was too large.')
        return json.loads(raw, parse_float=Decimal)
    finally:
        conn.close()


def read_spend_limit(key):
    """The API reports a monthly USD threshold in cents, independent of prepaid credit."""
    data = _billing_get(key, 'spend_limit')
    if data is None:
        return {}
    if (not isinstance(data, dict) or data.get('object') != 'organization.spend_limit' or
            data.get('currency') != 'USD' or data.get('interval') != 'month' or
            type(data.get('threshold_amount')) is not int or data['threshold_amount'] < 0):
        raise BillingError('Organization spending limit unavailable.')
    status = (data.get('enforcement') or {}).get('status')
    if status not in ('inactive', 'enforcing'):
        raise BillingError('Organization spending limit unavailable.')
    return dict(orgLimit=data['threshold_amount'] / 100, enforcing=status == 'enforcing')


def read_costs(key, now):
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    query = dict(start_time=int(start.timestamp()), end_time=int(now.timestamp()), limit=31)
    total = Decimal(0)
    for _ in range(10):
        data = _billing_get(key, 'costs?' + urlencode(query))
        if not isinstance(data['data'], list) or type(data.get('has_more')) is not bool:
            raise BillingError('The costs report is incomplete.')
        for bucket in data['data']:
            if not isinstance(bucket['results'], list):
                raise BillingError('The costs report is incomplete.')
            for row in bucket['results']:
                amount = row['amount']
                if str(amount['currency']).lower() != 'usd':
                    raise BillingError('Costs include a currency other than USD.')
                total += Decimal(str(amount['value']))
        if not data.get('has_more'):
            if not total.is_finite() or not math.isfinite(float(total)):
                raise BillingError('Invalid cost total.')
            return total
        query['page'] = data['next_page']
        if not isinstance(query['page'], str) or not query['page']:
            raise BillingError('The costs report is incomplete.')
    raise BillingError('The costs report is incomplete.')


def allowance_report(report, budget, now=None):
    """The most restrictive known monthly cap wins. A missing cap is never zero."""
    view = report.copy()
    if view.get('connected') and 'spent' in view and not current_costs(
            view, time.time() if now is None else now):
        # Never carry yesterday's month-to-date value across a UTC month change.
        view.pop('spent', None)
        view['stale'] = True
    caps = {}
    if budget:
        caps['budget'] = budget
    if 'orgLimit' in view:
        caps['organization'] = view['orgLimit']
    if caps:
        basis = min(caps, key=caps.get)
        view.update(basis=basis, cap=caps[basis])
        if 'spent' in view:
            used = max(Decimal(0), Decimal(str(view['spent'])))
            for name, cap in caps.items():
                amount = max(Decimal(0), Decimal(str(cap)) - used)
                view[name + 'Left'] = float(amount)
            view['left'] = view[basis + 'Left']
            if view.get('enforcing'):
                view['left'] = view['organizationLeft'] = 0
            view['percent'] = 100 * view['left'] / view['cap'] if view['cap'] else 0
    return view


class ApiUsage:
    def __init__(self):
        self.key = os.environ.pop('OPENAI_ADMIN_KEY', '').strip()
        self.lock = threading.Lock()
        self.generation = 0
        self.report = {}
        self.replace(self.key)

    def replace(self, key):
        with self.lock:
            self.key = key
            self.generation += 1
            self.report = {'connected': bool(key), 'busy': False, 'checked': 0}
        self.refresh()

    def refresh(self, force=True):
        with self.lock:
            if not self.key or self.report['busy']:
                return
            if not force:
                now = time.time()
                if (now < self.report['checked'] + 60 or
                        (not self.report.get('awaitingLimit') and current_costs(self.report, now))):
                    return
            self.report['busy'] = True
            threading.Thread(target=self._fetch, args=(self.generation,self.key), daemon=True).start()

    def _fetch(self, generation, key):
        report = {'connected': True, 'busy': False}
        now = datetime.now(timezone.utc)
        try:
            report['spent'] = float(read_costs(key, now))
            with self.lock:
                if generation != self.generation:
                    return
            try:
                report.update(read_spend_limit(key))
            except Exception:
                # Costs may be available even without permission to read the limit.
                report['limitError'] = True
        except (OSError, HTTPException):
            report['error'] = 'Unable to reach OpenAI billing.'
        except BillingError as exc:
            report['error'] = str(exc)
        except Exception:
            report['error'] = 'Unable to read the cost report.'
        report['checked'] = now.timestamp()
        with self.lock:
            if generation == self.generation:
                # A reporting outage must not quietly remove the last known
                # organization guard between automatic checklist turns.
                if (('orgLimit' in self.report or self.report.get('awaitingLimit'))
                        and (report.get('error') or report.get('limitError'))):
                    report['awaitingLimit'] = True
                self.report = report

    def snapshot(self, budget):
        with self.lock:
            view = self.report.copy()
        return allowance_report(view, budget)



def credit_amount(text):
    """Accept a single USD figure copied from Billing, with an optional heading."""
    match = re.fullmatch(
        r'\s*(?:(?:API\s+)?Credit balance\s*:?\s*)?([-−]?)\s*(?:USD\s*|\$\s*)?'
        r'([-−]?)([0-9]{1,10}|[0-9]{1,3}(?:,[0-9]{3}){1,3})(?:\.([0-9]{1,2}))?(?:\s*USD)?\s*',
        text, re.I)
    if not match or (match[1] and match[2]):
        raise ValueError("Copy just the credit balance in USD, for example $12.50.")
    cents = int(match[3].replace(',', '')) * 100 + int((match[4] or '').ljust(2, '0'))
    return -cents if match[1] or match[2] else cents


def credit_snapshot(cents, report, now):
    entry = dict(cents=cents, saved=now)
    if current_costs(report, now) and not report.get('busy'):
        entry.update(baseline=report['spent'], checked=report['checked'])
    return entry


def credit_basis(entry, report, now):
    """A balance can be compared only to the same UTC month's reported spending."""
    if not entry or 'baseline' not in entry or not current_costs(report, now):
        return False
    month = datetime.fromtimestamp(now, timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return (month.timestamp() <= entry['checked'] <= entry['saved'] <= now
            and report['spent'] >= entry['baseline'])


def credit_estimate(entry, report, now):
    """Use only a later report. Never feed this into routing."""
    if not credit_basis(entry, report, now) or report['checked'] <= entry['saved']:
        return None
    delta = Decimal(str(report['spent'])) - Decimal(str(entry['baseline']))
    return round(Decimal(entry['cents']) - delta * 100)
