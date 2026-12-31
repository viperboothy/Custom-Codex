// Execute the shipped reader with a synthetic DOM. Only the test server on
// loopback is reachable. Both the GM adapter and Chromium worker use real HMAC.
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const crypto = require("node:crypto").webcrypto;
const [dir,kind] = process.argv.slice(2);
const read = name => fs.readFileSync(path.join(dir, name), "utf8");
const reader = read("credit_reader.user.js");
const input = new URL(fs.readFileSync(0,"utf8").trim());
assert.equal(input.hostname, "127.0.0.1");
assert.equal(input.protocol, "http:");
const local = "http://127.0.0.1:47371/custom-codex-credit/";
const billing = "https://platform.openai.com/settings/organization/billing/overview#custom-codex-credit";
const store = {};
const sent = [];
const packets = [];
let worker, fakeApp = false, alarmHandler;
async function post(url, options) {
  assert.equal(url, local + "message");
  assert.equal(options.method, "POST");
  assert.equal(options.headers["X-Custom-Codex"], "credit-1");
  const packet = JSON.parse(options.body);
  packets.push(packet);
  if (Object.hasOwn(packet, "value")) sent.push(packet.value.replace(/^(firefox|chromium):(?=-?\d+$)/, ""));
  if (fakeApp) {
    assert.deepEqual(Object.keys(packet), ["challenge"]);
    return new Response(JSON.stringify({proof:"2".repeat(64), nonce:"1".repeat(64), command:"check"}));
  }
  if (kind === "chromium") {
    assert.equal(options.credentials, "omit");
    assert.equal(options.redirect, "error");
  }
  const target = new URL(url);
  target.port = input.port;
  return fetch(target, options);
}
if (kind === "chromium") {
  const noop={addListener:()=>{}};
  vm.runInNewContext(read("credit_worker.js"), {
    crypto, TextEncoder, AbortSignal, fetch:post, chrome:{
      runtime:{id:"test-addon",onStartup:noop,onInstalled:noop,onMessage:{addListener:fn=>{worker=fn;}}},
      storage:{onChanged:noop,local:{get:async k=>({[k]:store[k]})}},
      alarms:{onAlarm:{addListener:fn=>alarmHandler=fn}},tabs:{onActivated:noop,onRemoved:noop}
    }
  });
  for (const extra of [{url:billing.split("#")[0]}, {frameId:1}, {id:"different"}, {url:billing+"x"}]) {
    assert.equal(worker({challenge:"a".repeat(64)}, {url:billing,frameId:0,id:"test-addon",tab:{},...extra},()=>{}),false);
  }
  assert.equal(worker({nonce:"a",proof:"b",value:"background"},
    {url:billing,frameId:0,id:"test-addon",tab:{}},()=>{}),false);
  assert.equal(worker({closeCheck:"a".repeat(64)},
    {url:billing,frameId:0,id:"test-addon",tab:{}},()=>{}),false);
}

