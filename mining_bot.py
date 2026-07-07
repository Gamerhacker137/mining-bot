"""
mining_bot.py — drive the REAL in-game mining skill-check using the timing
strategy evolved in the web lab (index.html).

This is the bridge for improvement #4: it screen-captures the skill-check ring,
detects the red needle + blue zone + the required number, and presses that
number key at the right instant — compensating for input/display latency using
the `lead` you exported from the Evolution Lab (champion.json).

  STATUS: WORKING (validated against real footage). The capture REGION defaults
  to a 2560x1080 fullscreen layout; on any other screen run --autocalibrate ONCE
  to auto-find the ring and save calibration.json (auto-loaded on later runs).
  Use --calibrate for a live detection overlay to sanity-check colours.

Responsible use: only automate your own offline/single-player or a server where
you have permission. Botting a live multiplayer RP server usually breaks its
rules — don't point this at one you don't own or aren't allowed to script on.

Dependencies (install once):
    pip install mss numpy opencv-python pydirectinput

Optional, for reading the 1–4 number more robustly:
    pip install pytesseract        # plus the Tesseract OCR engine on PATH
"""

import argparse
import json
import math
import os
import sys
import time
import warnings

import numpy as np
import cv2
import mss

# Newer mss versions warn that the lowercase mss.mss() alias is deprecated. We use
# it throughout (works on all versions); silence the cosmetic warning for end users.
warnings.filterwarnings("ignore", message=r".*mss\.mss is deprecated.*")

try:
    import pydirectinput as keyboard          # DirectInput - works inside most games
    keyboard.PAUSE = 0                         # drop the default 0.1s post-press delay
    pydirectinput_available = True
except Exception:                             # fallback (may not register in-game)
    import pyautogui as keyboard
    pydirectinput_available = False


# Version + auto-update. UPDATE_MANIFEST_URL is the RAW url of a version.json you host
# (e.g. on GitHub). Empty = updates disabled. The check downloads newer files over the
# old ones (backing up mining_bot.py to .bak). See --update / the GUI "Check for updates".
__version__ = "1.0.2"
UPDATE_MANIFEST_URL = "https://raw.githubusercontent.com/Gamerhacker137/mining-bot/main/version.json"


# ----------------------------------------------------------------------------
# CONFIG — calibrate these to your screen (use --calibrate to find them).
# ----------------------------------------------------------------------------
CONFIG = {
    # Bounding box of the skill-check RING on screen, in pixels.
    # Measured on a real 2560x1080 game: ring centre = screen-centre (1280, 540),
    # radius ~51 px. The box is ~2x the ring diameter so the ring sits at ~0.52 of the
    # half-box (matches r_inner/r_outer below). If your resolution differs, recalibrate
    # with --box-ring (reliable) or --autocalibrate, or centre this box on your screen.
    "region": {"left": 1180, "top": 440, "width": 200, "height": 200},

    # HSV colour ranges (OpenCV H is 0–179). Tuned to the real ring:
    # bright saturated red pointer, bright blue target arc. The dark-navy ring
    # track is low-brightness so the V>=120 floor excludes it.
    "red":  [([0, 120, 110], [12, 255, 255]), ([168, 120, 110], [179, 255, 255])],
    "blue": [([95, 110, 110], [122, 255, 255])],

    # Radius band (fraction of half-size) where the ring track lives.
    # Ring radius ~52 px in a 100 px half-box -> ~0.52, thickness ~14 px.
    "r_inner": 0.38,
    "r_outer": 0.72,

    # Press timing: seconds to fire BEFORE the needle reaches the zone target.
    # Take this straight from the champion.json you exported (its `lead`),
    # or measure your own loop+display latency. 0.10 s is a sane starting point.
    "lead": 0.10,

    # Aim point inside the zone, 0 = entry .. 1 = exit (champion `aim`, ~0.5).
    "aim": 0.5,

    # Live lead auto-tune. True = hill-climb `lead` each fail to chase the best combo
    # (good for FINDING your latency). False = FREEZE at the value above / champion.json
    # (good once you've found it -- no noisy wandering). Toggle in the GUI.
    "tune_lead": True,

    # Don't re-press within this window after a press (debounce), seconds.
    "cooldown": 0.45,

    # A miss is GAME OVER in this minigame: the ring + combo panel vanish and the
    # "Open Crafting Station" prompt returns. So if the ring stays gone this long
    # (seconds), we count it a FAIL and tune `lead`. Long enough to not trip on a
    # normal between-rounds gap; short enough to react before you restart.
    "fail_gone": 0.6,

    # How much to nudge `lead` (seconds) after each fail while hunting the best
    # timing. This is just the STARTING (coarsest) step -- it auto-shrinks toward
    # 1 ms as the tuner closes in, so it makes ever-finer adjustments. Lower this
    # for gentler hunting, raise it to home in from a bad start faster.
    "lead_step": 0.006,

    # --- auto-restart after a fail ----------------------------------------
    # Re-open the minigame exactly like you do by hand: HOLD Left Alt -- this opens
    # the crafting GUI -- then left-click ONCE to free the cursor (the game pins it at
    # screen-centre until you click, so this 1st point can be anywhere central), MOVE
    # to the craft action and left-click it, then release Alt. So restart_clicks =
    # [[free-cursor click ~screen centre], ["Speedup Crafting"]]; only the 2nd point
    # needs precise calibration -- set it with `--setup`/`--box-picker`, dry-run with
    # `--restart-test`. Restart pulls the camera down briefly so retry is patient.
    # "restart" False = restart by hand.
    "restart": True,
    "restart_delay": 2.0,            # pause after the fail before starting (s)
    "restart_alt": True,             # hold Left Alt -- opens the crafting GUI
    "restart_clicks": [[1300, 560], [1398, 572]],   # [free-cursor click ~centre], ["Speedup Crafting"]
    "restart_retry": 15.0,           # ring still gone this long after restart -> try again (camera-down)

    # --- finished-crafting detection --------------------------------------
    # The bottom-right CRAFT QUEUE panel shows while a craft runs and vanishes
    # when it's done. We watch it: ring gone + queue STILL up = a FAIL (restart);
    # ring gone + queue GONE = crafting FINISHED -> stop. The panel reads as a
    # solid dark-green block (~0.57 of the box) vs ~0 when absent, so 0.3 cleanly
    # tells them apart. Region is screen px @2560x1080 -- verify with --craftq-test.
    # This skill-check is the server's universal minigame (mining/distilling/cooking/
    # cuffs/hotwiring). The detector + lead auto-tune work for ALL of them; only the
    # restart + finished-detection below are crafting-specific -- turn both OFF for
    # one-shot uses (cuffs, hotwiring) so the bot just solves the check and tunes.
    "detect_finished": True,         # stop when the CRAFT QUEUE panel vanishes (crafting jobs only)
    "craftq_region": {"left": 2120, "top": 975, "width": 425, "height": 85},
    "craftq_green_min": 0.3,         # >= this fraction of dark-green = panel present

    # Beep when the bot stops ON ITS OWN (crafting finished / out of mash / error),
    # so an AFK farm audibly announces it needs you. Toggle in the GUI.
    "beep_on_stop": True,

    # --- auto-care: keep your character fed / hydrated / alive while it farms ----
    # Items are used by pressing a HOTBAR / quick-slot key -- set these to YOUR slots.
    # Two triggers run together (the "hybrid"):
    #   - "every" seconds: press the key on a fixed TIMER (0 = off). Robust baseline.
    #   - an optional HUD WATCHER: press the key when a watched stat's coloured fill in
    #     its screen region drops below min_frac. Calibrate region+colour+threshold with
    #     --autocare-test (live fractions). Empty list = timers only.
    # Eating/drinking/healing CANNOT happen during a skill-check and each use plays a
    # ~10s lock animation. So auto-care runs as an INTERRUPT at a natural stop (after a
    # fail, before the restart): the minigame is already stopped, the bot eats/drinks/
    # heals each low stat UP TO FULL (reading the HUD bar), then restarts the minigame.
    # Use keys OUTSIDE 1-4 (those are the skill-check keys).
    "autocare": False,               # master on/off
    "autocare_hold": 10.0,           # seconds one eat/drink/heal animation takes (wait per use)
    "autocare_items": [              # simple TIMER use (one press at the next stop if due)
        {"name": "food",  "on": False, "key": "", "every": 300},   # e.g. "key":"9", every 5 min
        {"name": "water", "on": False, "key": "", "every": 300},
        {"name": "heal",  "on": False, "key": "", "every": 0},      # 0 = no timer
    ],
    # HUD watchers = "eat THIS until the bar is full". Calibrate region+colour with
    # --autocare-test/--box-picker. `low_frac` = start eating below this; `full_frac` =
    # stop at/above this; `max_uses` = safety cap per refill. OUT-OF-STOCK: if a use
    # doesn't raise the bar, the bot assumes you've run out and skips that stat for
    # `out_retry` seconds (default 600) so it stops interrupting mining.
    "autocare_watch": [],
    #   {"name":"food","on":true,"key":"9","region":{"left":..,"top":..,"width":..,"height":..},
    #    "lo":[H,S,V],"hi":[H,S,V],"low_frac":0.5,"full_frac":0.9,"max_uses":12,"out_retry":600}

    # --- which minigame to play -------------------------------------------------
    # "skillcheck" = the rotating ring (mining/winemaking/cooking/etc., handled by run()).
    # "distillation" = the temperature-hold: keep the WHITE marker inside the GREEN
    # target band on the gradient bar; A/Left = cool (move left), D/Right = heat (move
    # right). Pressure rises whenever the marker is OUTSIDE the band (and tanks quality),
    # so the whole job is to hold it in the band. Calibrate the bar with --calibrate-distill.
    "minigame": "skillcheck",
    "distill_bar_region": None,        # the gradient temperature bar (box it on a live run)
    "distill_cool_key": "a",           # A/Left = cool  (marker moves LEFT)
    "distill_heat_key": "d",           # D/Right = heat (marker moves RIGHT)
    "distill_green": [[40, 55, 120], [88, 255, 255]],  # the green target band colour (measured)
    "distill_deadband": 0.04,          # +-fraction of the bar around band-centre = "good enough"
    "distill_rate": 0.08,              # min seconds between key taps (pulse, don't spam)
    # Auto-START a run: click the green "Begin" button on the prepare screen. The bot
    # only clicks when that button is actually showing + ENABLED (bright green in its
    # region), then keeps clicking it after each run for hands-free farming. Calibrate
    # by boxing the Begin button with --calibrate-begin.
    "distill_begin_click": None,       # screen [x, y] of the Begin button (box centre)
    "distill_begin_region": None,      # box over Begin -> detect when it's enabled (green)
}


