"""Local server: JSON API + live board over SSE. Binds 127.0.0.1 only.

Run:  python -m sublink.app   (then open the printed URL; it carries a one-time token)
"""
import base64
import csv
import io
import json
import logging
import os
import queue
import re
import secrets
import shutil
import socket
import sqlite3
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .listener import PinListener
from .paid import Paid
from . import printing
from .printing import DryRun, PrintQueue, TabletPrinter, WindowsRaw, label
from .store import Store, clean_handle

PORT = 8765
UI = os.path.join(os.path.dirname(__file__), "ui.html")
STATIC = {"/": (UI, "text/html; charset=utf-8"),
          "/bg.jpg": (os.path.join(os.path.dirname(__file__), "bg.jpg"), "image/jpeg"),            # phones (tall)
          "/bg-wide.jpg": (os.path.join(os.path.dirname(__file__), "bg-wide.jpg"), "image/jpeg")}  # PCs (wide)
MAX_PRICE, MAX_QTY, MAX_PER_BUYER_PER_MIN = 50000, 99, 12
MAX_BG = 15 * 1024 * 1024  # an uploaded background picture (it's shrunk and saved as a JPG)
BG_FILES = {"/bg-wide.jpg": "wide", "/bg.jpg": "tall"}  # PC / tablet sideways, phones upright
PAIR_TTL, MAX_PAIR_WAITING = 120, 5  # a tablet's "may I connect?" waits 2 minutes for Allow on the PC
DEFAULT_PRESETS, MAX_PRESETS = [50, 100, 150, 200, 250, 300, 500], 30
log = logging.getLogger("sublink")


def live_param(path):
    """The ?live=<id> of a request as an int, or None (= the current live)."""
    try:
        return int(parse_qs(urlparse(path).query)["live"][0])
    except (KeyError, ValueError, IndexError):
        return None


def preset_op(cur, d):
    """One change to the price list, by value: add / remove / set (old->new) / move (dir -1 or +1).
    Returns the new list, or None if the request makes no sense."""
    try:
        price = float(d.get("price"))
    except (TypeError, ValueError):
        return None
    out = list(cur)
    idx = next((k for k, v in enumerate(out) if float(v) == price), None)
    op = d.get("op")
    if op == "add":
        return out if idx is not None else out + [price]
    if idx is None:
        return out  # already removed/changed on another screen: nothing to do
    if op == "remove":
        return out[:idx] + out[idx + 1:]
    if op == "set":
        try:
            new = float(d.get("new"))
        except (TypeError, ValueError):
            return None
        if any(float(v) == new for k, v in enumerate(out) if k != idx):
            return None  # would duplicate another button
        out[idx] = new
        return out
    if op == "move" and d.get("dir") in (-1, 1):
        j = idx + d["dir"]
        if 0 <= j < len(out):
            out[idx], out[j] = out[j], out[idx]
        return out
    return None


def clean_presets(raw):
    """Validated price list (order kept, duplicates dropped), or None if it isn't one."""
    if not isinstance(raw, list) or len(raw) > MAX_PRESETS:
        return None
    out = []
    for v in raw:
        try:
            p = round(float(v), 2)
        except (TypeError, ValueError):
            return None
        if not 0 < p <= MAX_PRICE:
            return None
        if p not in out:
            out.append(int(p) if p.is_integer() else p)
    return out


