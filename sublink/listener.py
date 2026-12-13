"""Optional TikTok Live pin listener (OFF unless the seller turns it on).

Uses the third-party TikTokLive library, an unofficial client of TikTok's
webcast protocol: it may break without notice and may conflict with TikTok's
terms. The rest of the app never depends on it - manual entry always works.
"""
import asyncio
import logging
import threading
from collections import OrderedDict

from .store import clean_handle

log = logging.getLogger("sublink.listener")


class Dedupe:
    """TikTok replays recent messages on every reconnect; remember the last N ids."""
    def __init__(self, n=2000):
        self.n, self.seen = n, OrderedDict()

    def first(self, key):
        if key is None:
            return True
        if key in self.seen:
            return False
        self.seen[key] = 1
        if len(self.seen) > self.n:
            self.seen.popitem(last=False)
        return True


OFFLINE_FAST_TRIES = 90  # ~15 min of checking every <=10 s
BLOCKED_WAIT = 60        # TikTok refused the connection ("DEVICE_BLOCKED"): give it a minute
PAUSED_WAIT = 15         # the other account is live: look again in a while


def backoff(fails, offline):
    # Host offline is normal (not live yet): check often at first, then every 30 s, because with
    # auto-start this can run all day and TikTok limits requests per internet connection.
    # Real errors back off harder.
    if offline:
        return min(10.0, 3.0 + fails) if fails < OFFLINE_FAST_TRIES else 30.0
    return min(120.0, 5.0 * 2 ** min(fails, 5))


def _dump(e):
    try:
        return str(e.to_dict())[:800]
    except Exception:  # noqa: BLE001 - diagnostics only
        return repr(e)[:800]


def _pick(obj, *names):
    for n in names:
        v = getattr(obj, n, None)
        if v:
            return v
    return None


class PinListener:
    def __init__(self, handle, on_pin, on_status=lambda s: None, may_check=lambda: True, delay=0.0):
        """may_check: False while another account is live (only one connection at a time, which is
        what TikTok tolerates). delay: seconds before the first check, so two accounts don't ask
        TikTok at the same moment."""
        self.handle = clean_handle(handle)
        self.on_pin, self._report = on_pin, on_status
        self.may_check, self.delay = may_check, delay
        self.dedupe, self._stop = Dedupe(), threading.Event()
        self.thread = self._loop = self._client = None

    def on_status(self, s):
        if not self._stop.is_set():  # a stopped listener must not overwrite the new status
            self._report(s)

    def start(self):
        if not self.handle:
            self.on_status("unconfigured")
            return False
        self._stop.clear()
        self.thread = threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True)
        self.thread.start()
        return True

    def stop(self):
        """Stops at once: no pin is passed on after this, and the live connection is closed."""
        self._stop.set()
        loop, client = self._loop, self._client
        if loop and client:
            try:
                asyncio.run_coroutine_threadsafe(client.disconnect(), loop)
            except Exception:  # noqa: BLE001 - loop already gone; the flag alone is enough
                pass

    async def _main(self):
        try:
            from TikTokLive import TikTokLiveClient
            from TikTokLive.events import ConnectEvent, DisconnectEvent, RoomPinEvent
            from TikTokLive.client.errors import UserOfflineError
        except ImportError:
            self.on_status("library_missing")  # pip install TikTokLive
            return
        try:
            from TikTokLive.client.errors import WebcastBlockedError
        except ImportError:  # an older library: no such error
            WebcastBlockedError = ()
        fails = 0
        self._loop = asyncio.get_running_loop()
        if self.delay:
            await asyncio.sleep(self.delay)
        while not self._stop.is_set():
            if not self.may_check():  # the other account is live: don't open a second connection
                self.on_status("paused")
                await asyncio.sleep(PAUSED_WAIT)
                continue
            client = self._client = TikTokLiveClient(unique_id=f"@{self.handle}")

            @client.on(ConnectEvent)
            async def _c(_e):
                self.on_status("connected")

            @client.on(DisconnectEvent)
            async def _d(_e):
                self.on_status("disconnected")

            @client.on(RoomPinEvent)
            async def _p(e):
                try:
                    if self._stop.is_set():
                        return  # stopped (or replaced by a new listener): ignore
                    if getattr(e, "action", 1) != 1:  # 1 = pin, anything else = unpin/clear
                        return
                    chat = e.chat_message
                    # The PIN's own id, not the comment's: re-pinning the same comment is a new
                    # sale, while a reconnect replay repeats the same pin id and is still dropped.
                    msg_id = getattr(getattr(e, "common", None), "msg_id", None) \
                        or getattr(getattr(chat, "common", None), "msg_id", None)
                    if not self.dedupe.first(str(msg_id) if msg_id else None):
                        return
                    user = _pick(chat, "user", "user_info")
                    raw = _pick(user, "display_id", "unique_id", "username")
                    name = clean_handle(raw)
                    nick = _pick(user, "nickname", "nick_name") or ""
                    if name:
                        self.on_pin(name, nick, getattr(chat, "content", "") or "",
                                    str(msg_id) if msg_id else None)
                    else:
                        log.warning("pinned comment with unreadable handle %r (%s): %s", raw, nick, _dump(e))
                except Exception:  # noqa: BLE001 - one bad payload must not kill the live
                    log.warning("could not read a pin event", exc_info=True)

            offline = False
            try:
                self.on_status("connecting")
                await client.connect()
                fails = 0
            except UserOfflineError:
                offline = True
                fails += 1  # see backoff(): fast for a while, then slower
                self.on_status("not_live")
            except WebcastBlockedError:  # TikTok refused this PC's connection for now
                fails += 1
                log.warning("TikTok blocked the live connection for @%s (DEVICE_BLOCKED); waiting", self.handle)
                self.on_status("blocked")
                await asyncio.sleep(BLOCKED_WAIT)
                continue
            except Exception as e:  # noqa: BLE001
                fails += 1
                log.warning("listener error for @%s", self.handle, exc_info=True)
                self.on_status(f"error: {type(e).__name__}")  # the UI shows why, not just "error"
            await asyncio.sleep(backoff(fails, offline))
