"""Turn a Valetudo map into a compact structure for the frontend.

Pure Python (no Home Assistant imports).

Output pixel runs are flat lists ``[x, y, length, x, y, length, ...]`` in map
pixel coordinates (horizontal runs).
"""

from __future__ import annotations


def pixels_to_runs(pixels: list[int]) -> list[int]:
    """Convert legacy flat ``[x, y, x, y, ...]`` pixels into horizontal runs."""
    points = sorted(
        ((pixels[i + 1], pixels[i]) for i in range(0, len(pixels) - 1, 2))
    )  # (y, x)
    runs: list[int] = []
    cur_x = cur_y = length = None
    for y, x in points:
        if cur_y == y and cur_x is not None and length is not None and x == cur_x + length:
            length += 1
            continue
        if cur_x is not None:
            runs += [cur_x, cur_y, length]
        cur_x, cur_y, length = x, y, 1
    if cur_x is not None:
        runs += [cur_x, cur_y, length]
    return runs


def layer_runs(layer: dict) -> list[int]:
    if layer.get("compressedPixels"):
        return list(layer["compressedPixels"])
    return pixels_to_runs(layer.get("pixels") or [])


def _bounds_from_runs(runs: list[int]) -> tuple[int, int, int, int] | None:
    if not runs:
        return None
    xs0 = runs[0::3]
    ys = runs[1::3]
    lens = runs[2::3]
    return (
        min(xs0),
        min(ys),
        max(x + n - 1 for x, n in zip(xs0, lens)),
        max(ys),
    )


def normalize_map(raw: dict) -> dict:
    """Simplify a Valetudo ``/robot/state/map`` payload."""
    pixel_size = raw.get("pixelSize") or 5
    floor: list[int] = []
    walls: list[int] = []
    segments: list[dict] = []
    bounds = [10**9, 10**9, -(10**9), -(10**9)]

    for layer in raw.get("layers") or []:
        runs = layer_runs(layer)
        b = _bounds_from_runs(runs)
        if b:
            bounds = [min(bounds[0], b[0]), min(bounds[1], b[1]),
                      max(bounds[2], b[2]), max(bounds[3], b[3])]
        ltype = layer.get("type")
        if ltype == "floor":
            floor += runs
        elif ltype == "wall":
            walls += runs
        elif ltype == "segment":
            meta = layer.get("metaData") or {}
            dims = layer.get("dimensions") or {}
            if b:
                cx = (dims.get("x") or {}).get("mid", (b[0] + b[2]) / 2)
                cy = (dims.get("y") or {}).get("mid", (b[1] + b[3]) / 2)
            else:
                cx = cy = 0
            area_cm2 = meta.get("area")
            if area_cm2 is None:
                area_cm2 = sum(runs[2::3]) * pixel_size * pixel_size
            segments.append(
                {
                    "id": str(meta.get("segmentId")),
                    "name": meta.get("name") or f"Segment {meta.get('segmentId')}",
                    "runs": runs,
                    "cx": cx,
                    "cy": cy,
                    "area_m2": round(area_cm2 / 10000, 2),
                }
            )

    robot = charger = None
    for ent in raw.get("entities") or []:
        pts = ent.get("points") or []
        if len(pts) < 2:
            continue
        pos = {"x": pts[0] / pixel_size, "y": pts[1] / pixel_size}
        if ent.get("type") == "robot_position":
            robot = {**pos, "angle": (ent.get("metaData") or {}).get("angle", 0)}
        elif ent.get("type") == "charger_location":
            charger = pos

    if bounds[0] > bounds[2]:
        bounds = [0, 0, 1, 1]
    return {
        "pixel_size": pixel_size,
        "bounds": bounds,
        "floor": floor,
        "walls": walls,
        "segments": segments,
        "robot": robot,
        "charger": charger,
    }


def segment_areas(raw: dict) -> dict[str, float]:
    """Segment id -> area in m2."""
    return {s["id"]: s["area_m2"] for s in normalize_map(raw)["segments"]}