class Core:
    def __init__(self, data_dir="data", printer=None):
        os.makedirs(data_dir, exist_ok=True)
        self.store = Store(os.path.join(data_dir, "sublink.db"))
        self.data_dir = data_dir
        self.price, self.qty = 0.0, 1
        self.free = False  # the FREE price button: new mines are giveaways (₱0, label says FREE)
        self.hosts = {"127.0.0.1", "localhost"}
        self.lan, self.token = False, None  # set by main()
        self.status = {"listener": "off", "printer": "dry-run"}
        self.subs, self.sublock = [], threading.Lock()
        self.recent = {}  # username -> [timestamps], flood guard against spam / replays
        self.dryrun = DryRun(os.path.join(data_dir, "labels"))
        self.printq = PrintQueue(self.dryrun, self._printed)
        self.tablet = TabletPrinter()  # a phone/tablet with a Bluetooth printer, via the SubLink app
        self.paid = Paid(self.store)  # TikTok Shop orders from the SubLink Chrome extension
        saved = self.store.get_config("printer", {})  # chosen in Setup; survives restarts
        self.label_size = tuple(saved.get("size", (50, 30)))
        self.label_flip = bool(saved.get("flip"))  # printer feeds labels the other way: turn them round
        self.set_printer(saved.get("name") or printer or "")
        self.listeners, self.tt = {}, {}  # TikTok capture: @handle -> listener / its status
        self.pairs, self.pairlock = {}, threading.Lock()
        self._blacklist_to_joyjoy()  # tablet app asking to connect: id -> request
        threading.Thread(target=self._backup_loop, daemon=True).start()

    # ---- tablet app pairing: it asks, someone taps Allow on a SubLink screen, it gets the key ----
    def pair_request(self, device):
        """The tablet app found this PC and asks to connect. It gets a secret id to check back with
        and a 4-digit code, shown on both screens so the right request gets allowed."""
        now = time.time()
        with self.pairlock:
            self.pairs = {k: p for k, p in self.pairs.items() if now - p["at"] < PAIR_TTL}
            if sum(p["state"] == "waiting" for p in self.pairs.values()) >= MAX_PAIR_WAITING:
                return {"error": "too many requests waiting; try again in a minute"}
            pid, code = secrets.token_urlsafe(16), f"{secrets.randbelow(10000):04d}"
            name = " ".join(str(device or "").split())[:40] or "Tablet"
            self.pairs[pid] = {"device": name, "code": code, "at": now, "state": "waiting"}
        self.publish("status")  # every open SubLink screen shows Allow / Deny
        return {"ok": True, "id": pid, "code": code}

    def pair_status(self, pid):
        """What the tablet sees while it waits. The key is handed out once, then the request is gone."""
        with self.pairlock:
            p = self.pairs.get(pid or "")
            if not p or time.time() - p["at"] >= PAIR_TTL:
                return {"state": "expired"}
            if p["state"] == "allowed":
                del self.pairs[pid]
                return {"state": "ok", "token": self.token, "name": mdns_name()}
            return {"state": p["state"]}

    def pair_answer(self, pid, allow):
        with self.pairlock:
            p = self.pairs.get(pid or "")
            if not p or p["state"] != "waiting" or time.time() - p["at"] >= PAIR_TTL:
                return {"error": "That request has expired. Tap Connect on the tablet again."}
            p["state"] = "allowed" if allow else "denied"
        self.publish("status")
        return {"ok": True}

    def pairs_waiting(self):
        now = time.time()
        with self.pairlock:
            return [{"id": k, "device": p["device"], "code": p["code"]} for k, p in self.pairs.items()
                    if p["state"] == "waiting" and now - p["at"] < PAIR_TTL]

    # ---- pub/sub for the UI ---------------------------------------------
    def phone_url(self, by_ip=False):
        """Link for phones on the same Wi-Fi, or None (phone access off, or Wi-Fi not connected).
        By default it uses this PC's name (e.g. desktop-m2k8dtm.local), which stays the same when
        the router gives the PC a new number address after a restart, so phones keep working.
        by_ip=True: the number address (e.g. 192.168.18.87), a backup for phones that can't use the name."""
        ip = lan_ip() if self.lan else None
        if not (ip and self.token):
            return None
        host = ip if by_ip else (mdns_name() or ip)
        return f"http://{host}:{PORT}/?t={self.token}"

    def publish(self, kind="board"):
        with self.sublock:
            for q in self.subs:
                q.put(kind)

    def set_printer(self, name):
        """'' = no printer (labels saved as files in data/labels); "@tablet" = the Bluetooth printer
        of a phone/tablet running the SubLink app."""
        tablet = name == TabletPrinter.NAME
        self.printq.backend = self.tablet if tablet else WindowsRaw(name) if name else self.dryrun
        self.printer_name = name
        self.status["printer"] = "phone/tablet (Bluetooth)" if tablet else name or "dry-run"
        self.status.pop("printer_error", None)

    def choose_printer(self, name, width, height, flip=None):
        """Setup tab: pick a printer ('' = none) and the label size in mm, and whether labels must be
        turned round (flip; None = keep as is); saved for next start."""
        try:
            size = (int(width), int(height))
        except (TypeError, ValueError):
            return {"error": "label size must be numbers (mm)"}
        if not (25 <= size[0] <= 120 and 15 <= size[1] <= 120):
            return {"error": "label size must be 25-120 mm wide and 15-120 mm tall"}
        name = (name or "").strip()
        if name and name != TabletPrinter.NAME:
            if not printing.CAN_PRINT:
                return {"error": "printer support isn't installed on this PC (pywin32)"}
            if name not in printing.list_printers():  # only printers Windows actually has
                return {"error": "that printer isn't installed on this PC"}
        self.label_size = size
        if flip is not None:
            self.label_flip = bool(flip)
        self.set_printer(name)
        self.store.set_config("printer", {"name": name, "size": list(size), "flip": self.label_flip})
        self.publish("status")
        return {"ok": True}

    def status_now(self):
        """Status for the screens, plus a warning when labels go to a phone/tablet that isn't there."""
        s = dict(self.status)
        if self.printq.backend is self.tablet and not self.tablet.online() and "printer_error" not in s:
            s["printer_error"] = "phone/tablet printer not connected: open the SubLink app on it"
        return s

    def _label(self, username, nickname, price, qty, seq, free=False):
        return label(username, nickname, price, qty, seq, *self.label_size, free=free, flip=self.label_flip)

    def _printed(self, seq, ok):
        if ok:
            self.status.pop("printer_error", None)
            if seq is not None:  # None = test print, not a sale
                self.store.add("printed", ref=seq, source="printer")
        else:
            self.status["printer_error"] = "test print failed" if seq is None else f"label #{seq} failed"
        self.publish()

    def _backup_loop(self):  # rolling backups: 5-minute snapshots, keep the last 12
        while True:
            time.sleep(300)
            try:
                d = os.path.join(self.data_dir, "backups")
                os.makedirs(d, exist_ok=True)
                self.store.backup(os.path.join(d, f"{int(time.time())}.db"))
                for old in sorted(os.listdir(d))[:-12]:
                    os.remove(os.path.join(d, old))
            except Exception:  # noqa: BLE001 - a backup hiccup must not stop the app
                pass

    # ---- actions ----------------------------------------------------------
    def mine(self, username, nickname="", price=None, qty=None, msg_id=None, source="manual"):
        user = clean_handle(username)
        free = self.free and price is None  # the FREE button is on (an explicit price wins)
        price = 0.0 if free else self.price if price is None else float(price)
        qty = self.qty if qty is None else int(qty)
        if not user:
            return {"error": "invalid handle"}
        # A TikTok pin with no price picked yet is still a sale: keep it at 0 and price it later.
        price_ok = free or 0 < price <= MAX_PRICE or (source == "tiktok" and price == 0)
        if not price_ok or not (0 < qty <= MAX_QTY):
            return {"error": "price/qty out of range"}  # a typo must not print a PHP 5,000,000 label
        now = time.time()
        hits = [t for t in self.recent.get(user, []) if now - t < 60]
        if source != "manual" and len(hits) >= MAX_PER_BUYER_PER_MIN:
            return {"error": "flood guard"}
        self.recent[user] = hits + [now]
        if user in self.store.blacklist():
            self.store.add("blocked", user, nickname, source=source, msg_id=msg_id)
            self.publish()
            return {"error": "blacklisted"}
        ev = self.store.add("mine", user, nickname, price, qty, msg_id=msg_id, source=source,
                            extra={"free": True} if free else None)
        if ev is None:
            return {"error": "duplicate"}
        # Every mine prints at once, even an unpriced pin (its label has a blank "PHP ____" to
        # write on); pricing it later prints a new label with the price (see edit).
        self.printq.submit(ev["seq"], self._label(user, nickname, price, qty, ev["seq"], free))
        self.publish()
        return {"ok": ev["seq"]}

    def edit(self, seq, price=None, qty=None, free=False):
        """Change an item's price/qty (default: the selected price, same qty), then print a new label.
        free=True: a giveaway on purpose: ₱0, and the label says FREE.

        Recorded as cancel + new mine so the history keeps what it was. Everything is checked
        BEFORE the cancel, and both writes happen under one lock, so an edit can never lose the item.
        """
        with self.store.lock:
            evs = self.store.events()
            ev = next((e for e in evs if e["seq"] == seq and e["type"] == "mine"), None)
            if not ev or any(e["type"] == "cancel" and e["ref"] == seq for e in evs):
                return {"error": "item not found (already edited or cancelled?)"}
            free = free or (price is None and self.free)  # "Print as FREE" while the FREE button is on
            try:
                price = 0.0 if free else self.price if price is None else float(price)
                qty = ev["qty"] if qty is None else int(qty)
            except (TypeError, ValueError):
                return {"error": "price and quantity must be numbers"}
            if not free and not (0 < price <= MAX_PRICE):
                return {"error": "pick a price first" if price == 0 else "price out of range"}
            if not (0 < qty <= MAX_QTY):
                return {"error": "quantity out of range"}
            self.store.add("cancel", ev["username"], ref=seq, extra={"reason": "edit"})
            new = self.store.add("mine", ev["username"], ev["nickname"], price, qty, source="edit",
                                 extra={"free": True} if free else None)
        self.printq.submit(new["seq"], self._label(new["username"], new["nickname"], price, qty, new["seq"], free))
        self.publish()
        return {"ok": new["seq"]}

    def _on_pin(self, username, nickname, comment, msg_id):
        r = self.mine(username, nickname, msg_id=msg_id, source="tiktok")
        if "ok" in r:  # tell every open screen who was just added (shown as a notification)
            self.publish(json.dumps({"pin": clean_handle(username), "nickname": nickname,
                                     "price": self.price, "qty": self.qty, "free": self.free}))
        elif r["error"] != "duplicate":  # replays are expected; anything else is a lost pin
            log.warning("pin from @%s (%s) not added: %s", username, nickname, r["error"])

    def cancel(self, seq):
        ev = next((e for e in self.store.events() if e["seq"] == seq and e["type"] == "mine"), None)
        if not ev:
            return {"error": "no such mine"}
        self.store.add("cancel", ev["username"], ref=seq)
        self.publish()
        return {"ok": True}

    def reprint(self, seq):
        ev = next((e for e in self.store.events() if e["seq"] == seq and e["type"] == "mine"), None)
        if not ev:
            return {"error": "no such mine"}
        self.printq.submit(seq, self._label(ev["username"], ev["nickname"], ev["price"], ev["qty"], seq,
                                            self.store.is_free(ev)))
        return {"ok": True}

    # Capture status per account, best first: one account live is what matters.
    TT_RANK = {"connected": 0, "connecting": 1, "starting": 2, "disconnected": 3, "blocked": 4, "not_live": 5,
               "paused": 6}

    def _may_check(self, handle):
        """Only one live connection at a time: while one account is live, the other waits."""
        return not any(s in ("connected", "connecting") for h, s in self.tt.items() if h != handle)

    def _tt_status(self, handle, s):
        self.tt[handle] = s
        self.status["listener"] = min(self.tt.values(), key=lambda v: self.TT_RANK.get(v, 5))
        if len(self.tt) > 1:
            self.status["listener_detail"] = dict(self.tt)
        else:
            self.status.pop("listener_detail", None)
        self.publish("status")

    def _save_tiktok(self, handle, handle2, auto):
        c = {"handle": handle or "", "auto": auto}
        if handle2:
            c["handle2"] = handle2
        self.store.set_config("tiktok", c)

    def listen(self, handle, handle2=None):
        """Start capture ('' = Stop) for @handle and, if set, a second account @handle2 (None = the
        saved one). Both are watched at once, so whichever account goes live is captured: swapping
        between them needs nothing. The handles are remembered; while capture is on it starts again
        by itself whenever SubLink starts (see auto_listen). Stop turns that off."""
        for pl in self.listeners.values():
            pl.stop()
        self.listeners, self.tt = {}, {}
        saved = self.store.get_config("tiktok", {})
        if handle2 is None:
            handle2 = saved.get("handle2", "")
        if not handle:  # Stop: keep the handles to pre-fill, but don't auto-start any more
            self._save_tiktok(saved.get("handle", ""), saved.get("handle2", ""), False)
            self.status["listener"] = "off"
            self.status.pop("listener_detail", None)
            self.publish("status")
            return {"ok": True}
        for i, raw in enumerate((handle, handle2)):
            key = clean_handle(raw) or str(raw or "")
            if not raw or key in self.listeners or key in self.tt:
                continue
            pl = PinListener(raw, self._on_pin, lambda s, k=key: self._tt_status(k, s),
                             may_check=lambda k=key: self._may_check(k), delay=7.0 * i)  # 2nd account: a bit later
            if pl.start():
                self.listeners[pl.handle] = pl
                if self.tt.get(key) in (None, "off"):  # the TikTok library takes a few seconds to load
                    self._tt_status(key, "starting")
        if self.listeners:
            names = list(self.listeners)
            self._save_tiktok(names[0], names[1] if len(names) > 1 else "", True)
        return {"ok": bool(self.listeners)}

    def _blacklist_to_joyjoy(self):
        """JOYJOY replaced the blacklist: buyers blacklisted before become JOYJOY. They can mine again,
        but their cards show red. Runs once, at start-up; nothing to do when the blacklist is empty."""
        old = self.store.blacklist()
        if not old:
            return
        with self.store.lock:
            marks = self.store.get_config("joyjoy", {})
            for u in old:
                marks.setdefault(u, time.time())
            self.store.set_config("joyjoy", marks)
            for u in old:
                self.store.blacklist_remove(u)
        log.info("blacklist moved to JOYJOY: %s", ", ".join(sorted(old)))

    # ---- background picture (Setup -> Look): one for wide screens, one for phones held upright ----
    def bg_path(self, slot):
        return os.path.join(self.data_dir, f"bg-custom-{slot}.jpg")

    def backgrounds(self):
        """{"wide": version, "tall": version}: 0 = SubLink's own picture."""
        return {s: int(os.path.getmtime(self.bg_path(s))) if os.path.exists(self.bg_path(s)) else 0
                for s in ("wide", "tall")}

    def set_background(self, slot, data):
        """Save a picture as the background ("both", "wide" or "tall"), shrunk to at most 2560 px."""
        slots = ("wide", "tall") if slot == "both" else (slot,) if slot in ("wide", "tall") else ()
        if not slots:
            return {"error": "unknown background"}
        try:
            from PIL import Image, ImageOps
            im = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))  # phone photos: the right way up
            im = im.convert("RGB")
            im.thumbnail((2560, 2560))
        except Exception:  # noqa: BLE001 - anything that isn't a picture
            return {"error": "SubLink can't read that picture. Use a JPG or PNG."}
        for s in slots:
            im.save(self.bg_path(s), "JPEG", quality=85, optimize=True)
        self.publish("status")  # every screen shows the new picture
        return {"ok": True}

    def reset_background(self):
        for s in ("wide", "tall"):
            if os.path.exists(self.bg_path(s)):
                os.remove(self.bg_path(s))
        self.publish("status")
        return {"ok": True}

    def joyjoy(self):
        """Buyers marked JOYJOY (mined before but didn't pay). They can still mine: their cards just
        show red, on every screen, in every live, until the mark is taken off."""
        return sorted(self.store.get_config("joyjoy", {}))

    def set_joyjoy(self, username, on):
        u = clean_handle(username)
        if not u:
            return {"error": "invalid handle"}
        with self.store.lock:
            marks = self.store.get_config("joyjoy", {})
            if on:
                marks[u] = time.time()
            else:
                marks.pop(u, None)
            self.store.set_config("joyjoy", marks)
        self.publish("status")
        return {"ok": True}

    def set_handle(self, handle, slot=1):
        """Save account 1's @handle (slot 1) or the optional second account's (slot 2; '' clears it)
        from any device. Locked while capture is on, so nobody can swap the live being captured
        mid-sale; turn capture off first."""
        h = clean_handle(handle) if handle else ""
        if (slot == 1 and not h) or (handle and not h):
            return {"error": "That is not a valid TikTok @handle"}
        saved = self.store.get_config("tiktok", {})
        key = "handle" if slot == 1 else "handle2"
        if (saved.get(key) or "") == h:
            return {"ok": True}
        if h and h == saved.get("handle2" if slot == 1 else "handle"):
            return {"error": "That's already the other account"}
        if self.listeners:
            return {"error": "Turn auto-capture off before changing the handle"}
        self._save_tiktok(h if slot == 1 else saved.get("handle", ""),
                          h if slot == 2 else saved.get("handle2", ""), False)
        self.publish("status")  # every open screen shows the new handle
        return {"ok": True}

    def auto_listen(self):
        """On start-up: resume capture if it was on when SubLink last stopped."""
        t = self.store.get_config("tiktok", {})
        if t.get("auto") and t.get("handle"):
            self.listen(t["handle"], t.get("handle2", ""))


