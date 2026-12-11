# Setup tab — design (approved 2026-11-18)

## Intent
Group things by purpose: the **Live** tab is only for selling; TikTok auto-capture and
live-session tools (Export CSV, Start new live) get their own place.

## Goals
- New **Setup** tab after Prices: `Live | All mines | Prices | Setup`.
- Setup holds two panels: **TikTok auto-capture** (handle, risk checkbox, Start/Stop) and
  **Live session** (Export CSV, Start new live).
- TikTok panel is always open (no fold) and shows the current status in words.
- Live tab keeps only price buttons, one-time price, quantity, buyer box and the board.

## Non-goals
- No behaviour changes to capture, export or new live.
- No other layout or visual changes.

## Anti-goals
- The seller must still see a dropped TikTok connection from any tab: the header TikTok dot stays.

## Approaches
- **One Setup tab (picked):** both panels in one place; keeps the tab bar short on phones.
- A tab per panel: two thin tabs, crowded tab bar on phones.
- A fold inside the Live tab: doesn't actually separate them.

## Builder notes
- Reuse the existing hash-tab mechanism (`#setup`) and existing element ids, so all handlers keep working.
- Keyboard shortcuts stay Live-tab only (already the case).
