# SubLink

Captures "mine" orders from a TikTok live, keeps a live board of buyers, and prints a label for each item.
It runs on a Windows PC; phones and tablets on the same Wi-Fi use it too.

## Install

Download the files from the **Releases** page of this repository.

**PC (Windows 10/11):** unzip `SubLink-Windows.zip`, open the `SubLink` folder and run `install.cmd`.
SubLink then starts by itself when you sign in to Windows. If Windows asks about the firewall,
allow SubLink on private networks (needed for phones and tablets).

**Android tablet or phone:** open `SubLink-Tablet.apk` on the tablet and allow
"Install unknown apps" for your Files app when Android asks (open the .apk from Files → Downloads). Then:

1. Open the SubLink app on the tablet. It finds SubLink on the Wi-Fi by itself and shows a 4-digit code.
2. On the PC, SubLink shows "… wants to connect" with the same code. Tap **Allow**.

You only do this once. (If the search can't find the PC, tap **Use a link instead** and paste the
phone link from `links.txt` in `%LOCALAPPDATA%\SubLink` on the PC.) After that the app finds the PC by itself, even when the PC restarts and gets a new address.

**Bluetooth label printer on the tablet** (for a PC without Bluetooth): in the SubLink app on the tablet,
open **Setup** → **This tablet's Bluetooth printer** → **Find printers**, pick the printer, then tap
**Print labels here**. Every label (from TikTok, the PC or any phone) then prints on it. Keep the app open
during the live.

**Paid tab (who checked out in TikTok Shop):** install the Chrome extension once on the PC: unzip
`SubLink-Chrome-Extension.zip`, open `chrome://extensions`, turn on **Developer mode**, **Load unpacked**,
pick the folder. Click its toolbar icon → **Connect to SubLink** → **Allow** on SubLink. During the live keep
TikTok Shop's **All** orders list open in Chrome (the extension's **Open orders page** button; orders count even after
they're shipped, cancelled ones don't): the Paid tab and the green **Paid** badges update every 30 s.
The extension never changes your orders: it clicks TikTok's eye button once per LIVE order of the current
live to show the full @username (can be turned off in its popup). If a name can't be shown, SubLink matches
the masked name's first and last letter and length to buyers of the current live.

**iPhone:** open the phone link from `links.txt` in `%LOCALAPPDATA%\SubLink` on the PC in Safari, then Share → **Add to Home Screen**.

## Build

- PC app: `build.cmd` (Python 3.12 environment in `%LOCALAPPDATA%\SubLink-build`, see `requirements.txt`) → `release\SubLink-Windows.zip`
- Chrome extension: the `extension` folder (zipped into `release\SubLink-Chrome-Extension.zip` by `build.cmd`)
- Tablet app: `build-android.cmd` (Java 17 + Android SDK build-tools 34 in the same folder) → `release\SubLink-Tablet.apk`
- Tests: `python -m unittest discover tests`

The tablet app is signed with a key kept in `%USERPROFILE%\SubLink-keys`. Back that folder up and never commit it:
a new version of the app only installs over the old one if it's signed with the same key.