def make_handler(core, token):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _ok_host(self):  # blocks DNS-rebinding: only our own addresses in the Host header
            host = self.headers.get("Host", "").split(":")[0].lower()
            # Wi-Fi may come up / change, so the address is checked on every request
            return host in core.hosts or (core.lan and host in (lan_ip(), mdns_name()))

        def _auth(self):
            q = parse_qs(urlparse(self.path).query)
            return secrets.compare_digest(self.headers.get("X-Token") or (q.get("t") or [""])[0], token)

        def _json(self, obj, code=200):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if not self._ok_host():
                return self._json({"error": "bad host"}, 403)
            p = urlparse(self.path).path
            if p in STATIC:  # page + background images; none holds store data, so no key
                path, ctype = STATIC[p]
                if p in BG_FILES and os.path.exists(core.bg_path(BG_FILES[p])):
                    path = core.bg_path(BG_FILES[p])  # a picture chosen in Setup -> Look
                with open(path, "rb") as f:  # closed at once: a new background can replace the file
                    b = f.read()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(b)))
                if p != "/":
                    self.send_header("Cache-Control", "max-age=86400")
                self.end_headers()
                return self.wfile.write(b)
            if p == "/api/hello":  # the tablet app searching the Wi-Fi: "is this SubLink?" (no data)
                return self._json({"sublink": True, "name": mdns_name()})
            if p == "/api/pair":  # the tablet app waiting for Allow
                return self._json(core.pair_status((parse_qs(urlparse(self.path).query).get("id") or [""])[0]))
            if not self._auth():
                return self._json({"error": "unauthorized"}, 401)
            if p == "/api/board":
                board = core.store.board()
                return self._json({"board": board, "status": core.status_now(),
                                   "paid": [b["username"] for b in core.paid.summary(board)["paid"]],
                                   "joyjoy": core.joyjoy(),
                                   "bg": core.backgrounds(),
                                   "price": core.price, "qty": core.qty, "free": core.free,
                                   "presets": core.store.get_config("presets", DEFAULT_PRESETS),
                                   "phone_url": core.phone_url(),
                                   "phone_url_ip": core.phone_url(by_ip=True),
                                   "pairing": core.pairs_waiting(),
                                   "tiktok_handle": core.store.get_config("tiktok", {}).get("handle", ""),
                                   "tiktok_handle2": core.store.get_config("tiktok", {}).get("handle2", ""),
                                   "tiktok_on": bool(core.listeners),
                                   "printer_name": core.printer_name, "printer_size": list(core.label_size)})
            live = live_param(self.path)  # ?live=<id> picks a past live; none = the current one
            if p == "/api/search":  # the buyer search with "All lives" on
                buyers, more = core.store.search((parse_qs(urlparse(self.path).query).get("q") or [""])[0])
                return self._json({"buyers": buyers, "more": more})
            if p == "/api/lives":
                return self._json({"lives": core.store.lives()})
            if p == "/api/mines":
                return self._json({"mines": core.store.mines(live)})
            if p == "/api/paid":  # the Paid tab: who paid in TikTok Shop during this live (or ?live=<id>)
                return self._json(core.paid.summary(sid=live_param(self.path)))
            if p == "/api/printjob":  # the SubLink app with a Bluetooth printer asks for the next label
                if core.printq.backend is not core.tablet:
                    return self._json({"use": False})  # this PC prints the labels itself
                try:
                    wait = min(25.0, max(0.0, float((parse_qs(urlparse(self.path).query).get("wait") or ["25"])[0])))
                except ValueError:
                    wait = 25.0
                job = core.tablet.take(wait)
                return self._json({"use": True, "id": job[0], "data": base64.b64encode(job[1]).decode()}
                                  if job else {"use": True})
            if p == "/api/printers":
                return self._json({"printers": printing.list_printers(), "can_print": printing.CAN_PRINT,
                                   "selected": core.printer_name, "size": list(core.label_size),
                                   "flip": core.label_flip})
            if p == "/api/export.csv":
                buf = io.StringIO()
                w = csv.writer(buf)
                w.writerow(["username", "nickname", "items", "total", "unprinted"])
                for c in core.store.board(live):
                    w.writerow([c["username"], c["nickname"],
                                "; ".join(("FREE" if i["free"] else f"{i['price']:g}") + f"x{i['qty']}" for i in c["items"]),
                                f"{c['total']:g}", sum(not i["printed"] for i in c["items"])])
                b = buf.getvalue().encode("utf-8-sig")  # BOM so Excel reads nicknames right
                started = core.store.session_started(live)
                name = "live-" + time.strftime("%Y-%m-%d_%H%M", time.localtime(started)) if started else "live"
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{name}.csv"')
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                return self.wfile.write(b)
            if p == "/api/stream":
                q = queue.Queue()
                with core.sublock:
                    core.subs.append(q)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    while True:
                        try:
                            self.wfile.write(f"data: {q.get(timeout=15)}\n\n".encode())
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                except OSError:
                    pass
                finally:
                    with core.sublock:
                        core.subs.remove(q)
                return
            self._json({"error": "not found"}, 404)

        def do_POST(self):
            if not self._ok_host():
                return self._json({"error": "unauthorized"}, 401)
            if urlparse(self.path).path == "/api/background":  # a picture, not JSON
                if not self._auth():
                    return self._json({"error": "unauthorized"}, 401)
                size = int(self.headers.get("Content-Length") or 0)
                if not 0 < size <= MAX_BG:
                    return self._json({"error": "That picture is too big (15 MB at most)."}, 413)
                slot = (parse_qs(urlparse(self.path).query).get("slot") or ["both"])[0]
                r = core.set_background(slot, self.rfile.read(size))
                return self._json(r, 400 if "error" in r else 200)
            n = min(int(self.headers.get("Content-Length") or 0), 65536)  # a page of 100 orders fits
            try:
                d = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._json({"error": "bad json"}, 400)
            p = urlparse(self.path).path
            if p == "/api/pair":  # the tablet app asks to connect (no key yet; a person must Allow it)
                r = core.pair_request(d.get("device"))
                return self._json(r, 429 if "error" in r else 200)
            if not self._auth():
                return self._json({"error": "unauthorized"}, 401)
            if p == "/api/paid":  # the SubLink Chrome extension sends the "To ship" orders it reads
                orders = d.get("orders")
                if not isinstance(orders, list):
                    return self._json({"error": "orders must be a list"}, 400)
                if core.paid.update(orders):
                    core.publish("status")  # every screen updates its Paid tab / badges
                return self._json({"ok": True, "since": core.paid.since()})  # reveal names from then on
            if p == "/api/printjob/done":  # the app printed it (ok) or its printer failed
                return self._json({"ok": core.tablet.done(d.get("id"), d.get("ok"))})
            if p == "/api/pair/answer":
                r = core.pair_answer(d.get("id"), bool(d.get("allow")))
            elif p == "/api/mine":
                r = core.mine(d.get("username"), d.get("nickname", ""))
            elif p == "/api/presets":
                # Read-modify-write under the store lock, applied to the CURRENT list, so two
                # screens editing at the same moment never undo each other's change.
                with core.store.lock:
                    cur = core.store.get_config("presets", DEFAULT_PRESETS)
                    new = preset_op(cur, d) if d.get("op") else d.get("presets")
                    presets = clean_presets(new)
                    if presets is None:
                        return self._json({"error": f"prices must be 1 to {MAX_PRICE:,} (max {MAX_PRESETS})"}, 400)
                    core.store.set_config("presets", presets)
                core.publish("status")  # every phone/PC picks up the new buttons at once
                r = {"ok": presets}
            elif p == "/api/price":
                try:
                    free = bool(d.get("free"))  # the FREE button; any price button turns it off
                    core.price, core.qty, core.free = 0.0 if free else float(d["price"]), int(d.get("qty", 1)), free
                except (KeyError, ValueError):
                    return self._json({"error": "bad price"}, 400)
                core.publish("status")
                r = {"ok": True}
            elif p == "/api/cancel":
                r = core.cancel(d.get("seq"))
            elif p == "/api/reprint":
                r = core.reprint(d.get("seq"))
            elif p == "/api/reprice":  # "Set ₱X" on an unpriced pin
                r = core.edit(d.get("seq"))
            elif p == "/api/edit":
                r = core.edit(d.get("seq"), d.get("price"), d.get("qty"))
            elif p == "/api/free":  # a giveaway on purpose: ₱0, label says FREE
                r = core.edit(d.get("seq"), qty=d.get("qty"), free=True)
            elif p == "/api/blacklist":
                u = clean_handle(d.get("username"))
                if not u:
                    r = {"error": "invalid handle"}
                else:
                    core.store.blacklist_add(u, d.get("reason", ""))
                    core.publish()
                    r = {"ok": True}
            elif p == "/api/background/reset":  # back to SubLink's own pictures
                r = core.reset_background()
            elif p == "/api/joyjoy":  # mark / unmark a buyer who mined but didn't pay
                r = core.set_joyjoy(d.get("username"), bool(d.get("on", True)))
            elif p == "/api/unblacklist":
                core.store.blacklist_remove(clean_handle(d.get("username")) or "")
                core.publish()
                r = {"ok": True}
            elif p == "/api/session":
                prev = core.store.current_session()
                saved_at = core.store.session_started(prev)
                core.store.start_session(d.get("handle", ""))
                core.publish()
                r = {"ok": True, "saved_live_started": saved_at}  # so the screen can say which live was saved
            elif p == "/api/printer":
                r = core.choose_printer(d.get("name", ""), d.get("width"), d.get("height"), d.get("flip"))
            elif p == "/api/testprint":
                core.printq.submit(None, core._label("sublink_test", "Test print", 100, 1, 0))
                r = {"ok": True}
            elif p == "/api/handle":  # slot 2 = the optional second TikTok account
                r = core.set_handle(d.get("handle", ""), 2 if d.get("slot") == 2 else 1)
            elif p == "/api/listen":
                r = core.listen(d.get("handle", ""), d.get("handle2"))
            else:
                return self._json({"error": "not found"}, 404)
            self._json(r, 400 if "error" in r else 200)
    return H


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent; just picks the LAN interface
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def mdns_name():
    """This PC's name on the Wi-Fi, e.g. desktop-m2k8dtm.local (Windows answers for it by itself),
    or None if the PC's name can't be used in a web address."""
    h = socket.gethostname().lower()
    return h + ".local" if re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", h) else None


