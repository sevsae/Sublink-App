import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from sublink.app import Core  # noqa: E402
from sublink.listener import Dedupe, backoff  # noqa: E402
from sublink.printing import label  # noqa: E402
from sublink.store import clean_handle  # noqa: E402


def _png():
    import io as _io
    from PIL import Image
    buf = _io.BytesIO()
    Image.new("RGB", (64, 32), "blue").save(buf, "PNG")
    return buf.getvalue()


def tspl_text(data):
    """A label's TSPL as text, with the picture bytes of BITMAP commands (the price tag) left out."""
    import re
    out, i = b"", 0
    for m in re.finditer(rb"BITMAP \d+,\d+,(\d+),(\d+),0,", data):
        if m.start() < i:
            continue
        out += data[i:m.end()]
        i = m.end() + int(m.group(1)) * int(m.group(2))
    return (out + data[i:]).decode("ascii")


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.core = Core(self.d.name)
        self.core.price = 100

    def tearDown(self):
        # let the printer queue finish its last label first: it records "printed" in the database,
        # and closing the database under it crashes Python (only tests ever close it while running)
        for _ in range(60):
            if self.core.printq.q.empty():
                break
            time.sleep(0.05)
        time.sleep(0.3)
        with self.core.store.lock:
            self.core.store.db.close()
        self.d.cleanup()

    def test_handles(self):
        self.assertEqual(clean_handle("@Maria_01"), "maria_01")
        for bad in ("@username", "a", "has space", "x" * 30, "", None):
            self.assertIsNone(clean_handle(bad))

    def test_mine_cancel_board(self):
        self.assertIn("ok", self.core.mine("@ana"))
        self.assertIn("ok", self.core.mine("@ana", qty=2))
        b = self.core.store.board()
        self.assertEqual(b[0]["total"], 300)
        self.core.cancel(b[0]["items"][0]["seq"])
        self.assertEqual(self.core.store.board()[0]["total"], 200)

    def test_replay_is_ignored(self):
        self.assertIn("ok", self.core.mine("@bea", msg_id="m1", source="tiktok"))
        self.assertEqual(self.core.mine("@bea", msg_id="m1", source="tiktok"), {"error": "duplicate"})
        self.assertEqual(len(self.core.store.board()[0]["items"]), 1)

    def test_unpriced_pin_is_kept_then_priced(self):
        self.core.price = 0
        self.assertEqual(self.core.mine("@ana")["error"], "price/qty out of range")  # manual still needs a price
        seq = self.core._on_pin("ana_k", "Ana ✨", "mine!", "p1") or \
            self.core.store.board()[0]["items"][0]["seq"]
        item = self.core.store.board()[0]["items"][0]
        self.assertEqual((item["price"], self.core.store.board()[0]["nickname"]), (0, "Ana ✨"))
        time.sleep(0.8)                                                          # printed at once, no price needed
        self.assertTrue(os.listdir(self.core.dryrun.folder))
        self.assertTrue(self.core.store.board()[0]["items"][0]["printed"])
        from sublink.printing import _amount
        self.assertEqual(_amount(0, 1), "PHP ____")                               # blank to write the price in
        self.assertEqual(self.core.edit(seq), {"error": "pick a price first"})
        self.core.price = 200
        self.assertIn("ok", self.core.edit(seq))
        b = self.core.store.board()[0]
        self.assertEqual((len(b["items"]), b["total"], b["nickname"]), (1, 200, "Ana ✨"))

    def test_edit_price_and_qty(self):
        seq = self.core.mine("@ana", qty=1)["ok"]
        bad = [self.core.edit(seq, 0, 1), self.core.edit(seq, 100, 0), self.core.edit(seq, "abc", 1),
               self.core.edit(seq, 999999, 1), self.core.edit(12345, 100, 1)]
        self.assertTrue(all("error" in r for r in bad))
        self.assertEqual(self.core.store.board()[0]["total"], 100)  # failed edits lost nothing
        new = self.core.edit(seq, "250", "3")["ok"]
        b = self.core.store.board()[0]
        self.assertEqual((len(b["items"]), b["total"], b["items"][0]["seq"]), (1, 750, new))
        self.assertIn("error", self.core.edit(seq, 300, 1))  # the old item can't be edited twice

    def test_pin_sends_new_miner_notice(self):
        import json
        import queue
        q = queue.Queue()
        self.core.subs.append(q)
        self.core._on_pin("Ana_K", "Ana ✨", "mine!", "p9")
        self.core._on_pin("Ana_K", "Ana ✨", "mine!", "p9")  # replay: no second notice
        msgs = [q.get_nowait() for _ in range(q.qsize())]
        notes = [json.loads(m) for m in msgs if m.startswith("{")]
        self.assertEqual(notes, [{"pin": "ana_k", "nickname": "Ana ✨", "price": 100, "qty": 1, "free": False}])

    def test_old_data_is_copied_once_to_new_folder(self):
        from unittest import mock
        from sublink.app import data_dir, load_token, migrate_old_data
        old = self.d.name  # this test's Core already has a db here
        self.core.mine("@ana", price=150)
        tok = load_token(old)
        with tempfile.TemporaryDirectory() as tmp:
            new = os.path.join(tmp, "SubLink")
            self.assertEqual(migrate_old_data(old, new), old)
            from sublink.store import Store
            s = Store(os.path.join(new, "sublink.db"))
            self.assertEqual(s.board()[0]["username"], "ana")       # sales came along
            self.assertEqual(load_token(new), tok)                   # same phone links
            s.db.close()
            self.assertIsNone(migrate_old_data(old, new))            # never overwrites
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": r"C:\Users\x\AppData\Local"}, clear=False):
            os.environ.pop("SUBLINK_DATA", None)
            self.assertEqual(data_dir(), os.path.join(r"C:\Users\x\AppData\Local", "SubLink"))

    def test_token_survives_restart(self):
        from sublink.app import load_token
        a = load_token(self.d.name)
        self.assertGreaterEqual(len(a), 16)
        self.assertEqual(load_token(self.d.name), a)  # same link after a restart
        with open(os.path.join(self.d.name, "token.txt"), "w") as f:
            f.write("short")  # damaged file -> new key, not a weak one
        self.assertNotIn(load_token(self.d.name), ("short", a))

    def test_phone_url_only_with_lan_and_wifi(self):
        from unittest import mock
        self.core.token = "k" * 22
        self.assertIsNone(self.core.phone_url())  # phone access off
        self.core.lan = True
        with mock.patch("sublink.app.lan_ip", return_value=None):
            self.assertIsNone(self.core.phone_url())  # Wi-Fi not up yet
        with mock.patch("sublink.app.lan_ip", return_value="192.168.1.5"):
            with mock.patch("sublink.app.mdns_name", return_value="shop-pc.local"):
                # the name link survives the router handing out a new number after a restart
                self.assertEqual(self.core.phone_url(), "http://shop-pc.local:8765/?t=" + "k" * 22)
                self.assertEqual(self.core.phone_url(by_ip=True), "http://192.168.1.5:8765/?t=" + "k" * 22)
            with mock.patch("sublink.app.mdns_name", return_value=None):  # unusable PC name
                self.assertEqual(self.core.phone_url(), "http://192.168.1.5:8765/?t=" + "k" * 22)

    def test_mdns_name(self):
        from unittest import mock
        from sublink.app import mdns_name
        with mock.patch("socket.gethostname", return_value="DESKTOP-M2K8DTM"):
            self.assertEqual(mdns_name(), "desktop-m2k8dtm.local")
        with mock.patch("socket.gethostname", return_value="Shop_PC"):
            self.assertIsNone(mdns_name())  # '_' isn't allowed in a web address

    def test_choose_printer(self):
        from unittest import mock
        from sublink import printing
        bad = [self.core.choose_printer("", "abc", 30), self.core.choose_printer("", 10, 30),
               self.core.choose_printer("", 50, 500)]
        self.assertTrue(all("error" in r for r in bad))
        with mock.patch.object(printing, "CAN_PRINT", False):
            self.assertIn("pywin32", self.core.choose_printer("Xprinter", 50, 30)["error"])
        with mock.patch.object(printing, "CAN_PRINT", True), \
                mock.patch.object(printing, "list_printers", return_value=["Xprinter"]):
            self.assertIn("error", self.core.choose_printer("Not There", 50, 30))  # only real printers
            self.assertEqual(self.core.choose_printer("Xprinter", 60, 40), {"ok": True})
        self.assertEqual((self.core.status["printer"], self.core.label_size), ("Xprinter", (60, 40)))
        self.assertEqual(self.core.store.get_config("printer"), {"name": "Xprinter", "size": [60, 40], "flip": False})
        self.core.choose_printer("", 60, 40)  # back to no printer
        self.assertIs(self.core.printq.backend, self.core.dryrun)
        self.assertIn("SIZE 60 mm,40 mm", tspl_text(self.core._label("a", "", 1, 1, 1)))

    def test_test_print_records_no_sale(self):
        self.core.printq.submit(None, self.core._label("t", "", 1, 1, 0))
        time.sleep(0.8)
        self.assertEqual([e for e in self.core.store.events() if e["type"] == "printed"], [])

    def test_capture_auto_starts_after_start_until_stop(self):
        from unittest import mock
        started = []
        with mock.patch("sublink.app.PinListener") as PL:
            PL.return_value.start.return_value = True
            PL.return_value.handle = "dzian.klls"
            self.core.listen("@dzian.klls")                       # Start
            self.core.auto_listen()                               # ...next SubLink start
            started = [c.args[0] for c in PL.call_args_list]
            self.assertEqual(started, ["@dzian.klls", "dzian.klls"])
            self.core.listen("")                                  # Stop
            PL.reset_mock()
            self.core.auto_listen()                               # next start: stays off
            PL.assert_not_called()
        self.assertEqual(self.core.store.get_config("tiktok"), {"handle": "dzian.klls", "auto": False})

    def test_handle_change_syncs_and_switches_capture(self):
        from unittest import mock
        self.assertIn("error", self.core.set_handle("not a handle"))
        self.assertEqual(self.core.set_handle("@Shop.One"), {"ok": True})  # capture off: just saved
        self.assertEqual(self.core.store.get_config("tiktok"), {"handle": "shop.one", "auto": False})
        with mock.patch("sublink.app.PinListener") as PL:
            PL.return_value.start.return_value = True
            PL.return_value.handle = "shop.one"
            self.core.listen("@shop.one")               # capture on
            r = self.core.set_handle("@shop.two")       # someone tries to change it on another device
            self.assertIn("off", r["error"])            # locked while capturing
            self.assertEqual(PL.call_count, 1)          # capture untouched
        self.assertEqual(self.core.store.get_config("tiktok"), {"handle": "shop.one", "auto": True})
        self.core.listen("")                            # capture off ...
        self.assertEqual(self.core.set_handle("@shop.two"), {"ok": True})  # ... now it can change

    def test_two_tiktok_accounts_watched_at_once(self):
        from unittest import mock
        self.assertEqual(self.core.set_handle("@Shop.One"), {"ok": True})
        self.assertEqual(self.core.set_handle("@shop.two", 2), {"ok": True})
        self.assertIn("error", self.core.set_handle("@shop.one", 2))              # already account 1
        self.assertEqual(self.core.store.get_config("tiktok"),
                         {"handle": "shop.one", "handle2": "shop.two", "auto": False})
        made = []

        def fake(raw, on_pin, on_status, may_check=None, delay=0):
            m = mock.Mock(handle=raw.lstrip("@").lower())
            m.start.return_value = True
            m.status, m.delay = on_status, delay
            made.append(m)
            return m
        with mock.patch("sublink.app.PinListener", side_effect=fake):
            self.assertEqual(self.core.listen("@shop.one"), {"ok": True})       # + the saved second account
            self.assertEqual([m.handle for m in made], ["shop.one", "shop.two"])
            self.assertEqual([m.delay for m in made], [0.0, 7.0])                # the 2nd account checks a bit later
            made[0].status("not_live")
            made[1].status("connected")                                         # the other account went live
            self.assertEqual(self.core.status["listener"], "connected")
            self.assertEqual(self.core.status["listener_detail"], {"shop.one": "not_live", "shop.two": "connected"})
            self.assertIn("off", self.core.set_handle("@other", 2)["error"])    # locked while capturing
            made.clear()
            self.core.auto_listen()                                             # next SubLink start: both again
            self.assertEqual([m.handle for m in made], ["shop.one", "shop.two"])
        self.core.listen("")
        self.assertEqual(self.core.status["listener"], "off")
        self.assertNotIn("listener_detail", self.core.status)
        self.assertEqual(self.core.set_handle("", 2), {"ok": True})               # second account cleared
        self.assertEqual(self.core.store.get_config("tiktok"), {"handle": "shop.one", "auto": False})

    def test_only_one_account_connects_at_a_time(self):
        self.core.tt = {"shop.one": "connected", "shop.two": "not_live"}
        self.assertFalse(self.core._may_check("shop.two"))                      # one is live: the other waits
        self.assertTrue(self.core._may_check("shop.one"))
        self.core.tt = {"shop.one": "not_live", "shop.two": "blocked"}
        self.assertTrue(self.core._may_check("shop.two"))
        self.core._tt_status("shop.two", "paused")
        self.assertEqual(self.core.status["listener"], "not_live")              # a paused account isn't "the" status

    def test_stopped_listener_reports_and_passes_nothing(self):
        from sublink.listener import PinListener
        seen = []
        pl = PinListener("@shop", on_pin=lambda *a: seen.append(a), on_status=seen.append)
        pl.on_status("connecting")
        pl.stop()
        pl.on_status("disconnected")  # an old listener must not overwrite "off"
        self.assertEqual(seen, ["connecting"])

    def test_listen_needs_no_checkbox(self):
        self.assertEqual(self.core.listen("@username"), {"ok": False})  # placeholder handle refused
        self.assertEqual(self.core.status["listener"], "unconfigured")
        self.assertEqual(self.core.listen(""), {"ok": True})  # Stop
        self.assertEqual(self.core.status["listener"], "off")

    def test_new_live_keeps_old_one_with_its_date(self):
        from sublink.app import live_param
        self.core.mine("@ana", price=150)
        self.core.mine("@bea", price=200, qty=2)
        first = self.core.store.current_session()
        started = self.core.store.session_started(first)
        self.core.store.start_session()                 # "Start new live"
        self.core.mine("@cy", price=100)
        lives = self.core.store.lives()
        self.assertEqual([l["current"] for l in lives], [True, False])  # newest first
        old = lives[1]
        self.assertEqual((old["id"], old["started"]), (first, started))
        self.assertIsNotNone(old["ended"])              # closed with its end time
        self.assertEqual((old["buyers"], old["items"], old["total"]), (2, 2, 550))
        self.assertEqual([m["username"] for m in self.core.store.mines(first)], ["bea", "ana"])
        self.assertEqual(len(self.core.store.board()), 1)  # board shows only the new live
        self.core.store.start_session()                 # empty live then another new one:
        self.assertEqual(len(self.core.store.lives()), 3)  # the empty past one is skipped
        self.assertEqual((live_param("/api/mines?live=7&t=x"), live_param("/api/mines")), (7, None))

    def test_preset_ops_dont_undo_each_other(self):
        from sublink.app import preset_op
        base = [50, 100, 888]
        # phone removes 888 while the PC (still showing 888) adds 123: both changes survive
        after_phone = preset_op(base, {"op": "remove", "price": 888})
        after_pc = preset_op(after_phone, {"op": "add", "price": 123})
        self.assertEqual(after_pc, [50, 100, 123])
        self.assertEqual(preset_op([50, 100], {"op": "move", "price": 100, "dir": -1}), [100, 50])
        self.assertEqual(preset_op([50, 100], {"op": "set", "price": 50, "new": 75}), [75, 100])
        self.assertIsNone(preset_op([50, 100], {"op": "set", "price": 50, "new": 100}))  # duplicate
        self.assertEqual(preset_op([50], {"op": "remove", "price": 999}), [50])  # already gone: no-op
        self.assertIsNone(preset_op([50], {"op": "add", "price": "abc"}))

    def test_presets_validation(self):
        from sublink.app import clean_presets
        self.assertEqual(clean_presets([150, "50", 150, 99.5]), [150, 50, 99.5])  # order kept, dupes dropped
        for bad in ([0], [-5], ["abc"], [10 ** 9], "100", None, list(range(1, 40))):
            self.assertIsNone(clean_presets(bad))
        self.assertEqual(self.core.store.get_config("presets", [1]), [1])
        self.core.store.set_config("presets", [20, 10])
        self.assertEqual(self.core.store.get_config("presets"), [20, 10])

    def test_mines_list_shows_history(self):
        a = self.core.mine("@ana")["ok"]
        b = self.core.mine("@bea")["ok"]
        c = self.core.edit(a, 300, 2)["ok"]
        self.core.cancel(b)
        st = {m["seq"]: m["status"] for m in self.core.store.mines()}
        self.assertEqual(st, {a: "edited", b: "cancelled", c: "active"})
        self.assertEqual(self.core.store.mines()[0]["seq"], c)  # newest first

    def test_edit_works_for_blacklisted_buyer(self):
        seq = self.core.mine("@ana")["ok"]
        self.core.store.blacklist_add("ana")
        self.assertIn("ok", self.core.edit(seq, 120, 1))
        self.assertEqual(self.core.store.board()[0]["total"], 120)

    def test_repin_same_comment_counts_but_replay_does_not(self):
        self.assertIn("ok", self.core.mine("@bea", msg_id="pin-1", source="tiktok"))
        self.assertIn("ok", self.core.mine("@bea", msg_id="pin-2", source="tiktok"))  # pinned again
        self.assertEqual(self.core.mine("@bea", msg_id="pin-2", source="tiktok"), {"error": "duplicate"})
        self.assertEqual(len(self.core.store.board()[0]["items"]), 2)

    def test_blacklist_blocks(self):
        self.core.store.blacklist_add("troll")
        self.assertEqual(self.core.mine("@troll"), {"error": "blacklisted"})
        self.assertEqual(self.core.store.board(), [])

    def test_range_and_flood_guards(self):
        self.assertIn("error", self.core.mine("@ana", price=5_000_000))
        self.assertIn("error", self.core.mine("@ana", qty=0))
        res = [self.core.mine("@spam", msg_id=f"x{i}", source="tiktok") for i in range(20)]
        self.assertEqual(sum("ok" in r for r in res), 12)

    def test_printed_event_after_queue(self):
        seq = self.core.mine("@cy")["ok"]
        for _ in range(50):
            if self.core.store.board()[0]["items"][0]["printed"]:
                break
            time.sleep(0.1)
        self.assertTrue(self.core.store.board()[0]["items"][0]["printed"], seq)

    def test_label_is_ascii_and_quote_safe(self):
        data = tspl_text(label('x"y', "Ana", 100, 1, 7))
        self.assertNotIn('""', data.split("TEXT")[1])
        self.assertIn("PRINT 1,1", data)

    def test_fancy_nicknames_print_in_the_standard_font(self):
        from sublink.printing import plain_text
        cases = {"𝓜𝓪𝓻𝓲𝓪 ᴄʟᴀʀᴀ \U0001F496": "Maria clara", "𝐁𝐄𝐀 ｓｔｏｒｅ": "BEA store",
                 "ⓙⓞⓨ": "joy", "꧁༺ Maña ༻꧂": "Mana", "José \U0001F49C": "Jose", "• ₱ Anne •": "Anne"}
        for nick, want in cases.items():
            self.assertEqual(plain_text(nick), want, nick)
            data = label("shop", nick, 150, 1, 9)
            self.assertNotIn(b"BITMAP 0,0,", data, nick)               # printer font (only the price tag is a picture)
            self.assertIn(f'"{want}"'.encode(), data, nick)
        self.assertEqual(plain_text("김민지 \U0001F338"), "김민지")  # other alphabets are kept

    def test_label_sizes_are_standard(self):
        import re
        sizes = lambda u, n, p, q: [r[:3] for r in re.findall(r'TEXT \d+,\d+,"(\d)",0,(\d),(\d),"(.*)"',
                                                                 tspl_text(label(u, n, p, q, 1)))]
        a, b = sizes("ana", "Ana", 50, 1), sizes("mariaclara.ph", "Maria Clara Santos", 1200, 2)
        self.assertEqual(a, b)  # short or long, the nickname line gets the same size
        self.assertEqual(a[0], ("3", "1", "1"))  # 50x30 mm nickname (the @name and price are tags)
        import re as _re
        tags = lambda u: [tuple(map(int, m)) for m in _re.findall(rb"BITMAP \d+,\d+,(\d+),(\d+),0,", label(u, "", 99, 1, 1))]
        self.assertEqual(tags("ana")[0][1], tags("the.real.bea_store22")[0][1])  # name tags: same height

    def test_other_alphabets_print_as_picture(self):
        import re
        from PIL import Image
        for nick in ("김민지 \U0001F338", "さくら", "Ἀλέξης"):
            data = label("shop", nick, 150, 1, 9)
            self.assertNotIn(b"?", data.split(b"BITMAP")[0])          # nothing turned into '?'
            m = re.search(rb"SIZE 50 mm,30 mm.*BITMAP 0,0,(\d+),(\d+),0,", data, re.S)
            wb, h = int(m.group(1)), int(m.group(2))
            self.assertEqual((wb, h), (50, 240))                       # 400 x 240 dots = 50 x 30 mm
            raw = data[m.end():m.end() + wb * h]
            self.assertEqual(len(raw), wb * h)
            self.assertTrue(data.endswith(b"\r\nPRINT 1,1\r\n"))
            img = Image.frombytes("1", (wb * 8, h), raw)
            ink = img.point(lambda v: 255 - v).getbbox()              # where the black dots are
            self.assertIsNotNone(ink)
            self.assertGreaterEqual(ink[0], 6)                         # nothing cut off left/right
            self.assertLessEqual(ink[2], 400 - 6)
        self.assertIn(b'TEXT', label("ana_k", "Ana", 150, 1, 1))      # plain names: printer font

    def test_label_lines_fit_and_are_centred(self):
        import re
        from unittest import mock
        from sublink.printing import FONTS, _wrap
        cases = [("ana_k", "Ana", 150, 1), ("mariaclara", "Maria", 250, 2),
                 ("the.real.bea_store22", "Bea Store", 1200, 1), ("x" * 24, "N" * 28, 49999, 99)]
        for wmm, hmm in [(50, 30), (40, 30), (58, 40), (100, 50), (40, 20), (30, 20)]:
            W, H = wmm * 8, hmm * 8
            for u, n, p, q in cases:
                data = label(u, n, p, q, 1234, wmm, hmm)
                tspl = tspl_text(data)
                msg = f"{wmm}x{hmm} {u!r}"
                rows = re.findall(r'TEXT (\d+),(\d+),"(\d)",0,(\d),(\d),"(.*)"', tspl)
                for x, y, f, mx, my, text in rows:                          # the nickname line
                    tw, th = len(text) * FONTS[f][0] * int(mx), FONTS[f][1] * int(my)
                    self.assertLessEqual(int(x) + tw, W, msg)
                    self.assertLessEqual(abs(W - tw - 2 * int(x)), 2, msg)  # centred
                tags = [tuple(map(int, m)) for m in re.findall(rb"BITMAP (\d+),(\d+),(\d+),(\d+),0,", data)]
                self.assertEqual(len(tags), 2, msg)                         # @name tag + price tag
                (nx, ny, nb, nh), (px, py, pb, ph) = tags
                for x, y, wb, h in tags:
                    self.assertLessEqual(x + wb * 8, W, msg)                # inside the label
                    self.assertLessEqual(abs(W - wb * 8 - 2 * x), 8, msg)   # centred
                self.assertLess(ny + nh, py, msg)                           # name on top, price below
                self.assertLessEqual(abs(ny - (H - (py + ph))), 2, msg)     # block centred: no gap in the middle
                self.assertNotIn("#1234", tspl)                             # no order number
        self.assertNotIn('""', tspl_text(label("ana_k", "", 150, 1, 1)))  # no blank nickname line
        self.assertIn("DIRECTION 0", tspl_text(label("ana_k", "", 150, 1, 1)))      # right way up
        self.assertIn("DIRECTION 1", tspl_text(label("ana_k", "", 150, 1, 1, flip=True)))  # "upside down" setting
        with mock.patch("sublink.printing._price_tag", return_value=None):  # no Pillow / fonts on the PC
            plain = label("the.real.bea_store22", "", 150, 1, 1, 30, 20).decode()
            self.assertIn('"PHP 150"', plain)                                # printer-font price instead
            self.assertRegex(plain, r'"@the\.real\.[^"]*\.\.\."')           # long name cut with "..."
        self.assertEqual(_wrap("@www.tiktokgojo2", 13), ["@www.", "tiktokgojo2"])

    def test_name_tag_cuts_long_names(self):
        from sublink.printing import _price_tag
        long_tag = _price_tag("@" + "x" * 24, 24, 216, filled=True, cut=True, scale=1.1)
        short_tag = _price_tag("@ana", 24, 216, filled=True, cut=True, scale=1.1)
        self.assertLessEqual(long_tag.width, 216)                           # fits the label, cut with "…"
        self.assertEqual(long_tag.height, short_tag.height)                 # same size as a short name
        self.assertLess(short_tag.width, long_tag.width)

    def test_http_auth_host_export_unblock(self):
        import json
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        from sublink.app import make_handler
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.core, "tok"))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"

        def call(path, body=None, token="tok", host=None):
            h = {"X-Token": token}
            if host:
                h["Host"] = host
            req = urllib.request.Request(base + path, json.dumps(body).encode() if body else None, h)
            try:
                with urllib.request.urlopen(req) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                return e.code, e.read()
        try:
            st, body = call("/api/presets", {"presets": [100, 50, 100]})          # instant save from Prices tab
            self.assertEqual((st, json.loads(body)["ok"]), (200, [100, 50]))      # duplicates dropped
            self.assertEqual(json.loads(call("/api/board")[1])["presets"], [100, 50])  # what every device loads
            self.assertEqual(call("/api/presets", {"presets": [0]})[0], 400)       # bad price refused
            self.assertEqual(call("/api/board", token="x")[0], 401)
            self.assertEqual(call("/api/board", host="evil.com")[0], 403)
            self.core.mine("@ana", nickname="Ana, \"Ate\"")
            st, body = call("/api/export.csv")
            self.assertEqual(st, 200)
            self.assertIn('ana,"Ana, ""Ate""",100x1,100,', body.decode("utf-8-sig"))
            call("/api/blacklist", {"username": "@bad1"})
            self.assertIn("bad1", self.core.store.blacklist())
            call("/api/unblacklist", {"username": "@bad1"})
            self.assertNotIn("bad1", self.core.store.blacklist())
            # tablet app pairing: finding SubLink and asking need no key; answering does
            self.core.token = "tok"
            self.assertTrue(json.loads(call("/api/hello", token="")[1])["sublink"])
            self.assertNotIn(b"board", call("/api/hello", token="")[1])          # no sales data without the key
            st, body = call("/api/pair", {"device": "Lenovo Tab"}, token="")
            pid = json.loads(body)["id"]
            self.assertEqual(st, 200)
            self.assertEqual(call("/api/pair/answer", {"id": pid, "allow": True}, token="x")[0], 401)
            self.assertEqual(json.loads(call(f"/api/pair?id={pid}", token="")[1])["state"], "waiting")
            self.assertEqual(json.loads(call("/api/board")[1])["pairing"][0]["device"], "Lenovo Tab")
            self.assertEqual(call("/api/pair/answer", {"id": pid, "allow": True})[0], 200)
            self.assertEqual(json.loads(call(f"/api/pair?id={pid}", token="")[1])["token"], "tok")
            self.assertEqual(call("/api/pair", {"device": "x"}, token="", host="evil.com")[0], 401)
            self.assertEqual(call("/api/paid", {"orders": []}, token="x")[0], 401)       # the key is needed
            self.assertTrue(json.loads(call("/api/paid", {"orders": []})[1])["ok"])
            self.assertEqual(call("/api/paid", {"orders": "nope"})[0], 400)
            self.assertIn("unpaid", json.loads(call("/api/paid")[1]))
            self.assertIn("unpaid", json.loads(call(f"/api/paid?live={self.core.store.current_session()}")[1]))
            self.assertIn("paid", json.loads(call("/api/board")[1]))
            self.assertEqual(json.loads(call("/api/joyjoy", {"username": "@zz_top", "on": True})[1]), {"ok": True})
            self.assertEqual(json.loads(call("/api/board")[1])["joyjoy"], ["zz_top"])
            self.assertEqual(call("/api/joyjoy", {"username": "zz_top"}, token="x")[0], 401)
            self.assertIn("buyers", json.loads(call("/api/search?q=an")[1]))
            self.assertEqual(call("/api/search?q=an", token="x")[0], 401)
            pic = _png()
            req = urllib.request.Request(base + "/api/background?slot=wide", pic, {"X-Token": "tok", "Content-Type": "image/png"})
            with urllib.request.urlopen(req) as r:
                self.assertEqual(json.loads(r.read()), {"ok": True})
            with urllib.request.urlopen(base + "/bg-wide.jpg") as r:                 # the picture everyone gets
                with open(self.core.bg_path("wide"), "rb") as f:
                    self.assertEqual(r.read(), f.read())
            self.assertEqual(json.loads(call("/api/board")[1])["bg"]["tall"], 0)     # phones keep the original
            bad = urllib.request.Request(base + "/api/background", pic, {"X-Token": "x"})
            self.assertRaises(urllib.error.HTTPError, urllib.request.urlopen, bad)    # the key is needed
            self.assertEqual(json.loads(call("/api/printjob?wait=0")[1]), {"use": False})  # PC prints itself
            self.assertEqual(call("/api/printjob?wait=0", token="x")[0], 401)
            self.core.choose_printer("@tablet", 50, 30)
            self.core.tablet.wait = 5
            self.core.printq.submit(None, b"LABEL")
            j = json.loads(call("/api/printjob?wait=3")[1])
            self.assertEqual((j["use"], j["data"]), (True, "TEFCRUw="))
            self.assertEqual(json.loads(call("/api/printjob/done", {"id": j["id"], "ok": True})[1]), {"ok": True})
            self.core.choose_printer("", 50, 30)
            call("/api/price", {"free": True, "qty": 1})                         # the FREE button
            self.assertEqual((self.core.free, self.core.price), (True, 0.0))
            self.assertTrue(json.loads(call("/api/board")[1])["free"])
            call("/api/price", {"price": 200})                                   # any price button turns it off
            self.assertEqual((self.core.free, self.core.price), (False, 200.0))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_free_giveaway(self):
        seq = self.core.mine("@gift", "Gift", price=0, source="tiktok")["ok"]   # pinned before a price
        self.assertFalse(self.core.store.board()[0]["items"][0]["free"])         # "no price yet", not free
        new = self.core.edit(seq, free=True)["ok"]
        item = self.core.store.board()[0]["items"][0]
        self.assertEqual((item["seq"], item["price"], item["free"]), (new, 0, True))
        self.assertTrue(self.core.store.mines()[0]["free"])
        self.assertEqual(self.core.reprint(new), {"ok": True})
        from sublink.printing import _amount
        self.assertEqual(_amount(0, 1, True), "FREE")                                # label says FREE, not PHP 0
        self.assertEqual(_amount(0, 2, True), "FREE x2")
        self.assertIn("error", self.core.edit(new, price=0))                     # a plain ₱0 edit is still refused
        priced = self.core.edit(new, price=150)["ok"]                            # a giveaway can get a price later
        self.assertFalse(self.core.store.board()[0]["items"][0]["free"])
        self.assertTrue(priced)

    def test_free_price_button(self):
        self.core.free, self.core.price = True, 0.0                               # FREE picked in the price buttons
        a = self.core.mine("@gift1", "")["ok"]                                    # by hand
        b = self.core.mine("@gift2", "", source="tiktok", msg_id="m1")["ok"]     # a TikTok pin
        items = {i["seq"]: i for c in self.core.store.board() for i in c["items"]}
        self.assertTrue(items[a]["free"] and items[b]["free"])
        self.assertEqual(self.core.mine("@paid", "", price=150)["ok"] in items, False)  # explicit price still wins
        self.core.free = False
        pin = self.core.mine("@later", "", price=0, source="tiktok")["ok"]       # unpriced pin
        self.core.free = True
        new = self.core.edit(pin)["ok"]                                          # "Print as FREE"
        self.assertTrue(next(i for c in self.core.store.board() for i in c["items"] if i["seq"] == new)["free"])
        self.assertIn("error", self.core.edit(new, price=0))                     # typing ₱0 is still refused

    def test_tablet_bluetooth_printer(self):
        import base64
        import threading
        from sublink.printing import TabletPrinter
        self.assertEqual(self.core.choose_printer("@tablet", 30, 20), {"ok": True})  # no Windows printer needed
        self.assertIs(self.core.printq.backend, self.core.tablet)
        self.assertIn("not connected", self.core.status_now()["printer_error"])  # no app has asked yet
        self.core.tablet.wait = 5
        seq = self.core.mine("@ana", "Ana")["ok"]
        job = self.core.tablet.take(3)                                            # the app takes the label
        self.assertIn(b"SIZE 30 mm,20 mm", job[1])
        self.assertNotIn("printer_error", self.core.status_now())                 # app seen: connected
        self.assertTrue(self.core.tablet.done(job[0], True))
        time.sleep(0.8)
        self.assertTrue(self.core.store.board()[0]["items"][0]["printed"], seq)
        self.assertIsNone(self.core.tablet.take(0.2))                             # nothing else waiting
        # a failed Bluetooth print is retried as a new job, never lost
        t = TabletPrinter(wait=2)
        threading.Thread(target=lambda: self.assertRaises(IOError, t.send, b"x"), daemon=True).start()
        j = t.take(2)
        t.done(j[0], False)
        self.assertFalse(t.done("nope", True))
        self.assertEqual(base64.b64decode(base64.b64encode(job[1])), job[1])
        self.core.choose_printer("", 30, 20)

    def test_paid_orders_match_buyers_of_this_live(self):
        from sublink.paid import masked_match, money
        self.assertTrue(masked_match("j**********o", "jessa_mae.go"))            # j + 10 hidden + o = 12
        self.assertFalse(masked_match("j**********o", "jessa_go"))               # wrong length
        self.assertFalse(masked_match("j**********o", "kessa_mae.go"))           # wrong first letter
        self.assertFalse(masked_match("", "ana"))
        self.assertEqual(money("₱1,233.32"), 1233.32)
        self.core.mine("@jessa_mae.go", "Jess", price=200)
        self.core.mine("@ana_k", "Ana", price=150)
        self.core.mine("@anna.k", "Anna", price=99)                               # same a....k? no: different length
        started = self.core.store.session_started()
        now = time.time()
        orders = [
            {"id": "587723014238340978", "live": True, "buyer": "j**********o", "total": "₱233.32", "ts": now},
            {"id": "587723014238340979", "live": False, "buyer": "a***k", "total": "₱150", "ts": now},   # not a LIVE order
            {"id": "587723014238340980", "live": True, "buyer": "a***k", "total": "₱150", "ts": started - 7200},  # earlier live
            {"id": "587723014238340981", "live": True, "buyer": "z****z", "total": "₱99", "ts": now},   # nobody on the board
            {"id": "not-an-id", "live": True, "buyer": "a***k", "total": "1"},
        ]
        self.assertTrue(self.core.paid.update(orders))
        self.assertFalse(self.core.paid.update(orders))                           # nothing new the second time
        s = self.core.paid.summary()
        self.assertEqual([b["username"] for b in s["paid"]], ["jessa_mae.go"])
        self.assertEqual(s["paid"][0]["paid"], 233.32)
        self.assertEqual(sorted(b["username"] for b in s["unpaid"]), ["ana_k", "anna.k"])
        self.assertEqual([o["mask"] for o in s["unmatched"]], ["z****z"])
        self.assertTrue(s["online"])
        self.assertEqual(self.core.paid.update([{"id": "587723014238340982", "live": True, "buyer": "a***k",
                                                 "total": "150", "ts": now}]), True)
        self.assertIn("ana_k", [b["username"] for b in self.core.paid.summary()["paid"]])  # a + 3 + k = ana_k
        # a revealed full name is an exact match, even where the masked name would fit two buyers
        self.core.mine("@anna_k", "Anna K", price=99)                             # a****k: same as... a + 4 + k
        self.assertTrue(self.core.paid.update([{"id": "587723014238340983", "live": True, "buyer": "a****k",
                                                "username": "@Anna_K", "total": "99", "ts": now}]))
        s = self.core.paid.summary()
        self.assertEqual([o["user"] for b in s["paid"] if b["username"] == "anna_k" for o in b["orders"]], ["anna_k"])
        self.assertFalse(any(o.get("guess") for b in s["paid"] for o in b["orders"] if o["user"]))
        self.assertTrue(self.core.paid.update([{"id": "587723014238340981", "live": True, "buyer": "z****z",
                                                "username": "zedzed", "total": "99", "ts": now}]))  # name came later
        self.assertEqual([o["user"] for o in self.core.paid.summary()["unmatched"]], ["zedzed"])
        self.assertLessEqual(self.core.paid.since(), self.core.store.session_started())
        self.core.store.start_session()
        self.assertEqual(self.core.paid.summary()["paid"], [])                   # a new live starts empty

    def test_paid_counts_from_the_lives_first_mine(self):
        from unittest import mock
        t0 = time.time()
        with mock.patch("sublink.store.time.time", return_value=t0 - 20 * 3600):  # "Start new live" yesterday
            self.core.store.start_session()
        self.core.mine("@ana_k", "Ana", price=150)                                   # this live's first mine: now
        self.assertGreater(self.core.paid.since(), t0 - 3600)                      # not yesterday
        old = {"id": "587700000000000010", "live": True, "buyer": "a***k", "username": "ana_k",
               "total": "150", "ts": t0 - 5 * 3600}                                  # paid hours before this live
        new = dict(old, id="587700000000000011", ts=t0 - 60)
        self.core.paid.update([old, new])
        self.assertEqual([o["id"] for b in self.core.paid.summary()["paid"] for o in b["orders"]], [new["id"]])

    def test_joyjoy_mark(self):
        import json
        self.assertEqual(self.core.set_joyjoy("@Bad_Payer", True), {"ok": True})
        self.assertEqual(self.core.joyjoy(), ["bad_payer"])
        self.assertIn("ok", self.core.mine("@bad_payer", "BP", price=100))         # can still mine (not blocked)
        self.assertEqual(self.core.set_joyjoy("bad_payer", False), {"ok": True})
        self.assertEqual(self.core.joyjoy(), [])
        self.assertIn("error", self.core.set_joyjoy("", True))

    def test_search_all_lives(self):
        a = self.core.mine("@ana_k", "Ana", price=150)["ok"]
        self.core.mine("@anaxk", "Other", price=99)                                # '_' must not act as a wildcard
        self.core.store.start_session()                                            # a new live
        b = self.core.mine("@ana_k", "Ana", price=200)["ok"]
        self.core.cancel(b)
        c = self.core.mine("@ana_k", "Ana", price=120)["ok"]
        self.core.edit(c, price=130)                                               # shows once, as the new price
        buyers, more = self.core.store.search("@ANA_K")
        self.assertEqual([x["username"] for x in buyers], ["ana_k"])
        ana = buyers[0]
        self.assertEqual(ana["lives"], 2)
        self.assertEqual(ana["total"], 280)                                         # 150 + 130 (cancelled not counted)
        self.assertEqual(sorted((m["price"], m["status"]) for m in ana["mines"]),
                         [(130, "active"), (150, "active"), (200, "cancelled")])
        self.assertTrue(all(m["ts"] for m in ana["mines"]))
        self.assertEqual({m["current"] for m in ana["mines"] if m["seq"] == a}, {False})
        self.assertEqual([x["username"] for x in self.core.store.search("other")[0]], ["anaxk"])  # by nickname
        self.assertEqual(self.core.store.search("a"), ([], False))                 # 2 letters at least
        self.assertIn("ts", self.core.store.board()[0]["items"][0])                 # cards show when it was mined

    def test_old_blacklist_becomes_joyjoy(self):
        self.core.store.blacklist_add("old_bad", "")
        again = Core(self.d.name)                                                  # next SubLink start
        self.assertEqual(again.joyjoy(), ["old_bad"])
        self.assertEqual(again.store.blacklist(), {})
        self.assertIn("ok", again.mine("@old_bad", "", price=100))                 # can mine again, card shows red
        again.store.db.close()

    def test_paid_status_and_display_names(self):
        now = time.time()
        self.core.mine("@maria.c", "Maria Clara", price=150)
        self.core.mine("@bea_store", "Bea", price=99)
        o = {"id": "587700000000000021", "live": True, "buyer": "", "name": "Maria Clara", "total": "150",
             "ts": now, "status": "Awaiting collection"}                          # shipping arranged: still paid
        self.assertTrue(self.core.paid.update([o]))
        s = self.core.paid.summary()
        self.assertEqual([b["username"] for b in s["paid"]], ["maria.c"])        # display name -> nickname
        shipped = {"id": "587700000000000022", "live": True, "buyer": "b*******e", "username": "bea_store",
                   "total": "99", "ts": now, "status": "Shipped"}
        self.core.paid.update([shipped])
        self.assertIn("bea_store", [b["username"] for b in self.core.paid.summary()["paid"]])
        self.assertTrue(self.core.paid.update([dict(shipped, status="Canceled")]))  # cancelled later: not paid
        self.assertNotIn("bea_store", [b["username"] for b in self.core.paid.summary()["paid"]])
        self.core.paid.update([{"id": "587700000000000023", "live": True, "name": "Someone Else", "total": "1",
                                "ts": now, "status": "Awaiting shipment"}])
        self.assertEqual([u["name"] for u in self.core.paid.summary()["unmatched"]], ["Someone Else"])

    def test_custom_background(self):
        import io as _io
        from PIL import Image
        buf = _io.BytesIO()
        Image.new("RGB", (4000, 1000), "red").save(buf, "PNG")
        self.assertEqual(self.core.backgrounds(), {"wide": 0, "tall": 0})
        self.assertEqual(self.core.set_background("both", buf.getvalue()), {"ok": True})
        v = self.core.backgrounds()
        self.assertTrue(v["wide"] and v["tall"])
        with Image.open(self.core.bg_path("wide")) as im:
            self.assertEqual(max(im.size), 2560)                                   # big photos are shrunk
        self.assertIn("error", self.core.set_background("both", b"not a picture"))
        self.assertIn("error", self.core.set_background("sideways", buf.getvalue()))
        self.assertEqual(self.core.reset_background(), {"ok": True})
        self.assertEqual(self.core.backgrounds(), {"wide": 0, "tall": 0})

    def test_each_live_has_its_own_paid_list(self):
        now = time.time()
        self.core.mine("@ana_k", "Ana", price=150)
        old = self.core.store.current_session()
        self.core.paid.update([{"id": "587700000000000031", "live": True, "username": "ana_k", "total": "150",
                                "ts": now, "status": "Awaiting shipment"}])
        self.core.store.start_session()                                            # Start new live
        self.assertEqual(self.core.paid.summary()["paid"], [])                     # a fresh, empty list
        self.assertEqual([b["username"] for b in self.core.paid.summary(sid=old)["paid"]], ["ana_k"])  # old one kept

    def test_tablet_pairing(self):
        self.core.token = "k" * 22
        r = self.core.pair_request("Samsung  SM-X200\n")
        self.assertEqual(self.core.pair_status(r["id"]), {"state": "waiting"})
        self.assertEqual(self.core.pairs_waiting(), [{"id": r["id"], "device": "Samsung SM-X200", "code": r["code"]}])
        self.assertRegex(r["code"], r"^\d{4}$")
        self.assertIn("error", self.core.pair_answer("guess", True))           # unknown request
        self.assertEqual(self.core.pair_answer(r["id"], True), {"ok": True})
        s = self.core.pair_status(r["id"])
        self.assertEqual((s["state"], s["token"]), ("ok", "k" * 22))
        self.assertEqual(self.core.pair_status(r["id"]), {"state": "expired"})  # the key is handed out once
        d = self.core.pair_request("")
        self.core.pair_answer(d["id"], False)
        self.assertEqual(self.core.pair_status(d["id"]), {"state": "denied"})
        self.assertIn("error", self.core.pair_answer(d["id"], True))           # no changing a Deny
        for _ in range(5):
            self.core.pair_request("spam")
        self.assertIn("error", self.core.pair_request("spam"))                 # flood of requests is capped
        from unittest import mock
        with mock.patch("sublink.app.time.time", return_value=time.time() + 121):
            self.assertEqual(self.core.pairs_waiting(), [])                     # unanswered requests expire
            self.assertIn("ok", self.core.pair_request("later"))

    def test_dedupe_and_backoff(self):
        d = Dedupe(2)
        self.assertTrue(d.first("a")); self.assertFalse(d.first("a"))
        d.first("b"); d.first("c")
        self.assertTrue(d.first("a"))  # evicted, bounded memory
        self.assertLessEqual(backoff(50, True), 10)
        self.assertLessEqual(backoff(50, False), 120)
        self.assertEqual(backoff(500, True), 30)  # waiting all day for a live: every 30 s, not every 10


if __name__ == "__main__":
    unittest.main()