function element(text="") {
  return {innerText:text, textContent:text, style:{}, append(...children) { this.children=children; },
    getClientRects() {return this.hidden ? [] : [{}];}, getAttribute:()=>null, closest:()=>null,
    checkVisibility:()=>true, getBoundingClientRect:()=>({width:80,height:30}),
    remove(){this.removed=true;}};
}
function createPage(url) {
  const location = new URL(url);
  const page = {location, age:2200, amount:"$1,234.50", label:"API credit balance", org:"Test organization",
    count:1, menus:1, busy:false, events:{}, hidden:false, reloads:0, scheduled:null,
    ids:{status:element(),title:element(),connect:element()}, time:Date.now()};
  location.replace = to => { page.next=to; };
  location.reload = () => { page.reloads++; };
  const body = element();
  body.appendChild = node => { page.host = node; };
  const document = {
    body, createElement:() => Object.assign(element(), {attachShadow:()=>({appendChild:box=>{page.box=box;}})}),
    getElementById:id=>page.ids[id],
    addEventListener:(name, fn)=>page.events[name]=fn,
    removeEventListener:name=>delete page.events[name],
    querySelectorAll:selector=>{
      if (selector === "details") return [];
      if (selector.startsWith("button")) return Array.from({length:page.menus},()=>element(page.org));
      if (selector.includes("dialog")) return page.busy ? [element()] : [];
      throw Error("Unexpected selector");
    },
    createTreeWalker:()=>{
      const rows = Array.from({length:page.count},()=>{
        const label = element(page.label);
        label.hidden = page.hidden;
        label.parentElement = element(page.label + "\n" + page.amount + "\n\nNext expiration: $3.00 on January 4");
        label.parentElement.parentElement = body;
        return {nodeValue:page.label,parentElement:label};
      });
      return {nextNode:()=>rows.shift()};
    }
  };
  const window={addEventListener:(name, fn)=>page.events[name]=fn};
  window.self = window.top = window;
  const adapter = kind === "firefox" ? {
    GM_getValue:(k,d)=>store[k]||d,
    GM_setValue:(k,v)=>{store[k]=v;},
    GM_xmlhttpRequest:async o=>{
      assert.equal(o.anonymous, true);
      const r = await post(o.url, {method:o.method,headers:o.headers,body:o.data});
      o.onload({status:r.status, finalUrl:o.url, responseText:await r.text()});
    }
  } : {chrome:{
    storage:{local:{get:async k=>({[k]:store[k]}),set:async o=>Object.assign(store,o)}},
    runtime:{sendMessage:message=>new Promise((resolve,reject)=>{
      if (!worker(message,{frameId:0,id:"test-addon",url:location.href,tab:{}},resolve)) reject(Error());
    })}
  }};
  const context = {...adapter, document, window, location, crypto, TextEncoder, NodeFilter:{SHOW_TEXT:4},
    Date:class extends Date {static now(){return page.time;}},
    performance:{now:()=>page.age,get timeOrigin(){return page.time - page.age;}},
    setTimeout:(fn, delay)=>{
      if (delay === 1600) { page.duringRead?.(); queueMicrotask(fn); }
      else {page.scheduled=fn;page.delay=delay;}
      return fn;
    }, clearTimeout:fn=>{ if (page.scheduled === fn) page.scheduled=null; }
  };
  page.run=()=>vm.runInNewContext(reader,context);
  page.repeat=async()=>{
    assert.equal(typeof page.scheduled,"function");
    const callback=page.scheduled;
    page.scheduled=null;
    await callback();
  };
  page.action=()=>page.box.children[2];
  page.note=()=>page.box.children[1].textContent;
  return page;
}
async function until(fn) {
  for (let i=0;i<300&&!fn();++i) await new Promise(resolve=>setTimeout(resolve,5));
  assert.ok(fn(), "Reader did not reach the expected state");
}
async function main() {
  const setup=createPage(local+"setup"+input.hash);
  setup.run();
  assert.equal(setup.ids.title.textContent, "Reader installed");
  assert.ok(setup.ids.status.textContent.includes(input.hash.slice(1,7).toUpperCase()));
  await setup.ids.connect.onclick({isTrusted:false});
  assert.equal(packets.length,0);
  await setup.ids.connect.onclick({isTrusted:true});
  assert.equal(setup.next,billing);
  assert.ok(store.credit.key);
  for (const url of [billing.split("#")[0],billing+"x",billing.replace("platform","other")]) {
    const ignored=createPage(url);
    ignored.run();
    assert.equal(ignored.host,undefined);
  }
  assert.equal(packets.length,1);
  const tab=createPage(billing);
  tab.run();
  await until(()=>tab.scheduled);
  assert.equal(sent.at(-1),"confirm");
  assert.equal(tab.action().textContent,"Use this balance");
  tab.action().onclick({isTrusted:false});
  assert.ok(!store.credit.mark);
  tab.action().onclick({isTrusted:true});
  await until(()=>sent.at(-1)==="123450" && tab.scheduled);
  assert.equal(tab.action().textContent, "Pause reader");
  assert.ok(store.credit.mark && store.credit.mark !== tab.org);
  await tab.repeat();
  assert.equal(sent.at(-1),"ready");
  const good={amount:tab.amount,label:tab.label,busy:false,menus:1,count:1,hidden:false,org:tab.org};
  for (const [override,expected] of [
    [{amount:"Next expiration: $25.00"},"missing"], [{amount:"$1.002"},"missing"],
    [{amount:"$12 $20"},"missing"], [{amount:"€25.10"},"missing"], [{amount:"$1,2.50"},"missing"],
    [{count:2},"missing"], [{count:0},"missing"], [{hidden:true},"missing"],
    [{label:"Monthly limit"},"missing"], [{org:"Another organization"},"account"],
    [{busy:true},"busy"], [{menus:0},"menu"], [{menus:2},"menu"]
  ]) {
    Object.assign(tab,good,override);
    await tab.repeat();
    assert.equal(sent.at(-1),expected);
  }
  Object.assign(tab,good,{amount:"$77.22"});
  tab.duringRead = ()=>{ tab.amount="$77.33"; };
  const count = sent.length;
  await tab.repeat();
  assert.equal(sent.length,count);
  tab.duringRead=null;
  fakeApp=true;
  await tab.repeat();
  assert.equal(sent.length,count);
  assert.ok(tab.note().includes("Waiting for the paired"));
  fakeApp=false;
  Object.assign(tab,good);
  tab.age=910000;
  tab.events.keydown();
  await tab.repeat();
  assert.equal(tab.reloads,0);
  tab.time+=65000;
  tab.busy=true;
  await tab.repeat();
  assert.equal(tab.reloads,0);
  tab.busy=false;
  await tab.repeat();
  assert.equal(tab.reloads,1);
  assert.ok(tab.host.removed);
  await new Promise(resolve=>setTimeout(resolve,2050));
  const next=createPage(billing);
  next.amount="USD 45.67";
  next.run();
  await until(()=>next.scheduled);
  assert.equal(sent.at(-1),"4567");
  next.action().onclick({isTrusted:true});
  await until(()=>next.next);
  assert.equal(next.next,billing.split("#")[0]);
  assert.equal(sent.at(-1),"paused");
  assert.ok(packets.some(p=>p.value===kind+":4567"));
  if (kind==="chromium") {
    const start=packets.length;
    alarmHandler({name:"check-credit"});
    await until(()=>packets.length===start+2);
    assert.equal(sent.at(-1),"background");
  }
  assert.ok(!JSON.stringify(packets).includes(store.credit.mark));
  assert.ok(!JSON.stringify(packets).includes("organization"));
  assert.equal(sent.filter(v=>/^-?\d+$/.test(v)).length,2);
  console.log(kind,"complete");
}
main().catch(e=>{console.error(e);process.exitCode=1;});
