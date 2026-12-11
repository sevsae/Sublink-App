"""TSPL label generation and a retrying print queue.

A mine is recorded BEFORE it is printed, so a dead printer never loses a sale;
the queue retries and the board shows which items are still unprinted.
"""
import importlib.util
import os
import queue
import subprocess
import threading
import time
import unicodedata

CAN_PRINT = importlib.util.find_spec("win32print") is not None  # pywin32 sends labels to real printers


def list_printers():
    """Names of the printers Windows knows about (empty list if none, or not on Windows)."""
    if CAN_PRINT:
        import win32print
        flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
        return sorted(p[2] for p in win32print.EnumPrinters(flags))
    try:  # without pywin32 we can still show what's installed
        out = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Printer | ForEach-Object Name"],
                             capture_output=True, text=True, timeout=15,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # no console flash
        return sorted(n.strip() for n in out.stdout.splitlines() if n.strip())
    except (OSError, subprocess.SubprocessError):
        return []


def _ascii(s, n):
    # TSPL built-in fonts are ASCII-only; labels with other characters go through _bitmap_label instead
    s = "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in (s or ""))
    return s.replace('"', "'").replace("\\", "/")[:n]


def _plain(s):
    return all(32 <= ord(ch) < 127 for ch in (s or ""))


_SMALL_CAPS = str.maketrans("ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡʏᴢ", "abcdefghijklmnopqrstuvwyz")


def plain_text(s):
    """A nickname in one standard style: 'fancy font' letters (𝓜𝓪𝓻𝓲𝓪, 𝐁𝐎𝐋𝐃, ｆｕｌｌ, ⓒⓘⓡⓒⓛⓔ, ᴄᴀᴘs)
    become normal letters, accents are dropped (Maña -> Mana), emoji and decorations are removed.
    So every label prints in the printer's own font; only other alphabets (Korean, Japanese...) stay."""
    out = []
    for ch in unicodedata.normalize("NFKC", s or "").translate(_SMALL_CAPS):
        base = unicodedata.normalize("NFKD", ch)[0]
        if 32 <= ord(base) < 127:  # accented Latin letter -> plain (ñ -> n); Korean/Japanese untouched
            ch = base
        cat = unicodedata.category(ch)
        if 32 <= ord(ch) < 127 or cat in ("Lu", "Ll", "Lt", "Lo", "Nd"):  # keyboard text, any alphabet
            out.append(ch)
        elif cat[0] == "Z":
            out.append(" ")
        # else dropped: accents (Mn), emoji and symbols, decorations like ꧁ ༺ • 『』, invisible joiners
    return " ".join("".join(out).split())


DOTS_PER_MM = 8  # 203 dpi, the resolution of nearly all thermal label printers
FONTS = {"1": (8, 12), "2": (12, 20), "3": (16, 24), "4": (24, 32)}  # TSPL built-in fonts: dots per char (w, h)
# Sizes each line may use, biggest first; a line takes the biggest one that fits the label.
HANDLE_SIZES = [("3", 2, 2), ("4", 1, 2), ("4", 1, 1), ("3", 1, 1), ("2", 1, 1), ("1", 1, 1)]
PRICE_SIZES = [("2", 2, 2), ("4", 1, 1), ("3", 1, 1), ("2", 1, 1), ("1", 1, 1)]  # always shorter than the name (see label)
NICK_SIZES = [("3", 1, 1), ("2", 1, 1), ("1", 1, 1)]
SEQ_SIZES = [("1", 1, 1)]
MARGIN, GAP = 12, 8  # dots
# One standard size per line: each line is sized for text this long, whatever the actual text is,
# so every label looks the same. Only a longer @name steps down to fit; nicknames are cut at NICK_LEN.
NAME_LEN, NICK_LEN, PRICE_LEN = 15, 20, 12  # e.g. "@mariaclara.ph", "Maria Clara Santos", "PHP 1,200 x2"


def _amount(price, qty, free=False):
    """The money line: "PHP 450 x3", "FREE" for a giveaway, or "PHP ____" (no price yet: write it in)."""
    return ("FREE" if free else f"PHP {price * qty:,.0f}" if price > 0 else "PHP ____") + (f" x{qty}" if qty > 1 else "")


