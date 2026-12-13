// SubLink: reads the TikTok Shop seller centre's "To ship" orders on this page and sends the LIVE
// ones to SubLink on this PC every 30 seconds. For LIVE orders of the current live it clicks TikTok's
// own "show name" eye once, so SubLink gets the full @username. It never changes your orders.
// While nobody is using this tab it reloads it once a minute, so new checkouts show up.
(() => {
  const READ_EVERY = 30000, RELOAD_AFTER = 60000, IDLE = 45000;
  const loadedAt = Date.now();
  let lastInput = Date.now();
  for (const ev of ["mousemove", "keydown", "wheel", "click", "touchstart"]) {
    addEventListener(ev, () => { lastInput = Date.now(); }, { passive: true, capture: true });
  }
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const onToShip = () => /to_ship|order_status(\[\]|%5B%5D)=1/.test(location.search);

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

  // ---- the order rows: "587723014238340978 LIVE Friday 14:57:16" | "j**********o" | ... | "₱233.32"
  function readOrders() {
    const byId = new Map();
    for (const tr of document.querySelectorAll("tr")) {
      const cells = [...tr.children].map((td) => td.innerText.replace(/\s+/g, " ").trim());
      const info = cells.find((t) => /^\d{15,24}\b/.test(t));
      if (!info) continue;
      const id = info.match(/^\d{15,24}/)[0];
      const cust = cells.find((t) => /\*{2,}/.test(t)) || "";
      const buyer = (cust.match(/[^\s*]\*{2,}[^\s*]/) || [""])[0];
      const total = [...cells].reverse().find((t) => /^(₱|PHP|\$)/.test(t)) || "";
      const when = info.replace(/^\d{15,24}\s*/, "").replace(/^LIVE(:\s*\d+\s*creators?)?\s*/i, "");
      const o = byId.get(id) || { id, live: false, buyer: "", total: "", when: "", ts: null, row: null };
      if (!o.row && nameEl(tr)) o.row = tr; // the row with the name (and its eye button)
      // the full name may already be showing (revealed earlier, or by Quick Tag): take it as it is
      const shown = nameEl(tr)?.textContent.trim() || "";
      if (!o.username && shown && !shown.includes("*") && HANDLE.test(shown)) o.username = shown.replace(/^@/, "");
      o.live = o.live || /\bLIVE\b/.test(info);
      o.buyer = o.buyer || buyer;
      o.total = o.total || total;
      if (!o.when && when) { o.when = when; o.ts = parseWhen(when); }
      byId.set(id, o); // the page can show a row twice (fixed columns): merge
    }
    return [...byId.values()];
  }

  // ---- full names: TikTok's own eye button next to a masked name shows the whole @username
  // (the same thing the Quick Tag extension clicks). Each order once; names are remembered.
  const nameEl = (tr) => tr.querySelector("div.flex > div > div.line-clamp-2");
  const HANDLE = /^@?[A-Za-z0-9._]{2,24}$/;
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
  async function names() {
    try { return (await chrome.storage.local.get("names")).names || {}; } catch (e) { return {}; }
  }
  async function saveNames(map) {
    const keep = Object.fromEntries(Object.entries(map).slice(-800)); // the newest 800 orders are plenty
    try { await chrome.storage.local.set({ names: keep }); } catch (e) { /* extension reloaded */ }
  }
  const autoReveal = async () => {
    try { return (await chrome.storage.local.get("reveal")).reveal !== false; } catch (e) { return true; }
  };

  // ---- a small note in the corner so you can see it's working
  const chip = document.createElement("div");
  chip.style.cssText = "position:fixed;left:12px;bottom:12px;z-index:2147483647;padding:6px 10px;border-radius:8px;" +
    "font:12px system-ui,sans-serif;color:#fff;background:#6f2dbd;opacity:.9;pointer-events:none;max-width:320px";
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
    if (!onToShip()) { chip.remove(); return; }
    if (busy) return;
    busy = true;
    try {
      const orders = readOrders();
      if (!orders.length) { show("waiting for the orders list…"); return; }
      const known = await names();
      let fresh = false; // names already showing on the page: remember them too (the page reloads)
      for (const o of orders) {
        if (known[o.id]) o.username = known[o.id];
        else if (o.username) { known[o.id] = o.username; fresh = true; }
      }
      if (fresh) await saveNames(known);
      let r = await send(orders);
      // names for this live's LIVE orders: one eye click each (max 20 per round, a short pause between)
      if (r && r.ok && (await autoReveal())) {
        const want = orders.filter((o) => o.live && !o.username && o.buyer && o.row &&
          (o.ts == null || o.ts >= (r.since || 0))).slice(0, 20);
        let got = 0;
        for (const o of want) {
          show(`showing names… ${got + 1}/${want.length}`);
          const u = await reveal(o.row);
          if (HANDLE.test(u)) { o.username = known[o.id] = u.replace(/^@/, ""); got++; }
          await sleep(400);
        }
        if (got) { await saveNames(known); r = await send(orders); }
      }
      const live = orders.filter((o) => o.live).length;
      const t = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
      if (r && r.ok) show(`sent ${live} LIVE order${live === 1 ? "" : "s"} · ${t}`);
      else show((r && r.error) || "not connected", true);
    } finally {
      busy = false;
    }
  }

  setTimeout(tick, 4000); // give the page time to load its list
  setInterval(tick, READ_EVERY);
  setInterval(() => {
    const inUse = busy || Date.now() - lastInput < IDLE || document.activeElement?.matches?.("input,textarea,select") ||
      document.querySelector("[role=dialog]") ||                                          // a TikTok window is open
      /⏹|Stopping/.test(document.querySelector(".qt-tagall-btn")?.textContent || "") ||  // Quick Tag "Tag all" running
      document.querySelector(".qt-tag-btn[disabled]");                                   // Quick Tag busy on one order
    if (onToShip() && !inUse && Date.now() - loadedAt > RELOAD_AFTER) location.reload();
  }, 5000);
})();
