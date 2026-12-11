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
MARGIN = 12      # dots left blank along every edge
ROW_GAP = 10     # dots between the table's rows (name / nickname / price)
NAME_MAX = 25    # "@" + the longest TikTok username (24 characters)
NICK_LEN = 20    # nicknames are cut here
PRICE_LEN = 14   # the longest money line, e.g. "PHP 49,500 x99"

# The invisible table every label is printed in, each row centred:
#
#   @long.user.name.     <- row 1: the @name, bold; a long one goes on 2 lines
#   _here_2024
#   Nickname             <- row 2: the nickname, right under the name
#
#   PHP 450 x3           <- row 3: the price, bold, always on the bottom line
#
# Fonts per row, biggest style first: (name, nickname, price), each (font, x-mult, y-mult). A label
# size uses the biggest style where a 25-character @name fits in 2 lines and all rows fit, so every
# label of that size has exactly the same fonts and positions.
STYLES = [
    (("4", 2, 2), ("4", 1, 1), ("4", 1, 1)),
    (("4", 1, 1), ("3", 1, 1), ("3", 1, 1)),
    (("3", 1, 1), ("2", 1, 1), ("3", 1, 1)),
    (("3", 1, 1), ("2", 1, 1), ("2", 1, 1)),
    (("2", 1, 1), ("1", 1, 1), ("2", 1, 1)),
    (("1", 1, 1), ("1", 1, 1), ("1", 1, 1)),
]


def _amount(price, qty, free=False):
    """The money line: "PHP 450 x3", "FREE" for a giveaway, or "PHP ____" (no price yet: write it in)."""
    return ("FREE" if free else f"PHP {price * qty:,.0f}" if price > 0 else "PHP ____") + (f" x{qty}" if qty > 1 else "")


def _cell(spec):
    f, mx, my = spec
    return FONTS[f][0] * mx, FONTS[f][1] * my  # (width, height) of one character in dots


