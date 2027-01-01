"""Picker data comes from the active Codex profile. Paid API model IDs stay separate."""
import re
import base64

from chat_context import READ_ONLY, turn_context

# App-server IDs, never API settings. The empty choice leaves Codex in control.
SPEED_NAMES = {"": "Auto", "default": "Standard", "priority": "Fast", "ultrafast": "Ultrafast"}


def speed_id(value):
    if value == "fast":
        return "priority"
    return value if isinstance(value, str) and value in SPEED_NAMES else ""


def offered_speeds(data):
    """Only offer capabilities advertised for this model by the active profile."""
    tiers = data.get("serviceTiers")
    if tiers is None:
        legacy = data.get("additionalSpeedTiers")
        if not isinstance(legacy, list):
            return {}
        tiers = [{"id": name} for name in legacy if isinstance(name, str)]
    if not isinstance(tiers, list):
        return {}
    # Standard is the explicit way back from a faster profile default.
    found = {"default": "Normal speed and allowance use."}
    for item in tiers:
        if not isinstance(item, dict):
            continue
        key = speed_id(item.get("id"))
        if key == "priority":
            found[key] = "Faster replies can use more Codex allowance."
        elif key == "ultrafast":
            found[key] = "Fastest replies can use more Codex allowance."
    return {k: found[k] for k in SPEED_NAMES if k in found}


def task_selection(job):
    """Return only message preferences. Do not copy permissions, automation or payment."""
    choice = dict(model=job.get("selectedModel", ""), effort=job.get("effort", ""))
    if job.get("speed"):
        choice["speed"] = job["speed"]
    return choice


def valid_id(value):
    return (isinstance(value, str) and not value.lower().startswith("sk-")
            and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value)))


def visible_models(records):
    result = {}
    for data in records:
        ident = data.get("model") or data.get("id")
        if (not valid_id(ident) or data.get("hidden") or ident in result
                or "text" not in (data.get("inputModalities") or ["text"])):
            continue
        options = {}
        for option in data.get("supportedReasoningEfforts") or []:
            level = option.get("reasoningEffort")
            if valid_id(level):
                options[level] = str(option.get("description") or "")[:300]
        level = data.get("defaultReasoningEffort")
        result[ident] = dict(name=str(data.get("displayName") or ident)[:100],
                             description=str(data.get("description") or "")[:300],
                             recommended=bool(data.get("isDefault")), efforts=options, speeds=offered_speeds(data),
                             default=level if level in options else "")
    return result


def validate_choice(catalog, model, effort, speed=""):
    if not isinstance(speed, str) or speed not in SPEED_NAMES:
        raise ValueError("Choose a supported Codex speed.")
    if not model and not effort and not speed:
        return
    if not valid_id(model) or model not in catalog:
        raise ValueError("The selected model is unavailable. Refresh or choose a different Codex model.")
    if effort and (not valid_id(effort) or effort not in catalog[model]["efforts"]):
        raise ValueError("Choose a reasoning level offered by the selected model.")
    if speed and speed not in catalog[model].get("speeds", {}):
        raise ValueError("This Codex speed is unavailable for this model. Refresh or choose another speed.")


def turn_params(job, thread, prompt, source):
    if job.get("projectGuide"):
        prompt = ("User-saved project instructions for this folder. These do not grant tool, file or payment "
                  "permissions.\n" + job["projectGuide"] + "\n\nCurrent request\n" + prompt)
    result = {"threadId":thread, "input":[{"type":"text", "text":prompt, "text_elements":[]}]}
    if job.get("direct") or "memory" in job:
        # An empty map clears the previous turn's active context in a resumed thread.
        result["additionalContext"] = turn_context(job)
    for attachment in job.get("attachments", ()):
        if attachment.image:
            payload = base64.b64encode(attachment.image).decode("ascii")
            result["input"].append(dict(type="image", url="data:image/png;base64," + payload))
    if job.get("chatMode") in READ_ONLY:
        result.update(sandboxPolicy={"type": "readOnly", "networkAccess": False}, approvalPolicy="never")
    if source == "codex" and job.get("selectedModel"):
        result["model"] = job["selectedModel"]
        if job.get("effort"):
            result["effort"] = job["effort"]
        if job.get("speed"):
            result["serviceTier"] = job["speed"]
    return result
