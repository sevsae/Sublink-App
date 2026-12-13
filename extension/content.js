// SubLink: reads the TikTok Shop seller centre's orders list on this page and sends the paid LIVE
// orders to SubLink on this PC every 30 seconds. Use the "All" list (sorted newest first): paid
// orders stay there whatever happens next (awaiting shipment, awaiting collection, shipped,
// completed), so none are missed. Cancelled ones don't count. For LIVE orders of the current live
// it clicks TikTok's own "show name" eye once, so SubLink gets the full name. While nobody is
// using this tab it also steps through the pages back to the start of the live (then returns to
// page 1) and reloads the tab once a minute. It never changes your orders.
(() => {
  const READ_EVERY = 30000, RELOAD_AFTER = 60000, IDLE = 45000, MAX_PAGES = 10, MAX_REVEALS = 40;
  const loadedAt = Date.now();
  let lastInput = Date.now();
  for (const ev of ["mousemove", "keydown", "wheel", "click", "touchstart"]) {
    addEventListener(ev, (e) => { if (e.isTrusted) lastInput = Date.now(); }, { passive: true, capture: true });
  }
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const onOrders = () => /^\/order\/?$/.test(location.pathname);              // the orders list (not one order)
  const onAll = () => !/[?&]tab=/.test(location.search) || /[?&]tab=all\b/.test(location.search);
  const filtered = () => /order_status|tab=to_ship/.test(location.search);
  const UNPAID = /cancel|unpaid|awaiting payment|pending payment|^pending$/i; // not (or no longer) a paid order
  const STATUS = /awaiting|shipped|in transit|delivered|completed|cancel|unpaid|pending|failed|refund|return/i;

  // ---- when was it ordered ("53 min ago", "Friday 14:57:16", "Today 09:10", "2026/12/11 14:57")
  const DAYS = ["sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"];
  function parseWhen(t) {
    const now = new Date();
    let m = t.match(/(\d+)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours)\s*ago/i);
    if (m) {
      const u = m[2].toLowerCase()[0] === "s" ? 1 : m[2].toLowerCase()[0] === "h" ? 3600 : 60;
      return Date.now() / 1000 - Number(m[1]) * u;
    }
    if (/just now/i.test(t)) return Date.now() / 1000;
    m = t.match(/(today|yesterday|sunday|monday|tuesday|wednesday|thursday|friday|saturday)\s+(\d{1,2}):(\d{2})(?::(\d{2}))?/i);
    if (m) {
      const w = m[1].toLowerCase();
      const back = w === "today" ? 0 : w === "yesterday" ? 1 : (now.getDay() - DAYS.indexOf(w) + 7) % 7;
      const d = new Date(now);
      d.setDate(d.getDate() - back);
      d.setHours(Number(m[2]), Number(m[3]), Number(m[4] || 0), 0);
      if (d > now) d.setDate(d.getDate() - 7);
      return d.getTime() / 1000;
    }
    m = t.match(/(\d{4})[\/-](\d{1,2})[\/-](\d{1,2})\D+(\d{1,2}):(\d{2})(?::(\d{2}))?/);
    if (m) return new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +(m[6] || 0)).getTime() / 1000;
    m = t.match(/(\d{1,2})\/(\d{1,2})\/(\d{4})\D+(\d{1,2}):(\d{2})(?::(\d{2}))?/); // dd/mm/yyyy
    if (m) return new Date(+m[3], +m[2] - 1, +m[1], +m[4], +m[5], +(m[6] || 0)).getTime() / 1000;
    return null; // unknown format: SubLink keeps it, matched by name only
  }

  // ---- names: the @username, or a display name if that's what TikTok shows
  const nameEl = (tr) => tr.querySelector("div.flex > div > div.line-clamp-2");
  const HANDLE = /^@?[A-Za-z0-9._]{2,24}$/;
  function setName(o, text) {
    text = (text || "").trim();
    if (!text || text.includes("*")) return false;
    if (HANDLE.test(text)) o.username = text.replace(/^@/, "");
    else o.name = text.slice(0, 60);
    return true;
  }

  // ---- the order rows: "587723014238340978 LIVE Friday 14:57:16" | name | items | status | ... | "₱233.32"
  function readOrders() {
    const byId = new Map();
    for (const tr of document.querySelectorAll("tr")) {
      const tds = [...tr.children];
      const cells = tds.map((td) => td.innerText.replace(/\s+/g, " ").trim());
      const custIdx = tds.findIndex((td) => nameEl(td)); // the customer column ("Pending reply" is a chat label there)
      const info = cells.find((t) => /^\d{15,24}\b/.test(t));
      if (!info) continue;
      const id = info.match(/^\d{15,24}/)[0];
      const cust = cells.find((t) => /\*{2,}/.test(t)) || "";
      const o = byId.get(id) || { id, live: false, buyer: "", total: "", when: "", ts: null, status: "", row: null };
      if (!o.row && nameEl(tr)) o.row = tr; // the row with the name (and its eye button)
      if (!o.username && !o.name) setName(o, nameEl(tr)?.textContent); // already showing (revealed, or by Quick Tag)
      o.live = o.live || /\bLIVE\b/.test(info);
      o.buyer = o.buyer || (cust.match(/[^\s*]\*{2,}[^\s*]/) || [""])[0];
      o.total = o.total || [...cells].reverse().find((t) => /^(₱|PHP|\$)/.test(t)) || "";
      o.status = o.status || cells.find((t, i) => i !== custIdx && t.length < 40 && STATUS.test(t) &&
        !t.includes("*") && !/^\d{15}/.test(t)) || "";
      const when = info.replace(/^\d{15,24}\s*/, "").replace(/^LIVE(:\s*\d+\s*creators?)?\s*/i, "");
      if (!o.when && when) { o.when = when; o.ts = parseWhen(when); }
      byId.set(id, o); // the page can show a row twice (fixed columns): merge
    }
    return [...byId.values()];
  }

  // ---- TikTok's own eye button next to a masked name shows the whole name (as Quick Tag does)
  async function reveal(tr) {
    const name = nameEl(tr);
    if (!name) return "";
    if (!name.textContent.includes("*")) return name.textContent.trim(); // already showing
    const eye = name.parentElement?.parentElement?.querySelector("span svg");
    if (!eye) return "";
    eye.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, view: window }));
    for (const end = Date.now() + 8000; Date.now() < end; ) {
      await sleep(150);
      const n = nameEl(tr);
      if (n && !n.textContent.includes("*")) return n.textContent.trim();
    }
    return "";
  }
  const store = chrome.storage.local;
  async function names() {
    try { return (await store.get("names")).names || {}; } catch (e) { return {}; }
  }
  async function saveNames(map) {
    const keep = Object.fromEntries(Object.entries(map).slice(-1500)); // the newest 1500 orders are plenty
    try { await store.set({ names: keep }); } catch (e) { /* extension reloaded */ }
  }
  const autoReveal = async () => {
    try { return (await store.get("reveal")).reveal !== false; } catch (e) { return true; }
  };

  // ---- paging (the All list shows 20 orders a page, newest first)
  const nextLi = () => document.querySelector("li.p-pagination-item-next");
  const canNext = () => {
    const n = nextLi();
    return !!n && !/disabled/.test(n.className) && n.getAttribute("aria-disabled") !== "true";
  };
  const firstId = () => readOrders()[0]?.id;
  async function goNext() {
    const before = firstId();
    nextLi().click();
    for (const end = Date.now() + 8000; Date.now() < end; ) {
      await sleep(200);
      const f = firstId();
      if (f && f !== before) { await sleep(500); return true; } // the next page has loaded
    }
    return false;
  }
  async function goFirst() {
    const one = [...document.querySelectorAll("li.p-pagination-item")].find((li) => li.textContent.trim() === "1");
    if (!one || /active/.test(one.className)) return;
    const before = firstId();
    one.click();
    for (const end = Date.now() + 10000; Date.now() < end; ) { // TikTok can take a few seconds
      await sleep(250);
      const f = firstId();
      if (f && f !== before) return;
    }
  }

  // ---- is somebody using this tab (or another extension busy on it)?
  const inUse = () => Date.now() - lastInput < IDLE || document.activeElement?.matches?.("input,textarea,select") ||
    document.querySelector("[role=dialog]") ||                                          // a TikTok window is open
    /⏹|Stopping/.test(document.querySelector(".qt-tagall-btn")?.textContent || "") ||  // Quick Tag "Tag all" running
    document.querySelector(".qt-tag-btn[disabled]");                                   // Quick Tag busy on one order

  // ---- a small note in the corner so you can see it's working
  const chip = document.createElement("div");
  chip.style.cssText = "position:fixed;left:12px;bottom:12px;z-index:2147483647;padding:6px 10px;border-radius:8px;" +
    "font:12px system-ui,sans-serif;color:#fff;background:#6f2dbd;opacity:.92;pointer-events:none;max-width:360px";
  const show = (text, bad) => {
    chip.textContent = "SubLink: " + text;
    chip.style.background = bad ? "#b3261e" : "#6f2dbd";
    if (!chip.isConnected) document.body.appendChild(chip);
  };

  let busy = false;
  const send = async (orders) => {
    const out = orders.map(({ row, ...o }) => o); // the page row stays here
    try {
      return await chrome.runtime.sendMessage({ type: "orders", orders: out });
    } catch (e) {
      return { error: "extension was updated: reload this page" };
    }
  };

  async function tick() {
    if (!onOrders()) { chip.remove(); return; }
    if (busy) return;
    busy = true;
    try {
      const known = await names();
      const all = new Map();
      let fresh = false;
      const collect = () => {
        const page = readOrders();
        for (const o of page) {
          if (known[o.id]) setName(o, known[o.id]);
          else if (o.username || o.name) { known[o.id] = o.username || o.name; fresh = true; }
          all.set(o.id, o);
        }
        return page;
      };
      let page = collect();
      if (!page.length) { show("waiting for the orders list…"); return; }
      let r = await send([...all.values()]);
      if (!r || !r.ok) { show((r && r.error) || "not connected", true); return; }
      const since = r.since || 0;
      const reveals = await autoReveal();
      let shown = 0;
      const revealPage = async (rows) => { // names for this live's paid LIVE orders, one eye click each
        if (!reveals) return;
        const want = rows.filter((o) => o.live && !o.username && !o.name && o.row && !UNPAID.test(o.status) &&
          (o.ts == null || o.ts >= since));
        for (const o of want) {
          if (shown >= MAX_REVEALS) return;
          show(`showing names… ${shown + 1}`);
          const text = await reveal(o.row);
          if (setName(o, text)) { known[o.id] = text.replace(/^@/, ""); fresh = true; shown++; }
          await sleep(250);
        }
      };
      await revealPage(page);
      // more pages, back to the start of this live: only on the All list, and only while nobody uses the tab
      let pages = 1;
      while (onAll() && !inUse() && canNext() && pages < MAX_PAGES) {
        const times = page.map((o) => o.ts).filter((t) => t != null);
        if (!times.length || Math.min(...times) < since) break; // this page already reaches back before the live
        show(`reading page ${pages + 1}…`);
        if (!(await goNext())) break;
        pages++;
        page = collect();
        await revealPage(page);
      }
      if (pages > 1) await goFirst();
      if (fresh) await saveNames(known);
      r = await send([...all.values()]);
      const live = [...all.values()].filter((o) => o.live && !UNPAID.test(o.status)).length;
      const t = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
      if (!r || !r.ok) show((r && r.error) || "not connected", true);
      else if (filtered()) show(`sent ${live} paid LIVE orders · ${t} · tip: use the All tab so shipped orders count too`, true);
      else show(`sent ${live} paid LIVE order${live === 1 ? "" : "s"}${pages > 1 ? ` (${pages} pages)` : ""} · ${t}`);
    } finally {
      busy = false;
    }
  }

  setTimeout(tick, 4000); // give the page time to load its list
  setInterval(tick, READ_EVERY);
  setInterval(() => {
    if (onOrders() && !busy && !inUse() && Date.now() - loadedAt > RELOAD_AFTER) location.reload();
  }, 5000);
})();
