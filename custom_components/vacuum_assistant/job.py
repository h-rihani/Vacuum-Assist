"""Per-robot cleaning job tracking (pure Python state machine).

Phases:
    starting  - command sent, robot hasn't reported cleaning yet
    active    - cleaning / returning
    washing   - docked mid-task while the dock washes the mop (counted)
    paused    - paused by a user (not counted)
    stuck     - robot in error state (not counted); notified after 30 s. Minor
                errors such as "Low battery" are not stuck. Once cleared, the
                job waits (paused) and continues as the same run when the
                robot cleans again
    charging  - docked mid-task to recharge, will resume (not counted)
    finishing - docked and done; becomes "completed" after a confirmation delay

How "docked" is interpreted:
  * Robots that report Valetudo's RESUMABLE status flag (e.g. Roborock) are
    trusted: docked + resumable = charging (or washing if the dock is busy),
    docked without the flag = finished.
  * Other robots (flag unknown) use a heuristic: docking with a low battery
    or with too little of the expected area cleaned means charging,
    otherwise the job finishes after a grace period.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field, fields

from .const import (
    MIN_AREA_RATIO_FOR_VALID,
    STATE_CLEANING,
    STATE_DOCKED,
    STATE_ERROR,
    STATE_IDLE,
    STATE_PAUSED,
    STATE_RETURNING,
)

COUNTING_PHASES = ("starting", "active", "washing", "finishing")

EVENT_STUCK = "stuck"
EVENT_UNSTUCK = "unstuck"
RESULT_COMPLETED = "completed"
RESULT_FAILED = "failed"

FLAG_CONFIRM_SECONDS = 20  # docked without RESUMABLE: confirm briefly, then done
LOW_BATTERY = 30  # % at docking: below this, assume a recharge (heuristic)
INCOMPLETE_AREA_RATIO = 0.85  # cleaned/expected below this: assume a recharge
FULL_CHARGE_WAIT = 600  # heuristic charging: full battery this long = finished
MAX_CHARGING_SECONDS = 8 * 3600  # give up on a job charging longer than this
STUCK_NOTIFY_SECONDS = 30  # notify only if the error lasts (ignores short blips)
MINOR_ERROR_LEVELS = ("info", "none")  # e.g. Valetudo's "Low battery" (level info)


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
    charging_seconds: float = 0.0
    seen_cleaning: bool = False
    end_candidate_at: float | None = None
    end_active_seconds: float | None = None
    confirm_after: float | None = None  # None = use the configured grace
    charging_by_heuristic: bool = False
    full_since: float | None = None
    area_m2: float | None = None
    invalid_reason: str | None = None
    # runs started outside Vacuum Assistant (e.g. from Valetudo's UI)
    source: str = "vacuum_assistant"  # or "valetudo"
    kind: str = "segment"  # segment | full | zone (zone/spot: rooms unknown)
    learnable: bool = True  # may be recorded in the history
    passes_guessed: bool = False
    pass_area_m2: float | None = None  # area of one pass, for live pass bumps
    error_pending: bool = False  # hit an error; cleared once it cleans again
    stuck_notified: bool = False
    stats_time: float | None = None  # Valetudo current-statistics time, to spot restarts

    def __post_init__(self) -> None:
        if not self.phase_since:
            self.phase_since = self.created_at

    # --- persistence --------------------------------------------------------
    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Job":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})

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
        elif self.phase == "charging":
            self.charging_seconds += elapsed
        self.phase = phase
        self.phase_since = now
        if phase != "finishing":
            self.end_candidate_at = None
            self.end_active_seconds = None
        if phase != "charging":
            self.charging_by_heuristic = False
            self.full_since = None

    def active_now(self, now: float) -> float:
        extra = max(0.0, now - self.phase_since) if self.phase in COUNTING_PHASES else 0.0
        return self.active_seconds + extra

    @property
    def duration(self) -> float | None:
        return self.end_active_seconds

    def _finish(self, now: float, confirm_after: float | None) -> None:
        if self.phase != "finishing":
            self._set_phase("finishing", now)
            self.end_candidate_at = now
            self.end_active_seconds = self.active_seconds
        self.confirm_after = confirm_after

    # --- transitions --------------------------------------------------------
    def on_state(
        self,
        state: str,
        now: float,
        *,
        resumable: bool | None = None,
        dock_busy: bool = False,
        battery: float | None = None,
        error: dict | None = None,
    ) -> str | None:
        """Feed the robot status. Returns an event, if any.

        resumable: True/False when the robot reports Valetudo's RESUMABLE flag,
                   None when it is unknown for this robot.
        dock_busy: the dock is washing the mop.
        error: Valetudo's error ({level, subsystem, message}) when state is error;
               minor ones (e.g. "Low battery") never count as stuck.
        """
        unstuck = None
        if self.phase == "stuck" and state != STATE_ERROR:
            unstuck = EVENT_UNSTUCK if self.stuck_notified else None
            self.stuck_notified = False

        if state == STATE_ERROR and self._is_minor_error(error, battery):
            # low battery & co.: the robot handles it (usually by recharging)
            low_power = (error or {}).get("subsystem") == "power" or (
                battery is not None and battery <= LOW_BATTERY
            )
            self._set_phase("charging" if low_power else "paused", now)
            if low_power:
                self.charging_by_heuristic = True  # ends if it sits fully charged
                self.full_since = (self.full_since or now) if (battery or 0) >= 100 else None
            return unstuck
        if state in (STATE_CLEANING, STATE_RETURNING):
            self.seen_cleaning = True
            if state == STATE_CLEANING:
                self.error_pending = False  # recovered and resumed: same run
            self._set_phase("active", now)
            return unstuck
        if state == STATE_PAUSED:
            self._set_phase("paused", now)
            return unstuck
        if state == STATE_ERROR:
            self._set_phase("stuck", now)
            self.error_pending = True
            if not self.stuck_notified and now - self.phase_since >= STUCK_NOTIFY_SECONDS:
                self.stuck_notified = True
                return EVENT_STUCK
            return None
        if state == STATE_IDLE and self.error_pending:
            # error cleared but not resumed yet: wait for the user (timer paused)
            self._set_phase("paused", now)
            return unstuck
        if state not in (STATE_DOCKED, STATE_IDLE):
            return None  # unavailable / unknown: ignore
        if not self.seen_cleaning:
            return None  # command not picked up yet

        if dock_busy and resumable is not False:
            self._set_phase("washing", now)
        elif resumable is True:
            self._set_phase("charging", now)
        elif resumable is False:
            self._finish(now, FLAG_CONFIRM_SECONDS)
        elif self.phase == "charging":
            pass  # heuristic already decided; don't flip as the battery rises
        elif self.phase != "finishing" and self._looks_like_recharge(battery):
            self._set_phase("charging", now)
            self.charging_by_heuristic = True
        else:
            self._finish(now, None)

        if self.phase == "charging" and self.charging_by_heuristic:
            if battery is not None and battery >= 100:
                self.full_since = self.full_since or now
            else:
                self.full_since = None
        return unstuck

    @staticmethod
    def _is_minor_error(error: dict | None, battery: float | None) -> bool:
        if error:
            return error.get("level") in MINOR_ERROR_LEVELS
        # no details (e.g. HA state only): a low battery explains the error
        return battery is not None and battery <= LOW_BATTERY

    def _looks_like_recharge(self, battery: float | None) -> bool:
        if battery is not None and battery <= LOW_BATTERY:
            return True
        p = self.progress()
        return p is not None and p < INCOMPLETE_AREA_RATIO

    def tick(self, now: float, grace: float, start_timeout: float) -> str | None:
        if self.phase == "starting" and now - self.created_at > start_timeout:
            self.invalid_reason = "robot never started"
            return RESULT_FAILED
        if self.phase == "charging":
            if now - self.phase_since > MAX_CHARGING_SECONDS:
                self.invalid_reason = "charging for too long"
                return RESULT_FAILED
            if self.full_since is not None and now - self.full_since >= FULL_CHARGE_WAIT:
                # fully charged and still docked: it was actually done
                self._finish(now, 0)
                return RESULT_COMPLETED
        if (
            self.phase == "finishing"
            and self.end_candidate_at is not None
            and now - self.end_candidate_at
            >= (self.confirm_after if self.confirm_after is not None else grace)
        ):
            return RESULT_COMPLETED
        return None

    def update_area(self, area_m2: float | None) -> None:
        if area_m2 is None:
            return
        self.area_m2 = max(self.area_m2 or 0.0, area_m2)

    def is_valid(self) -> bool:
        if self.error_pending and not self.invalid_reason:
            self.invalid_reason = "ended after an error without resuming"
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

    def remaining(self, now: float) -> float | None:
        if self.predicted <= 0:
            return None  # nothing to estimate (e.g. zone clean started in Valetudo)
        if self.phase == "finishing":
            return 0.0
        active = self.active_now(now)
        base = self.predicted - active
        p = self.progress()
        if p is not None and p >= 0.1 and active > 0:
            eta_area = active * (1 - p) / p
            w = min(p, 0.8)
            base = w * eta_area + (1 - w) * base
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
            "remaining": None if (r := self.remaining(now)) is None else round(r),
            "progress": self.progress(),
            "area_m2": self.area_m2,
            "started_at": self.created_at,
            "as_of": now,
            "source": self.source,
            "kind": self.kind,
            "passes_guessed": self.passes_guessed,
        }
