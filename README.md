# Vacuum Assistant

Room-based cleaning for **Valetudo** robots in Home Assistant: map Valetudo segments to your rooms,
pick rooms / mode / passes on one card, and follow every robot with a live, learned countdown.

## Features

- **Own rooms & floors** – copied once from HA areas/floors, then managed in the *Vacuum Assistant*
  sidebar panel. HA areas and Valetudo segments are never modified.
- **Segment mapping** – several segments → one room, segment-only rooms, or unassigned. Map it in the
  options flow (dropdowns) or in the panel by clicking segments on the robot's map.
- **Room icons** – preset household pictograms, any `mdi:` icon, or a custom image URL.
- **Lovelace card** – live map with the robot's path, rooms grouped by floor (automatic or custom per-floor grids with
  resizable area buttons, separate for mobile and desktop), mode (Vacuum / Mop / Vac+Mop / Vac→Mop), passes (1–3),
  Start, Pause/Resume, Stop & dock (all robots or one), map & statistics popups, robot pictures.
- **Shared live state** – selection and running jobs are held by the integration and pushed to every
  open dashboard.
- **Runs started in Valetudo** – a cleanup started from Valetudo's UI or app is picked up as a job too
  (rooms from the segments Valetudo marks active, or all rooms for a full clean): status, controls and a
  countdown on every card. Zone/spot cleanups get status and controls only.
- **One job per robot** – each room belongs to exactly one robot; busy robots' rooms are locked.
- **Mode fallback** – a robot that lacks the requested mode uses the closest one it supports
  (shown in the estimate).
- **Repeat last job** – refills the selection; you still press Start.
- **Time prediction** – learns per robot × room × mode from completed runs (see below), shown while you
  select and counted down while cleaning. Pauses when paused or stuck, re-estimates from cleaned area.
- **Stuck alerts** – persistent notification plus an optional notify service.

## Install

1. Copy `custom_components/vacuum_assistant` into your HA `config/custom_components/`
   (or add this repository to HACS as a custom *Integration* repository).
2. Restart HA, then *Settings → Devices & services → Add integration → Vacuum Assistant*.
3. *Configure → Add a robot*: pick the Valetudo vacuum entity; the Valetudo URL is read from the
   device info (editable; set username/password if Valetudo HTTP auth is on). You then map its segments.
4. Optional: *Configure → Rename a robot (alias)* to change the name shown for a robot on the card, in the
   panel and in notifications (empty = the HA entity name).
5. Optional: *Configure → Set a robot's map camera* to show a camera entity (e.g. [MQTT Vacuum Camera](https://github.com/sca075/mqtt_vacuum_camera))
   in the card's map popup, with a switch to the built-in map. Without a camera, the built-in
   map is used (it shows the robot's path too).

The card is loaded automatically (no Lovelace resource needed). Add it from the dashboard card picker
and configure it in the visual editor (title, layout, robot rows on/off, a picture per robot, per-floor grids and tints), or in YAML:

```yaml
type: custom:vacuum-assistant-card
title: Cleaning               # optional, omit for no title
layout: auto                 # auto | mobile | desktop (auto: mobile below 600 px card width)
robots:                      # optional pictures, keyed by vacuum entity
  vacuum.valetudo_downstairs:
    image: /local/robots/downstairs.png
  vacuum.valetudo_upstairs:
    image: /local/robots/upstairs.png
# show_robots: false         # hide the robot rows
# floor_layouts:              # optional per-floor grids, easiest to build in the visual editor
#   <floor id>:
#     desktop: { columns: 6, rows: 2, tiles: { <room id>: { x: 0, y: 0, w: 2, h: 2 } } }
#     mobile:  { columns: 4, rows: 3, shape: "2:1", tiles: { ... } }   # shape: cell width:height, 1:1 | 4:3 | 3:2 | 2:1
# floor_tints:                # optional light background per floor
#   <floor id>: "#4caf50"
```

## Services

| Service | Data |
|---|---|
| `vacuum_assistant.start` | `rooms` (names or ids, optional – defaults to the shared selection), `mode`, `passes` |
| `vacuum_assistant.pause` / `resume` / `stop` | `entity_id` (optional – default: all running jobs) |

## How the prediction works

For each robot and mode the integration fits

```
duration = overhead + (1 + k·(passes−1)) · Σ room_seconds
```

over all **completed** runs (ridge regression pulled towards a prior of room area × default rate).
Because every run is a different combination of rooms, solving them jointly separates each room's
time — the more varied your runs, the better. `k` (cost of an extra pass) is learned per robot.

A run is recorded only if it finished normally: not stopped, not ended while in error, and at least
40 % of the expected area was cleaned. Runs started in Valetudo are learned only when all their rooms are known; Valetudo doesn't report passes,
so the pass count is inferred from the duration (kept only when clearly 1, 2 or 3) and the run counts
half as much as a normal one. Time spent paused, stuck or **recharging mid-task** is excluded
(the countdown freezes); mop washing at the dock is counted.

Valetudo has no explicit "task finished" signal, so a docked robot is interpreted like this:

- **Robots reporting Valetudo's `resumable` status flag** (Roborock, or any robot once it has been seen
  sending it): docked + `resumable` = recharging (or washing if the dock is busy), docked without it =
  finished (after a 20 s confirmation).
- **Other robots** (e.g. Dreame): docking with ≤ 30 % battery or less than 85 % of the expected area
  cleaned = recharging; otherwise finished after the *completion grace* (default 120 s, in Settings).
  A "recharging" robot that sits fully charged for 10 min is counted as finished.

## Notes / limits

- Talks to Valetudo over its REST API (`/api/v2`) for segments, modes, commands, map and stats; live
  status comes from the existing MQTT vacuum entity.
- Valetudo credentials are stored in HA's `.storage/vacuum_assistant.data`.
- Stopping a job from outside (e.g. the Valetudo UI) may look like a finished run; the area check
  filters most of these.

## Development

```bash
pip install -r requirements_test.txt
pytest
```

## License

[GNU General Public License v3.0](LICENSE)
