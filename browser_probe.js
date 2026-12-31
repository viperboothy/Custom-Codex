// Runs in the browser's isolated application world. Never return page text, field values or console output.
(() => {
  const doc = document;
  const all = selectors => Array.from(doc.querySelectorAll(selectors));
  const visible = el => !!el && el.getClientRects().length > 0 &&
    el.checkVisibility({checkOpacity:true, checkVisibilityCSS:true});
  const links = all('a[href]');
  const errors = [], warnings = [], localLinks = [], missingTargets = [];
  let missing = 0, duplicate = 0, online = 0;
  const ids = new Set();
  for (const el of all('[id]')) {
    if (ids.has(el.id)) duplicate++;
    ids.add(el.id);
  }
  for (const el of links.slice(0, 500)) {
    let target;
    try { target = new URL(el.href, doc.baseURI); } catch { missing++; continue; }
    if (target.protocol !== location.protocol || target.host !== location.host) {
      if (/^https?:$/.test(target.protocol)) online++;
      continue;
    }
    if (target.pathname === location.pathname) {
      if (target.hash && target.hash !== '#top' && !target.hash.startsWith('#!')) {
        try {
          const name = decodeURIComponent(target.hash.slice(1));
          if (!doc.getElementById(name) && !doc.getElementsByName(name).length) {
            missing++;
            if (missingTargets.length<3 && /^[\w.-]{1,96}$/.test(name)) missingTargets.push(name);
          }
        } catch { missing++; }
      }
    } else if (!localLinks.includes(target.pathname) && target.pathname.length < 500)
      localLinks.push(target.pathname);
  }
  if (links.length > 500) warnings.push("Only the first 500 links were inspected.");
  if (missing) errors.push(missing + (missing===1 ? " broken link or missing section." : " broken links or missing sections."));
  if (duplicate) warnings.push(duplicate + " duplicate HTML id(s).");
  if (online) warnings.push("External destinations were not followed.");
  const docWidth = doc.scrollingElement?.scrollWidth || 0;
  const overflow = docWidth - (doc.scrollingElement?.clientWidth || innerWidth);
  if (overflow > 2) errors.push("Horizontal overflow of " + overflow + " px.");
  if (!doc.title.trim()) warnings.push("Missing page title.");
  if (!doc.querySelector('meta[name=viewport i]')) warnings.push("No mobile viewport declaration.");
  if (!doc.documentElement.lang) warnings.push("No document language.");
  if (!doc.querySelector("h1")) warnings.push("No main heading.");
  const images = all("img");
  const deadImages = images.filter(i => i.complete && !i.naturalWidth && (i.currentSrc || i.src) &&
      (!/^https?:/.test(i.currentSrc || i.src) || (i.currentSrc || i.src).startsWith(location.origin+"/")));
  if (deadImages.length) errors.push(deadImages.length + " broken local image(s).");
  const alt = images.filter(i => !i.hasAttribute("alt")).length;
  if (alt) warnings.push(alt + " image(s) without alternative text.");
  const controls = all("a[href],button,input,textarea,select,[role=button],[tabindex]").filter(visible);
  const name = el => el.getAttribute("aria-label")?.trim() ||
    el.getAttribute("aria-labelledby")?.split(/\s+/).some(i=>doc.getElementById(i)?.textContent.trim()) ||
    [...(el.labels || [])].some(l=>l.textContent.trim()) || el.innerText?.trim() ||
    el.querySelector("img[alt]")?.alt || el.title || (["submit","reset","button"].includes(el.type) && el.value);
  const untitled = controls.filter(e => e.matches("a,button,input,textarea,select,[role=button]") && !name(e)).length;
  if (untitled) warnings.push(untitled + " control(s) may need an accessible label.");
  if (controls.some(e => e.tabIndex > 0)) warnings.push("Positive tabindex changes keyboard focus order.");
  if (controls.some(e => e.matches("[role=button]") && e.tabIndex < 0))
    warnings.push("A button may be unreachable by keyboard.");
  const rgb = value => {
    const m = /^rgb\((\d+), (\d+), (\d+)\)$/.exec(value);
    if (!m) return null;
    return m.slice(1).map(v => { const c=Number(v)/255; return c<=.04045?c/12.92:((c+.055)/1.055)**2.4; })
      .reduce((s,c,i)=>s+c*[.2126,.7152,.0722][i],0);
  };
  let low = 0, hasText = false;
  const nodes = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT);
  for (let t, count=0; (t=nodes.nextNode()) && count<1200;) {
    const el=t.parentElement;
    if (!t.textContent.trim() || !visible(el) || el.matches('script,style,template,noscript')) continue;
    count++;
    hasText = true;
    const style=getComputedStyle(el), fg=rgb(style.color);
    if (fg===null) continue;
    let bg=null;
    for(let node=el;node;node=node.parentElement) {
      const s=getComputedStyle(node);
      if(s.backgroundImage!=="none" || s.opacity!=="1") break;
      bg=rgb(s.backgroundColor);
      if(bg!==null || s.backgroundColor!=="rgba(0, 0, 0, 0)") break;
    }
    if (bg===null) continue;
    const large=parseFloat(style.fontSize)>=(parseFloat(style.fontWeight)>=700?18.66:24);
    if ((Math.max(fg,bg)+.05)/(Math.min(fg,bg)+.05)<(large?3:4.5)) low++;
  }
  if (low) warnings.push(low+" text sample(s) may have low contrast on solid backgrounds.");
  if (!hasText && !all('img,svg,canvas,video,input,textarea,select,button').some(visible))
    errors.push("No visible page content.");
  if (globalThis.__ccErrors) errors.push("Unhandled JavaScript error or rejected promise.");
  if (doc.readyState!=="complete") errors.push("Page did not finish loading.");
  return JSON.stringify({width:innerWidth,height:innerHeight,errors,warnings,localLinks,missingTargets,links:links.length});
})()
