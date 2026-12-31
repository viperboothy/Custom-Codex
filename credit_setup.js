// The local setup page only prepares the reader and explains installation.
// Pairing still requires a trusted click handled inside the installed reader.
(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const base = "/custom-codex-credit/";
  const ticket = location.hash.slice(1);
  const connect = byId("connect");
  let installed = false, cancelled = false, waitForReturn = false, expires = 0, returning = false;
  const browser = /Edg\//.test(navigator.userAgent) ? "edge" :
    /(Chrome|Chromium)\//.test(navigator.userAgent) ? "chrome" : "firefox";
  function select(name) {
    document.querySelectorAll("[data-browser]").forEach(el => {
      el.setAttribute("aria-pressed", String(el.dataset.browser === name));
    });
    byId("firefox").hidden = name !== "firefox";
    byId("chromium").hidden = name === "firefox";
    byId("extensions").textContent = name === "edge" ? "edge://extensions" : "chrome://extensions";
    byId("notice").textContent = "";
    byId("manual").hidden = true;
  }
  function expired() {
    cancelled = true;
    byId("pair").hidden = byId("installer").hidden = byId("manual").hidden = true;
    byId("expired").hidden = false;
    byId("expiry").textContent = "Setup closed";
    byId("notice").textContent = "";
  }
  async function guide(action) {
    const r = await fetch(base + "guide", {
      method:"POST", credentials:"omit", mode:"same-origin", redirect:"error", cache:"no-store", referrerPolicy:"origin",
      headers:{"Content-Type":"application/json","X-Custom-Codex":"credit-1"},
      body:JSON.stringify({ticket, action})
    });
    if (r.status === 403 || r.status === 404) expired();
    if (!r.ok) throw Error();
    return r.json();
  }
  function clock() {
    if (cancelled || !expires) return;
    const left = Math.ceil((expires - Date.now()) / 60000);
    if (left <= 0) return expired();
    byId("expiry").textContent = "Private setup · " + left + " min left";
  }
  async function copy(value, note) {
    if (cancelled) return;
    const manual = byId("manual");
    const source = document.activeElement;
    manual.hidden = true;
    try {
      await navigator.clipboard.writeText(value);
      byId("notice").textContent = note;
      if (source?.tagName === "BUTTON" && !source.dataset.copying) {
        const title = source.textContent;
        source.dataset.copying = "true";
        source.textContent = "Copied ✓";
        setTimeout(() => { source.textContent = title; delete source.dataset.copying; }, 1800);
      }
    } catch {
      manual.hidden = false;
      manual.value = value;
      manual.focus();
      manual.select();
      byId("notice").textContent = "Select and copy the text below.";
    }
  }
  async function detect() {
    if (connect.disabled || installed || cancelled) return;
    installed = true;
    byId("installer").hidden = byId("manual").hidden = true;
    byId("notice").textContent = "";
    byId("pair").hidden = false;
    try { await guide("detected"); } catch { /* The pairing action verifies the ticket again. */ }
  }
  if (!/^[a-f0-9]{64}$/.test(ticket) || window.self !== window.top) return expired();
  select(browser);
  document.querySelectorAll("[data-browser]").forEach(el => {
    el.onclick = () => select(el.dataset.browser);
  });
  byId("address").onclick = () => copy(byId("extensions").textContent, "Address copied. Paste it into a new tab.");
  byId("link").onclick = () => copy(byId("install").href, "Local install link copied.");
  byId("folder").onclick = async event => {
    if (!event.isTrusted || installed || cancelled) return;
    try {
      const response = await guide("extension");
      if (!response.folder) throw Error();
      await copy(response.folder, "Folder ready. Paste its path into the Load unpacked window.");
      installedSoon();
    } catch {
      if (!cancelled) byId("notice").textContent = "Choose Extension folder in Custom Codex to open the folder.";
    }
  };
  byId("script").onclick = async () => {
    try {
      const r = await fetch(base + "reader.user.js", {credentials:"omit", mode:"same-origin", redirect:"error"});
      if (!r.ok) throw Error();
      await copy(await r.text(), "Reader copied. Paste it into a new script in Violentmonkey and save.");
      installedSoon();
    } catch { expired(); }
  };
  byId("install").onclick = installedSoon;
  byId("recheck").onclick = () => { if (!installed && !cancelled) location.reload(); };
  // New extensions run on the next page load. Only reload after the user
  // has left to install, never while a pairing prompt is in progress.
  function installedSoon() {
    waitForReturn = true;
    // Some browsers leave setup visible in a second window and never
    // deliver a focus change. Do a single follow-up check in that case.
    setTimeout(recheck, 12000);
  }
  function recheck() {
    if (returning || document.hidden || !waitForReturn || installed || cancelled) return;
    returning = true;
    setTimeout(async () => {
      returning = false;
      if (installed || cancelled || document.hidden) return;
      try {
        await guide("check");
        if (!installed && !cancelled && !document.hidden) {
          waitForReturn = false;
          location.reload();
        }
      } catch { expired(); }
    }, 500);
  }
  window.addEventListener("focus", recheck);
  document.addEventListener("visibilitychange", recheck);
  new MutationObserver(detect).observe(connect, {attributes:true, attributeFilter:["disabled"]});
  detect();
  guide("check").then(r => {
    expires = Date.now() + r.expiresIn * 1000;
    clock();
    setInterval(clock, 10000);
  }).catch(expired);
})();
