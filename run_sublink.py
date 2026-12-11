"""Entry point for the SubLink.exe build (PyInstaller).

SubLink.exe               -> start SubLink (if it's already running, just open it in the browser)
SubLink.exe --background  -> start without opening the browser (Windows startup)
SubLink.exe --selftest    -> check the bundled libraries load, write the result next to the data, exit
"""
import os
import sys

os.environ.setdefault("SUBLINK_LAN", "1")  # the installed app is meant to be used from the phone too

if "--selftest" in sys.argv:
    from sublink.app import data_dir
    result = []
    for mod in ("TikTokLive", "TikTokLive.events", "TikTokLive.client.errors", "win32print", "PIL", "sublink.printing"):
        try:
            __import__(mod)
            result.append(f"ok   {mod}")
        except Exception as e:  # noqa: BLE001 - report every failure, don't stop at the first
            result.append(f"FAIL {mod}: {type(e).__name__}: {e}")
    try:  # a Korean nickname must come out as a picture, not '?'
        from sublink.printing import label
        ok = b"BITMAP" in label("shop", "김민지 \U0001F49C", 150, 1, 1)
        result.append(("ok   " if ok else "FAIL ") + "picture label for other alphabets")
    except Exception as e:  # noqa: BLE001
        result.append(f"FAIL picture label: {type(e).__name__}: {e}")
    os.makedirs(data_dir(), exist_ok=True)
    with open(os.path.join(data_dir(), "selftest.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(result) + "\n")
    sys.exit(0 if all(r.startswith("ok") for r in result) else 1)

from sublink.app import main  # noqa: E402

main()
