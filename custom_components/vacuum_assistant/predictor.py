"""Duration prediction learned from completed cleaning runs.

Pure Python (no Home Assistant imports) so it can be unit tested directly.

Model, per robot and per mode::

    duration = overhead + f(passes) * sum(room_seconds[r] for r in rooms)
    f(passes) = 1 + k * (passes - 1)

``overhead`` and ``room_seconds`` are fitted by ridge regression pulled
towards priors (room area x default rate). Because the system is solved
jointly across all runs, rooms that were cleaned in different combinations
get separated ("intersecting" past selections). ``k`` (the pass multiplier)
is shared by all modes of a robot and chosen by grid search.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

ROOM_PRIOR_WEIGHT = 0.5  # a prior is worth half an observed run
OVERHEAD_PRIOR_WEIGHT = 1.0
MIN_ROOM_SECONDS = 20.0
MAX_RECORDS_PER_MODE = 40
K_GRID = [round(0.5 + 0.05 * i, 2) for i in range(15)]  # 0.50 .. 1.20


@dataclass
class RunRecord:
    """A successfully completed run."""

    rooms: list[str]
    mode: str
    passes: int
    duration: float  # active seconds (paused/stuck time excluded)
    ts: float = 0.0
    weight: float = 1.0  # < 1 for runs whose passes were guessed

    @classmethod
    def from_dict(cls, data: dict) -> "RunRecord":
        return cls(
            rooms=list(data["rooms"]),
            mode=data["mode"],
            passes=int(data.get("passes", 1)),
            duration=float(data["duration"]),
            ts=float(data.get("ts", 0.0)),
            weight=float(data.get("weight", 1.0)),
        )


@dataclass
class ModeModel:
    overhead: float
    rooms: dict[str, float]
    samples: int


@dataclass
class RobotModel:
    k: float
    modes: dict[str, ModeModel] = field(default_factory=dict)


def pass_factor(passes: int, k: float) -> float:
    return 1.0 + k * (max(1, passes) - 1)


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting (small dense systems)."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-12:
            continue
        m[col], m[pivot] = m[pivot], m[col]
        for r in range(col + 1, n):
            factor = m[r][col] / m[col][col]
            if factor:
                for c in range(col, n + 1):
                    m[r][c] -= factor * m[col][c]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        if abs(m[i][i]) < 1e-12:
            continue
        x[i] = (m[i][n] - sum(m[i][j] * x[j] for j in range(i + 1, n))) / m[i][i]
    return x


def _fit_mode(
    records: list[RunRecord],
    k: float,
    priors: dict[str, float],
    overhead_prior: float,
) -> tuple[ModeModel, float]:
    """Ridge fit of overhead + per-room seconds. Returns model and SSE."""
    room_ids = sorted({r for rec in records for r in rec.rooms} | set(priors))
    index = {rid: i + 1 for i, rid in enumerate(room_ids)}
    n = len(room_ids) + 1
    ata = [[0.0] * n for _ in range(n)]
    aty = [0.0] * n
    rows: list[tuple[list[float], float, float]] = []
    for rec in records:
        row = [0.0] * n
        row[0] = 1.0
        f = pass_factor(rec.passes, k)
        for rid in rec.rooms:
            row[index[rid]] += f
        w = rec.weight
        rows.append((row, rec.duration, w))
        for i in range(n):
            if row[i]:
                aty[i] += w * row[i] * rec.duration
                for j in range(n):
                    if row[j]:
                        ata[i][j] += w * row[i] * row[j]
    # ridge towards priors
    ata[0][0] += OVERHEAD_PRIOR_WEIGHT
    aty[0] += OVERHEAD_PRIOR_WEIGHT * overhead_prior
    for rid in room_ids:
        i = index[rid]
        prior = priors.get(rid)
        if prior is None:
            prior = sum(priors.values()) / len(priors) if priors else 600.0
        ata[i][i] += ROOM_PRIOR_WEIGHT
        aty[i] += ROOM_PRIOR_WEIGHT * prior
    theta = _solve(ata, aty)
    overhead = max(0.0, theta[0])
    rooms = {rid: max(MIN_ROOM_SECONDS, theta[index[rid]]) for rid in room_ids}
    sse = 0.0
    for row, y, w in rows:
        pred = overhead + sum(row[index[rid]] * rooms[rid] for rid in room_ids)
        sse += w * (pred - y) ** 2
    return ModeModel(overhead=overhead, rooms=rooms, samples=len(records)), sse


def fit_robot(
    records: Iterable[RunRecord],
    priors_by_mode: dict[str, dict[str, float]],
    overhead_prior: float,
    default_k: float,
) -> RobotModel:
    """Fit a model for one robot over all its modes."""
    by_mode: dict[str, list[RunRecord]] = {}
    for rec in sorted(records, key=lambda r: r.ts):
        by_mode.setdefault(rec.mode, []).append(rec)
    for mode in by_mode:
        by_mode[mode] = by_mode[mode][-MAX_RECORDS_PER_MODE:]

    has_multi_pass = any(r.passes > 1 for recs in by_mode.values() for r in recs)
    candidates = K_GRID if has_multi_pass else [default_k]

    best: RobotModel | None = None
    best_sse = float("inf")
    for k in candidates:
        model = RobotModel(k=k)
        total = 0.0
        for mode, recs in by_mode.items():
            mm, sse = _fit_mode(recs, k, priors_by_mode.get(mode, {}), overhead_prior)
            model.modes[mode] = mm
            total += sse
        if total < best_sse:
            best, best_sse = model, total
    assert best is not None
    return best


def estimate(
    model: RobotModel | None,
    rooms: list[str],
    mode: str,
    passes: int,
    priors: dict[str, float],
    overhead_prior: float,
    default_k: float,
) -> tuple[float, int]:
    """Estimate seconds for a run. Returns (seconds, matching samples)."""
    k = model.k if model else default_k
    mm = model.modes.get(mode) if model else None
    overhead = mm.overhead if mm else overhead_prior
    total = 0.0
    for rid in rooms:
        if mm and rid in mm.rooms:
            total += mm.rooms[rid]
        else:
            total += priors.get(rid, 600.0)
    return overhead + pass_factor(passes, k) * total, (mm.samples if mm else 0)


PASS_GUESS_TOLERANCE = 0.25  # best guess must predict the duration within 25 %
PASS_GUESS_MARGIN = 0.10  # ...and beat the runner-up by at least 10 points


def infer_passes(
    model: RobotModel | None,
    rooms: list[str],
    mode: str,
    duration: float,
    priors: dict[str, float],
    overhead_prior: float,
    default_k: float,
    max_passes: int = 3,
) -> int | None:
    """Guess how many passes a run made from its duration.

    Used for runs started outside Vacuum Assistant (Valetudo doesn't report
    the pass count). Returns None when no guess is clearly right.
    """
    if duration <= 0 or not rooms:
        return None
    errors = []
    for n in range(1, max_passes + 1):
        predicted, _ = estimate(model, rooms, mode, n, priors, overhead_prior, default_k)
        if predicted > 0:
            errors.append((abs(duration - predicted) / predicted, n))
    errors.sort()
    if not errors or errors[0][0] > PASS_GUESS_TOLERANCE:
        return None
    if len(errors) > 1 and errors[1][0] - errors[0][0] < PASS_GUESS_MARGIN:
        return None
    return errors[0][1]
