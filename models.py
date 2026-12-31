"""Picker data comes from the active Codex profile. Paid API model IDs stay separate."""
import re
import base64

from chat_context import READ_ONLY, turn_context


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
                             recommended=bool(data.get("isDefault")), efforts=options,
                             default=level if level in options else "")
    return result


def validate_choice(catalog, model, effort):
    if not model and not effort:
        return
    if not valid_id(model) or model not in catalog:
        raise ValueError("The selected model is unavailable. Refresh or choose a different Codex model.")
    if effort and (not valid_id(effort) or effort not in catalog[model]["efforts"]):
        raise ValueError("Choose a reasoning level offered by the selected model.")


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
    return result
