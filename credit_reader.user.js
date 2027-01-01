// ==UserScript==
// @name         Custom Codex Credit
// @namespace    local.customcodex.desktop
// @version      3.0.5
// @description  Read the displayed USD balance for this computer. Optional short checks close their own tab.
// @match        https://platform.openai.com/settings/organization/billing/overview*
// @match        http://127.0.0.1/custom-codex-credit/setup*
// @include      /^http:\/\/127\.0\.0\.1:47371\/custom-codex-credit\/setup(#.*)?$/
// @inject-into  content
// @noframes
// @run-at       document-idle
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_xmlhttpRequest
// @grant        window.close
// @connect      127.0.0.1
// @downloadURL  none
// @updateURL    none
// ==/UserScript==

(() => {
  "use strict";
  const local = "http://127.0.0.1:47371/custom-codex-credit/";
  const tab = "https://platform.openai.com/settings/organization/billing/overview#custom-codex-credit";
  const isHex = s => typeof s === "string" && /^[0-9a-f]{64}$/.test(s);
  const hex = bytes => Array.from(new Uint8Array(bytes), n => n.toString(16).padStart(2, "0")).join("");
  const bytes = s => new TextEncoder().encode(s);
  const gm = typeof GM_xmlhttpRequest === "function";
  const reader = gm ? "firefox" : "chromium";
  const read = async () => gm ? GM_getValue("credit", {}) : (await chrome.storage.local.get("credit")).credit || {};
  const store = async credit => gm ? GM_setValue("credit", credit) : chrome.storage.local.set({credit});

  function request(data) {
    if (!gm) return chrome.runtime.sendMessage(data);
    return new Promise((resolve, reject) => {
      GM_xmlhttpRequest({
        method: "POST", url: local + "message", anonymous: true, timeout: 5000, redirect: "error",
        headers: {"Content-Type": "application/json", "X-Custom-Codex": "credit-1"},
        data: JSON.stringify(data),
        onload: r => {
          try {
            if (r.status !== 200 || (r.finalUrl && r.finalUrl !== local + "message")) throw Error();
            resolve(JSON.parse(r.responseText));
          } catch { reject(Error()); }
        },
        onabort: reject, ontimeout: reject, onerror: reject
      });
    });
  }

  // A new local challenge is required before each reading. Never send a
  // figure to another process that happens to listen on the same port.
  async function authenticate(secret) {
    const key = await crypto.subtle.importKey("raw",
      new Uint8Array(secret.match(/../g).map(p => parseInt(p, 16))),
      {name:"HMAC", hash:"SHA-256"}, false, ["sign", "verify"]);
    const challenge = hex(crypto.getRandomValues(new Uint8Array(32)));
    const r = await request({challenge});
    if (!r || !isHex(r.nonce) || !isHex(r.proof) || !["check", "refresh"].includes(r.command)) throw Error();
    const signature = new Uint8Array(r.proof.match(/../g).map(p => parseInt(p, 16)));
    if (!await crypto.subtle.verify("HMAC", key, signature,
        bytes("app:" + challenge + ":" + r.nonce + ":" + r.command))) throw Error();
    return {
      refresh: r.command === "refresh",
      version: r.version,
      async send(value, destination = tab) {
        const proof = hex(await crypto.subtle.sign("HMAC", key, bytes("tab:" + r.nonce + ":" + value)));
        if (location.href !== destination) throw Error();
        const reply = await request({nonce: r.nonce, value, proof});
        if (!reply?.ok) throw Error();
        if (destination !== tab) {
          if (!isHex(reply.finish) || !await crypto.subtle.verify("HMAC", key,
            new Uint8Array(reply.finish.match(/../g).map(p => parseInt(p,16))),
            bytes("finish:" + r.nonce + ":" + value))) throw Error();
        }
      }
    };
  }

  function setup(ticket) {
    const status = document.getElementById("status");
    const connect = document.getElementById("connect");
    if (!status || !connect || !isHex(ticket)) return;
    const installer = document.getElementById("installer");
    const pair = document.getElementById("pair");
    if (installer && pair && document.getElementById("expired")?.hidden) {
      installer.hidden = true;
      pair.hidden = false;
    }
    document.querySelectorAll("details").forEach(e => e.open = false);
    document.getElementById("title").textContent = "Reader installed";
    status.textContent = "Check that code " + ticket.slice(0, 6).toUpperCase() +
      " matches the code shown in Custom Codex on this device. Only connect if you opened this setup page from the app.";
    connect.textContent = "Connect and open Billing";
    connect.disabled = false;
    connect.onclick = async event => {
      if (!event.isTrusted || connect.disabled || location.href !== local + "setup#" + ticket) return;
      connect.disabled = true;
      try {
        const response = await request({ticket});
        if (!isHex(response?.key)) throw Error();
        await store({key: response.key});
        if ((await read()).key !== response.key) throw Error();
        location.replace(tab);
      } catch {
        status.textContent = "Pairing did not finish. Disconnect in API Credit if needed, then reopen setup.";
      }
    };
  }

  function visible(node) {
    if (!node || !node.getClientRects().length || node.closest('[hidden],[aria-hidden="true"],[inert]')) return false;
    if (typeof node.checkVisibility === "function") return node.checkVisibility({opacityProperty:true,visibilityProperty:true});
    return getComputedStyle(node).visibility === "visible";
  }

  function money(text) {
    const m = /^([-−]?)\s*(?:\$|USD\s+)\s*([-−]?)([0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3})(?:\.([0-9]{1,2}))?(?:\s*USD)?$/i.exec(text.trim());
    if (!m || (m[1] && m[2])) return null;
    const amount = Number(m[3].replace(/,/g, "")) * 100 + Number((m[4] || "").padEnd(2,"0"));
    return amount * (m[1] || m[2] ? -1 : 1);
  }

  // The next rendered line of the labelled block is the value. No search
  // through unrelated dollar amounts, credit grants or expiration details.
  function balance() {
    const label = /^(?:(?:API|Prepaid)\s+)?credit balance\s*:?$/i;
    const values = [];
    const nodes = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let node = nodes.nextNode(); node; node = nodes.nextNode()) {
      if (!label.test(node.nodeValue.trim())) continue;
      let el = node.parentElement;
      if (!visible(el) || el.closest("input,textarea,select,script,style,template,[contenteditable]")) continue;
      let value = null;
      for (let i = 0; el && el !== document.body && i < 5; ++i, el = el.parentElement) {
        const lines = (el.innerText || "").split(/\n/).map(s => s.trim()).filter(Boolean);
        if (lines.length < 2) continue;
        if (label.test(lines[0])) value = money(lines[1]);
        break;
      }
      values.push(value);
    }
    return values.length === 1 ? values[0] : null;
  }

  // Keep the comparison local to the browser. The app never sees this text
  // or its digest. This is a guard against changing the visible organization.
  async function accountMark() {
    const menus = Array.from(document.querySelectorAll('button[aria-haspopup="menu"]'))
      .filter(e => visible(e) && e.innerText.trim());
    if (menus.length !== 1) return "";
    const label = menus[0].innerText.trim() + "\n" + (menus[0].getAttribute("aria-label") || "");
    return hex(await crypto.subtle.digest("SHA-256", bytes(label)));
  }

  function busy() {
    return Array.from(document.querySelectorAll(
      'dialog[open],[role="dialog"],[role="alertdialog"],[role="menu"],[aria-expanded="true"][aria-haspopup],input,textarea,select,[contenteditable=true],iframe'
    )).some(el => visible(el) && el.getBoundingClientRect().width > 12 && el.getBoundingClientRect().height > 8);
  }

  // A small, isolated indicator on the explicitly opened sync tab only.
  function indicator() {
    const host = document.createElement("div");
    host.style.cssText = "position:fixed;bottom:12px;left:50%;transform:translateX(-50%);width:max-content;z-index:2147483000;max-width:calc(100vw - 24px)";
    const root = host.attachShadow({mode:"closed"});
    const box = document.createElement("div");
    box.style.cssText = "background:#14212b;color:#e6f1fa;border:1px solid #45605f;border-radius:12px;padding:12px 15px;font:13px/1.45 system-ui;max-width:370px;box-shadow:0 3px 16px #0003";
    const title = document.createElement("strong");
    title.textContent = "Custom Codex · API credit";
    title.style.color = "#80e7ca";
    const note = document.createElement("div");
    const action = document.createElement("button");
    action.style.cssText = "cursor:pointer;margin-top:8px;background:#80e7ca;color:#101d21;border:none;border-radius:6px;font-weight:600;padding:6px 10px";
    box.append(title, note, action);
    root.appendChild(box);
    document.body.appendChild(host);
    return {remove: () => host.remove(), show(text, caption, onClick) {
      note.textContent = text;
      action.hidden = !caption;
      action.textContent = caption || "";
      action.onclick = e => { if (e.isTrusted && onClick) onClick(); };
    }};
  }

  async function watch() {
    const initial = await read();
    if (!isHex(initial.key) || location.href !== tab) return;
    const banner = indicator();
    let stopped = false, active = false, retry = false, lastInput = 0, lastValue = null, sent = 0, timer;
    const here = () => !stopped && location.href === tab;
    const inputs = ["keydown","pointerdown","input","wheel","touchstart"];
    const interact = () => { lastInput = Date.now(); };
    const stop = () => {
      stopped = true;
      clearTimeout(timer);
      banner.remove();
      for (const event of inputs) document.removeEventListener(event, interact, true);
    };
    for (const event of inputs) document.addEventListener(event, interact, {capture:true, passive:true});
    for (const event of ["hashchange","popstate"]) window.addEventListener(event, () => { if (!here()) stop(); });
    window.addEventListener("pagehide", stop, {once:true});

    async function tick() {
      if (!here()) return stop();
      if (active) {
        retry = true;
        return;
      }
      active = true;
      let delay = 30000;
      try {
        const link = await read();
        if (link.key !== initial.key) return stop();
        const app = await authenticate(link.key);
        if (!here()) return stop();
        const mark = await accountMark();
        if (!here()) return stop();
        const cents = balance();
        const age = Math.max(performance.now(), Date.now() - performance.timeOrigin);
        const refresh = age >= 900000 || (app.refresh && sent > 0);
        const idle = Date.now() - lastInput > 60000;
        if (busy()) {
          banner.show("Waiting for you to finish using Billing.");
          await app.send("busy");
        } else if (cents === null) {
          banner.show("Waiting for API credit balance. Check sign-in and the English Billing overview.");
          delay = age < 45000 ? 4000 : 30000;
          await app.send("missing");
        } else if (!mark) {
          banner.show("Expand the Billing sidebar to show the organization.");
          await app.send("menu");
        } else if (!link.mark) {
          banner.show("Check the organization. Share this balance with Custom Codex on this computer? This tab refreshes every 15 minutes while open and idle.", "Use this balance", async () => {
            if (!here() || busy() || (await accountMark()) !== mark || (await read()).key !== initial.key) return;
            await store({key: link.key, mark});
            clearTimeout(timer);
            tick();
          });
          await app.send("confirm");
        } else if (link.mark !== mark) {
          banner.show("Account label changed. Return to the selected organization or disconnect and pair again.");
          await app.send("account");
        } else if (refresh && idle) {
          if (here() && !busy()) {
            stop();
            location.reload();
          }
        } else if (refresh) {
          banner.show("This tab will refresh when idle.");
          await app.send("busy");
        } else {
          if (lastValue !== cents) {
            await new Promise(resolve => setTimeout(resolve, 1600));
            if (!here() || busy() || balance() !== cents || await accountMark() !== mark || !here()) {
              delay = 4000;
              return;
            }
            await app.send(app.version === 2 ? reader + ":" + cents : String(cents));
            lastValue = cents;
            sent = Date.now();
          } else {
            await app.send("ready");
          }
          banner.show("Balance sent at " + new Date(sent).toLocaleTimeString() +
            ". For updates after closing this tab, choose API Credit → Reader in Custom Codex.", "Pause reader", async () => {
            if (!here()) return;
            stop();
            try { await (await authenticate(initial.key)).send("paused"); } catch {}
            if (location.href === tab) location.replace(tab.split("#")[0]);
          });
        }
      } catch {
        if (here()) banner.show("Waiting for the paired Custom Codex app. Check that it is running with the same profile.", "Stop trying", () => {
          if (here()) {
            stop();
            location.replace(tab.split("#")[0]);
          }
        });
      } finally {
        active = false;
        if (here()) timer = setTimeout(tick, retry ? 0 : delay);
        else stop();
        retry = false;
      }
    }
    banner.show("Checking the connection to this computer…");
    await tick();
  }

  // A temporary visit must be authorized by the paired desktop, including
  // the exact one-time identifier. Never close a regular sync or billing tab.
  async function visit(token) {
    const url = tab + "-" + token;
    let touched = false;
    const keep = () => { touched = true; };
    const here = () => location.href === url;
    for (const event of ["keydown", "pointerdown", "input", "wheel", "touchstart"]) {
      document.addEventListener(event, keep, {capture:true, passive:true});
    }
    for (const event of ["pagehide", "popstate", "hashchange"]) window.addEventListener(event, keep);
    const initial = await read();
    if (!isHex(initial.key) || !isHex(initial.mark) || !here()) return;
    const report = async value => {
      const link = await read();
      if (!here() || link.key !== initial.key || link.mark !== initial.mark) throw Error();
      const app = await authenticate(link.key);
      if (app.version !== 2) throw Error();
      await app.send(reader + ":" + token + ":" + value, url);
    };
    await report("begin");
    if (!here()) return;
    const banner = indicator();
    banner.show("Temporary balance check. This tab will close automatically.", "Keep open", keep);
    const start = Date.now();
    let result = "missing";
    const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
    while (here() && Date.now() - start < 35000) {
      if (touched) {
        result = "busy";
        break;
      }
      const mark = await accountMark();
      const cents = balance();
      if (busy()) result = "busy";
      else if (!mark) result = "menu";
      else if (mark !== initial.mark) result = "account";
      else if (cents === null) result = "missing";
      else {
        await wait(1600);
        if (here() && !touched && !busy() && balance() === cents && await accountMark() === mark) {
          result = String(cents);
          break;
        }
        result = "missing";
      }
      await wait(1000);
    }
    if (!here()) return;
    if (touched) result = "busy";
    await report(result);
    if (!here() || touched || !/^-?\d+$/.test(result) || busy()) {
      if (here()) banner.show("This tab is staying open. Check API Credit → Reader in Custom Codex.");
      if (/^-?\d+$/.test(result)) await report("stuck");
      return;
    }
    banner.show("Balance sent. Closing this check tab…");
    // Browser settings, a changed document, or user focus can prevent
    // closing. Pause further visits instead of leaving more tabs behind.
    setTimeout(() => {
      if (here()) {
        banner.show("Balance sent. Close this tab and check API Credit → Reader before retrying.");
        report("stuck").catch(() => {});
      }
    }, 2400);
    if (gm) window.close();
    else {
      chrome.runtime.onMessage.addListener((message, sender, reply) => {
        if (sender.id === chrome.runtime.id && message?.check === token)
          reply(here() && !touched && !busy());
      });
      await chrome.runtime.sendMessage({closeCheck: token});
    }
  }

  if (window.top !== window.self) return;
  if (location.href.startsWith(local + "setup#")) setup(location.hash.slice(1));
  else if (location.href === tab) watch().catch(() => {});
  else if (location.href.startsWith(tab + "-")) {
    const token = location.href.slice(tab.length + 1);
    if (isHex(token)) visit(token).catch(() => {});
  }
})();
