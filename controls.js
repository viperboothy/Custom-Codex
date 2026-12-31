// macOS System Events. Arguments are JSON on stdin. No keystrokes or script interpolation.
ObjC.import("Foundation")
function run() {
    try {
        const bytes = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile
        const input = ObjC.unwrap($.NSString.alloc.initWithDataEncoding(bytes, $.NSUTF8StringEncoding))
        const request = JSON.parse(input)
        return JSON.stringify({result: operate(request[0], request[1])})
    } catch (e) {
        return JSON.stringify({error: e instanceof Error && e.message.startsWith("Control")
            ? e.message : "Check Accessibility and Automation permissions for Custom Codex in System Settings."})
    }
}
function safe(fn) {
    try { return fn() || "" } catch (e) { return "" }
}
function operate(action, args) {
    const events = Application("System Events")
    const processes = events.applicationProcesses.whose({backgroundOnly: false})()
    const names = processes.map(p => safe(() => p.name()))
    if (action === "list") {
        return names.filter(n => n && !/custom codex/i.test(n)).sort()
    }
    const matches = processes.filter((p, i) => names[i] === args.app && !/custom codex/i.test(names[i]))
    if (matches.length !== 1) throw Error("Control unavailable. Open one instance of the approved app.")
    const app = matches[0]
    const pid = String(app.unixId())
    const work = app.windows().map((node, i) => ({node: node, key: pid + ":" + i}))
    const found = []
    for (let n = 0; work.length > 0 && n < 600 && found.length < 180; n++) {
        const current = work.shift()
        const obj = current.node
        const role = safe(() => obj.role())
        const subrole = safe(() => obj.subrole())
        if (!role || /secure|password/i.test(role + subrole)) continue
        const name = String(safe(() => obj.name()) || safe(() => obj.description())).slice(0, 140)
        const detail = {control: current.key, role: role, name: name}
        const editable = role === "AXTextField" || role === "AXTextArea"
        if (action === "inspect_app" && (name || editable)) found.push(detail)
        if (action !== "inspect_app" && current.key === args.control) {
            if (args.expected.name !== name || args.expected.role !== role ||
                args.expected.control !== current.key || !safe(() => obj.enabled())) {
                throw Error("Control changed. Inspect this app again.")
            }
            if (action === "click") {
                obj.actions.byName("AXPress").perform()
            } else if (action === "type_text" && editable) {
                const previous = obj.value()
                if (typeof previous !== "string") throw Error("Control is not a plain text field.")
                obj.value = previous + args.text
            } else throw Error("Control does not support that action.")
            return "Action performed."
        }
        const children = safe(() => obj.uiElements()) || []
        children.slice(0, 120).forEach((child, i) => work.push({node: child, key: current.key + "." + i}))
    }
    if (action === "inspect_app") return found
    throw Error("Control no longer exists. Inspect this app again.")
}
