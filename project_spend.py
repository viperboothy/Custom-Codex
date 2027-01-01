"""This app's API estimates by local folder. No organization-wide charges attributed to unrelated projects."""

import math
import os
import re
import time
from copy import deepcopy
from datetime import datetime, timezone
from decimal import ROUND_CEILING, Decimal

# Standard text prices per million tokens. User-editable in project health.
# https://developers.openai.com/api/docs/models/gpt-5.4-mini
# https://developers.openai.com/api/docs/models/gpt-5.4
RATES = {"gpt-5.4-mini": (0.75, 0.075, 4.5), "gpt-5.4": (2.5, 0.25, 15)}


def key(job):
    return job["profile"] + "/" + os.path.normcase(os.path.normpath(job["folder"]))


def date(now=None):
    return datetime.fromtimestamp(now if now is not None else time.time(), timezone.utc).strftime("%Y-%m-%d")


def account(settings, job):
    return settings.get("folderUsage", {}).get(key(job), {})


def pricing(row, model):
    base = re.sub(r"-\d{4}-\d\d-\d\d$", "", model)
    return row.get("rates", {}).get(model, RATES.get(base, ()))


def summary(settings, job, now=None):
    row = account(settings, job)
    today = date(now)
    days = row.get("days", {})
    current = [v for k, v in days.items() if k.startswith(today[:7])]
    day = days.get(today, {})
    return dict(
        daily=row.get("daily", 0),
        monthly=row.get("monthly", 0),
        today=day.get("micros", 0) / 1e6,
        month=sum(d.get("micros", 0) for d in current) / 1e6,
        incomplete=sum(d.get("unknown", 0) for d in current),
        todayMissing=day.get("unknown", 0),
        turns=sum(d.get("turns", 0) for d in current),
        rates=pricing(row, settings.get("apiModel", "")),
    )


def limited(row):
    return bool(row.get("daily") or row.get("monthly"))


def hold(settings, job, now=None):
    if not limited(account(settings, job)):
        return ""
    view = summary(settings, job, now)
    if view["incomplete"] and view["monthly"] or view["todayMissing"] and view["daily"]:
        return "Unpriced API work · review the project budget"
    if view["daily"] and view["today"] >= view["daily"]:
        return "Project daily API limit reached"
    if view["monthly"] and view["month"] >= view["monthly"]:
        return "Project monthly API limit reached"
    if job.get("media") or job.get("chatMode") == "research":
        return "The project limit blocks paid media and web research with unpriced fees"
    if not view["rates"]:
        return "Set token prices for this model under Project health"
    return ""


def amount(value, maximum=1_000_000):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= maximum:
        raise ValueError("Use a non-negative dollar amount within the field limit.")
    return value


def save_changes(ws, job, row):
    ledger = ws.settings.setdefault("folderUsage", {})
    name = key(job)
    previous = ledger.get(name)
    ledger[name] = row
    try:
        ws.save()
    except OSError:
        if previous is None:
            ledger.pop(name, None)
        else:
            ledger[name] = previous
        raise
    ws.chat.forget_payment()
    ws.wake.set()


def configure(ws, profile, folder, model, daily, monthly, rates):
    with ws.lock:
        if profile != ws.settings["profile"] or model != ws.settings["apiModel"] or ws.account_changed:
            raise ValueError("Profile or API model changed. Reopen the budget.")
        if ws.active or ws.media:
            raise ValueError("Let the current request finish before adjusting project costs.")
        daily, monthly = amount(daily), amount(monthly)
        rates = [amount(x) for x in rates]
        if rates and (len(rates) != 3 or not rates[0] or not rates[2] or rates[1] > rates[0]):
            raise ValueError("Enter input and output prices. Cached input must not exceed input.")
        if not rates and (daily or monthly):
            raise ValueError("Enter token prices for this API model before setting a limit.")
        job = dict(profile=profile, folder=folder)
        row = deepcopy(account(ws.settings, job))
        row.update(daily=daily, monthly=monthly)
        if rates:
            row.setdefault("rates", {})[model] = rates
        save_changes(ws, job, row)


def reconcile(ws, profile, folder, day, dollars):
    with ws.lock:
        if ws.active or ws.media or ws.account_changed or ws.settings["profile"] != profile:
            raise ValueError("Wait for work to finish in the selected profile.")
        job = dict(profile=profile, folder=folder)
        record = deepcopy(account(ws.settings, job))
        row = record.get("days", {}).get(day)
        if not row or not row.get("unknown"):
            raise ValueError("Choose a day with unpriced usage.")
        micros = Decimal(str(amount(dollars))) * 1_000_000
        row.update(micros=int(micros.to_integral_value(rounding=ROUND_CEILING)), unknown=0, manual=True)
        save_changes(ws, job, record)


class Meter:
    """Mark unfinished billing estimates on disk before sending. A crash never counts as free usage."""

    def __init__(self, ws, job, model):
        self.ws, self.job, self.model = ws, job, model
        self.last_total = None
        self.valid = True
        self.seen = False
        self.settled = False
        self.day = None
        self.price = None

    def begin(self):
        row = self.ws.settings.setdefault("folderUsage", {}).setdefault(key(self.job), {})
        self.price = pricing(row, self.model)
        days = row.setdefault("days", {})
        self.date_key = date()
        self.day = days.setdefault(self.date_key, dict(turns=0, micros=0, unknown=0))
        self.day["unknown"] += 1
        self.day["turns"] += 1
        if not self.job.get("direct"):
            self.job["paidTurns"] = self.job.get("paidTurns", 0) + 1
            self.job["unpricedTurns"] = self.job.get("unpricedTurns", 0) + 1
        for old in sorted(days)[:-93]:
            del days[old]
        self.ws.save()

    def update(self, info):
        if not self.day or not self.price:
            return
        try:
            usage, total = info["last"], info["total"]["totalTokens"]
            inputs, cached, outputs = (usage[k] for k in ("inputTokens", "cachedInputTokens", "outputTokens"))
            if (
                not all(type(x) is int and 0 <= x < 10**14 for x in (total, inputs, cached, outputs))
                or cached > inputs
                or usage.get("cacheWriteInputTokens", 0)
            ):
                raise ValueError
            if not inputs + outputs or self.last_total == total:
                return
            if self.last_total is not None and total < self.last_total:
                raise ValueError
            self.last_total = total
            cost = sum(n * Decimal(str(r)) for n, r in zip((inputs - cached, cached, outputs), self.price))
            micros = int(cost.to_integral_value(rounding=ROUND_CEILING))
            # Adding a task or assigning a project can atomically replace
            # settings while this request runs. Always debit the live ledger.
            self.day = account(self.ws.settings, self.job)["days"][self.date_key]
            self.day["micros"] += micros
            if not self.job.get("direct"):
                self.job["spentMicros"] = self.job.get("spentMicros", 0) + micros
                self.job["turnSpent"] = self.job.get("turnSpent", 0) + micros
                from queue_policy import ledger, enforce
                row = ledger(self.ws.settings)
                row["spentMicros"] = row.get("spentMicros", 0) + micros
                enforce(self.ws)
            self.seen = True
            self.ws.save()
        except (ArithmeticError, KeyError, TypeError, ValueError):
            self.valid = False

    def finish(self, completed):
        if self.day and self.seen and self.valid and completed:
            self.day = account(self.ws.settings, self.job)["days"][self.date_key]
            self.day["unknown"] = max(0, self.day["unknown"] - 1)
            if not self.job.get("direct"):
                self.job["unpricedTurns"] = max(0, self.job.get("unpricedTurns", 0) - 1)
            self.ws.save()
            self.settled = True
        self.day = None