def data_dir():
    """Where SubLink keeps sales, settings, labels and the access key: the user's own AppData
    folder, which is always writable (Program Files, where an installed .exe lives, is not).
    SUBLINK_DATA overrides it."""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.environ.get("SUBLINK_DATA") or os.path.join(base, "SubLink")


def migrate_old_data(old, new):
    """One-time move from the old ./data folder: copy the database (with its unsaved WAL part),
    the access key (so phone links keep working) and the label files. Never overwrites existing data.
    Returns the old folder if it copied, else None."""
    old_db, new_db = os.path.join(old, "sublink.db"), os.path.join(new, "sublink.db")
    if os.path.exists(new_db) or not os.path.exists(old_db) or os.path.abspath(old) == os.path.abspath(new):
        return None
    os.makedirs(new, exist_ok=True)
    src, dst = sqlite3.connect(old_db), sqlite3.connect(new_db)
    try:
        src.backup(dst)  # consistent copy, including anything still in the -wal file
    finally:
        src.close()
        dst.close()
    for name in ("token.txt",):
        if os.path.exists(os.path.join(old, name)):
            shutil.copy2(os.path.join(old, name), os.path.join(new, name))
    if os.path.isdir(os.path.join(old, "labels")):
        shutil.copytree(os.path.join(old, "labels"), os.path.join(new, "labels"), dirs_exist_ok=True)
    return old