def load_champion(path):
    """Pull lead/aim out of a champion.json exported from the web lab.

    Resolves a bare filename next to THIS script as well as the working dir (so
    the bot finds a champion.json beside it no matter where it's launched from),
    warns loudly if the file is a neural-net champion (which this bot can't run --
    it only understands the lead/aim genome), and tells 'no file' apart from a
    real parse error so a silent fallback to defaults isn't mistaken for success.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    if not os.path.isabs(path) and not os.path.exists(path):
        beside = os.path.join(here, path)
        if os.path.exists(beside):
            path = beside
    if not os.path.exists(path):                          # backward-compat: old flat champion.json
        legacy = os.path.join(here, "champion.json")
        if os.path.exists(legacy):
            path = legacy
    if not os.path.exists(path):
        print(f"(no champion at {path} - using defaults: "
              f"lead={CONFIG['lead']*1000:.0f} ms aim={CONFIG['aim']*100:.0f}%)")
        return
    try:
        with open(path) as f:
            data = json.load(f)
    except Exception as e:
        print(f"(couldn't parse {path}: {e} - using defaults)")
        return
    genes = data.get("genes", {})
    if "net" in genes or data.get("brainType") == "net" or data.get("kind") == "net":
        print(f"WARNING: {path} is a neural-net champion -- this bot only runs the "
              f"lead/aim genome, so it CANNOT use it. Re-export a 'Simple genome' "
              f"champion from the lab. Running on defaults for now.")
        return
    if "lead" in genes:
        CONFIG["lead"] = float(genes["lead"])
    if "aim" in genes:
        CONFIG["aim"] = float(genes["aim"])
    print(f"Loaded champion: lead={CONFIG['lead']*1000:.0f} ms  aim={CONFIG['aim']*100:.0f}%")


CALIB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "calibration.json")


def load_calibration(path=CALIB_PATH):
    """Apply a saved auto-calibration (region + palette) over CONFIG if present.

    Written by --autocalibrate. Silent-no-op when absent so the bot just falls
    back to the hardcoded default region. Region is required; r_inner/r_outer and
    the red/blue colour ranges are applied only if the file carries them (older
    files may not), so a partial calibration still helps.
    """
    if not os.path.exists(path):
        return False
    try:
        with open(path) as f:
            data = json.load(f)
    except Exception as e:
        print(f"(couldn't parse {path}: {e} - using default region)")
        return False
    reg = data.get("region")
    if not reg:
        print(f"(no 'region' in {path} - using default)")
        return False
    CONFIG["region"] = reg
    for key in ("r_inner", "r_outer", "red", "blue",
                "restart_clicks", "craftq_region", "lead", "aim",
                "restart", "detect_finished", "tune_lead", "beep_on_stop",
                "autocare", "autocare_hold", "autocare_items", "autocare_watch",
                "minigame", "distill_bar_region", "distill_cool_key", "distill_heat_key",
                "distill_green", "distill_deadband", "distill_rate",
                "distill_begin_click", "distill_begin_region"):
        if key in data:
            CONFIG[key] = data[key]
    scr = data.get("screen", {})
    extras = [k for k in ("restart_clicks", "craftq_region") if k in data]
    print(f"Loaded calibration: region={reg['left']},{reg['top']} "
          f"{reg['width']}x{reg['height']}"
          + (f"  (calibrated @ {scr.get('width')}x{scr.get('height')})" if scr else "")
          + (f"  + {', '.join(extras)}" if extras else ""))
    return True


def grab(sct, region):
    img = np.array(sct.grab(region))            # BGRA
    return cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)


def craft_queue_present(sct):
    """True while the bottom-right CRAFT QUEUE panel is showing (a craft is still
    running). It vanishes when the craft finishes. Detected by the panel's solid
    dark-green tint filling CONFIG['craftq_region'] -- ~0.57 when up, ~0 when gone."""
    r = grab(sct, CONFIG["craftq_region"])
    hsv = cv2.cvtColor(r, cv2.COLOR_BGR2HSV)
    green = cv2.inRange(hsv, np.array([40, 40, 30]), np.array([90, 255, 150]))
    frac = cv2.countNonZero(green) / float(r.shape[0] * r.shape[1])
    return frac >= CONFIG["craftq_green_min"]


def _fill_frac(sct, region, lo, hi):
    """Fraction of pixels in `region` whose HSV falls in [lo, hi] -- a stat bar/ring's
    'fill'. Used by auto-care HUD watchers; tune lo/hi + threshold with --autocare-test."""
    r = grab(sct, region)
    hsv = cv2.cvtColor(r, cv2.COLOR_BGR2HSV)
    m = cv2.inRange(hsv, np.array(lo), np.array(hi))
    return cv2.countNonZero(m) / float(r.shape[0] * r.shape[1])


def autocare_needed(sct):
    """True if any auto-care use is due right now -- a HUD watcher below its low_frac, or
    a timer item past its interval. Cheap; called each frame to decide whether to break
    off mining and refill. `last` timestamps live on CONFIG so timers persist across calls."""
    if not CONFIG.get("autocare"):
        return False
    last = CONFIG.setdefault("_autocare_last", {})
    now = time.time()
    for w in CONFIG.get("autocare_watch", []):
        if w.get("on", True) and w.get("key"):
            if now - last.get("r:" + w["name"], 0.0) < w.get("cooldown", 20):
                continue                                       # just refilled this one; don't re-trigger
            if now - last.get("out:" + w["name"], 0.0) < w.get("out_retry", 600):
                continue                                       # out of stock -> don't interrupt mining
            try:
                if _fill_frac(sct, w["region"], w["lo"], w["hi"]) < w.get("low_frac", 0.5):
                    return True
            except Exception:
                pass
    for it in CONFIG.get("autocare_items", []):
        if it.get("on") and it.get("key") and it.get("every"):
            if now - last.get("t:" + it["name"], 0.0) >= it["every"]:
                return True
    return False


def autocare_service(sct, should_stop=None):
    """Do a full feed/hydrate/heal pass. Call this ONLY when the minigame is stopped
    (no ring up). For each HUD watcher below low_frac, press its key repeatedly -- waiting
    out the ~10s animation each time -- until the bar reads full_frac (or max_uses). Timer
    items get a single press if due. Blocks for the animations; honours should_stop."""
    if not CONFIG.get("autocare"):
        return
    last = CONFIG.setdefault("_autocare_last", {})
    hold = CONFIG.get("autocare_hold", 10.0)

    def press_wait(key):                                       # press, then wait out the animation
        keyboard.press(key)
        steps = max(1, int(hold / 0.2))
        for _ in range(steps):
            if should_stop is not None and should_stop():
                return False
            time.sleep(0.2)
        return True

    for w in CONFIG.get("autocare_watch", []):                # HUD watchers -> eat to FULL
        if not w.get("on", True) or not w.get("key"):
            continue
        try:
            frac = _fill_frac(sct, w["region"], w["lo"], w["hi"])
        except Exception:
            continue
        low, full = w.get("low_frac", 0.5), w.get("full_frac", 0.9)
        if frac >= low:
            continue
        print(f"\n[auto-care] {w['name']} at {frac:.0%} -> eating to {full:.0%}")
        uses, maxu, prev = 0, w.get("max_uses", 12), frac
        while frac < full and uses < maxu:
            if not press_wait(w["key"]):
                return
            uses += 1
            try:
                frac = _fill_frac(sct, w["region"], w["lo"], w["hi"])
            except Exception:
                break
            print(f"  {w['name']} = {frac:.0%}  (use {uses})")
            if frac <= prev + 0.02:                            # bar didn't rise -> OUT of stock / can't use
                print(f"[auto-care] {w['name']} didn't go up -- looks like you're OUT of "
                      f"{w['name']}; skipping it for {int(w.get('out_retry', 600) / 60)} min")
                last["out:" + w["name"]] = time.time()
                break
            prev = frac
        last["r:" + w["name"]] = time.time()                   # cooldown so it doesn't re-trigger
        print(f"[auto-care] {w['name']} now {frac:.0%}")

    now = time.time()
    for it in CONFIG.get("autocare_items", []):                # timer items -> single press if due
        if not it.get("on") or not it.get("key") or not it.get("every"):
            continue
        if now - last.get("t:" + it["name"], 0.0) >= it["every"]:
            print(f"\n[auto-care] timer: {it['name']} -> press '{it['key']}'")
            if not press_wait(it["key"]):
                return
            last["t:" + it["name"]] = now


def mask_for(hsv, ranges):
    m = None
    for lo, hi in ranges:
        part = cv2.inRange(hsv, np.array(lo), np.array(hi))
        m = part if m is None else cv2.bitwise_or(m, part)
    return m


_BAND_CACHE = {}
def ring_band(shape, r_inner, r_outer):
    """Boolean mask of the annulus where the ring track sits (cached per size)."""
    h, w = shape[:2]
    key = (h, w, r_inner, r_outer)
    cached = _BAND_CACHE.get(key)
    if cached is None:
        cy, cx = h / 2.0, w / 2.0
        yy, xx = np.mgrid[0:h, 0:w]
        rr = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2) / (min(h, w) / 2.0)
        cached = ((rr >= r_inner) & (rr <= r_outer), (cx, cy))
        _BAND_CACHE[key] = cached
    return cached


def angle_of(points, center, min_resultant=0.0):
    """Circular-mean angle (radians) of (row,col) pixels around center.

    Returns None when there are no points, or -- if min_resultant > 0 -- when the
    points are too dispersed to define a single direction: the circular resultant
    length R = |mean(e^{i.theta})| falls below min_resultant. A clean needle is a
    tight radial line (R ~ 1); red leaking in from clothing/ore/UI drops R, so this
    rejects a contaminated reading instead of returning a confident-but-wrong angle.
    """
    if len(points) == 0:
        return None
    cx, cy = center
    ang = np.arctan2(points[:, 0] - cy, points[:, 1] - cx)   # note: rows=y, cols=x
    s, c = np.sin(ang).mean(), np.cos(ang).mean()
    if min_resultant > 0.0 and math.hypot(s, c) < min_resultant:
        return None
    return math.atan2(s, c)


# Zone-arc acceptance. The real target arc is one CONTIGUOUS run of blue; stray
# blue (the player's clothing, UI) is scattered elsewhere in the band. Group blue
# pixels into angular runs, bridging gaps up to ZONE_GAP (so the red needle
# crossing the arc doesn't split it), keep the densest run, and require its span
# to be plausible -- otherwise noise can no longer inflate the zone.
ZONE_GAP = math.radians(20)      # max angular spacing tolerated within one arc
ZONE_MIN = math.radians(8)       # narrower than this = noise
ZONE_MAX = math.radians(120)     # real zone is ~30-50 deg; wider = contaminated


def _zone_from_blue(blue_pts, center, min_pts=8):
    """Largest contiguous blue arc as (zone_start, zone_arc) radians, or (None, None)."""
    if len(blue_pts) < min_pts:
        return None, None
    cx, cy = center
    ang = np.mod(np.arctan2(blue_pts[:, 0] - cy, blue_pts[:, 1] - cx), 2 * math.pi)
    ang.sort()
    n = len(ang)
    gaps = np.diff(np.concatenate([ang, [ang[0] + 2 * math.pi]]))  # last gap wraps
    breaks = np.where(gaps > ZONE_GAP)[0]            # boundaries between runs
    if len(breaks) == 0:                             # one blob, no real gap = full ring / noise
        return None, None
    best = None                                      # (pixel_count, start_angle, span)
    nb = len(breaks)
    for bi in range(nb):
        s = (breaks[bi] + 1) % n                     # first index of this run
        e = breaks[(bi + 1) % nb]                    # last index of this run (inclusive)
        if s <= e:
            cnt, span = e - s + 1, ang[e] - ang[s]
        else:                                        # run wraps past 0
            cnt, span = (n - s) + (e + 1), (ang[e] + 2 * math.pi) - ang[s]
        if best is None or cnt > best[0]:
            best = (cnt, ang[s], span)
    cnt, start, span = best
    if cnt < min_pts or span < ZONE_MIN or span > ZONE_MAX:
        return None, None
    return float(np.mod(start, 2 * math.pi)), float(span)


def detect(frame):
    """Return (needle_angle, zone_start, zone_arc, center); angle/zone may be None."""
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    band, center = ring_band(frame.shape, CONFIG["r_inner"], CONFIG["r_outer"])

    red = mask_for(hsv, CONFIG["red"]) > 0
    blue = mask_for(hsv, CONFIG["blue"]) > 0

    red_pts = np.argwhere(red & band)        # (row, col)
    blue_pts = np.argwhere(blue & band)

    needle = angle_of(red_pts, center, min_resultant=0.55) if len(red_pts) else None
    zone_start, zone_arc = _zone_from_blue(blue_pts, center)
    return needle, zone_start, zone_arc, center


# ----------------------------------------------------------------------------
# AUTO-CALIBRATION (#16/#17): find the ring anywhere on screen, derive the
# capture region, and persist it -- so the bot works at any resolution / camera
# without hand-editing CONFIG["region"]. It's the SAME minigame at every
# resolution (just larger/smaller), drawn at screen centre. The blue arc is
# FRAGMENTED in practice (the needle crosses it; JPEG/anti-aliasing break it up),
# so fitting a circle to blue blobs recovers a fragment's curvature, not the
# ring's. Instead we reuse the VALIDATED detect() logic -- which groups blue by
# angle about an assumed centre and tolerates that fragmentation -- and grid-
# search the capture box (centre + size) near screen centre, keeping the box
# where the detector resolves the cleanest needle + arc.
# ----------------------------------------------------------------------------
RING_R_MIN = 12            # px: a box smaller than this can't hold the ring
RING_MIN_ARCPX = 40        # need at least this many blue px inside the zone arc
RING_NEEDLE_R = 0.55       # red-in-band circular resultant floor (a real radial needle)
RING_ARC_THIN = 0.18       # arc radial std must be < this fraction of r (a thin ring, not clutter)
RING_R_FRAC = 0.048        # arc-centreline radius as a fraction of screen HEIGHT for this
                           # minigame (r~52 @1080). The search is bounded to a band around
                           # this scaled guess, so an oversized box can't win by hoovering
                           # up scene clutter -- the failure mode of an unconstrained search.


def _eval_box(full_bgr, cx, cy, half):
    """Score a candidate capture box (centre cx,cy; half-size `half`) by how
    cleanly the validated detector resolves a ring inside it. Returns a ring dict
    {cx,cy,r,...,score} in full-frame coords, or None.

    The discriminator vs. a big box that just hoovers up scene clutter: a REAL
    ring's arc sits at a CONSTANT radius (a thin annulus) and its needle is a
    tight radial line. So we reject any candidate whose in-arc blue is radially
    spread out, and score by tightness (needle resultant, low radial spread) --
    NOT raw pixel count, which an oversized band would inflate. The measured
    radius/centre come from the actual arc pixels, so any box size that frames the
    true ring yields the same correct geometry; concentricity (min spread) also
    pins the centre, so the score peaks when the box is centred on the real ring.
    """
    H, W = full_bgr.shape[:2]
    half = int(round(half)); side = 2 * half
    x, y = int(round(cx)) - half, int(round(cy)) - half
    if side < 2 * RING_R_MIN or x < 0 or y < 0 or x + side > W or y + side > H:
        return None
    crop = full_bgr[y:y + side, x:x + side]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    band, center = ring_band(crop.shape, CONFIG["r_inner"], CONFIG["r_outer"])
    red_pts = np.argwhere((mask_for(hsv, CONFIG["red"]) > 0) & band)
    blue_pts = np.argwhere((mask_for(hsv, CONFIG["blue"]) > 0) & band)
    if len(red_pts) < 5 or len(blue_pts) < 8:
        return None
    lx, ly = center                                       # box-local centre (col,row)
    # needle: circular resultant of red-in-band must clear the radial-line floor
    ra = np.arctan2(red_pts[:, 0] - ly, red_pts[:, 1] - lx)
    needle_R = math.hypot(np.sin(ra).mean(), np.cos(ra).mean())
    if needle_R < RING_NEEDLE_R:
        return None
    zs, za = _zone_from_blue(blue_pts, center)
    if zs is None:
        return None
    # blue-in-band pixels inside the detected arc span (the arc itself, ignoring
    # stray in-band blue), and their radii about the candidate centre
    ba = np.mod(np.arctan2(blue_pts[:, 0] - ly, blue_pts[:, 1] - lx), 2 * math.pi)
    in_zone = blue_pts[np.mod(ba - zs, 2 * math.pi) <= za]
    if len(in_zone) < RING_MIN_ARCPX:
        return None
    rad = np.sqrt((in_zone[:, 1] - lx) ** 2 + (in_zone[:, 0] - ly) ** 2)
    r = float(np.median(rad))
    spread = float(np.std(rad))
    if spread > RING_ARC_THIN * r:                        # not a thin constant-radius arc -> clutter
        return None
    return {"cx": x + lx, "cy": y + ly, "r": r, "resid": round(spread, 2),
            "blue_px": int(len(blue_pts)), "red_px": int(len(red_pts)),
            "score": len(in_zone) * needle_R / (1.0 + spread)}


def find_ring(full_bgr, search=None):
    """Locate the skill-check ring in a full-screen BGR frame.

    Returns {"cx","cy","r","blue_px","red_px","score"} in full-frame pixel coords,
    or None if no ring is present (a blank / non-minigame frame yields nothing,
    not a false region). Coarse-to-fine grid search of the capture box centred
    near the frame centre (where the game draws the ring); `search`=(x,y,w,h)
    overrides the point it searches around.
    """
    H, W = full_bgr.shape[:2]
    m = min(W, H)
    cx0 = (W / 2.0) if search is None else (search[0] + search[2] / 2.0)
    cy0 = (H / 2.0) if search is None else (search[1] + search[3] / 2.0)
    # box half-sizes for a ring radius within ~0.6x..1.25x of the scaled guess --
    # bounded so an oversized box (which would inflate its arc count with clutter)
    # is never even tried
    guess_r = RING_R_FRAC * H
    halfs = sorted({max(RING_R_MIN + 4, int(round(guess_r * f / 0.52)))
                    for f in (0.6, 0.8, 1.0, 1.25)})

    # On a busy scene a stray clutter arc can score as high as the true ring, so a
    # bare argmax picks wrong on the odd frame. Break ties with a PRIOR: this
    # minigame is drawn at screen centre with r ~= guess_r, so down-weight
    # candidates far from the centre or off the expected radius. The sigmas are
    # loose enough (~0.045*short-edge, ~0.5*guess_r) to still admit real variation.
    sig_c, sig_r = 0.045 * m, 0.5 * guess_r

    def weighted(cand):
        d2 = (cand["cx"] - cx0) ** 2 + (cand["cy"] - cy0) ** 2
        return cand["score"] * math.exp(-d2 / sig_c ** 2) \
            * math.exp(-((cand["r"] - guess_r) / sig_r) ** 2)

    best, best_w = None, -1.0
    span = 0.05 * m                                       # search centre +-5% of short edge
    coarse = [-span, -span / 2, 0.0, span / 2, span]
    for half in halfs:
        for dx in coarse:
            for dy in coarse:
                cand = _eval_box(full_bgr, cx0 + dx, cy0 + dy, half)
                if cand and weighted(cand) > best_w:
                    best, best_w = cand, weighted(cand)
    if best is None:
        return None

    # refine: tighten the centre (+-12px) and box size around the coarse winner
    bcx, bcy, bhalf = best["cx"], best["cy"], int(round(best["r"] / 0.52))
    for half in sorted({max(RING_R_MIN + 4, bhalf - 12), bhalf, bhalf + 12}):
        for dx in (-12, -8, -4, 0, 4, 8, 12):
            for dy in (-12, -8, -4, 0, 4, 8, 12):
                cand = _eval_box(full_bgr, bcx + dx, bcy + dy, half)
                if cand and weighted(cand) > best_w:
                    best, best_w = cand, weighted(cand)
    return best


def region_from_ring(ring, screen_w, screen_h):
    """Capture box centred on the ring, sized so the ring lands at ~0.52 of the
    half-box -- the geometry the validated CONFIG r_inner/r_outer (0.38/0.72)
    assume (r~52 in a 200px box). Clamped to the screen."""
    half = int(round(ring["r"] / 0.52))
    side = 2 * half
    left = int(round(ring["cx"])) - half
    top = int(round(ring["cy"])) - half
    left = max(0, min(left, screen_w - side))
    top = max(0, min(top, screen_h - side))
    side = min(side, screen_w, screen_h)
    return {"left": left, "top": top, "width": side, "height": side}


_HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(_HERE, "minigames", "skillcheck", "templates")
if not os.path.isdir(TEMPLATE_DIR):                  # backward-compat with the old flat layout
    TEMPLATE_DIR = os.path.join(_HERE, "templates")
_TEMPLATES = None
def _load_templates():
    global _TEMPLATES
    if _TEMPLATES is None:
        _TEMPLATES = {}
        for d in (1, 2, 3, 4):
            img = cv2.imread(os.path.join(TEMPLATE_DIR, f"{d}.png"), cv2.IMREAD_GRAYSCALE)
            if img is not None:
                _TEMPLATES[d] = img
    return _TEMPLATES

def _num_box(frame):
    """Binary mask of the centre WHITE digit.

    The digit is the only near-white thing in the centre (the box is dark navy,
    the floor behind is brown/saturated), so isolate it by whiteness in HSV:
    high brightness + low saturation. Robust to lighting and box position.
    """
    h, w = frame.shape[:2]
    crop = frame[int(h*0.33):int(h*0.67), int(w*0.33):int(w*0.67)]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    return cv2.inRange(hsv, np.array([0, 0, 180]), np.array([179, 80, 255]))

def digit_sig(frame):
    """Position/scale-normalised binary signature of the centre digit.

    Crops the number box, binarises it, then tightens to the digit's bounding
    box and rescales to a fixed size -- so where the digit sits in the box and
    how big it is no longer affect the match. Returns a 32x24 uint8 or None.
    """
    box = _num_box(frame)
    ys, xs = np.nonzero(box)
    if len(xs) < 6:                              # no real digit present
        return None
    digit = box[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    # rescale preserving aspect ratio, then centre-pad into a fixed canvas, so a
    # thin "1" stays thin instead of being stretched into a block.
    TW, TH = 24, 32
    dh, dw = digit.shape
    scale = min(TW / dw, TH / dh)
    nw, nh = max(1, int(round(dw * scale))), max(1, int(round(dh * scale)))
    resized = cv2.resize(digit, (nw, nh), interpolation=cv2.INTER_NEAREST)
    canvas = np.zeros((TH, TW), np.uint8)
    x0, y0 = (TW - nw) // 2, (TH - nh) // 2
    canvas[y0:y0 + nh, x0:x0 + nw] = resized
    return canvas

def read_number(frame):
    """Identify the 1-4 in the ring centre.

    Fast path: bounding-box-normalised template match (IoU) against the 4
    prebuilt digit signatures (~0.05 ms, built with build_templates.py).
    Falls back to OCR only if the templates are missing.
    """
    sig = digit_sig(frame)
    if sig is None:
        return None
    tps = _load_templates()
    if tps:
        best, best_iou = None, -1.0              # intersection-over-union of white pixels
        for d, t in tps.items():
            inter = cv2.countNonZero(cv2.bitwise_and(sig, t))
            union = cv2.countNonZero(cv2.bitwise_or(sig, t))
            iou = inter / union if union else 0.0
            if iou > best_iou:
                best_iou, best = iou, d
        return best if best_iou >= 0.45 else None
    # fallback: OCR (slow) only if templates were not built
    try:
        import pytesseract
        txt = pytesseract.image_to_string(
            _num_box(frame), config="--psm 10 -c tessedit_char_whitelist=1234").strip()
        if txt and txt[0] in "1234":
            return int(txt[0])
    except Exception:
        pass
    return None


SCHED_HORIZON = 0.08   # s: commit to a scheduled press only this close to the aim
                       # moment, so the omega estimate it relies on is barely stale


def _sleep_until(t_target):
    """Sleep until time.perf_counter() == t_target with ~sub-ms accuracy: coarse
    sleep first, then spin the last ~2 ms (OS sleep granularity is too coarse for
    press timing that's tuned in 1 ms steps)."""
    while True:
        dt = t_target - time.perf_counter()
        if dt <= 0:
            return
        if dt > 0.003:
            time.sleep(dt - 0.002)


def _beep(kind="done"):
    """Audible alert for unattended stops (crafting finished / out of mash / error).
    winsound ships with Python on Windows -- no new dependency; silently skipped
    if unavailable or the beep_on_stop option is off."""
    if not CONFIG.get("beep_on_stop", True):
        return
    try:
        import winsound
        if kind == "done":
            for f in (880, 1320):
                winsound.Beep(f, 180)
        else:
            for _ in range(3):
                winsound.Beep(600, 250)
    except Exception:
        pass


def run(debug=False, should_stop=None):
    """Main play loop. `should_stop` (optional) is a no-arg callable polled each frame;
    when it returns True the loop exits cleanly -- the GUI uses it to STOP gracefully
    (a clean exit lets any in-progress restart finish and release Left Alt)."""
    print("Input backend:", "pydirectinput" if pydirectinput_available else "pyautogui (may not work in-game)")
    print("Press Ctrl+C to stop." + ("  [DEBUG: logging detection]" if debug else "") + "\n")
    TAU = 2 * math.pi
    last_press = 0.0
    prev_needle = prev_t = None
    omega = 0.0                                  # estimated needle angular speed (rad/s)
    cached_num = None                            # last number read (refreshed away from zone)
    num_pending = None                           # digit seen once; must match a 2nd frame to be trusted
    fps_t = time.perf_counter(); fps_n = 0
    last_dbg = 0.0

    # --- auto-tune state ---
    # Any miss ends the game, so the score for a `lead` is how high the COMBO
    # climbs before a fail. We hill-climb: each fail, if we beat the previous
    # game keep nudging `lead` the same way, else reverse and shrink the step.
    lead = float(CONFIG["lead"])
    lead_dir, lead_step = 1.0, float(CONFIG["lead_step"])
    hits = games = 0
    combo = 0                                    # hits this game (mirrors the on-screen COMBO xN)
    prev_combo = -1                              # combo at the previous fail
    best = {"combo": -1, "lead": lead}           # highest combo survived so far + the lead that did it
    gone_since = None                            # when the ring first went absent (None = present)
    pending = None                               # {"zone":..,"deadline":..} press in flight (debounce)
    awaiting_restart = False                      # clicked restart, waiting for the ring to return
    restart_t = 0.0
    need_refill = False                           # auto-care: a stat is low -> break off and eat
    last_care_check = 0.0
    seen_ring = False                             # have we ever seen the ring? (don't "finish" at cold start)

    sct = mss.mss()
    try:
        while True:
            if should_stop is not None and should_stop():
                print("\nstopped.")
                return
            t = time.perf_counter()              # not time.time(): it isn't reliably sub-ms on
            frame = grab(sct, CONFIG["region"])  # Windows, and the lead is tuned in 1 ms steps
            needle, z_start, z_arc, _ = detect(frame)

            # auto-care can't happen during a skill-check, so when a stat goes low we set
            # need_refill, STOP solving (below) to let the game end, then eat-to-full +
            # restart at the stop. Throttled so we don't read the HUD every frame.
            if CONFIG.get("autocare") and not awaiting_restart and t - last_care_check > 0.4:
                need_refill = autocare_needed(sct)
                last_care_check = t

            # --- judge by how the round resolves -----------------------------
            # The zone JUMPING to a new spot = the round advanced = a HIT, so the
            # on-screen COMBO ticks up. The ring VANISHING and staying gone = the
            # skill-check ended = a FAIL (every miss here is game over: the ring +
            # combo panel are replaced by the "Open Crafting Station" prompt until
            # you restart). On a fail we steer `lead` toward surviving a higher combo.
            if z_start is not None:
                gone_since = None
                seen_ring = True                                   # mining has actually started
                if pending is not None:
                    moved = abs((z_start - pending["zone"] + math.pi) % TAU - math.pi)
                    if moved > math.radians(12):                       # zone jumped = next round = HIT
                        hits += 1; combo += 1; pending = None
                        cached_num = None; num_pending = None          # new round -> re-read the digit
                    elif t > pending["deadline"]:                      # neither advanced nor failed
                        pending = None                                 # stale -> re-arm pressing
            else:
                if gone_since is None:
                    gone_since = t
                elif (t - gone_since) > CONFIG["fail_gone"]:
                    if CONFIG["detect_finished"] and seen_ring and not craft_queue_present(sct):
                        print(f"\ncrafting finished (combo x{combo}) - stopping.")   # queue gone = DONE
                        _beep("done")
                        return
                    if need_refill:
                        # We stopped ON PURPOSE to eat -- NOT a real miss, so don't tune
                        # lead. Eat/drink/heal to full while stopped, then restart.
                        print(f"\n[auto-care] stopping minigame to refill (combo was x{combo})")
                        combo = 0; pending = None; gone_since = None
                        autocare_service(sct, should_stop)
                        need_refill = False
                        if CONFIG["restart"]:
                            restart_minigame()
                            restart_t = time.perf_counter(); awaiting_restart = True
                    elif combo > 0 or pending is not None:             # a real FAIL (missed)
                        games += 1
                        if combo > best["combo"]:                      # remember what this lead survived
                            best["combo"], best["lead"] = combo, lead
                        if CONFIG.get("tune_lead", True):              # live hill-climb (explore)
                            if combo <= prev_combo:                    # didn't beat last game -> turn around
                                lead_dir = -lead_dir
                                lead_step = max(0.001, lead_step * 0.75)   # refine: ever-smaller steps
                            lead = min(0.35, max(0.0, lead + lead_dir * lead_step))
                            print(f"\nFAIL at combo x{combo}  ->  lead={lead*1000:.0f} ms   "
                                  f"(game {games}, prev combo x{max(prev_combo, 0)})")
                        else:                                          # frozen: keep the champion lead
                            print(f"\nFAIL at combo x{combo}  (lead frozen at {lead*1000:.0f} ms, game {games})")
                        prev_combo = combo
                        combo = 0; pending = None; gone_since = None
                        if CONFIG["restart"]:
                            autocare_service(sct, should_stop)         # also top up at a real stop if low
                            restart_minigame()
                            restart_t = time.perf_counter(); awaiting_restart = True

            # --- a restart click that didn't land: try again -----------------
            if awaiting_restart:
                if z_start is not None:
                    awaiting_restart = False                       # ring is back = new game started
                elif CONFIG["detect_finished"] and not craft_queue_present(sct):
                    print("crafting finished - stopping.")         # queue vanished while waiting
                    _beep("done")
                    return
                elif time.perf_counter() - restart_t > CONFIG["restart_retry"]:
                    print("  -> ring still gone, retrying restart")
                    restart_minigame(); restart_t = time.perf_counter()

            if debug and t - last_dbg > 0.3:
                wpx = int(cv2.countNonZero(_num_box(frame)))
                dnum = read_number(frame) if (needle is not None or z_start is not None) else None
                nd = f"{math.degrees(needle):.0f}" if needle is not None else "--"
                zd = f"{math.degrees(z_start):.0f}" if z_start is not None else "--"
                print(f"[dbg] needle={nd:>5}  zone={zd:>5}  num={dnum}  whitepx={wpx}  w={omega:.1f}")
                last_dbg = t

            # estimate needle angular velocity from frame to frame. Keep the last
            # good (needle, t) ACROSS dropout frames (don't overwrite prev_* with
            # None) so velocity resumes instantly after a flicker, and ignore an
            # implausibly large single-step jump (stale sample / aliasing) so it
            # can't corrupt omega's sign or magnitude.
            if needle is not None:
                if prev_needle is not None and prev_t is not None:
                    dt = t - prev_t
                    d = (needle - prev_needle + math.pi) % TAU - math.pi
                    if 0.0 < dt < 0.2 and abs(d) < math.pi * 0.9:
                        inst = d / dt
                        omega = 0.7 * omega + 0.3 * inst if omega else inst
                prev_needle, prev_t = needle, t

            # read the digit as soon as a ring is present (fast template match),
            # not gated on time-to-zone -- otherwise a fast round where the needle
            # is never >0.18 s before the zone would never get a number and so
            # never fire (a silent, unjudged miss). The template match is ~0.05 ms,
            # so reading each frame until a digit is found is cheap.
            if z_start is not None:
                if cached_num is None:
                    n = read_number(frame)
                    if n in (1, 2, 3, 4):
                        if n == num_pending:     # same digit 2 frames running -> trust it
                            cached_num = n       # (one misread = wrong key = instant game over)
                        num_pending = n
                    else:
                        num_pending = None
            else:
                cached_num = None; num_pending = None    # ring gone -> forget the number

            # one press in flight: don't fire again until the last press has been
            # judged, so the cooldown<deadline gap can't drop a pending sample.
            if (needle is not None and z_start is not None and abs(omega) > 1e-3
                    and not need_refill and cached_num and pending is None
                    and (t - last_press) > CONFIG["cooldown"]):
                # (need_refill suppresses solving so the game ends and we can eat)
                # project the needle forward by the press lead, then measure how far
                # it has travelled INTO the zone from the entry edge, in the needle's
                # actual direction of travel -- so 'aim' means the same physical point
                # whether the needle sweeps + or - (the lab only trains +, but a real
                # screen can spin either way).
                projected = needle + omega * lead
                if omega >= 0:
                    into = (projected - z_start) % TAU                 # 0 at entry edge z_start
                    wait = ((z_start + CONFIG["aim"] * z_arc - omega * lead - needle) % TAU) / omega
                else:
                    into = (z_start + z_arc - projected) % TAU         # 0 at entry edge z_start+arc
                    wait = ((needle - (z_start + (1.0 - CONFIG["aim"]) * z_arc - omega * lead)) % TAU) / -omega
                # fire NOW if the projected needle is already inside the press window;
                # otherwise the aim moment falls BETWEEN frames -- sleep to it exactly
                # and press mid-frame. Without this the press is quantized to the
                # capture rate (10-16 ms), which drowns out the 1-6 ms lead tuning.
                press_t = None
                if CONFIG["aim"] * z_arc <= into <= z_arc:
                    press_t = t
                elif wait <= SCHED_HORIZON:
                    _sleep_until(t + wait)
                    press_t = time.perf_counter()
                if press_t is not None:
                    keyboard.press(str(cached_num))
                    last_press = press_t
                    print(f"\nPRESS {cached_num}  needle={math.degrees(needle):.0f}  "
                          f"zone={math.degrees(z_start):.0f}+{math.degrees(z_arc):.0f}  "
                          f"lead={lead*1000:.0f}ms  w={omega:.2f}")
                    pending = {"zone": z_start, "deadline": press_t + 0.7}
                    cached_num = None; num_pending = None    # new number next round -> re-read

            # live FPS readout (updates in place)
            fps_n += 1
            if t - fps_t >= 1.0:
                print(f"\r[{fps_n} fps]   ", end="", flush=True)
                fps_n = 0; fps_t = t
    finally:
        sct.close()
        # session summary on ANY exit -- STOP button, crafting finished, or Ctrl+C
        if games or hits or combo:
            bc = max(best["combo"], combo)                # count the game in progress too
            bl = best["lead"] if best["combo"] >= combo else lead
            print(f"\n--- session: {games} fail(s)  {hits} hits  best combo x{bc} "
                  f"at lead={bl*1000:.0f} ms ---")
            if CONFIG.get("tune_lead", True) and bc > 0:
                print(f"    to keep it: set Lead (ms) to {bl*1000:.0f} in the GUI and untick auto-tune")


def detect_distill(sct):
    """Read the distillation temperature bar. Returns (marker, lo, hi, present):
    marker = white current-temp position (0..1 across the bar), lo/hi = the green
    target band edges (0..1), present = whether a bar was found. Nones when off-screen."""
    bar = CONFIG.get("distill_bar_region")
    if not bar:
        return (None, None, None, False)
    img = grab(sct, bar)
    h, w = img.shape[:2]
    if w < 4:
        return (None, None, None, False)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    # green target band: columns that are mostly the band's green
    g = cv2.inRange(hsv, np.array(CONFIG["distill_green"][0]), np.array(CONFIG["distill_green"][1]))
    gcol = g.sum(axis=0) > (h * 0.35 * 255)
    xs = np.where(gcol)[0]
    if len(xs) < 2:
        return (None, None, None, False)                 # no band -> run not showing
    lo, hi = xs.min() / w, xs.max() / w
    # white marker: the near-white vertical line (high V, low S). Pick the strongest
    # white column; if none, fall back to None so we just hold.
    white = cv2.inRange(hsv, np.array([0, 0, 205]), np.array([179, 55, 255]))
    wcol = white.sum(axis=0)
    marker = (int(np.argmax(wcol)) / w) if wcol.max() > h * 0.3 * 255 else None
    return (marker, lo, hi, True)


def _distill_begin_ready(sct):
    """True when the green 'Begin' button is showing AND enabled (bright green fills its
    region) -- used to auto-start a distillation run."""
    reg = CONFIG.get("distill_begin_region")
    if not reg:
        return False
    try:
        r = grab(sct, reg)
        hsv = cv2.cvtColor(r, cv2.COLOR_BGR2HSV)
        green = cv2.inRange(hsv, np.array([40, 70, 70]), np.array([90, 255, 255]))
        return cv2.countNonZero(green) / float(r.shape[0] * r.shape[1]) > 0.35
    except Exception:
        return False


def run_distillation(should_stop=None):
    """Hold the spirit run in the target temperature range: keep the WHITE marker inside
    the GREEN band by tapping cool (A) / heat (D). Pressure rises only when the marker is
    OUT of band, so simply holding it there keeps quality high. Ends when the bar vanishes."""
    print("Distillation control. Start a run so the bar is on screen.  Ctrl+C to stop.")
    if not CONFIG.get("distill_bar_region"):
        print("Not calibrated -- run --calibrate-distill (box the temperature bar) first.")
        return
    cool, heat = CONFIG["distill_cool_key"], CONFIG["distill_heat_key"]
    dead = CONFIG.get("distill_deadband", 0.04)
    begin_pt = CONFIG.get("distill_begin_click")              # auto-start: click "Begin" (continuous)
    last_begin = 0.0
    await_begin = None                                        # set when we click Begin, until the bar shows
    gone_since = None
    seen = False                                              # don't "end" before a run appears
    held = None                                               # currently HELD key (bang-bang control)
    if begin_pt:
        print("Auto-Begin ON: will click the green Begin button to start each run.")

    def set_hold(which):                                      # hold cool/heat continuously to keep up
        nonlocal held
        if which == held:
            return
        if held == "heat":
            keyboard.keyUp(heat)
        elif held == "cool":
            keyboard.keyUp(cool)
        held = which
        if which == "heat":
            keyboard.keyDown(heat)
        elif which == "cool":
            keyboard.keyDown(cool)

    try:
        with mss.mss() as sct:
            while True:
                if should_stop is not None and should_stop():
                    print("\nstopped."); return
                t = time.time()
                marker, lo, hi, present = detect_distill(sct)
                if not present:
                    set_hold(None)
                    if begin_pt:                              # CONTINUOUS: click Begin to (re)start
                        if await_begin is not None:
                            # we clicked Begin -- if no bar shows up, the run didn't start
                            if t - await_begin > 4.5:
                                print("\n[distill] Begin didn't start a run -- out of Fermented Mash "
                                      "/ water, or your inventory is full. Stopping.")
                                _beep("alert"); return
                        elif _distill_begin_ready(sct):
                            _set_cursor(begin_pt[0], begin_pt[1]); time.sleep(0.05); _click()
                            last_begin = t; await_begin = t; seen = False
                            print("\n[distill] clicked Begin...")
                    elif seen:                                # manual: end AFTER we've played a run
                        if gone_since is None:
                            gone_since = t
                        elif t - gone_since > 2.0:
                            print("\ndistillation run ended - stopping."); _beep("done"); return
                    time.sleep(0.05); continue
                seen = True; gone_since = None; await_begin = None
                if marker is None:
                    set_hold(None); time.sleep(0.02); continue
                centre = (lo + hi) / 2.0                       # aim for the band centre
                if marker < centre - dead:
                    set_hold("heat")                          # below band -> heat (move right)
                elif marker > centre + dead:
                    set_hold("cool")                          # above band -> cool (move left)
                else:
                    set_hold(None)                            # in the sweet spot -> let go
                print(f"\r[distill] {held or 'hold'}  m{marker:.2f} band[{lo:.2f},{hi:.2f}]      ",
                      end="", flush=True)
                time.sleep(0.02)
    finally:
        set_hold(None)                                        # never leave a key stuck down


def calibrate_distill():
    """Box the distillation temperature bar so the bot can read the marker + green band.
    Start a real run first so the bar is visible during capture."""
    print("Start a distillation run so the gradient bar is on screen, then box it.")
    r = box_picker(out_name=None, countdown=4,
                   prompt="Box the TEMPERATURE gradient bar (the long blue->green->red strip)")
    if not r:
        print("cancelled."); return
    _write_calib_keys({"distill_bar_region": {k: r[k] for k in ("left", "top", "width", "height")},
                       "minigame": "distillation"})
    print(f"saved distill_bar_region = {r['left']},{r['top']} {r['width']}x{r['height']}")
    print("Verify with --distill-test, then run the bot in Distillation mode.")


def calibrate_begin():
    """Box the green 'Begin' button on the Distillation prepare screen so the bot can
    auto-start runs (click it, and detect when it's enabled). Open the prepare screen
    first so the button is visible during capture."""
    print("Open the Distillation Control PREPARE screen (with the green Begin button), then box it.")
    r = box_picker(out_name=None, countdown=4, prompt="Box the green 'Begin' button")
    if not r:
        print("cancelled."); return
    _write_calib_keys({"distill_begin_click": r["center"],
                       "distill_begin_region": {k: r[k] for k in ("left", "top", "width", "height")}})
    print(f"saved Begin click {r['center']}. The bot will now auto-start distillation runs,")
    print("and STOP if a Begin doesn't start a run (out of mash/water or inventory full).")


def distill_test():
    """Live-print the distillation reading (marker vs green band) to verify calibration."""
    if not CONFIG.get("distill_bar_region"):
        print("Not calibrated -- run --calibrate-distill first."); return
    print("Watching the distillation bar. Start a run; move temp to see the marker shift. Ctrl+C to stop.\n")
    with mss.mss() as sct:
        try:
            while True:
                marker, lo, hi, present = detect_distill(sct)
                if not present:
                    msg = "no bar (run not on screen / green not detected)"
                else:
                    m = f"{marker:.2f}" if marker is not None else "--"
                    inb = (marker is not None and lo <= marker <= hi)
                    msg = f"marker={m}  band=[{lo:.2f},{hi:.2f}]  {'IN BAND' if inb else 'out'}"
                print("\r" + msg + "          ", end="", flush=True)
                time.sleep(0.1)
        except KeyboardInterrupt:
            print()


def calibrate():
    """Live view with the detected needle/zone overlaid, to tune CONFIG."""
    print("Calibration view. Tune CONFIG['region'] and colour ranges until the\n"
          "needle (red dot) and zone (blue arc) are tracked. Press q to quit.")
    with mss.mss() as sct:
        while True:
            frame = grab(sct, CONFIG["region"])
            needle, z_start, z_arc, center = detect(frame)
            vis = frame.copy()
            cx, cy = int(center[0]), int(center[1])
            R = int(min(frame.shape[:2]) / 2 * 0.85)
            if needle is not None:
                x = int(cx + math.cos(needle) * R); y = int(cy + math.sin(needle) * R)
                cv2.line(vis, (cx, cy), (x, y), (0, 0, 255), 2)
            if z_start is not None:
                for k in range(0, 30):
                    a = z_start + z_arc * k / 29.0
                    cv2.circle(vis, (int(cx + math.cos(a) * R), int(cy + math.sin(a) * R)), 2, (255, 120, 0), -1)
            num = read_number(frame)
            cv2.putText(vis, f"num={num}", (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
            cv2.imshow("calibrate (q=quit)", vis)
            if cv2.waitKey(1) & 0xFF == ord('q'):
                break
        cv2.destroyAllWindows()


def auto_calibrate(path=CALIB_PATH, tries=40, gap=0.25, save=True):
    """Find the ring on the live screen and write region + palette to calibration.json.

    Have the minigame ON SCREEN, then run `python mining_bot.py --autocalibrate`.
    Grabs the primary monitor and searches for the ring's colour signature; retries
    for ~`tries*gap` seconds so you have time to trigger the check. On success it
    writes calibration.json (loaded automatically on the next normal run) and saves
    an annotated _autocal_preview.png so you can eyeball the fit. Returns the region
    dict or None. No game input is sent."""
    print("Auto-calibrating: put the skill-check RING on screen now.\n"
          f"Scanning the primary monitor for up to {tries * gap:.0f}s (Ctrl+C to stop)...")
    WANT = 6                                           # aggregate this many hits, then stop
    hits, last_full = [], None
    with mss.mss() as sct:
        mon = sct.monitors[1]                         # full primary monitor
        sw, sh = mon["width"], mon["height"]
        for _ in range(tries):
            full = grab(sct, mon)
            ring = find_ring(full)
            if ring is not None:
                hits.append(ring); last_full = full
                if len(hits) >= WANT:
                    break
            time.sleep(gap)
    if not hits:
        print("  -> no ring found. Is the minigame visible? Try again, or tune the\n"
              "     red/blue HSV ranges in CONFIG and rerun --autocalibrate.")
        return None

    # robust aggregate: take the MEDIAN centre/radius across frames, so the odd
    # frame where the needle overlaps the arc (and throws one reading off) can't
    # skew the saved region.
    cx = float(np.median([h["cx"] for h in hits]))
    cy = float(np.median([h["cy"] for h in hits]))
    r = float(np.median([h["r"] for h in hits]))
    spread = max(float(np.std([h["cx"] for h in hits])), float(np.std([h["cy"] for h in hits])))
    ring = {"cx": cx, "cy": cy, "r": r}
    region = region_from_ring(ring, sw, sh)
    # the region is monitor-local; add the monitor origin so mss grabs the right
    # spot on multi-monitor setups (the primary monitor may not start at 0,0).
    region = {"left": region["left"] + mon["left"], "top": region["top"] + mon["top"],
              "width": region["width"], "height": region["height"]}
    print(f"  -> ring at screen ({cx:.0f}, {cy:.0f})  r={r:.1f}px   "
          f"(median of {len(hits)} frames; centre spread +-{spread:.0f}px)")
    print(f"  -> capture region: left={region['left']} top={region['top']} "
          f"{region['width']}x{region['height']}")

    vis = (last_full if last_full is not None else full).copy()
    cv2.circle(vis, (int(cx), int(cy)), int(r), (0, 255, 0), 2)
    cv2.rectangle(vis, (region["left"] - mon["left"], region["top"] - mon["top"]),
                  (region["left"] - mon["left"] + region["width"],
                   region["top"] - mon["top"] + region["height"]), (0, 200, 255), 2)
    preview = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_autocal_preview.png")
    cv2.imwrite(preview, vis)

    if save:
        # MERGE into any existing calibration.json so we don't wipe the user's
        # restart_clicks / craftq_region / autocare settings -- only update the ring.
        out = {}
        if os.path.exists(path):
            try:
                with open(path) as f:
                    out = json.load(f)
            except Exception:
                out = {}
        out.update({
            "region": region,
            "ring": {"cx": round(cx, 1), "cy": round(cy, 1), "r": round(r, 1)},
            "screen": {"width": sw, "height": sh},
            "frames": len(hits),
            "r_inner": CONFIG["r_inner"], "r_outer": CONFIG["r_outer"],
            "red": CONFIG["red"], "blue": CONFIG["blue"],
            "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        })
        tags = set(out.get("estimated_keys", [])) - {"region"}   # region is now real
        if tags:
            out["estimated_keys"] = sorted(tags)
        else:
            out.pop("estimated_keys", None)
        with open(path, "w") as f:
            json.dump(out, f, indent=2)
        print(f"  -> saved {path}  (loaded automatically next run)")
        print(f"  -> preview: {preview} (green=ring fit, orange=capture box) -- eyeball it.")
    return region


def restart_minigame():
    """Re-open the minigame after a fail, matching the manual sequence: HOLD Left Alt
    (opens the crafting GUI) -> left-click once to free the cursor -> move to the craft
    action and left-click it -> release Alt. Points are CONFIG['restart_clicks'] =
    [[free-cursor click ~centre], ['Speedup Crafting']]; only the 2nd needs precise
    calibration. Calibrate with --setup/--box-picker, dry-run with --restart-test.
    Deliberately slow; timing isn't critical."""
    time.sleep(CONFIG["restart_delay"])
    try:
        if CONFIG["restart_alt"]:
            keyboard.keyDown("alt"); time.sleep(0.5)       # let the menu appear before clicking
        for i, (x, y) in enumerate(CONFIG["restart_clicks"]):
            _set_cursor(x - 4, y - 4); time.sleep(0.05)   # nudge so the menu registers a move..
            _set_cursor(x, y); time.sleep(0.3)            # ..onto the item, then settle on target
            _click(); time.sleep(0.25)                    # real press+hold (instant click is dropped)
            print(f"  -> restart click {i + 1} at ({x}, {y})")
        if CONFIG["restart_alt"]:
            time.sleep(0.1)
    except Exception as e:
        print(f"  -> restart click failed: {e}")
    finally:
        if CONFIG["restart_alt"]:
            try:
                keyboard.keyUp("alt")                     # never leave Alt held, even on a failed click
            except Exception:
                pass


def _cursor_pos():
    """Current mouse position in screen px (Windows)."""
    import ctypes
    from ctypes import wintypes
    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def _set_cursor(x, y):
    """Teleport the cursor to a real screen pixel (Windows). Unlike
    pydirectinput.moveTo, this takes raw pixels (0..2559, 0..1079 on a 2560x1080
    monitor) -- no 0-65535 normalization, so it doesn't drift under DPI scaling."""
    import ctypes
    ctypes.windll.user32.SetCursorPos(int(x), int(y))


def _click(hold=0.06):
    """Left-click with a real press DURATION so the game / FiveM's CEF menu
    registers it. pydirectinput.click() at PAUSE=0 fires down+up in the same
    instant, which the NUI overlay usually drops -- down -> hold -> up is reliable.
    Falls back to a plain click if the backend lacks mouseDown/mouseUp."""
    try:
        keyboard.mouseDown(button="left"); time.sleep(hold); keyboard.mouseUp(button="left")
    except Exception:
        keyboard.click()


def screen_grid():
    """Screenshot the screen and overlay a labeled pixel grid, so you can read off
    the exact (x, y) of a UI element (e.g. the Speedup Crafting button) and tell me.
    Hold Left Alt so the target menu is visible when it captures."""
    print("Switch to the game and HOLD Left Alt so the menu shows.\n"
          "Capturing the full screen in 5 seconds...")
    time.sleep(5)
    with mss.mss() as sct:
        mon = sct.monitors[1]                         # primary monitor
        img = grab(sct, mon)
    h, w = img.shape[:2]
    ox, oy = mon["left"], mon["top"]
    for x in range(0, w, 50):                         # minor lines 50px, major 100px
        cv2.line(img, (x, 0), (x, h - 1), (0, 150, 0) if x % 100 == 0 else (55, 55, 55), 1)
    for y in range(0, h, 50):
        cv2.line(img, (0, y), (w - 1, y), (0, 150, 0) if y % 100 == 0 else (55, 55, 55), 1)
    for x in range(0, w, 200):                        # absolute coord labels every 200px
        for y in range(0, h, 200):
            cv2.putText(img, f"{ox + x},{oy + y}", (x + 3, y + 16),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 255), 1)
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_screen_grid.png")
    cv2.imwrite(out, img)
    print(f"\nsaved {out}\nOpen it and read TWO points off the overlay: (1) where you first click to\n"
          f"open the menu, and (2) the centre of 'Speedup Crafting'. Tell me both, or set\n"
          f"CONFIG['restart_clicks'] = [[x1, y1], [x2, y2]].")


def box_picker(out_name="_box_pick.json", scale=None, mag=12, mag_px=31, prompt=None, countdown=5):
    """Interactive region picker. Screenshot the screen, then DRAG a box with the
    mouse to define a screen region (a capture region, the craft-queue panel, or a
    single click point via the box centre). A zoomed magnifier with a true 1px grid
    follows the cursor so you can place edges to the exact pixel; arrow keys nudge
    the box 1px. Returns {left, top, width, height, center} (screen px) and, when
    OUT_NAME is given, also writes it there + prints CONFIG-ready snippets. `prompt`
    is shown to tell the user WHAT to box (used by the setup wizard).
    Hold Left Alt before capture if you need a menu up.

    Keys:  drag = draw box     arrows = move box 1px     w/a/s/d = resize 1px
           [ / ] = grid finer/coarser     g = toggle grid     r = reset
           Enter or Space = save + quit     q or Esc = cancel
    """
    if prompt:
        print(f"\n>> {prompt}")
    print("Switch to the game; HOLD Left Alt if you need a menu visible.\n"
          f"Capturing the full screen in {countdown} seconds...")
    time.sleep(countdown)
    with mss.mss() as sct:
        mon = sct.monitors[1]                         # primary monitor
        full = grab(sct, mon)
    H, W = full.shape[:2]
    ox, oy = mon["left"], mon["top"]
    if scale is None:                                 # fit the view on-screen
        scale = min(1.0, 1900.0 / W, 980.0 / H)
    DW, DH = int(W * scale), int(H * scale)
    base = cv2.resize(full, (DW, DH), interpolation=cv2.INTER_AREA)

    st = {"box": None, "drag": None, "cur": (0, 0), "grid": 50, "show_grid": True}

    def to_full(x, y):
        fx = max(0, min(W - 1, int(round(x / scale))))
        fy = max(0, min(H - 1, int(round(y / scale))))
        return fx, fy

    def on_mouse(event, x, y, flags, _):
        fx, fy = to_full(x, y)
        st["cur"] = (fx, fy)
        if event == cv2.EVENT_LBUTTONDOWN:
            st["drag"] = (fx, fy); st["box"] = (fx, fy, fx, fy)
        elif event == cv2.EVENT_MOUSEMOVE and st["drag"] is not None:
            sx, sy = st["drag"]; st["box"] = (sx, sy, fx, fy)
        elif event == cv2.EVENT_LBUTTONUP and st["drag"] is not None:
            sx, sy = st["drag"]; st["box"] = (sx, sy, fx, fy); st["drag"] = None

    def norm(b):
        x0, y0, x1, y1 = b
        return min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0)

    win = (prompt or "box picker") + "  (drag = box, arrows = move, wasd = resize, Enter = save, q = cancel)"
    cv2.namedWindow(win)
    cv2.setMouseCallback(win, on_mouse)
    print("window open: drag a box, fine-tune with arrows/wasd, Enter to save.")

    while True:
        disp = base.copy()
        if st["show_grid"]:                           # overview grid (px in full-res)
            g = st["grid"]
            for gx in range(0, W, g):
                dx = int(gx * scale)
                cv2.line(disp, (dx, 0), (dx, DH - 1),
                         (0, 140, 0) if gx % (g * 4) == 0 else (45, 45, 45), 1)
            for gy in range(0, H, g):
                dy = int(gy * scale)
                cv2.line(disp, (0, dy), (DW - 1, dy),
                         (0, 140, 0) if gy % (g * 4) == 0 else (45, 45, 45), 1)
        if st["box"]:
            l, t, w, h = norm(st["box"])
            cv2.rectangle(disp, (int(l * scale), int(t * scale)),
                          (int((l + w) * scale), int((t + h) * scale)), (0, 200, 255), 2)
        cx, cy = st["cur"]                             # readout (in absolute screen px)
        info = f"cursor {ox + cx},{oy + cy}"
        if st["box"]:
            l, t, w, h = norm(st["box"])
            info += (f"   box  L{ox + l} T{oy + t}  W{w} H{h}   "
                     f"center {ox + l + w // 2},{oy + t + h // 2}")
        cv2.rectangle(disp, (0, 0), (DW, 24), (0, 0, 0), -1)
        cv2.putText(disp, info, (6, 17), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)

        half = mag_px // 2                            # magnifier with a true 1px grid
        mx0, my0 = max(0, min(W - mag_px, cx - half)), max(0, min(H - mag_px, cy - half))
        crop = full[my0:my0 + mag_px, mx0:mx0 + mag_px]
        if crop.size:
            big = cv2.resize(crop, (crop.shape[1] * mag, crop.shape[0] * mag),
                             interpolation=cv2.INTER_NEAREST)
            for i in range(crop.shape[1] + 1):
                cv2.line(big, (i * mag, 0), (i * mag, big.shape[0]), (60, 60, 60), 1)
            for i in range(crop.shape[0] + 1):
                cv2.line(big, (0, i * mag), (big.shape[1], i * mag), (60, 60, 60), 1)
            ax, ay = (cx - mx0) * mag, (cy - my0) * mag   # highlight the cursor's pixel
            cv2.rectangle(big, (ax, ay), (ax + mag, ay + mag), (0, 0, 255), 2)
            bh, bw = big.shape[:2]
            disp[DH - bh:DH, DW - bw:DW] = big

        cv2.imshow(win, disp)
        key = cv2.waitKeyEx(20)
        k = key & 0xFF
        if k in (13, 32):                             # Enter / Space -> save
            break
        if k in (27, ord('q')):                       # Esc / q -> cancel
            st["box"] = None; break
        if k == ord('r'):
            st["box"] = None
        elif k == ord('g'):
            st["show_grid"] = not st["show_grid"]
        elif k == ord(']'):
            st["grid"] = min(200, st["grid"] + 10)
        elif k == ord('['):
            st["grid"] = max(10, st["grid"] - 10)
        elif st["box"] is not None:
            x0, y0, x1, y1 = st["box"]
            if key in (2424832, 0x250000) or k == ord('h'):   x0 -= 1; x1 -= 1   # left
            elif key in (2555904, 0x270000) or k == ord('l'): x0 += 1; x1 += 1   # right
            elif key in (2490368, 0x260000) or k == ord('k'): y0 -= 1; y1 -= 1   # up
            elif key in (2621440, 0x280000) or k == ord('j'): y0 += 1; y1 += 1   # down
            elif k == ord('a'): x1 -= 1                                          # resize
            elif k == ord('d'): x1 += 1
            elif k == ord('w'): y1 -= 1
            elif k == ord('s'): y1 += 1
            st["box"] = (max(0, x0), max(0, y0), min(W - 1, x1), min(H - 1, y1))
    cv2.destroyAllWindows()

    if not st["box"]:
        print("cancelled - nothing saved.")
        return None
    l, t, w, h = norm(st["box"])
    region = {"left": ox + l, "top": oy + t, "width": w, "height": h,
              "center": [ox + l + w // 2, oy + t + h // 2]}
    if out_name:
        out = os.path.join(os.path.dirname(os.path.abspath(__file__)), out_name)
        with open(out, "w") as f:
            json.dump(region, f, indent=2)
        print(f"\nsaved {out}\n  region = {region}")
        print(f"  -> as a CONFIG region: {{\"left\": {region['left']}, \"top\": {region['top']}, "
              f"\"width\": {w}, \"height\": {h}}}")
        print(f"  -> as a click point (box centre): {region['center']}")
    return region


def calibrate_ring_box():
    """Manual ring calibration -- more reliable than --autocalibrate (which can
    over-measure the radius and build too big a capture box). You box the RING tightly;
    we expand that into the proper capture region (centred on the ring, sized so the
    ring sits at ~0.52 of the half-box, matching r_inner/r_outer) and save it to
    calibration.json. Trigger the minigame so the ring is visible during capture."""
    print("Trigger the minigame so the RING is on screen, then box it TIGHTLY\n"
          "(just around the dark ring circle).")
    r = box_picker(out_name=None, countdown=4,
                   prompt="Box the skill-check RING tightly (around the circle)")
    if not r:
        print("cancelled -- ring not calibrated."); return
    cx = r["left"] + r["width"] / 2.0
    cy = r["top"] + r["height"] / 2.0
    rad = (r["width"] + r["height"]) / 4.0            # ring radius from the boxed circle
    half = int(round(rad / 0.52))                     # validated: ring at ~0.52 of half-box
    region = {"left": int(round(cx - half)), "top": int(round(cy - half)),
              "width": half * 2, "height": half * 2}
    _write_calib_keys({"region": region,
                       "ring": {"cx": round(cx, 1), "cy": round(cy, 1), "r": round(rad, 1)}})
    print(f"\nsaved ring calibration -> region={region}  (ring r={rad:.0f})")
    print("Loads automatically next run. Sanity-check with --calibrate.")


def setup_wizard(path=CALIB_PATH):
    """Guided one-time calibration for a NEW machine -> writes everything into
    calibration.json so the bot runs with NO code edits. Share the .py with a friend;
    they run `python mining_bot.py --setup` once. Three skippable steps: (1) auto-find
    the ring, (2) box the craft-queue panel, (3) box the two restart click points (the
    box CENTRE is the click). calibration.json is auto-loaded on every later run.

    Why a wizard and not just my numbers: region / restart_clicks / craftq_region are
    all SCREEN PIXELS -- they depend on the friend's resolution, HUD scale and camera,
    so they must be measured on THEIR machine."""
    def ask(q):
        try:
            return (input(q).strip().lower() or "y").startswith("y")
        except EOFError:
            return True

    print("\n=== mining_bot setup ===")
    print("Calibrates THIS machine and writes calibration.json. Get FiveM running")
    print("in fullscreen-BORDERLESS (exclusive fullscreen can swallow the clicks).\n")

    data = {}
    if os.path.exists(path):
        try:
            with open(path) as f:
                data = json.load(f)
        except Exception:
            data = {}
    wrote = set()                                     # keys given REAL values this run

    # 1) ring -- auto. auto_calibrate() OVERWRITES the file, so run it FIRST then reload.
    if ask("STEP 1/3  Auto-find the skill-check ring? Put the minigame on screen. [Y/n] "):
        if auto_calibrate():
            with open(path) as f:
                data = json.load(f)                       # reload region+palette it wrote
        else:
            print("  ring not found -- keeping existing/default region (re-run --setup later).")

    # 2) craft-queue panel -- for finished-detection.
    if ask("\nSTEP 2/3  Calibrate the CRAFT QUEUE panel (finished-detection)? [Y/n] "):
        print("  Start a craft so the bottom-right CRAFT QUEUE panel is showing.")
        r = box_picker(out_name=None, prompt="Box the CRAFT QUEUE panel (bottom-right)")
        if r:
            data["craftq_region"] = {k: r[k] for k in ("left", "top", "width", "height")}
            wrote.add("craftq_region")
            print(f"  craftq_region = {data['craftq_region']}")

    # 3) restart: HOLD Alt opens the GUI -> click once to free the locked cursor
    #    (screen-centre is fine) -> click the craft action. Only the action needs
    #    precise calibration, so we auto-use screen centre for the free-cursor click.
    if ask("\nSTEP 3/3  Calibrate the RESTART action (auto-reopen after a fail)? [Y/n] "):
        print("  Hold Left Alt to open the crafting GUI (cursor freed after a click).")
        p = box_picker(out_name=None, prompt="Box the craft action you click, e.g. 'Speedup Crafting'")
        if p:
            with mss.mss() as sct:
                mon = sct.monitors[1]
            centre = [mon["left"] + mon["width"] // 2, mon["top"] + mon["height"] // 2]
            data["restart_clicks"] = [centre, p["center"]]
            wrote.add("restart_clicks")
            print(f"  restart_clicks = {data['restart_clicks']}  (1st = free-cursor @ centre)")
        else:
            print("  skipped -- set restart False, or re-run --setup.")

    tags = set(data.get("estimated_keys", [])) - wrote     # real values clear the tag
    if tags:
        data["estimated_keys"] = sorted(tags)
    else:
        data.pop("estimated_keys", None)
    with open(path, "w") as f:
        json.dump(data, f, indent=2)
    print(f"\nSaved {path}")
    print("Done. Verify the clicks:  python mining_bot.py --restart-test")
    print("Then play:              python mining_bot.py")


def mouse_pos():
    """Live-print the mouse position to read a click point for CONFIG['restart_clicks']
    (hover each spot in turn). --grid is usually easier for two points. Ctrl+C to stop."""
    print("Hover over a click target (the open-menu spot, or 'Speedup Crafting').\n"
          "Put the printed (x, y) into CONFIG['restart_clicks'].  Ctrl+C to stop.\n")
    try:
        while True:
            x, y = _cursor_pos()
            print(f"\rmouse = ({x}, {y})        ", end="", flush=True)
            time.sleep(0.1)
    except KeyboardInterrupt:
        print()


def craftq_test():
    """Live-print whether the CRAFT QUEUE panel is detected, to verify the region
    + threshold. Should read True with a craft running, False once it's gone."""
    print("Watching CONFIG['craftq_region']. True = a craft is running, False = no\n"
          "queue (finished). Start/finish a craft to check both.  Ctrl+C to stop.\n")
    with mss.mss() as sct:
        try:
            while True:
                r = grab(sct, CONFIG["craftq_region"])
                hsv = cv2.cvtColor(r, cv2.COLOR_BGR2HSV)
                green = cv2.inRange(hsv, np.array([40, 40, 30]), np.array([90, 255, 150]))
                frac = cv2.countNonZero(green) / float(r.shape[0] * r.shape[1])
                print(f"\rcraft queue present = {frac >= CONFIG['craftq_green_min']}   "
                      f"green_frac = {frac:.2f}      ", end="", flush=True)
                time.sleep(0.1)
        except KeyboardInterrupt:
            print()


def restart_test():
    """Dry-run the restart click sequence once (switch to the game first)."""
    print("Running the restart sequence in 3 s -- click into the game window now...")
    time.sleep(3)
    restart_minigame()
    print("done. If a click wasn't on target, recalibrate restart_clicks "
          "with --setup or --box-picker.")


def autocare_run(should_stop=None):
    """Run ONLY auto-care, no mining -- the 'separate' use: keep fed/hydrated/healed
    while you do something else. Same timers/watchers as during mining (no skill-check
    gating, since nothing's being solved)."""
    if not CONFIG.get("autocare"):
        print("NOTE: auto-care master switch is OFF -- enable it (GUI or calibration.json) first.")
    on = [i["name"] for i in CONFIG.get("autocare_items", []) if i.get("on") and i.get("key")]
    print(f"Auto-care running (no mining). Active timers: {', '.join(on) or 'none'}.")
    print(">>> SWITCH TO THE GAME WINDOW NOW <<< starting in 6s so the keys reach the game.")
    for _ in range(30):                                        # 6s grace to focus the game
        if should_stop is not None and should_stop():
            return
        time.sleep(0.2)
    print("auto-care active. Ctrl+C to stop.")
    with mss.mss() as sct:
        try:
            while True:
                if should_stop is not None and should_stop():
                    print("\nstopped."); return
                if autocare_needed(sct):
                    autocare_service(sct, should_stop)         # eat-to-full / timer use
                time.sleep(0.5)
        except KeyboardInterrupt:
            print()


def autocare_test():
    """Live-print each HUD watcher's fill fraction, to set its colour range + low_frac.
    Add watchers to CONFIG['autocare_watch'] first (get the region from --box-picker),
    then drain a stat and watch its number fall past the threshold. Ctrl+C to stop."""
    watch = CONFIG.get("autocare_watch", [])
    if not watch:
        print("No watchers configured in CONFIG['autocare_watch']. Add one like:\n"
              '  {"name":"health","key":"8","region":{...from --box-picker...},\n'
              '   "lo":[0,120,80],"hi":[10,255,255],"low_frac":0.35,"full_frac":0.9,\n'
              '   "max_uses":12,"out_retry":600,"cooldown":15}\n'
              "then re-run --autocare-test.")
        return
    print("Watching auto-care HUD regions. Drain a stat to see its fraction drop. Ctrl+C to stop.\n")
    with mss.mss() as sct:
        try:
            while True:
                parts = []
                for w in watch:
                    try:
                        f = _fill_frac(sct, w["region"], w["lo"], w["hi"])
                        low, full = w.get("low_frac", 0.5), w.get("full_frac", 0.9)
                        tag = " LOW->eat" if f < low else (" full" if f >= full else "")
                        parts.append(f"{w['name']}={f:.2f}{tag}")
                    except Exception:
                        parts.append(f"{w['name']}=ERR")
                print("\r" + "   ".join(parts) + "        ", end="", flush=True)
                time.sleep(0.2)
        except KeyboardInterrupt:
            print()


def _read_calib():
    """calibration.json as a dict ({} if absent/unreadable)."""
    if os.path.exists(CALIB_PATH):
        try:
            with open(CALIB_PATH) as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _write_calib_keys(updates, estimated=()):
    """Merge `updates` into calibration.json (preserving the ring calibration etc.).
    Keys listed in `estimated` are screen-scaled guesses: they're tagged in
    'estimated_keys' until a real calibration writes them, so the GUI can show
    which values still deserve a proper calibration."""
    data = _read_calib()
    data.update(updates)
    tags = set(data.get("estimated_keys", []))
    tags -= {k for k in updates if k not in estimated}   # a real write clears the tag
    tags |= set(estimated)
    if tags:
        data["estimated_keys"] = sorted(tags)
    else:
        data.pop("estimated_keys", None)
    with open(CALIB_PATH, "w") as f:
        json.dump(data, f, indent=2)


REF_W, REF_H = 2560, 1080            # the screen every hardcoded CONFIG default was measured on


def _scaled_defaults(sw, sh):
    """Screen-proportional first guesses for a machine with no calibration: capture
    region centred on screen (the game draws the ring at screen centre, radius
    ~RING_R_FRAC*height), craft-queue box + restart clicks scaled per-axis from the
    2560x1080 reference layout. Good enough to start playing; tagged 'estimated'
    until a real calibration replaces them."""
    sx, sy = sw / float(REF_W), sh / float(REF_H)
    half = int(round((RING_R_FRAC * sh) / 0.52))
    return {
        "region": {"left": sw // 2 - half, "top": sh // 2 - half,
                   "width": 2 * half, "height": 2 * half},
        "craftq_region": {"left": int(round(2120 * sx)), "top": int(round(975 * sy)),
                          "width": int(round(425 * sx)), "height": int(round(85 * sy))},
        "restart_clicks": [[sw // 2, sh // 2], [int(round(1398 * sx)), int(round(572 * sy))]],
    }


def apply_screen_defaults(save=False):
    """Fill calibration gaps with screen-scaled estimates on a not-yet-calibrated
    machine. No-op at the reference resolution, and never overwrites real values.
    save=True also writes them to calibration.json tagged as estimated (so the GUI
    shows what still deserves a proper calibration). Returns the estimated keys."""
    calib = _read_calib()
    try:
        with mss.mss() as s:
            mon = s.monitors[1]
        sw, sh = mon["width"], mon["height"]
    except Exception:
        return []
    if (sw, sh) == (REF_W, REF_H):
        return []
    guesses = _scaled_defaults(sw, sh)
    missing = [k for k in ("region", "craftq_region", "restart_clicks") if k not in calib]
    if not missing:
        return []
    for k in missing:
        CONFIG[k] = guesses[k]
    print(f"(estimated {', '.join(missing)} for this {sw}x{sh} screen - "
          f"verify with the GUI's test buttons or run Auto-setup)")
    if save:
        _write_calib_keys({k: guesses[k] for k in missing}, estimated=missing)
    return missing


def _version_tuple(s):
    try:
        return tuple(int(x) for x in str(s).strip().split("."))
    except Exception:
        return (0,)


def check_for_update(apply=False, log=print):
    """Compare the local __version__ against a hosted version.json and optionally install.

    The manifest (JSON at UPDATE_MANIFEST_URL) looks like:
      {"version":"1.1.0", "notes":"...", "base":"https://.../", "files":["mining_bot.py", ...]}
    Each file is downloaded from base+path to a temp folder, then copied over the local
    copy (mining_bot.py is backed up to mining_bot.py.bak). Downloads happen fully BEFORE
    anything is overwritten, so a failed download leaves the install untouched. Returns
    (status, latest) where status is one of: disabled/error/current/available/updated."""
    import urllib.request, ssl, tempfile, shutil
    if not UPDATE_MANIFEST_URL:
        log("Updates aren't configured yet (no update URL set).")
        return ("disabled", None)
    try:
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(UPDATE_MANIFEST_URL, timeout=15, context=ctx) as r:
            manifest = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        log(f"Update check failed: {e}")
        return ("error", None)
    latest = str(manifest.get("version", "0"))
    if _version_tuple(latest) <= _version_tuple(__version__):
        log(f"You're up to date (v{__version__}).")
        return ("current", latest)
    log(f"Update available: v{__version__} -> v{latest}." +
        (f"  {manifest['notes']}" if manifest.get("notes") else ""))
    if not apply:
        return ("available", latest)

    base = manifest.get("base", "")
    files = manifest.get("files", [])
    here = os.path.dirname(os.path.abspath(__file__))
    tmp = tempfile.mkdtemp(prefix="mbupd_")
    try:
        staged = {}
        for rel in files:                              # download EVERYTHING first
            if ".." in rel or rel.startswith(("/", "\\")) or ":" in rel:
                log(f"  skip unsafe path: {rel}"); continue
            url = base + rel.replace("\\", "/")
            dst = os.path.join(tmp, rel)
            os.makedirs(os.path.dirname(dst) or tmp, exist_ok=True)
            with urllib.request.urlopen(url, timeout=30, context=ctx) as r, open(dst, "wb") as f:
                shutil.copyfileobj(r, f)
            staged[rel] = dst
            log(f"  downloaded {rel}")
        for rel, src in staged.items():                # then install
            dst = os.path.join(here, rel)
            os.makedirs(os.path.dirname(dst) or here, exist_ok=True)
            if rel == "mining_bot.py" and os.path.exists(dst):
                try: shutil.copy2(dst, dst + ".bak")    # keep a rollback of the main script
                except Exception: pass
            shutil.copy2(src, dst)
        log(f"Updated to v{latest}. Close and reopen the app to use it.")
        return ("updated", latest)
    except Exception as e:
        log(f"Update failed mid-download: {e}  (nothing was changed)")
        return ("error", latest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def launch_gui():
    """A small desktop control panel (Tkinter -- ships with Python, no extra install).
    Start/stop the bot with a live log, flip the options, and launch each calibration
    tool -- so a non-technical user never has to touch the command line. The bot runs
    in a background thread and stops gracefully (so an in-progress restart finishes and
    Left Alt is released); the calibration tools open in their own console windows."""
    import threading, queue, subprocess
    import tkinter as tk
    from tkinter import ttk, scrolledtext, messagebox

    # Child tools (wizard, tests, box picker) need a REAL console to show. If the GUI
    # was started with pythonw.exe (windowless, e.g. via MiningBot.bat), swap to the
    # console python.exe so CREATE_NEW_CONSOLE actually opens a visible window.
    PY = sys.executable
    if os.path.basename(PY).lower() == "pythonw.exe":
        _cand = os.path.join(os.path.dirname(PY), "python.exe")
        if os.path.exists(_cand):
            PY = _cand
    SCRIPT = os.path.abspath(__file__)
    NEWCON = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)

    load_champion("minigames/skillcheck/champion.json")                    # so the lead field shows the real value
    load_calibration()                                # reflect saved settings in the toggles
    restart_default = bool(CONFIG["restart"])
    finish_default = bool(CONFIG["detect_finished"])
    care_default = bool(CONFIG.get("autocare"))
    care_cfg = {it["name"]: it for it in CONFIG.get("autocare_items", [])}
    hold_default = CONFIG.get("autocare_hold", 5.5)
    CARE_NAMES = ("food", "water", "heal")

    root = tk.Tk()
    root.title("Minigame Bot")
    root.geometry("700x780")
    root.minsize(600, 580)

    # --- dark theme -----------------------------------------------------
    BG, CARD, TXT, SUB, BORDER = "#0d1117", "#161b22", "#e6edf3", "#8b949e", "#30363d"
    GREEN, RED, HOVER = "#238636", "#da3633", "#21262d"
    root.configure(bg=BG)
    style = ttk.Style()
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure(".", background=BG, foreground=TXT, font=("Segoe UI", 10),
                    fieldbackground=CARD, bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER)
    style.configure("TFrame", background=BG)
    style.configure("TLabel", background=BG, foreground=TXT)
    style.configure("Sub.TLabel", foreground=SUB)
    style.configure("Title.TLabel", font=("Segoe UI", 16, "bold"))
    style.configure("TLabelframe", background=BG, bordercolor=BORDER, relief="solid", borderwidth=1)
    style.configure("TLabelframe.Label", background=BG, foreground=SUB, font=("Segoe UI", 10, "bold"))
    style.configure("TButton", background=CARD, foreground=TXT, bordercolor=BORDER,
                    focuscolor=BG, padding=6, relief="flat")
    style.map("TButton", background=[("active", HOVER), ("disabled", "#11151a")],
              foreground=[("disabled", "#5a636d")])
    style.configure("Start.TButton", background=GREEN, foreground="white",
                    font=("Segoe UI", 11, "bold"), padding=9)
    style.map("Start.TButton", background=[("active", "#2ea043"), ("disabled", "#11251a")],
              foreground=[("disabled", "#5a7d64")])
    style.configure("Stop.TButton", background=RED, foreground="white",
                    font=("Segoe UI", 11, "bold"), padding=9)
    style.map("Stop.TButton", background=[("active", "#f85149"), ("disabled", "#2a1416")],
              foreground=[("disabled", "#8a5a5c")])
    style.configure("TCheckbutton", background=BG, foreground=TXT, focuscolor=BG)
    style.map("TCheckbutton", background=[("active", BG)], indicatorcolor=[("selected", GREEN)])
    style.configure("TCombobox", fieldbackground=CARD, background=CARD, foreground=TXT,
                    arrowcolor=TXT, bordercolor=BORDER, padding=3)
    style.map("TCombobox", fieldbackground=[("readonly", CARD)], foreground=[("readonly", TXT)])
    style.configure("TEntry", fieldbackground=CARD, foreground=TXT, bordercolor=BORDER,
                    insertcolor=TXT, padding=3)
    root.option_add("*TCombobox*Listbox.background", CARD)
    root.option_add("*TCombobox*Listbox.foreground", TXT)
    root.option_add("*TCombobox*Listbox.selectBackground", GREEN)

    log_q = queue.Queue()
    stop_event = threading.Event()
    state = {"thread": None}

    def log(msg):
        log_q.put(msg if str(msg).endswith("\n") else str(msg) + "\n")

    class _Writer:                                    # redirect the bot's print() to the log
        def write(self, s):
            if s:
                log_q.put(s.replace("\r", "\n"))
        def flush(self):
            pass

    def set_running():
        status.config(text="● RUNNING", foreground="#3fb950")
        start_btn.config(state="disabled"); stop_btn.config(state="normal")

    def set_stopped():
        status.config(text="● Stopped", foreground="#888")
        start_btn.config(state="normal"); stop_btn.config(state="disabled")
        state["thread"] = None

    def bot_worker(debug, care_only):
        old = sys.stdout
        sys.stdout = _Writer()
        try:
            load_champion("minigames/skillcheck/champion.json")
            load_calibration()
            apply_screen_defaults()               # new PC? fill gaps with scaled estimates
            # the dropdown is the source of truth: calibration tools (--calibrate-distill)
            # can write a different 'minigame' into calibration.json while the GUI is open
            CONFIG["minigame"] = ("distillation" if v_minigame.get() == "Distillation"
                                  else "skillcheck")
            if care_only:
                autocare_run(should_stop=stop_event.is_set)   # auto-care alone, no mining
            elif CONFIG.get("minigame") == "distillation":
                run_distillation(should_stop=stop_event.is_set)
            else:
                run(debug=debug, should_stop=stop_event.is_set)
        except Exception as e:
            log_q.put(f"\n[error] {e}\n")
            _beep("alert")
        finally:
            sys.stdout = old
            try:
                keyboard.keyUp("alt")                 # never leave Alt stuck after a stop
            except Exception:
                pass
            log_q.put("\n--- bot stopped ---\n")
            root.after(0, set_stopped)

    def start_bot():
        if state["thread"]:
            return
        calib = _read_calib()                         # pre-flight: don't start blind
        if v_minigame.get() == "Distillation":
            if not calib.get("distill_bar_region"):
                messagebox.showwarning("Minigame Bot",
                    "Distillation isn't calibrated yet — click 'Calibrate distillation' "
                    "(with a run on screen) first.")
                return
        elif "region" not in calib:
            if not messagebox.askyesno("Minigame Bot",
                    "The ring isn't calibrated on this PC yet, so the bot may not see the "
                    "minigame.\n\nRecommended: click ⚡ Auto-setup first (with the ring on "
                    "screen).\n\nStart anyway?"):
                return
        save_opts(); save_autocare()                  # persist current settings for this run
        stop_event.clear()
        t = threading.Thread(target=bot_worker,
                             args=(bool(v_debug.get()), bool(v_careonly.get())), daemon=True)
        state["thread"] = t
        set_running()
        log("Starting auto-care only..." if v_careonly.get()
            else "Starting bot -- get the minigame on screen. Press STOP to end.")
        t.start()

    def stop_bot():
        stop_event.set()
        stop_btn.config(state="disabled")
        log("Stopping... (lets an in-progress restart finish)")

    def launch_tool(args, label):
        try:
            subprocess.Popen([PY, SCRIPT] + args, creationflags=NEWCON)
            log(f"Opened '{label}' in a separate window -- follow the prompts there.")
        except Exception as e:
            messagebox.showerror("Minigame Bot", f"Couldn't open {label}:\n{e}")

    def updates_check():
        log("Checking for updates...")
        def worker():
            status, latest = check_for_update(apply=False, log=lambda m: log_q.put(str(m) + "\n"))
            if status == "available":
                root.after(0, lambda: (
                    threading.Thread(target=lambda: apply_update(latest), daemon=True).start()
                    if messagebox.askyesno("Minigame Bot",
                        f"Update v{latest} is available.\nDownload and install it now?") else None))
            elif status == "disabled":
                root.after(0, lambda: messagebox.showinfo("Minigame Bot",
                    "Auto-update isn't set up for this copy yet."))
        threading.Thread(target=worker, daemon=True).start()

    def apply_update(latest):
        status, _ = check_for_update(apply=True, log=lambda m: log_q.put(str(m) + "\n"))
        if status == "updated":
            root.after(0, lambda: messagebox.showinfo("Minigame Bot",
                f"Updated to v{latest}.\nClose and reopen the app to use it."))

    def save_opts():
        try:
            lead_s = max(0.0, min(0.35, float(v_lead.get()) / 1000.0))
        except (ValueError, tk.TclError):
            lead_s = CONFIG.get("lead", 0.1)
        _write_calib_keys({"restart": bool(v_restart.get()),
                           "detect_finished": bool(v_finish.get()),
                           "tune_lead": bool(v_tune.get()),
                           "autostart": bool(v_autostart.get()),
                           "beep_on_stop": bool(v_beep.get()),
                           "lead": round(lead_s, 4)})

    def save_autocare():
        items = []
        for name in CARE_NAMES:
            v = care_vars[name]
            try:
                every = max(0, int(float(v["every"].get() or 0)))
            except ValueError:
                every = 0
            items.append({"name": name, "on": bool(v["on"].get()),
                          "key": v["key"].get().strip(), "every": every})
        try:
            hold = max(0.0, float(v_carehold.get() or 5.5))
        except ValueError:
            hold = 5.5
        # keep any HUD watchers already in the file (calibrated separately)
        _write_calib_keys({"autocare": bool(v_caremaster.get()),
                           "autocare_hold": hold,
                           "autocare_items": items,
                           "autocare_watch": _read_calib().get("autocare_watch",
                                                               CONFIG.get("autocare_watch", []))})
        log("Saved auto-care settings.")

    # --- global start/stop hotkey (works while the GAME is focused) ------
    HOTKEYS = {"F6": 0x75, "F7": 0x76, "F8": 0x77, "F9": 0x78, "F10": 0x79,
               "F11": 0x7A, "F12": 0x7B, "Home": 0x24, "End": 0x23,
               "Insert": 0x2D, "Delete": 0x2E, "Pause": 0x13}
    hk = {"vk": HOTKEYS.get(_read_calib().get("hotkey", "F8"), 0x77), "down": False}

    def toggle_bot():
        (stop_bot if state["thread"] else start_bot)()

    def on_hotkey_change(*_):
        hk["vk"] = HOTKEYS.get(v_hotkey.get(), 0x77)
        _write_calib_keys({"hotkey": v_hotkey.get()})
        log(f"Start/stop hotkey set to {v_hotkey.get()}.")

    def hotkey_poll():
        import ctypes
        user32 = ctypes.windll.user32
        while not closing["v"]:
            try:
                pressed = bool(user32.GetAsyncKeyState(hk["vk"]) & 0x8000)
            except Exception:
                pressed = False
            if pressed and not hk["down"]:
                hk["down"] = True
                root.after(0, toggle_bot)                 # run on the Tk thread
            elif not pressed:
                hk["down"] = False
            time.sleep(0.04)

    closing = {"v": False}

    def on_close():
        closing["v"] = True
        stop_event.set()
        root.after(150, root.destroy)

    # --- layout ----------------------------------------------------------
    pad = {"padx": 10, "pady": 5}
    top = ttk.Frame(root); top.pack(fill="x", padx=10, pady=(10, 4))
    ttk.Label(top, text="Minigame Bot", style="Title.TLabel").pack(side="left")
    ttk.Label(top, text=f"v{__version__}", style="Sub.TLabel").pack(side="left", padx=8, pady=(6, 0))
    status = ttk.Label(top, text="● Stopped", foreground=SUB, font=("Segoe UI", 11, "bold"))
    status.pack(side="right")
    ttk.Button(top, text="Check for updates", command=updates_check).pack(side="right", padx=8)

    runbar = ttk.Frame(root); runbar.pack(fill="x", **pad)
    start_btn = ttk.Button(runbar, text="▶  START", command=start_bot, style="Start.TButton")
    start_btn.pack(side="left", expand=True, fill="x", padx=(0, 4))
    stop_btn = ttk.Button(runbar, text="■  STOP", command=stop_bot, state="disabled", style="Stop.TButton")
    stop_btn.pack(side="left", expand=True, fill="x", padx=(4, 0))

    mgbar = ttk.Frame(root); mgbar.pack(fill="x", **pad)
    ttk.Label(mgbar, text="Minigame:").pack(side="left")
    MG = {"skillcheck": "Skill-check", "distillation": "Distillation"}
    v_minigame = tk.StringVar(value=MG.get(CONFIG.get("minigame", "skillcheck"), "Skill-check"))
    def on_minigame_change(*_):
        _write_calib_keys({"minigame": "distillation" if v_minigame.get() == "Distillation" else "skillcheck"})
        log(f"Minigame set to {v_minigame.get()}.")
    mg_combo = ttk.Combobox(mgbar, textvariable=v_minigame, width=14, state="readonly",
                            values=["Skill-check", "Distillation"])
    mg_combo.pack(side="left", padx=6)
    mg_combo.bind("<<ComboboxSelected>>", on_minigame_change)
    ttk.Label(mgbar, text="   Hotkey:").pack(side="left")
    _hk0 = _read_calib().get("hotkey", "F8")
    v_hotkey = tk.StringVar(value=_hk0 if _hk0 in HOTKEYS else "F8")
    hk_combo = ttk.Combobox(mgbar, textvariable=v_hotkey, width=8, state="readonly",
                            values=list(HOTKEYS.keys()))
    hk_combo.pack(side="left", padx=6)
    hk_combo.bind("<<ComboboxSelected>>", on_hotkey_change)
    threading.Thread(target=hotkey_poll, daemon=True).start()   # global key listener

    opt = ttk.LabelFrame(root, text="Options")
    opt.pack(fill="x", **pad)
    v_restart = tk.BooleanVar(value=restart_default)
    v_finish = tk.BooleanVar(value=finish_default)
    v_tune = tk.BooleanVar(value=bool(CONFIG.get("tune_lead", True)))
    v_debug = tk.BooleanVar(value=False)
    ttk.Checkbutton(opt, text="Auto-restart after a miss", variable=v_restart,
                    command=save_opts).pack(anchor="w", padx=8, pady=1)
    ttk.Checkbutton(opt, text="Stop when crafting finishes", variable=v_finish,
                    command=save_opts).pack(anchor="w", padx=8, pady=1)
    ttk.Checkbutton(opt, text="Auto-tune lead (uncheck = freeze at the value below)",
                    variable=v_tune, command=save_opts).pack(anchor="w", padx=8, pady=1)
    leadrow = ttk.Frame(opt); leadrow.pack(anchor="w", padx=8, pady=1)
    ttk.Label(leadrow, text="Lead (ms):").pack(side="left")
    v_lead = tk.StringVar(value=str(int(round(CONFIG.get("lead", 0.1) * 1000))))
    ttk.Entry(leadrow, textvariable=v_lead, width=6).pack(side="left", padx=4)
    ttk.Button(leadrow, text="Set", command=save_opts).pack(side="left")
    ttk.Label(leadrow, text="start value; used as-is when auto-tune is off",
              foreground="#888").pack(side="left", padx=8)
    ttk.Checkbutton(opt, text="Debug logging (show detection each frame)",
                    variable=v_debug).pack(anchor="w", padx=8, pady=1)
    v_autostart = tk.BooleanVar(value=bool(_read_calib().get("autostart")))
    ttk.Checkbutton(opt, text="Auto-start when this window opens (waits for the minigame)",
                    variable=v_autostart, command=save_opts).pack(anchor="w", padx=8, pady=1)
    v_beep = tk.BooleanVar(value=bool(CONFIG.get("beep_on_stop", True)))
    ttk.Checkbutton(opt, text="Beep when the bot stops by itself (finished / out of stock / error)",
                    variable=v_beep, command=save_opts).pack(anchor="w", padx=8, pady=1)

    # --- Auto-care: eat / drink / heal on hotbar keys --------------------
    care = ttk.LabelFrame(root, text="Auto-care  (press a hotbar key to eat / drink / heal)")
    care.pack(fill="x", **pad)
    v_caremaster = tk.BooleanVar(value=care_default)
    v_careonly = tk.BooleanVar(value=False)
    ttk.Checkbutton(care, text="Enable auto-care", variable=v_caremaster,
                    command=lambda: save_autocare()).pack(anchor="w", padx=8, pady=(2, 0))
    hdr = ttk.Frame(care); hdr.pack(fill="x", padx=8, pady=(4, 0))
    ttk.Label(hdr, text="on", width=4).grid(row=0, column=0)
    ttk.Label(hdr, text="item", width=8, anchor="w").grid(row=0, column=1, sticky="w")
    ttk.Label(hdr, text="key", width=6).grid(row=0, column=2)
    ttk.Label(hdr, text="every (sec, 0=off)", anchor="w").grid(row=0, column=3, sticky="w")
    care_vars = {}
    for name in CARE_NAMES:
        c = care_cfg.get(name, {})
        row = ttk.Frame(care); row.pack(fill="x", padx=8, pady=1)
        v_on = tk.BooleanVar(value=bool(c.get("on")))
        v_key = tk.StringVar(value=str(c.get("key", "")))
        v_every = tk.StringVar(value=str(c.get("every", 0)))
        ttk.Checkbutton(row, variable=v_on).grid(row=0, column=0, padx=(6, 0))
        ttk.Label(row, text=name, width=8, anchor="w").grid(row=0, column=1, sticky="w")
        ttk.Entry(row, textvariable=v_key, width=6).grid(row=0, column=2, padx=4)
        ttk.Entry(row, textvariable=v_every, width=10).grid(row=0, column=3, sticky="w")
        care_vars[name] = {"on": v_on, "key": v_key, "every": v_every}
    hold_row = ttk.Frame(care); hold_row.pack(fill="x", padx=8, pady=(3, 0))
    ttk.Label(hold_row, text="use-animation wait (sec, ~how long one eat/drink takes):").pack(side="left")
    v_carehold = tk.StringVar(value=str(hold_default))
    ttk.Entry(hold_row, textvariable=v_carehold, width=6).pack(side="left", padx=4)
    crow = ttk.Frame(care); crow.pack(fill="x", padx=8, pady=(2, 2))
    ttk.Button(crow, text="Save auto-care", command=lambda: save_autocare()).pack(side="left")
    ttk.Button(crow, text="HUD test (emergency heal)",
               command=lambda: launch_tool(["--autocare-test"], "Auto-care HUD test")).pack(side="left", padx=8)
    ttk.Checkbutton(care, text="Auto-care only (no mining) when I press START",
                    variable=v_careonly).pack(anchor="w", padx=10, pady=(0, 4))

    cal = ttk.LabelFrame(root, text="Setup & calibration  (tools open their own window)")
    cal.pack(fill="x", **pad)

    # --- one-click Auto-setup + live status ------------------------------
    setup_bar = ttk.Frame(cal); setup_bar.pack(fill="x", padx=6, pady=(6, 2))
    auto_btn = ttk.Button(setup_bar, text="⚡ Auto-setup", style="Start.TButton",
                          command=lambda: auto_setup())
    auto_btn.pack(side="left")
    ttk.Label(setup_bar, text="one click — get the minigame RING on screen first, then press this",
              style="Sub.TLabel").pack(side="left", padx=10)
    ST_COL = {"ok": "#3fb950", "est": "#d29922", "warn": "#d29922", "off": SUB, "bad": "#f85149"}
    strows = ttk.Frame(cal); strows.pack(fill="x", padx=10, pady=(2, 0))
    status_rows = {}
    for _k in ("ring", "craftq", "restart", "distill"):
        _l = ttk.Label(strows, text="", font=("Segoe UI", 9))
        _l.pack(anchor="w")
        status_rows[_k] = _l

    def refresh_setup_status():
        c = _read_calib()
        est = set(c.get("estimated_keys", []))
        try:
            with mss.mss() as _s:
                _m = _s.monitors[1]
            sw, sh = _m["width"], _m["height"]
        except Exception:
            sw = sh = 0

        def setrow(k, state_, text):
            status_rows[k].config(text=text, foreground=ST_COL[state_])

        if "region" not in c:
            setrow("ring", "bad", "✗ ring: not calibrated — click Auto-setup with the ring on screen")
        else:
            scr = c.get("screen") or {}
            if scr and sw and (scr.get("width"), scr.get("height")) != (sw, sh):
                setrow("ring", "warn", f"! ring: calibrated for {scr.get('width')}x{scr.get('height')} "
                                       f"but this screen is {sw}x{sh} — re-run Auto-setup")
            elif "region" in est:
                setrow("ring", "est", "~ ring: estimated — verify with Detection preview")
            else:
                setrow("ring", "ok", "✓ ring: calibrated")
        if "craftq_region" in c:
            if "craftq_region" in est:
                setrow("craftq", "est", "~ craft queue: estimated for this screen — check with Craft-queue test")
            else:
                setrow("craftq", "ok", "✓ craft queue: calibrated")
        else:
            setrow("craftq", "off", "· craft queue: not set (used by 'stop when crafting finishes')")
        if "restart_clicks" in c:
            if "restart_clicks" in est:
                setrow("restart", "est", "~ restart clicks: estimated — dry-run with Test restart clicks")
            else:
                setrow("restart", "ok", "✓ restart clicks: calibrated")
        else:
            setrow("restart", "off", "· restart clicks: not set (used by auto-restart)")
        if c.get("distill_bar_region"):
            setrow("distill", "ok", "✓ distillation: bar calibrated"
                   + ("" if c.get("distill_begin_click") else "  (Begin button not set — no auto-start)"))
        else:
            setrow("distill", "off", "· distillation: not calibrated (only needed for Distillation mode)")

    def auto_setup():
        if state["thread"]:
            messagebox.showinfo("Minigame Bot", "Stop the bot first, then run Auto-setup.")
            return
        if not messagebox.askokcancel("Auto-setup",
                "One-click setup:\n\n"
                "1)  FiveM in fullscreen-BORDERLESS\n"
                "2)  trigger the minigame so the RING is on screen\n\n"
                "Click OK while the ring is visible — finding it takes ~5-15 s."):
            return
        auto_btn.config(state="disabled")

        def worker():
            old = sys.stdout
            sys.stdout = _Writer()                    # route auto_calibrate prints to the log
            try:
                region = auto_calibrate()             # finds the ring, writes region + screen
                est_keys = apply_screen_defaults(save=True) if region else []
            except Exception as e:
                region, est_keys = None, []
                print(f"[auto-setup] error: {e}")
            finally:
                sys.stdout = old

            def finish():
                auto_btn.config(state="normal")
                refresh_setup_status()
                if region:
                    extra = ("\n\nRestart clicks + the craft-queue box were ESTIMATED for your "
                             "screen — if a restart click misses, run 'Test restart clicks', "
                             "then the wizard for just that step." if est_keys else "")
                    messagebox.showinfo("Auto-setup", "Ring calibrated — press START." + extra)
                else:
                    messagebox.showwarning("Auto-setup",
                        "Couldn't find the ring. Get the minigame ring on screen and try "
                        "again (or use 'Box the ring' to set it by hand).")
            root.after(0, finish)
        threading.Thread(target=worker, daemon=True).start()

    grid = ttk.Frame(cal); grid.pack(fill="x", padx=4, pady=4)
    tools = [
        ("Setup / Calibrate (wizard)", ["--setup"]),
        ("Box the ring (recommended)", ["--box-ring"]),
        ("Auto-find ring", ["--autocalibrate"]),
        ("Detection preview", ["--calibrate"]),
        ("Test restart clicks", ["--restart-test"]),
        ("Craft-queue test", ["--craftq-test"]),
        ("Box picker", ["--box-picker"]),
        ("Calibrate distillation", ["--calibrate-distill"]),
        ("Calibrate Begin button", ["--calibrate-begin"]),
        ("Distillation test", ["--distill-test"]),
    ]
    for i, (label, args) in enumerate(tools):
        ttk.Button(grid, text=label, command=lambda a=args, l=label: launch_tool(a, l)
                   ).grid(row=i // 2, column=i % 2, sticky="ew", padx=3, pady=3)
    grid.columnconfigure(0, weight=1); grid.columnconfigure(1, weight=1)

    logframe = ttk.LabelFrame(root, text="Log")
    logframe.pack(fill="both", expand=True, **pad)
    txt = scrolledtext.ScrolledText(logframe, height=12, wrap="word", font=("Consolas", 9),
                                    state="disabled", background="#0a0e14", foreground="#9fb0c0",
                                    insertbackground=TXT, relief="flat", borderwidth=0,
                                    highlightthickness=0)
    txt.pack(fill="both", expand=True, padx=6, pady=6)

    calib_mtime = {"v": -1}                           # -1 so the first tick always refreshes

    def drain_log():
        try:
            while True:
                line = log_q.get_nowait()
                txt.configure(state="normal")
                txt.insert("end", line); txt.see("end")
                txt.configure(state="disabled")
        except queue.Empty:
            pass
        try:                                          # a tool saved calibration.json -> refresh status
            mt = os.path.getmtime(CALIB_PATH) if os.path.exists(CALIB_PATH) else None
        except OSError:
            mt = None
        if mt != calib_mtime["v"]:
            calib_mtime["v"] = mt
            refresh_setup_status()
        root.after(80, drain_log)

    first = ("Welcome! Two-click setup:  1) trigger the minigame so the RING is on screen,  "
             "2) click ⚡ Auto-setup.  Then press START.\n")
    log(first if not os.path.exists(CALIB_PATH) else "Ready. Press START, or re-calibrate above.\n")
    root.protocol("WM_DELETE_WINDOW", on_close)
    drain_log()
    if v_autostart.get():                             # auto-start: begin watching right away
        log("Auto-start on -- starting automatically (waiting for the minigame)...")
        root.after(1500, start_bot)
    root.mainloop()


if __name__ == "__main__":
    try:                                          # avoid cp1252 console crashes
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="Real-game mining skill-check bot")
    ap.add_argument("--calibrate", action="store_true", help="show detection overlay to tune CONFIG")
    ap.add_argument("--autocalibrate", action="store_true", help="auto-find the ring on screen + save calibration.json, then exit")
    ap.add_argument("--setup", action="store_true", help="guided one-time calibration for a new machine -> writes calibration.json (give this to a friend)")
    ap.add_argument("--debug", action="store_true", help="run + log live detection every frame")
    ap.add_argument("--champion", default="minigames/skillcheck/champion.json", help="genome exported from the web lab")
    ap.add_argument("--grid", action="store_true", help="screenshot + labeled pixel grid to read click coords")
    ap.add_argument("--box-picker", action="store_true", help="interactive: drag a box on a screenshot (1px magnifier) and save its coords")
    ap.add_argument("--box-ring", action="store_true", help="box the skill-check ring to set the capture region (reliable alternative to --autocalibrate)")
    ap.add_argument("--mousepos", action="store_true", help="live-print mouse pos to calibrate restart clicks")
    ap.add_argument("--restart-test", action="store_true", help="dry-run the restart click sequence once")
    ap.add_argument("--craftq-test", action="store_true", help="live-print CRAFT QUEUE detection (finished check)")
    ap.add_argument("--autocare", action="store_true", help="run ONLY auto-care (eat/drink/heal), no mining")
    ap.add_argument("--autocare-test", action="store_true", help="live-print auto-care HUD watcher fractions")
    ap.add_argument("--calibrate-distill", action="store_true", help="box the distillation temperature bar")
    ap.add_argument("--calibrate-begin", action="store_true", help="box the green Begin button for auto-start")
    ap.add_argument("--distill-test", action="store_true", help="live-print distillation marker vs target band")
    ap.add_argument("--distill", action="store_true", help="run the distillation minigame bot (temperature hold)")
    ap.add_argument("--gui", action="store_true", help="open the desktop control panel (start/stop, calibrate, options)")
    ap.add_argument("--update", action="store_true", help="download + install the latest version (if newer)")
    ap.add_argument("--version", action="store_true", help="print the version and exit")
    args = ap.parse_args()
    if args.version:
        print(f"mining_bot v{__version__}")
        sys.exit(0)
    if args.update:
        check_for_update(apply=True)
        sys.exit(0)
    if args.gui:
        launch_gui()
        sys.exit(0)
    if args.autocalibrate:
        auto_calibrate()
        sys.exit(0)
    if args.setup:
        setup_wizard()
        sys.exit(0)
    load_champion(args.champion)
    load_calibration()                 # override region from calibration.json if present
    apply_screen_defaults()            # new PC? fill any gaps with screen-scaled estimates
    if args.calibrate:
        calibrate()
    elif args.grid:
        screen_grid()
    elif args.box_picker:
        box_picker()
    elif args.box_ring:
        calibrate_ring_box()
    elif args.mousepos:
        mouse_pos()
    elif args.restart_test:
        restart_test()
    elif args.craftq_test:
        craftq_test()
    elif args.autocare_test:
        autocare_test()
    elif args.autocare:
        autocare_run()
    elif args.calibrate_distill:
        calibrate_distill()
    elif args.calibrate_begin:
        calibrate_begin()
    elif args.distill_test:
        distill_test()
    elif args.distill or CONFIG.get("minigame") == "distillation":
        try:
            run_distillation()
        except KeyboardInterrupt:
            print("\nstopped.")
    else:
        try:
            run(debug=args.debug)
        except KeyboardInterrupt:
            print("\nstopped.")
