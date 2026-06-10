# Skill-check minigame

The rotating-ring skill-check used across the server's activities (mining,
winemaking/distilling prep, cooking, cuffs, hotwiring…). The bot detects the red
needle + blue target zone + the required number and presses the key at the right
instant, then auto-tunes the press `lead` to your latency.

## Assets here
- **`champion.json`** — the timing genome (`lead`, `aim`) the bot starts from. Made
  in the Evolution Lab (`../../index.html`) or by the live tuner. *Personal — not
  in the repo.*
- **`templates/1–4.png`** — the digit recognizers (bounding-box-normalised, so they
  work at any resolution). The bot matches the centre number against these.

## Calibration (lives in `../../calibration.json`)
- `region` — the capture box over the ring (use **Box the ring**).
- `restart_clicks` — the free-cursor click + the "Speedup Crafting" click (auto-restart).
- `craftq_region` — the craft-queue panel (finished-detection).
- `lead`, `aim`, `tune_lead` — press timing + whether to keep live-tuning.
