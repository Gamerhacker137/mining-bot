# Distillation minigame

"Distillation Control — hold the spirit run in the target temperature range." Keep
the **white marker** (current temp) inside the **green target band** on the gradient
bar; **A/Left = cool** (move left), **D/Right = heat** (move right). Pressure rises
only while the marker is OUTSIDE the band, and pressure tanks quality — so the whole
job is to hold it in the band. The bot holds Cool/Heat continuously to track the
(moving) band, hitting ~99% time-in-band.

## Auto-start
The bot can click the green **Begin** button to start each run and loop hands-free.
If a Begin click doesn't produce the bar within ~4.5 s, the run didn't start (out of
Fermented Mash / water, or inventory full) and the bot stops.

## Calibration (lives in `../../calibration.json`)
- `distill_bar_region` — the temperature gradient bar (**Calibrate distillation**).
- `distill_green` — the target band colour (HSV lo/hi).
- `distill_cool_key` / `distill_heat_key` — default `a` / `d`.
- `distill_deadband` — how close to band-centre counts as "good enough".
- `distill_begin_click` / `distill_begin_region` — the Begin button (**Calibrate Begin button**).

No image templates needed — detection is pure colour (white marker, green band).
