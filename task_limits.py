"""Lifetime usage stops for one queue task. Account windows are estimates only."""
import math
import time

from routing import balance, PENDING

FIELDS = ("limitPercent", "limitTokens", "limitUSD")
TOKEN_MAX = 2_147_483_647


def values(data):
    """Validate both new tasks and edits. Zero disables only the named limit."""
    result = {}
    for field, maximum, name in (("limitPercent", 100, "Codex percentage points"),
                                  ("limitTokens", TOKEN_MAX, "Codex tokens")):
        if field in data:
            value = data[field]
            if type(value) is not int or not 0 <= value <= maximum:
                raise ValueError(f"Enter a whole number from 0 to {maximum:,} for {name}.")
            result[field] = value
    if "limitUSD" in data:
        value = data["limitUSD"]
        if (type(value) not in (float, int) or not 0 <= value <= 1_000_000 or not math.isfinite(value)
                or round(value, 2) != value):
            raise ValueError("Use a dollar amount from 0 to 1,000,000 with up to two decimal places.")
        result["limitUSD"] = value
    return result


def recover_usage(job, recent):
    """Do not replenish an allocated allowance when recovering earlier queue state."""
    if recent:
        for field in ("limitTokens", "limitPercent", "roleTokenLimit"):
            if recent.get(field) and (not job.get(field) or recent[field] < job[field]):
                job[field] = recent[field]
        if recent.get("codexTokens", 0) > job.get("codexTokens", 0):
            job["codexTokens"] = recent["codexTokens"]
        for key, drop in recent.get("codexDrops", {}).items():
            values = job.setdefault("codexDrops", {})
            values[key] = max(drop, values.get(key, 0))
        for field in ("missingTokens", "missingAllowance"):
            if recent.get(field):
                job[field] = True
    if any(row and row["state"] == "Running" and row.get("sent") for row in (job, recent)):
        if job.get("limitTokens"):
            job["missingTokens"] = True
        if job.get("limitPercent"):
            job["missingAllowance"] = True


def points(job):
    # Multiple windows can fall for the very same request. Count the larger
    # cumulative drop in any one window, never sum weekly and session usage.
    return max(job.get("codexDrops", {}).values(), default=0)


def usage(job):
    return (points(job), job.get("codexTokens", 0), job.get("spentMicros", 0) / 1e6)


def summary(job):
    parts = []
    pct, tokens, cost = usage(job)
    if job.get("limitPercent"):
        parts.append(f"Codex ~{pct:g}/{job['limitPercent']} pts")
    if job.get("limitTokens"):
        parts.append(f"{tokens:,}/{job['limitTokens']:,} tokens")
    if job.get("limitUSD"):
        parts.append(f"API ~\u0024{cost:,.4f}/\u0024{job['limitUSD']:,.2f}")
    return "   ·   ".join(parts)


def reached(job, *, in_flight=False):
    if job.get("direct"):
        return ""
    if job.get("limitTokens") and job.get("codexTokens", 0) >= job["limitTokens"]:
        return "Task Codex token limit reached"
    if job.get("limitPercent") and points(job) >= job["limitPercent"]:
        return "Task Codex percentage limit reached"
    if job.get("limitUSD"):
        if job.get("spentMicros", 0) >= round(job["limitUSD"] * 1e6):
            return "Task API budget reached"
        # The meter reserves one unfinished turn before making the API call.
        if job.get("unpricedTurns", 0) > int(in_flight):
            return "Review unpriced task spending in Monitor → Report → Confirm cost"
    if job.get("limitTokens") and job.get("missingTokens"):
        return "Codex token usage incomplete. Review the task limits"
    if job.get("limitPercent") and job.get("missingAllowance"):
        return "Codex allowance reading incomplete. Review the task limits"
    return ""


def pause(job, reason, completed=False):
    if job["state"] in PENDING:
        since = job.pop("queuedAt", None)
        if since:
            job["waitingSeconds"] = job.get("waitingSeconds", 0) + max(0, time.time() - since)
    job.update(once=False, readySource="", state="Paused", limitReason=reason)
    if completed:
        # A terminal result can beat the interrupt. Require review but never
        # dispatch the completed item again, even on a brand new login.
        job["limitComplete"] = True
        return reason + ". The task finished. Review the result and accept it in Task limits."
    return reason + ". Paused for review. Check Task limits before choosing Run once."


def windows(limits):
    if not isinstance(limits, dict) or balance(limits) is None:
        return {}
    out = {}
    for i, w in enumerate(limits["windows"]):
        duration = w.get("minutes")
        key = str(duration) if type(duration) is int and duration > 0 else "slot" + str(i)
        reset = w.get("reset")
        if type(reset) not in (int, float) or not math.isfinite(reset) or reset <= 0:
            reset = None
        out[key] = w["left"], reset
    return out


def event_limits(params):
    """Accept Codex readings only. These are never authorization for API use."""
    row = params.get("rateLimits") or {}
    if not isinstance(row, dict) or row.get("limitId") not in (None, "codex"):
        return None
    result = []
    for name in ("primary", "secondary"):
        source = row.get(name)
        if not isinstance(source, dict):
            continue
        value = source.get("usedPercent")
        if type(value) in (int, float) and 0 <= value <= 100:
            result.append(dict(left=100-value, reset=source.get("resetsAt"),
                               minutes=source.get("windowDurationMins")))
    return dict(windows=result) if result else None


class WindowMeter:
    """Fresh baseline per run. Only the cumulative drops survive pauses and restarts."""
    def __init__(self, limits):
        self.previous = windows(limits)

    def update(self, job, limits, now=None):
        current = windows(limits)
        now = time.time() if now is None else now
        for key, (left, reset) in current.items():
            prior, old_reset = self.previous.get(key, (left, reset))
            if reset and old_reset and reset < old_reset:
                continue  # A late reading from the previous period.
            if reset and old_reset and reset > old_reset and old_reset <= now:
                prior = 100
            # A stale/repeated reading or a mid-period top-up must neither give
            # this task its allowance back nor count the same drop twice.
            delta = max(0, prior - left)
            if delta:
                totals = job.setdefault("codexDrops", {})
                totals[key] = round(totals.get(key, 0) + delta, 6)
            self.previous[key] = (min(left, prior), reset or old_reset)
        return bool(current)
