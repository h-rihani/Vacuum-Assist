"""Per-robot cleaning job tracking (pure Python state machine).

Phases:
    starting  - command sent, robot hasn't reported cleaning yet
    active    - cleaning / returning (dock trips mid-job count as active)
    paused    - paused by a user (time not counted)
    stuck     - robot in error state (time not counted)
    finishing - robot docked/idle; becomes "completed" after a grace period
                unless it resumes (e.g. it only went back to wash its mop)
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field

from .const import (
    MIN_AREA_RATIO_FOR_VALID,
    STATE_CLEANING,
    STATE_DOCKED,
    STATE_ERROR,
    STATE_IDLE,
    STATE_PAUSED,
    STATE_RETURNING,
)

COUNTING_PHASES = ("starting", "active", "finishing")

EVENT_STUCK = "stuck"
EVENT_UNSTUCK = "unstuck"
RESULT_COMPLETED = "completed"
RESULT_FAILED = "failed"


@dataclass
class Job:
    robot_id: str
    rooms: list[str]
    segments: list[str]
    requested_mode: str
    mode: str
    passes: int
    predicted: float
    expected_area_m2: float | None
    created_at: float
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    phase: str = "starting"
    phase_since: float = 0.0
    active_seconds: float = 0.0
    paused_seconds: float = 0.0
    stuck_seconds: float = 0.0
    seen_cleaning: bool = False
    end_candidate_at: float | None = None
    end_active_seconds: float | None = None
    area_m2: float | None = None
    invalid_reason: str | None = None

    def __post_init__(self) -> None:
        if not self.phase_since:
            self.phase_since = self.created_at

    # --- persistence --------------------------------------------------------
    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Job":
        return cls(**data)

    # --- time accounting ----------------------------------------------------
    def _set_phase(self, phase: str, now: float) -> None:
        if phase == self.phase:
            return
        elapsed = max(0.0, now - self.phase_since)
        if self.phase in COUNTING_PHASES:
            self.active_seconds += elapsed
        elif self.phase == "paused":
            self.paused_seconds += elapsed
        elif self.phase == "stuck":
            self.stuck_seconds += elapsed
        self.phase = phase
        self.phase_since = now

    def active_now(self, now: float) -> float:
        extra = max(0.0, now - self.phase_since) if self.phase in COUNTING_PHASES else 0.0
        return self.active_seconds + extra

    @property
    def duration(self) -> float | None:
        return self.end_active_seconds

    # --- transitions --------------------------------------------------------
    def on_state(self, state: str, now: float) -> str | None:
        """Feed a Home Assistant vacuum state. Returns an event, if any."""
        was_stuck = self.phase == "stuck"
        if state in (STATE_CLEANING, STATE_RETURNING):
            self.seen_cleaning = True
            self.end_candidate_at = None
            self.end_active_seconds = None
            self._set_phase("active", now)
            return EVENT_UNSTUCK if was_stuck else None
        if state == STATE_PAUSED:
            self._set_phase("paused", now)
            return EVENT_UNSTUCK if was_stuck else None
        if state == STATE_ERROR:
            self._set_phase("stuck", now)
            return None if was_stuck else EVENT_STUCK
        if state in (STATE_DOCKED, STATE_IDLE):
            if not self.seen_cleaning:
                return None  # command not picked up yet
            if was_stuck:
                self.invalid_reason = "ended while in error"
            if self.phase != "finishing":
                self._set_phase("finishing", now)
                self.end_candidate_at = now
                self.end_active_seconds = self.active_now(now)
            return EVENT_UNSTUCK if was_stuck else None
        return None  # unavailable / unknown: ignore

    def tick(self, now: float, grace: float, start_timeout: float) -> str | None:
        if self.phase == "starting" and now - self.created_at > start_timeout:
            self.invalid_reason = "robot never started"
            return RESULT_FAILED
        if (
            self.phase == "finishing"
            and self.end_candidate_at is not None
            and now - self.end_candidate_at >= grace
        ):
            return RESULT_COMPLETED
        return None

    def update_area(self, area_m2: float | None) -> None:
        if area_m2 is None:
            return
        self.area_m2 = max(self.area_m2 or 0.0, area_m2)

    def is_valid(self) -> bool:
        if self.invalid_reason or self.duration is None:
            return False
        if self.expected_area_m2 and self.area_m2 is not None:
            return self.area_m2 >= MIN_AREA_RATIO_FOR_VALID * self.expected_area_m2
        return True

    # --- estimation ---------------------------------------------------------
    def progress(self) -> float | None:
        if not self.expected_area_m2 or self.area_m2 is None:
            return None
        return max(0.0, min(0.99, self.area_m2 / self.expected_area_m2))

    def remaining(self, now: float) -> float:
        active = self.active_now(now)
        base = self.predicted - active
        p = self.progress()
        if p is not None and p >= 0.1 and active > 0:
            eta_area = active * (1 - p) / p
            w = min(p, 0.8)
            base = w * eta_area + (1 - w) * base
        if self.phase == "finishing":
            return 0.0
        return max(0.0, base)

    def public(self, now: float) -> dict:
        return {
            "id": self.id,
            "robot_id": self.robot_id,
            "rooms": self.rooms,
            "mode": self.mode,
            "requested_mode": self.requested_mode,
            "passes": self.passes,
            "phase": self.phase,
            "predicted": round(self.predicted),
            "active_seconds": round(self.active_now(now)),
            "remaining": round(self.remaining(now)),
            "progress": self.progress(),
            "area_m2": self.area_m2,
            "started_at": self.created_at,
            "as_of": now,
        }
