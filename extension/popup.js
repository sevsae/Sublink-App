const ORDERS = "https://seller-ph.tiktok.com/order?selected_sort=6&tab=all"; // All orders, newest first
const view = document.getElementById("view");
const ask = (msg) => chrome.runtime.sendMessage(msg);
let timer;

function html(s) {
  view.innerHTML = s;
}

async function render() {
  clearTimeout(timer);
  const s = await ask({ type: "status" });
  if (!s.connected) {
    html(`<p>Not connected to SubLink yet. SubLink must be running on this PC.</p>
      <button class="p" id="pair">Connect to SubLink</button><p class="bad" id="err"></p>`);
    document.getElementById("pair").onclick = pair;
    return;
  }
  const last = s.last;
  const when = last ? new Date(last.at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) : "";
  html(`<p class="ok">✓ Connected to SubLink</p>
    <p class="muted">${last ? (last.ok ? `Last sent ${when}: ${last.count} LIVE order${last.count === 1 ? "" : "s"}.`
                                       : `<span class="bad">${last.error}</span> (${when})`)
                            : "Nothing sent yet."}</p>
    <label class="muted" style="display:flex;gap:6px;margin:0 0 10px"><input type="checkbox" id="reveal"> Show full names automatically (clicks TikTok's eye button once per LIVE order of this live)</label>
    <p class="muted">Keep the <b>All</b> orders list open in a tab during the live (the button below), so orders count even after they're shipped. It never changes your orders. While you're not using that tab it pages back through this live's orders and reloads it every minute.</p>
    <button class="p" id="open">Open orders page</button><button id="forget">Disconnect</button>`);
  const box = document.getElementById("reveal");
  box.checked = (await chrome.storage.local.get("reveal")).reveal !== false;
  box.onchange = () => chrome.storage.local.set({ reveal: box.checked });
  document.getElementById("open").onclick = () => chrome.tabs.create({ url: ORDERS });
  document.getElementById("forget").onclick = async () => { await ask({ type: "forget" }); render(); };
}

async function pair() {
  const r = await ask({ type: "pair" });
  if (r.error) {
    document.getElementById("err").textContent = r.error;
    return;
  }
  html(`<p>On the PC, SubLink now shows <b>"Chrome: TikTok Shop orders wants to connect"</b> with this code. Tap <b>Allow</b>.</p>
    <div class="code">${r.code}</div><p class="muted" id="wait">Waiting…</p>`);
  const check = async () => {
    const s = await ask({ type: "pairStatus" });
    if (s.state === "ok") return render();
    if (s.state === "denied" || s.state === "expired" || s.state === "none") {
      html(`<p class="bad">${s.state === "denied" ? "Someone tapped Deny on SubLink." : "The request timed out."}</p>
        <button class="p" id="again">Try again</button>`);
      document.getElementById("again").onclick = pair;
      return;
    }
    timer = setTimeout(check, 2000);
  };
  timer = setTimeout(check, 2000);
}

render();
