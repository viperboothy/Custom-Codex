// Only the signed, paired desktop can ask for one visit to the fixed Billing URL.
// No permission to browse tab contents, inspect cookies, or run arbitrary URLs.
"use strict";
const local = "http://127.0.0.1:47371/custom-codex-credit/";
const billing = "https://platform.openai.com/settings/organization/billing/overview#custom-codex-credit";
const alarm = "check-credit";
const isHex = s => typeof s === "string" && /^[0-9a-f]{64}$/.test(s);
const hex = bytes => Array.from(new Uint8Array(bytes), n => n.toString(16).padStart(2,"0")).join("");
const data = s => new Uint8Array(s.match(/../g).map(p => parseInt(p,16)));
const bytes = s => new TextEncoder().encode(s);

async function request(packet) {
  const body = JSON.stringify(packet);
  if (body.length > 512) return null;
  const r = await fetch(local + "message", {method:"POST", body, credentials:"omit", redirect:"error",
    cache:"no-store", referrerPolicy:"no-referrer", signal:AbortSignal.timeout(5000),
    headers:{"Content-Type":"application/json","X-Custom-Codex":"credit-1"}});
  return r.ok ? r.json() : null;
}

async function poll() {
  const {credit} = await chrome.storage.local.get("credit");
  if (!isHex(credit?.key) || !isHex(credit?.mark)) return;
  const key = await crypto.subtle.importKey("raw", data(credit.key),
    {name:"HMAC",hash:"SHA-256"}, false, ["sign","verify"]);
  const valid = (sig, message) => isHex(sig) && crypto.subtle.verify("HMAC", key, data(sig), bytes(message));
  const challenge = hex(crypto.getRandomValues(new Uint8Array(32)));
  const r = await request({challenge});
  if (r?.version !== 2 || !isHex(r.nonce) || !["check","refresh"].includes(r.command) ||
      !await valid(r.proof,"app:" + challenge + ":" + r.nonce + ":" + r.command)) return;
  const value = "background";
  const proof = hex(await crypto.subtle.sign("HMAC",key,bytes("tab:" + r.nonce + ":" + value)));
  const reply = await request({nonce:r.nonce,value,proof});
  if (!reply?.ok || !isHex(reply.id) ||
      !await valid(reply.proof,"open:" + r.nonce + ":" + reply.id)) return;
  const current = (await chrome.storage.local.get("credit")).credit;
  if (current?.key !== credit.key || current?.mark !== credit.mark) return;
  const tab = await chrome.tabs.create({active:false, url:billing + "-" + reply.id});
  await chrome.storage.session.set({visit:{id:tab.id, token:reply.id, expires:Date.now()+75000}});
}

async function schedule() {
  const {credit} = await chrome.storage.local.get("credit");
  if (isHex(credit?.key) && isHex(credit?.mark)) {
    if (!await chrome.alarms.get(alarm)) await chrome.alarms.create(alarm, {periodInMinutes:1});
    await poll();
  } else {
    await chrome.alarms.clear(alarm);
  }
}

async function forget(id) {
  const {visit} = await chrome.storage.session.get("visit");
  if (visit?.id === id) await chrome.storage.session.remove("visit");
}

async function owned(sender, token) {
  const {visit} = await chrome.storage.session.get("visit");
  return visit?.id === sender.tab.id && visit.token === token && Date.now() < visit.expires;
}

async function temporary(sender, token, packet) {
  if (!await owned(sender, token)) return null;
  if (packet.closeCheck !== token) return request(packet);
  // Check with the original document, then recheck ownership and focus.
  // A tab the user selected, pinned, repurposed or navigated is theirs.
  const id = sender.tab.id;
  if (!sender.documentId || !await chrome.tabs.sendMessage(id, {check:token},
      {documentId:sender.documentId}) || !await owned(sender,token)) return null;
  const current = await chrome.tabs.get(id);
  if (current.active || current.pinned || current.pendingUrl) return null;
  await chrome.tabs.remove(id);
  return true;
}

chrome.runtime.onMessage.addListener((packet, sender, respond) => {
  if (sender.id !== chrome.runtime.id || sender.frameId !== 0 || !sender.tab ||
      !packet || typeof packet !== "object") return false;
  const keys = Object.keys(packet).sort().join(",");
  const setup = sender.url?.startsWith(local + "setup#");
  const token = sender.url?.startsWith(billing+"-") ? sender.url.slice(billing.length+1) : "";
  const visit = isHex(token);
  if (setup ? keys !== "ticket" || sender.url !== local + "setup#" + packet.ticket :
      (!visit && sender.url !== billing) || packet.value === "background" ||
      !(["challenge", "nonce,proof,value"].includes(keys) ||
        (visit && keys === "closeCheck" && packet.closeCheck === token))) return false;
  (visit ? temporary(sender,token,packet) : request(packet)).then(respond).catch(() => respond(null));
  return true;
});

chrome.runtime.onStartup.addListener(() => schedule().catch(() => {}));
chrome.runtime.onInstalled.addListener(() => schedule().catch(() => {}));
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && changes.credit) schedule().catch(() => {});
});
chrome.alarms.onAlarm.addListener(a => {
  if (a.name === alarm) poll().catch(() => {});
});
chrome.tabs.onActivated.addListener(({tabId}) => forget(tabId).catch(() => {}));
chrome.tabs.onRemoved.addListener(id => forget(id).catch(() => {}));