def load_token(data_dir):
    """The access key, kept in data/token.txt so links (and phone home-screen icons) survive restarts.
    Delete that file and restart to invalidate every old link."""
    path = os.path.join(data_dir, "token.txt")
    try:
        with open(path, encoding="ascii") as f:
            tok = f.read().strip()
        if len(tok) >= 16:
            return tok
    except OSError:
        pass
    tok = secrets.token_urlsafe(16)
    with open(path, "w", encoding="ascii") as f:
        f.write(tok)
    return tok


ALREADY_RUNNING = 3  # exit code: the start script stops retrying instead of looping


def main():
    # --background: started by Windows at sign-in (or the restart loop): don't open a browser.
    # Without it (she clicked the SubLink icon), open SubLink in the browser.
    background = "--background" in sys.argv
    # Windows lets 0.0.0.0 and 127.0.0.1 bind the same port, so two copies could run on one
    # database with split boards and double labels. Refuse to start a second copy.
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", PORT)) == 0:
            print(f"SubLink is already running on port {PORT}. Close the other window first.")
            if not background:  # clicking the icon while it runs = just open it
                webbrowser.open(f"http://127.0.0.1:{PORT}/?t={load_token(data_dir())}")
            raise SystemExit(ALREADY_RUNNING)
    ddir = data_dir()
    moved_from = migrate_old_data(os.path.abspath("data"), ddir)
    core = Core(ddir, printer=os.environ.get("SUBLINK_PRINTER"))
    logging.basicConfig(filename=os.path.join(ddir, "sublink.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if moved_from:
        log.info("copied existing data from %s to %s", moved_from, ddir)
    token = load_token(ddir)
    core.lan = os.environ.get("SUBLINK_LAN") == "1"  # phones on the same Wi-Fi, opt-in
    core.token = token
    srv = ThreadingHTTPServer(("0.0.0.0" if core.lan else "127.0.0.1", PORT), make_handler(core, token))
    links = f"Open on this PC: http://127.0.0.1:{PORT}/?t={token}\n"
    if core.lan:
        links += f"Open on phone/tablet (same Wi-Fi): {core.phone_url() or '(Wi-Fi not connected yet)'}\n"
        if core.phone_url() and core.phone_url() != core.phone_url(by_ip=True):
            links += f"Backup phone link (changes when the PC restarts): {core.phone_url(by_ip=True)}\n"
    print(links, end="")
    with open(os.path.join(ddir, "links.txt"), "w", encoding="utf-8") as f:
        f.write(links)  # running in the background there is no window, so the links are kept here too
    log.info("SubLink started (lan=%s)", core.lan)
    core.auto_listen()
    if not background:
        threading.Timer(1.0, webbrowser.open, [f"http://127.0.0.1:{PORT}/?t={token}"]).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()
