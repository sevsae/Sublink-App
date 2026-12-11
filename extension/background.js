// SubLink extension: talks to SubLink on this PC (port 8765). Connecting works like the tablet app:
// it asks, someone taps Allow on SubLink (same 4-digit code on both), and it gets SubLink's key.
const BASES = ["http://127.0.0.1:8765", "http://localhost:8765"];
const store = chrome.storage.local;

async function call(path, body, token) {
  for (const base of BASES) {
    try {
      const r = await fetch(base + path, {
        method: body ? "POST" : "GET",
        headers: Object.assign({ "Content-Type": "application/json" }, token ? { "X-Token": token } : {}),
        body: body ? JSON.stringify(body) : undefined,
      });
      return { status: r.status, json: await r.json().catch(() => ({})) };
    } catch (e) {
      // try the next address
    }
  }
  return null; // SubLink isn't running
}

async function handle(msg) {
  const { token, pairId } = await store.get(["token", "pairId"]);
  if (msg.type === "orders") {
    if (!token) return { error: "not connected: click the SubLink icon in Chrome's toolbar" };
    const r = await call("/api/paid", { orders: msg.orders }, token);
    let state;
    if (!r) state = { error: "SubLink isn't running on this PC" };
    else if (r.status === 401) {
      await store.remove("token");
      state = { error: "SubLink's key changed: connect again (SubLink icon)" };
    } else state = { ok: true, since: r.json.since || 0 };
    await store.set({ last: { at: Date.now(), count: msg.orders.filter((o) => o.live).length, ...state } });
    return state;
  }
  if (msg.type === "pair") {
    const r = await call("/api/pair", { device: "Chrome: TikTok Shop orders" });
    if (!r) return { error: "SubLink isn't running on this PC" };
    if (r.status !== 200 || !r.json.id) return { error: r.json.error || "SubLink said no" };
    await store.set({ pairId: r.json.id });
    return { code: r.json.code };
  }
  if (msg.type === "pairStatus") {
    if (!pairId) return { state: "none" };
    const r = await call("/api/pair?id=" + encodeURIComponent(pairId));
    if (!r) return { state: "offline" };
    if (r.json.state === "ok" && r.json.token) {
      await store.set({ token: r.json.token });
      await store.remove("pairId");
    } else if (r.json.state !== "waiting") await store.remove("pairId");
    return { state: r.json.state };
  }
  if (msg.type === "status") {
    const { last } = await store.get("last");
    return { connected: !!token, last: last || null };
  }
  if (msg.type === "forget") {
    await store.remove(["token", "pairId", "last"]);
    return { ok: true };
  }
  return { error: "unknown request" };
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  handle(msg).then(reply, (e) => reply({ error: String(e) }));
  return true; // answer comes later
});