def _fit(text, sizes, width, design=0):
    """(text, font, mx, my, w, h) at the biggest size where a `design`-long text (or the text, if
    longer) fits; the smallest size trims if needed."""
    n = max(len(text), design)
    for f, mx, my in sizes:
        cw, ch = FONTS[f][0] * mx, FONTS[f][1] * my
        if n * cw <= width:
            return text, f, mx, my, len(text) * cw, ch
    f, mx, my = sizes[-1]
    cw, ch = FONTS[f][0] * mx, FONTS[f][1] * my
    text = text[:max(1, width // cw)]
    return text, f, mx, my, len(text) * cw, ch


def label(username, nickname, price, qty, seq, width_mm=50, height_mm=30, free=False):
    """TSPL for one label, always in the same standard style (see plain_text): the printer's own
    font (crisp, tiny data). Only a nickname in another alphabet (Korean, Japanese...) is drawn
    on the PC and sent as a picture, since the printer's font can't show it."""
    username, nickname = plain_text(username), plain_text(nickname)[:NICK_LEN].strip()
    if not (_plain(username) and _plain(nickname)):
        pic = _bitmap_label(username, nickname, price, qty, seq, width_mm, height_mm, free)
        if pic is not None:
            return pic
    return _text_label(username, nickname, price, qty, seq, width_mm, height_mm, free)


# ---- picture labels (accents, Korean/Japanese, emoji) ------------------------------------------
FONT_DIR = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
_FONT_FILES = {"latin": "segoeui.ttf", "latin_bold": "segoeuib.ttf", "cjk": "malgun.ttf",
               "cjk_bold": "malgunbd.ttf", "emoji": "seguiemj.ttf"}  # all ship with Windows 10/11


def _script(ch):
    cp = ord(ch)
    if 0x1F000 <= cp <= 0x1FAFF or 0x2600 <= cp <= 0x27BF or 0x2B00 <= cp <= 0x2BFF:
        return "emoji"
    if 0x1100 <= cp <= 0x11FF or 0x3040 <= cp <= 0x30FF or 0x3130 <= cp <= 0x318F \
            or 0x4E00 <= cp <= 0x9FFF or 0xAC00 <= cp <= 0xD7AF:
        return "cjk"
    return "latin"


def _runs(text, bold):
    """Split text into (piece, font key) runs so each piece is drawn with a font that has it."""
    out = []
    for ch in text:
        if ch in "\u200d\ufe0f" or ord(ch) < 32:  # emoji joiners / variation selectors / control chars
            continue
        key = _script(ch)
        if bold and key != "emoji":
            key += "_bold"
        if out and out[-1][1] == key:
            out[-1][0] += ch
        else:
            out.append([ch, key])
    return out


def _bitmap_label(username, nickname, price, qty, seq, width_mm, height_mm, free=False):
    """The same layout as _text_label (bold name biggest, centred, shrunk to fit), drawn as a
    1-bit picture and sent with TSPL BITMAP. Returns None if Pillow or the fonts are missing."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    cache = {}

    def font(key, px):
        if (key, px) not in cache:
            path = os.path.join(FONT_DIR, _FONT_FILES[key])
            if not os.path.exists(path):  # e.g. no bold Korean font: use the regular one
                path = os.path.join(FONT_DIR, _FONT_FILES[key.replace("_bold", "")])
            cache[key, px] = ImageFont.truetype(path, px)
        return cache[key, px]

    w, h = width_mm * DOTS_PER_MM, height_mm * DOTS_PER_MM
    try:
        font("latin", 10)
    except OSError:
        return None
    amount = _amount(price, qty, free)
    # (text, bold, biggest px, smallest px, standard length: see NAME_LEN)
    rows = [("@" + (username or "")[:24], True, 48, 14, NAME_LEN)]
    if (nickname or "").strip():
        rows.append((nickname, False, 26, 12, NICK_LEN))
    rows += [(amount, True, 40, 12, PRICE_LEN), (f"#{seq}", False, 14, 12, 0)]

    def width(text, bold, px):
        return sum(font(k, px).getlength(t) for t, k in _runs(text, bold))

    def fit(text, bold, top, low, design):  # biggest size up to `top` where a standard-length text fits
        px = top
        while px > low and max(width(text, bold, px), width("n" * design, bold, px)) > w - 2 * MARGIN:
            px -= 1
        return px

    caps = [r[2] for r in rows]
    while True:
        sizes = [fit(rows[0][0], True, caps[0], rows[0][3], rows[0][4])]
        for (t, b, top, low, design), cap in zip(rows[1:], caps[1:]):
            sizes.append(fit(t, b, max(low, min(cap, sizes[0] - 6)), low, design))  # the name stays the biggest
        heights = [int(px * 1.25) for px in sizes]
        total = sum(heights) + GAP * (len(rows) - 1)
        if total <= h - 2 * MARGIN or all(c <= r[3] for c, r in zip(caps, rows)):
            break
        k = max(range(len(rows)), key=lambda k: sizes[k])  # too tall: shrink the biggest line
        caps[k] = max(rows[k][3], sizes[k] - 2)

    img = Image.new("L", (w, h), 255)
    draw = ImageDraw.Draw(img)
    y = max(0, (h - total) // 2)
    for (text, bold, _, _, _), px, lh in zip(rows, sizes, heights):
        x = (w - width(text, bold, px)) / 2
        base = y + int(px * 1.0)  # baseline
        for piece, key in _runs(text, bold):
            draw.text((x, base), piece, font=font(key, px), fill=0, anchor="ls")
            x += font(key, px).getlength(piece)
        y += lh + GAP
    pic = img.point(lambda v: 255 if v > 140 else 0).convert("1")  # sharp black & white, no grey
    bytes_per_row = (w + 7) // 8
    # shortcut: assumes the common TSPL convention 0 bit = black dot; if a printer prints it inverted,
    # flip with ImageOps.invert before convert("1")
    head = "\r\n".join([f"SIZE {width_mm} mm,{height_mm} mm", "GAP 2 mm,0 mm", "DIRECTION 1", "CLS",
                        f"BITMAP 0,0,{bytes_per_row},{h},0,"]).encode("ascii")
    return head + pic.tobytes() + b"\r\nPRINT 1,1\r\n"


def _text_label(username, nickname, price, qty, seq, width_mm=50, height_mm=30, free=False):
    """TSPL for one label: every line centred, each shrunk just enough to fit the label's width,
    and the whole block shrunk further and centred vertically if the label is short."""
    w, h = width_mm * DOTS_PER_MM, height_mm * DOTS_PER_MM
    amount = _amount(price, qty, free)
    rows = [("@" + _ascii(username, 24), HANDLE_SIZES, NAME_LEN)]
    if nickname and _ascii(nickname, NICK_LEN).strip():
        rows.append((_ascii(nickname, NICK_LEN), NICK_SIZES, NICK_LEN))
    rows += [(_ascii(amount, 20), PRICE_SIZES, PRICE_LEN), (f"#{seq}", SEQ_SIZES, 0)]
    start = [0] * len(rows)  # how many sizes each row has stepped down
    while True:
        fitted = [_fit(rows[0][0], rows[0][1][start[0]:], w - 2 * MARGIN - 1, NAME_LEN)]  # -1: the bold copy
        name_h = fitted[0][5]
        for (t, s, design), i in zip(rows[1:], start[1:]):
            smaller = [z for z in s[i:] if FONTS[z[0]][1] * z[2] < name_h] or s[-1:]  # the name stays the biggest
            fitted.append(_fit(t, smaller, w - 2 * MARGIN, design))
        total = sum(r[5] for r in fitted) + GAP * (len(fitted) - 1)
        if total <= h - 2 * MARGIN:
            break
        # too tall: shrink the tallest row that still has a smaller size left
        shrinkable = [k for k, (t, s, _) in enumerate(rows) if start[k] < len(s) - 1]
        if not shrinkable:
            break  # shortcut: on a tiny label the smallest font may still overflow; pick a bigger label size
        k = max(shrinkable, key=lambda k: fitted[k][5])
        start[k] += 1
    y = max(0, (h - total) // 2)
    out = [f"SIZE {width_mm} mm,{height_mm} mm", "GAP 2 mm,0 mm", "DIRECTION 1", "CLS"]
    for k, (text, f, mx, my, tw, th) in enumerate(fitted):
        x = (w - tw) // 2
        out.append(f'TEXT {x},{y},"{f}",0,{mx},{my},"{text}"')
        if k == 0:  # the name again, 1 dot to the right: built-in fonts have no bold, this fakes it
            out.append(f'TEXT {x + 1},{y},"{f}",0,{mx},{my},"{text}"')
        y += th + GAP
    return "\r\n".join(out + ["PRINT 1,1", ""]).encode("ascii")


class DryRun:
    """Writes each label to a file; the default so nothing prints by accident."""
    def __init__(self, folder="labels"):
        self.folder = folder
        os.makedirs(folder, exist_ok=True)

    def send(self, data):
        with open(os.path.join(self.folder, f"{time.time_ns()}.tspl"), "wb") as f:
            f.write(data)


class WindowsRaw:
    """Raw bytes to a Windows printer queue (needs: pip install pywin32)."""
    def __init__(self, printer_name):
        self.name = printer_name

    def send(self, data):
        import win32print
        h = win32print.OpenPrinter(self.name)
        try:
            win32print.StartDocPrinter(h, 1, ("label", None, "RAW"))
            win32print.StartPagePrinter(h)
            win32print.WritePrinter(h, data)
            win32print.EndPagePrinter(h)
            win32print.EndDocPrinter(h)
        finally:
            win32print.ClosePrinter(h)


class TabletPrinter:
    """Labels printed by the SubLink app on a phone/tablet with a Bluetooth printer (for a PC
    without Bluetooth). The PC still makes every label; the app asks for the next one
    (take), prints it, and reports back (done). send() waits for that report, so a missing or
    failed tablet is an error like a jammed printer, and PrintQueue retries it in order."""
    NAME = "@tablet"

    def __init__(self, wait=30):
        self.wait = wait
        self.jobs = queue.Queue()
        self.pending, self.lock = {}, threading.Lock()
        self.seen = 0.0  # last time an app asked for work

    def send(self, data):
        jid = os.urandom(8).hex()
        slot = {"data": data, "ok": False, "ev": threading.Event()}
        with self.lock:
            self.pending[jid] = slot
        self.jobs.put(jid)
        try:
            if not slot["ev"].wait(self.wait) or not slot["ok"]:
                raise IOError("the phone/tablet printer didn't print this label")
        finally:
            with self.lock:
                self.pending.pop(jid, None)

    def take(self, timeout):
        """(job id, label bytes) for the app, or None if nothing came within `timeout` seconds."""
        self.seen = time.time()
        end = time.time() + timeout
        try:
            while True:
                jid = self.jobs.get(timeout=max(0.01, end - time.time()))
                with self.lock:
                    slot = self.pending.get(jid)
                if slot:  # else: it timed out already and is being retried as a new job
                    return jid, slot["data"]
        except queue.Empty:
            return None
        finally:
            self.seen = time.time()

    def done(self, jid, ok):
        with self.lock:
            slot = self.pending.get(jid or "")
        if not slot:
            return False
        slot["ok"] = bool(ok)
        slot["ev"].set()
        return True

    def online(self):
        return time.time() - self.seen < 45  # the app asks again at least every ~25 s


class PrintQueue:
    """One worker, in-order, retries with backoff, minimum gap between labels."""
    def __init__(self, backend, on_done, min_gap=0.4, max_tries=6):
        self.backend, self.on_done = backend, on_done
        self.min_gap, self.max_tries = min_gap, max_tries
        self.q = queue.Queue()
        self.failed = 0
        threading.Thread(target=self._run, daemon=True).start()

    def submit(self, seq, data):
        self.q.put((seq, data))

    def _run(self):
        while True:
            seq, data = self.q.get()
            for attempt in range(self.max_tries):
                try:
                    self.backend.send(data)
                    self.on_done(seq, True)
                    break
                except Exception:  # noqa: BLE001 - any printer fault means retry
                    time.sleep(min(2 ** attempt, 20))
            else:
                self.failed += 1
                self.on_done(seq, False)
            time.sleep(self.min_gap)
