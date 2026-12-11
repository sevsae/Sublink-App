# SubLink

Captures "mine" orders from a TikTok live, keeps a live board of buyers, and prints a label for each item.
It runs on a Windows PC; phones and tablets on the same Wi-Fi use it too.

## Install

Download the files from the **Releases** page of this repository.

**PC (Windows 10/11):** unzip `SubLink-Windows.zip`, open the `SubLink` folder and run `install.cmd`.
SubLink then starts by itself when you sign in to Windows. If Windows asks about the firewall,
allow SubLink on private networks (needed for phones and tablets).

**Android tablet or phone:** open `SubLink-Tablet.apk` on the tablet and allow
"Install unknown apps" for your browser or Files app when Android asks. Then:

1. On the PC, open SubLink → **Setup** → **Connect a phone** and send the **Phone link** to the tablet (Messenger, email…).
2. On the tablet, tap the link and choose **SubLink**, or copy it and paste it in the app.

You only do this once. After that the app finds the PC by itself, even when the PC restarts and gets a new address.

**iPhone:** open the Phone link in Safari, then Share → **Add to Home Screen**.

## Build

- PC app: `build.cmd` (Python 3.12 environment in `%LOCALAPPDATA%\SubLink-build`, see `requirements.txt`) → `release\SubLink-Windows.zip`
- Tablet app: `build-android.cmd` (Java 17 + Android SDK build-tools 34 in the same folder) → `release\SubLink-Tablet.apk`
- Tests: `python -m unittest discover tests`

The tablet app is signed with a key kept in `%USERPROFILE%\SubLink-keys`. Back that folder up and never commit it:
a new version of the app only installs over the old one if it's signed with the same key.
