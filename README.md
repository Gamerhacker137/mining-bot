# Minigame bot — setup

A skill-check helper for the FiveM crafting/mining minigame. It watches the
skill-check ring, presses the right key at the right moment, and (optionally)
re-opens the minigame after a miss until the craft queue is empty.

> Use it only where you're allowed to. Botting a live RP server you don't own
> usually breaks its rules.

## What you need
- **Windows** + FiveM running in **fullscreen-borderless** (exclusive fullscreen can
  swallow the bot's clicks).
- That's it — `setup.bat` installs **Python and everything else automatically** if it's
  not already there.

## First-time setup (do this once)
1. Double-click **`setup.bat`**. It will:
   - install **Python** if you don't have it (via winget, or by downloading the official
     installer) — this part may take a few minutes the first time,
   - install the required packages,
   - open the **control panel** (the app window).
   > If it installed Python on a clean machine, it may ask you to **close the window and
   > double-click `setup.bat` again** so Windows picks up the new install — that's normal.
2. In the control panel, click **"Setup / Calibrate (wizard)"**. It has 3 quick steps:
   - **Ring** — put the skill-check minigame on screen; it auto-finds it.
   - **Craft queue** — start a craft so the bottom-right panel shows; drag a box around it.
   - **Restart action** — hold **Left Alt** to open the crafting GUI; drag a box around
     the action you click to restart, e.g. "Speedup Crafting". (The bot left-clicks
     screen-center first to free the cursor, then clicks your boxed action.)
   In the box picker: **drag** to draw, **arrow keys / wasd** to fine-tune by 1px,
   **Enter** to save, **Esc** to skip a step.
3. Everything is saved to `calibration.json` — you never edit the code.

If you don't craft (e.g. cuffs/hotwiring), you can skip the craft-queue and restart steps,
and untick those options in the control panel.

## Running it
- Double-click **`MiningBot.bat`** to open the control panel, then press **START**.
- Get the minigame on screen, then let it play. The first miss is normal — that's it
  auto-tuning its timing to your latency. Press **STOP** any time.
- **Start/Stop hotkey:** pick a key (default **F8**) in the control panel — it toggles
  the bot **even while the game is focused**, so you don't have to alt-tab.

The control panel also has buttons to re-calibrate, preview detection, test the restart
clicks, and check craft-queue detection — no command line needed.

## Auto-care (eat / drink / heal)
Keeps your character fed, hydrated and alive while it farms. In the **Auto-care** section:
1. Tick **Enable auto-care**.
2. For **food / water / heal**, tick the ones you want, set the **hotbar key** you press to
   use that item, and an interval in **seconds** (e.g. food every 300s; leave heal at 0 if
   you only want it for emergencies). Use keys **outside 1–4** (those are the skill-check keys).
3. Click **Save auto-care**.

It only acts **between skill-checks**, so it never disrupts a press. Tick **"Auto-care only
(no mining)"** to run just the eating/drinking/healing without playing the minigame.

> Emergency "heal when health gets low" (reading the HUD bars) is supported but needs
> calibrating to your HUD — ask and we'll set it up with the **Auto-care HUD test** button.

## Advanced (optional command line)
- `python mining_bot.py` — run without the GUI
- `python mining_bot.py --setup` — calibration wizard
- `python mining_bot.py --autocalibrate` — just the ring
- `python mining_bot.py --restart-test` — check the restart clicks land
- `python mining_bot.py --debug` — log what it's detecting

## Updates
- Click **"Check for updates"** (top-right of the control panel). If a newer version is
  available it downloads and installs it; close and reopen the app to use it.
- Your settings are safe — updates only replace program files, not your `calibration.json`.
- (Command line: `python mining_bot.py --update`, or `--version` to see the version.)

## Notes
- Each minigame lives in **`minigames/`** — `skillcheck/` (its digit `templates/` +
  `champion.json`) and `distillation/`. Keep that folder next to `mining_bot.py`.
  The digit templates are resolution-independent, so they work on any screen.
- `calibration.json` is specific to **your** screen resolution, HUD scale and camera —
  don't copy someone else's. If you change resolution, run setup again.
