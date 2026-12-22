"""Validate stored data on load (pure Python, no Home Assistant imports).

Anything malformed is dropped or reset with a note instead of raising, so a
damaged storage file can never stop the integration (or HA) from starting.
"""

from __future__ import annotations

from typing import Any

from .const import (
    DEFAULT_COMPLETION_GRACE,
    DEFAULT_MAP_REFRESH,
    MAX_MAP_REFRESH,
    MIN_MAP_REFRESH,
    MODE_VACUUM,
    MODES,
)


def _is_str(v: Any) -> bool:
    return isinstance(v, str) and v != ""


def _num_or_none(v: Any) -> float | int | None:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def sanitize_data(raw: Any) -> tuple[dict, list[str]]:
    """Return (clean data, list of problems found)."""
    problems: list[str] = []
    data = raw if isinstance(raw, dict) else {}
    if raw is not None and not isinstance(raw, dict):
        problems.append("data file was not an object; starting empty")

    def clean_list(key: str, check) -> list[dict]:
        items = data.get(key)
        if items is None:
            return []
        if not isinstance(items, list):
            problems.append(f"{key}: not a list, reset")
            return []
        good = [i for i in items if isinstance(i, dict) and check(i)]
        if len(good) != len(items):
            problems.append(f"{key}: dropped {len(items) - len(good)} invalid entr(y/ies)")
        return good

    floors = clean_list("floors", lambda f: _is_str(f.get("id")) and isinstance(f.get("name"), str))
    for f in floors:
        f["level"] = _num_or_none(f.get("level"))

    rooms = clean_list("rooms", lambda r: _is_str(r.get("id")) and isinstance(r.get("name"), str))
    floor_ids = {f["id"] for f in floors}
    for i, r in enumerate(rooms):
        if r.get("floor_id") not in floor_ids:
            r["floor_id"] = None
        for key in ("icon", "image", "source_id"):
            if not isinstance(r.get(key), str):
                r[key] = None
        if _num_or_none(r.get("order")) is None:
            r["order"] = i

    robots = clean_list(
        "robots",
        lambda r: _is_str(r.get("id")) and _is_str(r.get("entity_id")) and _is_str(r.get("url")),
    )
    room_ids = {r["id"] for r in rooms}
    for r in robots:
        r.setdefault("name", r["entity_id"])
        for key in ("username", "password"):
            if not isinstance(r.get(key), str):
                r[key] = ""
        seg_map = r.get("segment_map")
        if not isinstance(seg_map, dict):
            seg_map = {}
        r["segment_map"] = {
            str(s): room for s, room in seg_map.items() if isinstance(room, str) and room in room_ids
        }
        r["reports_resumable"] = r.get("reports_resumable") is True
        cam = r.get("camera_entity")
        r["camera_entity"] = cam if isinstance(cam, str) and cam.startswith("camera.") else None

    sel = data.get("selection") if isinstance(data.get("selection"), dict) else {}
    selection = {
        "rooms": [x for x in sel.get("rooms", []) if x in room_ids] if isinstance(sel.get("rooms"), list) else [],
        "mode": sel.get("mode") if sel.get("mode") in MODES else MODE_VACUUM,
        "passes": sel.get("passes") if sel.get("passes") in (1, 2, 3) else 1,
    }

    last = data.get("last_used")
    if not (
        isinstance(last, dict)
        and isinstance(last.get("rooms"), list)
        and last.get("mode") in MODES
        and last.get("passes") in (1, 2, 3)
    ):
        last = None

    st = data.get("settings") if isinstance(data.get("settings"), dict) else {}
    grace = _num_or_none(st.get("completion_grace"))
    refresh = _num_or_none(st.get("map_refresh"))
    settings = {
        "notify_service": st.get("notify_service") if isinstance(st.get("notify_service"), str) else "",
        "completion_grace": grace if grace and 10 <= grace <= 3600 else DEFAULT_COMPLETION_GRACE,
        "map_refresh": (
            refresh if refresh and MIN_MAP_REFRESH <= refresh <= MAX_MAP_REFRESH else DEFAULT_MAP_REFRESH
        ),
    }

    jobs = data.get("jobs") if isinstance(data.get("jobs"), dict) else {}
    robot_ids = {r["id"] for r in robots}
    jobs = {k: v for k, v in jobs.items() if k in robot_ids and isinstance(v, dict)}

    return (
        {
            "floors": floors,
            "rooms": rooms,
            "robots": robots,
            "selection": selection,
            "last_used": last,
            "settings": settings,
            "jobs": jobs,
            "initialized": data.get("initialized") is True,
        },
        problems,
    )


def sanitize_history(raw: Any) -> tuple[dict[str, list[dict]], int]:
    """Return (clean history, number of dropped records)."""
    if not isinstance(raw, dict):
        return {}, 0
    dropped = 0
    out: dict[str, list[dict]] = {}
    for robot_id, records in raw.items():
        if not isinstance(records, list):
            continue
        good = []
        for rec in records:
            if (
                isinstance(rec, dict)
                and isinstance(rec.get("rooms"), list)
                and all(isinstance(x, str) for x in rec["rooms"])
                and rec.get("mode") in MODES
                and rec.get("passes") in (1, 2, 3)
                and _num_or_none(rec.get("duration")) is not None
                and rec["duration"] > 0
                and _num_or_none(rec.get("weight", 1)) is not None
                and 0 < rec.get("weight", 1) <= 1
            ):
                good.append(rec)
            else:
                dropped += 1
        out[str(robot_id)] = good
    return out, dropped
