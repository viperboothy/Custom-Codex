"""Inspect and act on Windows UI Automation elements without sending global keystrokes."""
from collections import deque
import os
from pathlib import Path


def operate(action, args):
    import comtypes.client as com
    com.gen_dir = None
    uia = com.GetModule(str(Path(os.environ["SystemRoot"]) / "System32/UIAutomationCore.dll"))
    if not hasattr(uia, "IUIAutomation") or not hasattr(uia, "CUIAutomation"):
        raise ValueError("Windows UI Automation is unavailable. Open this build on a native Windows desktop.")
    ui = com.CreateObject(uia.CUIAutomation, interface=uia.IUIAutomation)
    view = ui.ControlViewWalker

    def children(node):
        child = view.GetFirstChildElement(node)
        for _ in range(140):
            if not child:
                break
            yield child
            child = view.GetNextSiblingElement(child)

    windows = {}
    for element in children(ui.GetRootElement()):
        try:
            title = (element.CurrentName or "").strip()
            if (title and not element.CurrentIsOffscreen and not element.CurrentIsPassword
                    and "custom codex" not in title.casefold() and element.CurrentIsEnabled):
                windows.setdefault(title[:240], []).append(element)
        except Exception:
            continue
    if action == "list":
        return sorted(windows, key=str.casefold)
    selected = windows.get(args["app"], [])
    if len(selected) != 1:
        raise ValueError("Select exactly one matching window. Refresh the allowed list if its title changed.")

    def info(element):
        if element.CurrentIsPassword or element.CurrentIsOffscreen or not element.CurrentIsEnabled:
            return
        runtime = element.GetRuntimeId()
        if not runtime:
            return
        ident = str(element.CurrentProcessId) + ":" + ".".join(map(str, runtime))
        return {"control": ident, "role": element.CurrentLocalizedControlType or "control",
                "name": (element.CurrentName or "")[:140]}

    match = None
    found = []
    work = deque(selected)
    for _ in range(600):
        if not work or len(found) >= 180:
            break
        obj = work.popleft()
        try:
            detail = info(obj)
            if not detail:
                continue
            if action == "inspect_app":
                if detail["name"] or obj.CurrentControlType == uia.UIA_EditControlTypeId:
                    found.append(detail)
            elif detail["control"] == args["control"]:
                match = obj
                break
            work.extend(children(obj))
        except Exception:
            continue
    if action == "inspect_app":
        return found
    if not match or info(match) != args["expected"]:
        raise ValueError("That control changed. Inspect the app again.")
    try:
        if action == "click":
            control = match.GetCurrentPattern(uia.UIA_InvokePatternId)
            control.QueryInterface(uia.IUIAutomationInvokePattern).Invoke()
        elif action == "type_text" and match.CurrentControlType == uia.UIA_EditControlTypeId:
            control = match.GetCurrentPattern(uia.UIA_ValuePatternId)
            value = control.QueryInterface(uia.IUIAutomationValuePattern)
            if value.CurrentIsReadOnly or match.CurrentIsPassword:
                raise ValueError("This field is unavailable.")
            value.SetValue((value.CurrentValue or "") + args["text"])
        else:
            raise ValueError("Unsupported control type.")
    except Exception:
        raise ValueError("The window does not support this accessibility action.") from None
    return "Action performed."
