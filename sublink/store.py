"""Append-only event store (SQLite/WAL) and the board folded from it.

Every action is an event; the board is a pure function of events, so a crash,
a replay or an undo can never leave the board and the log disagreeing.
"""
import json
import re
import sqlite3
import threading
import time

HANDLE_RE = re.compile(r"^[A-Za-z0-9._]{2,24}$")  # TikTok's own handle rule
PLACEHOLDERS = {"username", "yourhandle", "your_handle", "your_username", "tiktokusername"}


def clean_handle(raw):
    """Normalised handle without '@', or None if it cannot be a real account."""
    h = (raw or "").strip().lstrip("@").lower()
    return h if HANDLE_RE.match(h) and h not in PLACEHOLDERS else None


class Store:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")  # a mine is money; never lose an acked one
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY, handle TEXT, started REAL, ended REAL);
        CREATE TABLE IF NOT EXISTS events(
          seq INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER NOT NULL, type TEXT NOT NULL,
          username TEXT, nickname TEXT, price REAL, qty INTEGER, ref INTEGER,
          msg_id TEXT, source TEXT, ts REAL, extra TEXT);
        CREATE UNIQUE INDEX IF NOT EXISTS ux_msg ON events(session_id, type, msg_id) WHERE msg_id IS NOT NULL;
        CREATE TABLE IF NOT EXISTS blacklist(username TEXT PRIMARY KEY, reason TEXT, ts REAL);
        CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY, value TEXT);
        """)

    # ---- settings shared by every device (price list, ...) ---------------
    def get_config(self, key, default=None):
        with self.lock:
            r = self.db.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
            return json.loads(r["value"]) if r else default

    def set_config(self, key, value):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO config VALUES(?,?)", (key, json.dumps(value)))

    # ---- sessions -------------------------------------------------------
    def start_session(self, handle=""):
        with self.lock:
            self.db.execute("UPDATE sessions SET ended=? WHERE ended IS NULL", (time.time(),))
            return self.db.execute("INSERT INTO sessions(handle,started) VALUES(?,?)",
                                   (handle, time.time())).lastrowid

    def session_started(self, session_id=None):
        """When a live started (unix time), or None if there is no such live."""
        with self.lock:
            sid = session_id or self.current_session()
            r = self.db.execute("SELECT started FROM sessions WHERE id=?", (sid,)).fetchone()
            return r["started"] if r else None

    def current_session(self):
        with self.lock:
            r = self.db.execute("SELECT id FROM sessions WHERE ended IS NULL ORDER BY id DESC LIMIT 1").fetchone()
            return r["id"] if r else self.start_session()

    # ---- events ---------------------------------------------------------
    def add(self, type, username="", nickname="", price=0.0, qty=1, ref=None,
            msg_id=None, source="manual", extra=None):
        """Append an event. Returns its row dict, or None if msg_id was already seen."""
        with self.lock:
            sid = self.current_session()
            try:
                cur = self.db.execute(
                    "INSERT INTO events(session_id,type,username,nickname,price,qty,ref,msg_id,source,ts,extra)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (sid, type, username, nickname, price, qty, ref, msg_id, source, time.time(),
                     json.dumps(extra) if extra else None))
            except sqlite3.IntegrityError:
                return None  # replayed message
            return dict(self.db.execute("SELECT * FROM events WHERE seq=?", (cur.lastrowid,)).fetchone())

    def events(self, session_id=None):
        with self.lock:
            sid = session_id or self.current_session()
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM events WHERE session_id=? ORDER BY seq", (sid,))]

    # ---- blacklist ------------------------------------------------------
    def blacklist_add(self, username, reason=""):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO blacklist VALUES(?,?,?)", (username, reason, time.time()))

    def blacklist_remove(self, username):
        with self.lock:
            self.db.execute("DELETE FROM blacklist WHERE username=?", (username,))

    def blacklist(self):
        with self.lock:
            return {r["username"]: r["reason"] for r in self.db.execute("SELECT * FROM blacklist")}

    # ---- board ----------------------------------------------------------
    @staticmethod
    def is_free(e):
        """A ₱0 item marked as a giveaway on purpose (not just 'no price yet')."""
        try:
            return bool(json.loads(e["extra"] or "{}").get("free"))
        except (ValueError, AttributeError):
            return False

    def board(self, session_id=None):
        """Fold events -> one card per buyer, newest activity first."""
        evs = self.events(session_id)
        cancelled = {e["ref"] for e in evs if e["type"] == "cancel"}
        printed = {e["ref"] for e in evs if e["type"] == "printed"}
        bl = self.blacklist()
        cards = {}
        for e in evs:
            if e["type"] != "mine" or e["seq"] in cancelled:
                continue
            c = cards.setdefault(e["username"], {"username": e["username"], "nickname": e["nickname"],
                                                 "items": [], "total": 0.0, "last": 0,
                                                 "blacklisted": e["username"] in bl})
            c["items"].append({"seq": e["seq"], "price": e["price"], "qty": e["qty"], "ts": e["ts"],
                               "printed": e["seq"] in printed, "free": self.is_free(e)})
            c["total"] += e["price"] * e["qty"]
            c["last"] = e["seq"]
        return sorted(cards.values(), key=lambda c: -c["last"])

    def mines(self, session_id=None):
        """Every mine of the live, newest first, with what became of it (for the admin list)."""
        evs = self.events(session_id)
        ended = {e["ref"]: ("edited" if (e["extra"] or "").find('"edit"') >= 0 else "cancelled")
                 for e in evs if e["type"] == "cancel"}
        printed = {e["ref"] for e in evs if e["type"] == "printed"}
        return [{"seq": e["seq"], "ts": e["ts"], "username": e["username"], "nickname": e["nickname"],
                 "price": e["price"], "qty": e["qty"], "source": e["source"],
                 "printed": e["seq"] in printed, "status": ended.get(e["seq"], "active"),
                 "free": self.is_free(e)}
                for e in reversed(evs) if e["type"] == "mine"]

    def search(self, q, limit=300):
        """Buyers of every live whose @username or nickname contains q, newest first, each with their
        mines (when, which live, price, what became of it). Edited mines show once, as the new version."""
        q = (q or "").strip().lstrip("@").lower()
        if len(q) < 2:
            return [], False
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"  # _ and % are literal
        with self.lock:
            rows = [dict(r) for r in self.db.execute(
                "SELECT e.*, s.started AS live_started FROM events e JOIN sessions s ON s.id = e.session_id "
                "WHERE e.type = 'mine' AND (lower(e.username) LIKE ? ESCAPE '\\' OR lower(e.nickname) LIKE ? ESCAPE '\\') "
                "ORDER BY e.seq DESC LIMIT ?", (like, like, limit))]
            seqs = [r["seq"] for r in rows]
            marks = ",".join("?" * len(seqs)) or "NULL"
            ended = {r["ref"]: r["extra"] or "" for r in self.db.execute(
                f"SELECT ref, extra FROM events WHERE type = 'cancel' AND ref IN ({marks})", seqs)}
            printed = {r["ref"] for r in self.db.execute(
                f"SELECT ref FROM events WHERE type = 'printed' AND ref IN ({marks})", seqs)}
            cur = self.current_session()
        buyers = {}
        for r in rows:
            status = "active" if r["seq"] not in ended else "edited" if '"edit"' in ended[r["seq"]] else "cancelled"
            if status == "edited":
                continue  # its replacement is another row
            b = buyers.setdefault(r["username"], {"username": r["username"], "nickname": r["nickname"],
                                                  "mines": [], "total": 0.0, "lives": set()})
            b["mines"].append({"seq": r["seq"], "ts": r["ts"], "price": r["price"], "qty": r["qty"],
                               "free": self.is_free(r), "printed": r["seq"] in printed, "status": status,
                               "live": r["session_id"], "live_started": r["live_started"],
                               "current": r["session_id"] == cur})
            if status == "active":
                b["total"] += r["price"] * r["qty"]
                b["lives"].add(r["session_id"])
        out = [dict(b, lives=len(b["lives"])) for b in buyers.values()]
        return out, len(rows) == limit

    def lives(self):
        """Every live (newest first) with its start/end time and totals; empty past lives are skipped."""
        with self.lock:
            cur = self.current_session()
            rows = [dict(r) for r in self.db.execute("SELECT * FROM sessions ORDER BY id DESC")]
        out = []
        for s in rows:
            active = [m for m in self.mines(s["id"]) if m["status"] == "active"]
            if not active and s["id"] != cur:
                continue
            out.append({"id": s["id"], "started": s["started"], "ended": s["ended"], "current": s["id"] == cur,
                        "items": len(active), "buyers": len({m["username"] for m in active}),
                        "total": sum(m["price"] * m["qty"] for m in active)})
        return out

    def backup(self, dest):
        """Consistent online copy (safe while WAL is active)."""
        with self.lock:
            out = sqlite3.connect(dest)
            self.db.backup(out)
            out.close()
