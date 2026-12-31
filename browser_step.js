// Input is data, never executable test code.
(step => {
  try {
    const items = document.querySelectorAll(step.selector);
    if (step.action === "absent" && !items.length) return "ok";
    if (items.length !== 1) return items.length ? "matched multiple controls" : "target missing";
    const el = items[0];
    if (step.action === "absent") return "target still present";
    if (!el.getClientRects().length || !el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}))
      return "not visible";
    switch (step.action) {
      case "visible": break;
      case "click":
        if (el.matches(':disabled,[aria-disabled=true],input[type=file]')) return "not clickable";
        el.click();
        break;
      case "fill": {
        if (!el.matches('textarea,input[type=text],input[type=search],input[type=email],input:not([type])') ||
            el.disabled || el.readOnly) return "not a text field";
        const proto=el.tagName==="INPUT"?HTMLInputElement.prototype:HTMLTextAreaElement.prototype;
        Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, step.value);
        el.dispatchEvent(new Event("input",{bubbles:true}));
        el.dispatchEvent(new Event("change",{bubbles:true}));
        break;
      }
      case "contains": if (!el.innerText?.includes(step.value)) return "expected text missing"; break;
      case "expanded": if (!el.open && el.getAttribute("aria-expanded")!=="true") return "not expanded"; break;
      case "checked": if (!el.checked && el.getAttribute("aria-checked")!=="true") return "not checked"; break;
      case "focus": el.focus(); if (document.activeElement!==el) return "cannot receive focus"; break;
      case "focused": if (document.activeElement!==el) return "does not have focus"; break;
      default: return "unknown action";
    }
    return "ok";
  } catch { return "invalid selector or action"; }
})