def _line_gap(char_h):
    return max(4, char_h // 4)  # space between the 2 lines of a long @name


TAG_PAD = 4  # dots of black bar above and below the price's digits


def _table(width_mm, height_mm):
    """(style, usable width, usable height) of the invisible table for this label size."""
    w, h = width_mm * DOTS_PER_MM - 2 * MARGIN, height_mm * DOTS_PER_MM - 2 * MARGIN
    for st in STYLES:
        (nw, nh), (kw, kh), (pw, ph) = (_cell(s) for s in st)
        rows_h = 2 * nh + _line_gap(nh) + ROW_GAP + kh + ROW_GAP + ph + 2 * TAG_PAD
        if 2 * ((w - 1) // nw) >= NAME_MAX and rows_h <= h and PRICE_LEN * pw <= w - 1:
            return st, w, h
    return STYLES[-1], w, h  # shortcut: a label this small can't hold everything; pick a bigger size


def _wrap(text, per_line):
    """The @name in 1 line, or 2 if it's too long; a long name breaks after . _ or - when it can."""
    if len(text) <= per_line:
        return [text]
    # the latest . _ - in line 1 that leaves a line 2 short enough; else a plain cut at the line's end
    cut = max((i + 1 for i, c in enumerate(text[:per_line]) if c in "._-" and i > 0
               and len(text) - (i + 1) <= per_line), default=per_line)
    return [text[:cut], text[cut:cut + per_line]]


def label(username, nickname, price, qty, seq=None, width_mm=50, height_mm=30, free=False, flip=False):
    """TSPL for one label, always in the same table (see STYLES) and the printer's own font (crisp,
    tiny data). Only a nickname in another alphabet (Korean, Japanese...) is drawn on the PC and sent
    as a picture, since the printer's font can't show it. flip: print it the other way round, for a
    printer that feeds labels upside down. (seq: the order number, not printed.)"""
    username, nickname = plain_text(username), plain_text(nickname)[:NICK_LEN].strip()
    if not (_plain(username) and _plain(nickname)):
        pic = _bitmap_label(username, nickname, price, qty, width_mm, height_mm, free, flip)
        if pic is not None:
            return pic
    return _text_label(username, nickname, price, qty, width_mm, height_mm, free, flip)


def _head(width_mm, height_mm, flip):
    return [f"SIZE {width_mm} mm,{height_mm} mm", "GAP 2 mm,0 mm", f"DIRECTION {1 if flip else 0}", "CLS"]


PRICE_FONTS = ("seguibl.ttf", "arialbd.ttf")  # Segoe UI Black (Windows 10/11), else Arial Bold


def _price_tag(text, digits_h, max_w, filled=True):
    """The price as its own little tag, in its own font: white heavy digits on a black rounded bar
    (filled), or black digits in an outlined box (not filled: "PHP ____", so a price can be written
    in). A 1-bit picture as wide as a whole number of bytes, or None without Pillow or the fonts."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    path = next((os.path.join(FONT_DIR, f) for f in PRICE_FONTS if os.path.exists(os.path.join(FONT_DIR, f))), None)
    if path is None:
        return None
    text = text.replace("____", " " * 6)  # no price yet: open space in the box to write it in
    px = int(digits_h * 1.3)  # these fonts' digits are ~0.72 em tall: fills the row
    while True:
        f = ImageFont.truetype(path, px)
        pad = max(6, digits_h // 2)
        tw = int(f.getlength(text)) + 2 * pad
        if tw <= max_w or px <= 8:
            break
        px -= 1
    th = digits_h + 2 * TAG_PAD
    W = min((tw + 7) // 8 * 8, max_w // 8 * 8)
    img = Image.new("L", (W, th), 255)
    d = ImageDraw.Draw(img)
    box = ((W - tw) // 2, 0, (W - tw) // 2 + tw - 1, th - 1)
    if filled:
        d.rounded_rectangle(box, radius=th // 3, fill=0)
    else:
        d.rounded_rectangle(box, radius=th // 3, outline=0, width=2)
    d.text((W / 2, th / 2), text, font=f, fill=255 if filled else 0, anchor="mm")
    return img.point(lambda v: 255 if v > 140 else 0).convert("1")


def _bitmap_cmd(x, y, pic):
    """TSPL BITMAP for a 1-bit picture. shortcut: assumes the common TSPL convention 0 bit = black
    dot; if a printer prints it inverted, flip with ImageOps.invert before convert("1")."""
    return f"BITMAP {x},{y},{pic.width // 8},{pic.height},0,".encode("ascii") + pic.tobytes()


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


def _bitmap_label(username, nickname, price, qty, width_mm, height_mm, free=False, flip=False):
    """The same table as _text_label, drawn as a 1-bit picture (Windows fonts, for alphabets the
    printer's font lacks) and sent with TSPL BITMAP. None if Pillow or the fonts are missing."""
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

    try:
        font("latin", 10)
    except OSError:
        return None
    W, H = width_mm * DOTS_PER_MM, height_mm * DOTS_PER_MM
    st, w, _ = _table(width_mm, height_mm)
    (_, nh), (_, kh), (_, ph) = (_cell(s) for s in st)

    def width(text, bold, px):
        return sum(font(k, px).getlength(t) for t, k in _runs(text, bold))

    def fit(text, bold, px):  # cut to the column width
        while text and width(text, bold, px) > w:
            text = text[:-1]
        return text

    name = "@" + (username or "")[:24]
    lines = [name] if width(name, True, nh) <= w else [fit(name, True, nh)]
    if lines[0] != name:  # 2 lines, like the printer-font labels
        lines.append(fit(name[len(lines[0]):], True, nh))
    img = Image.new("L", (W, H), 255)
    draw = ImageDraw.Draw(img)

    def put(text, bold, px, y):  # one row, centred across the label
        x = (W - width(text, bold, px)) / 2
        for piece, key in _runs(text, bold):
            draw.text((x, y), piece, font=font(key, px), fill=0, anchor="lt")
            x += font(key, px).getlength(piece)

    amount = _amount(price, qty, free)
    tag = _price_tag(amount, ph, w, filled=price > 0 or free)
    y = _block_top(H, len(lines), nh, kh if nickname else 0, tag.height if tag else ph)
    for line in lines:
        put(line, True, nh, y)
        y += nh + _line_gap(nh)
    y += ROW_GAP - _line_gap(nh)
    if nickname:
        put(fit(nickname, False, kh), False, kh, y)
        y += kh + ROW_GAP
    if tag:
        img.paste(tag.convert("L"), ((W - tag.width) // 2, y))
    else:
        put(fit(amount, True, ph), True, ph, y)
    pic = img.point(lambda v: 255 if v > 140 else 0).convert("1")  # sharp black & white, no grey
    if pic.width % 8:
        pic = pic.crop((0, 0, (pic.width + 7) // 8 * 8, pic.height))  # whole bytes per row (pads white)
    head = "\r\n".join(_head(width_mm, height_mm, flip)).encode("ascii") + b"\r\n"
    return head + _bitmap_cmd(0, 0, pic) + b"\r\nPRINT 1,1\r\n"


def _text_label(username, nickname, price, qty, width_mm=50, height_mm=30, free=False, flip=False):
    """TSPL for one label in the invisible table (see STYLES), every row centred: the @name on top (2 lines
    if long), the nickname under it, the price on the bottom line."""
    H = height_mm * DOTS_PER_MM
    st, w, _ = _table(width_mm, height_mm)
    (name_f, nick_f, price_f) = st
    (nw, nh), (kw, kh), (pw, ph) = (_cell(s) for s in st)
    out = _head(width_mm, height_mm, flip)

    W = width_mm * DOTS_PER_MM

    def text(spec, y, s, bold=False):  # one row, centred across the label
        f, mx, my = spec
        x = (W - len(s) * _cell(spec)[0] - (1 if bold else 0)) // 2
        out.append(f'TEXT {x},{y},"{f}",0,{mx},{my},"{s}"')
        if bold:  # the same text 1 dot to the right: built-in fonts have no bold, this fakes it
            out.append(f'TEXT {x + 1},{y},"{f}",0,{mx},{my},"{s}"')

    lines = _wrap("@" + _ascii(username, 24), (w - 1) // nw)
    nick = _ascii(nickname, min(NICK_LEN, w // kw)).strip() if nickname else ""
    amount = _ascii(_amount(price, qty, free), (w - 1) // pw)
    tag = _price_tag(amount, ph, w, filled=price > 0 or free)  # the price: its own font, as a tag
    y = _block_top(H, len(lines), nh, kh if nick else 0, tag.height if tag else ph)
    for line in lines:
        text(name_f, y, line, bold=True)
        y += nh + _line_gap(nh)
    y += ROW_GAP - _line_gap(nh)
    if nick:
        text(nick_f, y, nick)
        y += kh + ROW_GAP
    parts = [s.encode("ascii") for s in out]
    if tag:
        parts.append(_bitmap_cmd((W - tag.width) // 2, y, tag))
    else:  # no Pillow / fonts: the printer's font, bold
        text(price_f, y, amount, bold=True)
        parts += [s.encode("ascii") for s in out[len(parts):]]
    return b"\r\n".join(parts + [b"PRINT 1,1", b""])


def _block_top(H, name_lines, nh, nick_h, price_h):
    """Where the name/nickname/price block starts so it sits in the middle of the label: the spare
    space goes evenly above and below it, not between the rows."""
    block = name_lines * nh + (name_lines - 1) * _line_gap(nh) + (ROW_GAP + nick_h if nick_h else 0) \
        + ROW_GAP + price_h
    return max(MARGIN, (H - block) // 2)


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
