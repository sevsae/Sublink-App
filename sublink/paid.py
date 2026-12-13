"""Who has paid: TikTok Shop orders (read by the SubLink Chrome extension from the seller centre's
"To ship" page, i.e. paid and waiting to be shipped) matched to the buyers of the current live.

The extension clicks TikTok's own "show name" eye on LIVE orders of this live and sends the full
@username: an exact match. If that didn't work, the masked name still helps: TikTok keeps its first
and last character and its length (j**********o), so within one live it almost always points to one
buyer on the board.
"""
import re
import time

from .store import clean_handle

MASK = re.compile(r"^([^*\s])(\*+)([^*\s])$")
UNPAID = re.compile(r"cancel|unpaid|awaiting payment|pending payment|^pending$", re.I)  # not (or no longer) paid
EARLY = 600          # an order up to 10 minutes before "Start new live" still counts for this live
FIRST_MARGIN = 1800  # ... and up to 30 minutes before the live's first mine


def masked_match(mask, username):
    """True if a masked TikTok Shop name (j**********o) can be this @username."""
    m = MASK.match((mask or "").strip())
    u = (username or "").lower()
    return bool(m) and len(u) == len(mask.strip()) and u[0] == m.group(1).lower() and u[-1] == m.group(3).lower()


def money(text):
    """₱1,233.32 -> 1233.32 (0 if there's no number)."""
    m = re.search(r"\d[\d,]*(?:\.\d+)?", str(text or ""))
    return float(m.group(0).replace(",", "")) if m else 0.0


class Paid:
    def __init__(self, store):
        self.store = store
        self.seen = 0.0  # last time the extension sent the orders page

    def since(self, sid=None):
        """When a live (default: this one) began, as far as orders go: its first mine (less 30 minutes, for
        an early checkout), or "Start new live" if nothing is mined yet. Older checkouts belong to earlier
        lives, even when "Start new live" wasn't pressed in between. The extension only reveals names from here on."""
        start = (self.store.session_started(sid) or 0) - EARLY
        first = min((e["ts"] for e in self.store.events(sid) if e["type"] == "mine"), default=None)
        return max(start, first - FIRST_MARGIN) if first else start

    def _key(self, sid=None):
        return f"paid_orders_{sid or self.store.current_session()}"

    def update(self, orders):
        """Keep the LIVE orders of the current live from what the extension read. Orders stay once
        seen (paid stays paid, even after they're shipped and leave the "To ship" page).
        Returns True if anything new arrived."""
        sid = self.store.current_session()
        since = self.since()
        with self.store.lock:
            saved = self.store.get_config(self._key(sid), {})
            changed = False
            for o in (orders or [])[:500]:
                oid = str(o.get("id", ""))
                if not re.fullmatch(r"\d{10,24}", oid) or not o.get("live"):
                    continue
                if UNPAID.search(str(o.get("status") or "")):  # cancelled (or not paid): drop it if we had it
                    changed = saved.pop(oid, None) is not None or changed
                    continue
                ts = o.get("ts")
                ts = float(ts) if isinstance(ts, (int, float)) else None
                if ts is not None and ts < since:
                    continue  # paid in an earlier live
                user = clean_handle(str(o.get("username") or "")) or ""  # full @username, if it was shown
                name = " ".join(str(o.get("name") or "").split())[:60]     # or the display name TikTok shows
                if oid not in saved:
                    saved[oid] = {"mask": str(o.get("buyer", ""))[:40].strip(), "total": money(o.get("total")),
                                  "ts": ts, "first": time.time(), "user": user, "name": name}
                    changed = True
                else:
                    for k, v in (("user", user), ("name", name)):
                        if v and saved[oid].get(k) != v:
                            saved[oid][k] = v
                            changed = True
            if changed:
                self.store.set_config(self._key(sid), saved)
        self.seen = time.time()
        return changed

    def summary(self, board=None, sid=None):
        """For a live (default: this one, each live has its own list): {paid: buyers with their orders,
        unpaid: buyers without, unmatched: orders we couldn't place, online: extension sent something in
        the last 2 minutes, seen: when}."""
        board = [c for c in (board if board is not None else self.store.board(sid)) if c["items"]]
        since = self.since(sid)
        orders = {k: o for k, o in self.store.get_config(self._key(sid), {}).items()
                  if o.get("ts") is None or o["ts"] >= since}  # saved before the live's first mine was known
        got = {}  # username -> [orders]
        unmatched = []
        for oid, o in sorted(orders.items(), key=lambda kv: kv[1].get("ts") or kv[1]["first"]):
            user, name = o.get("user"), (o.get("name") or "").casefold()
            if user:  # the @username was shown: exact
                cands = [c for c in board if c["username"] == user]
            elif name:  # a display name: the buyer's nickname (or @username) on the board
                cands = [c for c in board if name in ((c["nickname"] or "").strip().casefold(), c["username"])]
            else:
                cands = [c for c in board if masked_match(o["mask"], c["username"])]
            row = {"id": oid, "mask": o["mask"], "user": user or "", "name": o.get("name") or "",
                   "total": o["total"], "ts": o.get("ts") or o["first"]}
            if not cands:
                unmatched.append(row)
                continue
            if len(cands) > 1:  # same first/last letter and length: the closest total wins, marked as a guess
                cands.sort(key=lambda c: abs(c["total"] - o["total"]))
                row["guess"] = True
            got.setdefault(cands[0]["username"], []).append(row)
        paid, unpaid = [], []
        for c in board:
            entry = {"username": c["username"], "nickname": c["nickname"], "total": c["total"],
                     "items": len(c["items"])}
            if c["username"] in got:
                entry["orders"] = got[c["username"]]
                entry["paid"] = round(sum(o["total"] for o in entry["orders"]), 2)
                paid.append(entry)
            else:
                unpaid.append(entry)
        return {"paid": paid, "unpaid": unpaid, "unmatched": unmatched,
                "online": time.time() - self.seen < 120, "seen": self.seen or None}
