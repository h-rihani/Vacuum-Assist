"""Core state for Vacuum Assistant: rooms, robots, mapping, jobs, predictions."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Callable

from homeassistant.components import persistent_notification
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store

from . import predictor
from .const import (
    DEFAULT_COMPLETION_GRACE,
    DEFAULT_MAP_REFRESH,
    DEFAULT_OVERHEAD_SECONDS,
    DEFAULT_PASS_FACTOR,
    DEFAULT_RATE_S_PER_M2,
    DEFAULT_ROOM_SECONDS,
    DOMAIN,
    MODE_FALLBACKS,
    MODE_VACUUM,
    MODE_VACUUM_THEN_MOP,
    MODES,
    POLL_INTERVAL,
    REFRESH_INTERVAL,
    ROOM_ICON_PRESETS,
    START_TIMEOUT,
    STATE_CLEANING,
    STATE_ERROR,
    STATE_PAUSED,
    STATE_RETURNING,
    STORAGE_KEY_DATA,
    STORAGE_KEY_HISTORY,
    STORAGE_VERSION,
    guess_icon,
)
from .job import EVENT_STUCK, EVENT_UNSTUCK, RESULT_COMPLETED, RESULT_FAILED, Job
from .map_utils import normalize_map
from .sanitize import sanitize_data, sanitize_history
from .valetudo import (
    CAP_CURRENT_STATS,
    CAP_OPERATION_MODE,
    CAP_SEGMENTS,
    CAP_TOTAL_STATS,
    ValetudoClient,
    DOCK_WASHING_STATES,
    FLAG_RESUMABLE,
    VALETUDO_TO_HA_STATE,
    ValetudoError,
    parse_attributes,
    stat_value,
)

_LOGGER = logging.getLogger(__name__)

BUSY_STATES = (STATE_CLEANING, STATE_RETURNING, STATE_PAUSED, STATE_ERROR)
STATUS_TIMEOUT = 5  # seconds, for the frequent status polls
MAX_HISTORY_PER_ROBOT = 200


def _new_id() -> str:
    return uuid.uuid4().hex[:10]


@dataclass
class RobotRuntime:
    """Live, non-persisted info about a robot."""

    client: ValetudoClient
    online: bool = False
    model: str | None = None
    capabilities: set[str] = field(default_factory=set)
    modes: list[str] = field(default_factory=list)
    segments: dict[str, dict] = field(default_factory=dict)  # id -> {name, area_m2}
    max_iterations: int = 3
    custom_order: bool = False
    last_error: str | None = None


class VacuumAssistantManager:
    """Owns all persistent data and runtime behaviour."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store = Store(hass, STORAGE_VERSION, STORAGE_KEY_DATA)
        self._history_store = Store(hass, STORAGE_VERSION, STORAGE_KEY_HISTORY)
        self.data: dict[str, Any] = {}
        self.history: dict[str, list[dict]] = {}
        self.runtime: dict[str, RobotRuntime] = {}
        self.jobs: dict[str, Job] = {}
        self.models: dict[str, predictor.RobotModel] = {}
        self._listeners: set[Callable[[dict], None]] = set()
        self._unsubs: list[Callable[[], None]] = []
        self._state_unsub: Callable[[], None] | None = None
        self._last_refresh = 0.0
        self._refit_running: set[str] = set()
        self._refit_dirty: set[str] = set()
        self._tick_running = False
        self._sync_locks: dict[str, asyncio.Lock] = {}

    # ======================================================================
    # lifecycle
    # ======================================================================
    async def async_load(self) -> None:
        self.data, problems = sanitize_data(await self._store.async_load())
        for problem in problems:
            _LOGGER.warning("Stored data: %s", problem)
        self.history, dropped = sanitize_history(await self._history_store.async_load())
        if dropped:
            _LOGGER.warning("Stored history: dropped %s invalid run record(s)", dropped)

        if not self.data["initialized"]:
            self.import_from_ha()
            self.data["initialized"] = True
            self._save()

        for rid, jd in self.data["jobs"].items():
            try:
                job = Job.from_dict(jd)
                if not isinstance(job.rooms, list) or not isinstance(job.created_at, (int, float)):
                    raise TypeError("bad field types")
                self.jobs[rid] = job
            except (TypeError, ValueError) as err:
                _LOGGER.warning("Dropping unreadable stored job for %s: %s", rid, err)

        for robot in self.data["robots"]:
            self._make_runtime(robot)
        for robot in self.data["robots"]:
            self._schedule_refit(robot["id"])

    async def async_run(self) -> None:
        self._track_entities()
        self._unsubs.append(
            async_track_time_interval(self.hass, self._async_tick, timedelta(seconds=POLL_INTERVAL))
        )
        await self.async_refresh_robots()

    async def async_unload(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._state_unsub:
            self._state_unsub()
            self._state_unsub = None
        await self._store.async_save(self._data_to_save())

    def _data_to_save(self) -> dict:
        self.data["jobs"] = {rid: job.to_dict() for rid, job in self.jobs.items()}
        return self.data

    def _save(self) -> None:
        self._store.async_delay_save(self._data_to_save, 2)

    def _save_history(self) -> None:
        self._history_store.async_delay_save(lambda: self.history, 5)

    # ======================================================================
    # listeners (card / panel subscriptions)
    # ======================================================================
    @callback
    def add_listener(self, cb: Callable[[dict], None]) -> Callable[[], None]:
        self._listeners.add(cb)

        def _remove() -> None:
            self._listeners.discard(cb)

        return _remove

    @callback
    def notify(self) -> None:
        if not self._listeners:
            return
        state = self.public_state()
        for cb in list(self._listeners):
            try:
                cb(state)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Listener failed")

    # ======================================================================
    # floors & rooms (integration-owned; HA areas are never modified)
    # ======================================================================
    def import_from_ha(self) -> int:
        """Copy HA floors/areas into the integration (adds missing ones only)."""
        added = 0
        floors = self.data["floors"]
        known_floor_src = {f.get("source_id") for f in floors}
        for floor in fr.async_get(self.hass).async_list_floors():
            if floor.floor_id in known_floor_src:
                continue
            floors.append(
                {
                    "id": _new_id(),
                    "source_id": floor.floor_id,
                    "name": floor.name,
                    "level": floor.level,
                }
            )
            added += 1
        floor_by_src = {f.get("source_id"): f["id"] for f in floors}
        known_area_src = {r.get("source_id") for r in self.data["rooms"]}
        for area in ar.async_get(self.hass).async_list_areas():
            if area.id in known_area_src:
                continue
            self.data["rooms"].append(
                {
                    "id": _new_id(),
                    "source_id": area.id,
                    "name": area.name,
                    "floor_id": floor_by_src.get(area.floor_id),
                    "icon": area.icon or guess_icon(area.name),
                    "image": None,
                    "order": len(self.data["rooms"]),
                }
            )
            added += 1
        return added

    def room(self, room_id: str) -> dict | None:
        return next((r for r in self.data["rooms"] if r["id"] == room_id), None)

    def save_room(self, room: dict) -> dict:
        existing = self.room(room["id"]) if room.get("id") else None
        if existing is None:
            existing = {
                "id": _new_id(),
                "source_id": None,
                "name": "New room",
                "floor_id": None,
                "icon": None,
                "image": None,
                "order": len(self.data["rooms"]),
            }
            self.data["rooms"].append(existing)
        for key in ("name", "floor_id", "icon", "image", "order"):
            if key in room:
                existing[key] = room[key]
        if not existing.get("icon") and not existing.get("image"):
            existing["icon"] = guess_icon(existing["name"])
        self._changed()
        return existing

    def delete_room(self, room_id: str) -> None:
        self.data["rooms"] = [r for r in self.data["rooms"] if r["id"] != room_id]
        for robot in self.data["robots"]:
            robot["segment_map"] = {
                s: r for s, r in robot["segment_map"].items() if r != room_id
            }
        sel = self.data["selection"]
        sel["rooms"] = [r for r in sel["rooms"] if r != room_id]
        self._changed()

    def save_floor(self, floor: dict) -> dict:
        existing = next((f for f in self.data["floors"] if f["id"] == floor.get("id")), None)
        if existing is None:
            existing = {"id": _new_id(), "source_id": None, "name": "New floor", "level": None}
            self.data["floors"].append(existing)
        for key in ("name", "level"):
            if key in floor:
                existing[key] = floor[key]
        self._changed()
        return existing

    def delete_floor(self, floor_id: str) -> None:
        self.data["floors"] = [f for f in self.data["floors"] if f["id"] != floor_id]
        for room in self.data["rooms"]:
            if room.get("floor_id") == floor_id:
                room["floor_id"] = None
        self._changed()

    def room_robot(self, room_id: str) -> str | None:
        """The robot that owns a room (rooms are never shared)."""
        for robot in self.data["robots"]:
            if room_id in robot["segment_map"].values():
                return robot["id"]
        return None

    def room_segments(self, robot_id: str, room_id: str) -> list[str]:
        robot = self.robot(robot_id)
        if not robot:
            return []
        return [s for s, r in robot["segment_map"].items() if r == room_id]

    def room_area(self, robot_id: str, room_id: str) -> float | None:
        rt = self.runtime.get(robot_id)
        if not rt:
            return None
        areas = [
            rt.segments.get(s, {}).get("area_m2")
            for s in self.room_segments(robot_id, room_id)
        ]
        areas = [a for a in areas if a]
        return sum(areas) if areas else None

    # ======================================================================
    # robots & mapping
    # ======================================================================
    def robot(self, robot_id: str) -> dict | None:
        return next((r for r in self.data["robots"] if r["id"] == robot_id), None)

    def _make_runtime(self, robot: dict) -> RobotRuntime:
        client = ValetudoClient(
            async_get_clientsession(self.hass),
            robot["url"],
            robot.get("username") or None,
            robot.get("password") or None,
        )
        rt = RobotRuntime(client=client)
        self.runtime[robot["id"]] = rt
        return rt

    async def async_add_robot(
        self, entity_id: str, url: str, username: str | None, password: str | None, name: str
    ) -> dict:
        if any(r["entity_id"] == entity_id for r in self.data["robots"]):
            raise HomeAssistantError(f"{entity_id} is already configured")
        robot = {
            "id": _new_id(),
            "entity_id": entity_id,
            "name": name,
            "url": url,
            "username": username or "",
            "password": password or "",
            "segment_map": {},
        }
        self.data["robots"].append(robot)
        self._make_runtime(robot)
        await self._async_refresh_robot(robot)
        self._track_entities()
        self._changed()
        return robot

    def set_robot_alias(self, robot_id: str, alias: str | None) -> str:
        """Rename a robot (the name shown on the card, panel and alerts).

        An empty alias falls back to the Home Assistant entity name."""
        robot = self.robot(robot_id)
        if robot is None:
            raise HomeAssistantError("Unknown robot")
        alias = (alias or "").strip()
        if not alias:
            state = self.hass.states.get(robot["entity_id"])
            alias = state.name if state else robot["entity_id"]
        robot["name"] = alias
        self._changed()
        return alias

    def remove_robot(self, robot_id: str) -> None:
        self.data["robots"] = [r for r in self.data["robots"] if r["id"] != robot_id]
        self.runtime.pop(robot_id, None)
        self._sync_locks.pop(robot_id, None)
        self.jobs.pop(robot_id, None)
        self.models.pop(robot_id, None)
        self.history.pop(robot_id, None)
        self._save_history()
        self._track_entities()
        self._changed()

    def set_mapping(self, robot_id: str, segment_id: str, target: str | None) -> str | None:
        """Map a segment to a room.

        target: a room id, None (unassigned) or "__new__" (create an
        integration-only room named after the segment). Returns the room id.
        """
        robot = self.robot(robot_id)
        if robot is None:
            raise HomeAssistantError("Unknown robot")
        segment_id = str(segment_id)
        if target == "__new__":
            seg = self.runtime[robot_id].segments.get(segment_id, {})
            name = seg.get("name") or f"Segment {segment_id}"
            target = self.save_room({"name": name})["id"]
        if target:
            if self.room(target) is None:
                raise HomeAssistantError("Unknown room")
            owner = self.room_robot(target)
            if owner and owner != robot_id:
                owner_name = self.robot(owner)["name"]
                raise HomeAssistantError(
                    f"Room is already cleaned by {owner_name}; rooms can't be shared"
                )
            robot["segment_map"][segment_id] = target
        else:
            robot["segment_map"].pop(segment_id, None)
        self._schedule_refit(robot_id)
        self._changed()
        return target

    async def async_refresh_robots(self) -> None:
        self._last_refresh = time.time()
        await asyncio.gather(
            *(self._async_refresh_robot(r) for r in self.data["robots"]),
            return_exceptions=True,
        )
        for robot in self.data["robots"]:
            self._schedule_refit(robot["id"])
        self.notify()

    async def _async_refresh_robot(self, robot: dict) -> None:
        rt = self.runtime.get(robot["id"]) or self._make_runtime(robot)
        client = rt.client
        try:
            info = await client.robot_info()
            rt.model = " ".join(
                x for x in (info.get("manufacturer"), info.get("modelName")) if x
            ) or None
            if str(info.get("implementation") or "").startswith("Roborock"):
                robot["reports_resumable"] = True  # Valetudo sets RESUMABLE for Roborock
            rt.capabilities = set(await client.capabilities())
            if CAP_OPERATION_MODE in rt.capabilities:
                rt.modes = [m for m in await client.modes() if m in MODES]
            else:
                rt.modes = []
            segments: dict[str, dict] = {}
            if CAP_SEGMENTS in rt.capabilities:
                for seg in await client.segments():
                    segments[str(seg["id"])] = {"name": seg.get("name") or f"Segment {seg['id']}"}
                try:
                    props = await client.segment_properties()
                    rt.max_iterations = int(
                        (props.get("iterationCount") or {}).get("max", 1)
                    )
                    rt.custom_order = bool(props.get("customOrderSupport"))
                except ValetudoError:
                    pass
            try:
                raw_map = await client.map()
                normalized = await self.hass.async_add_executor_job(normalize_map, raw_map)
                for seg in normalized["segments"]:
                    segments.setdefault(seg["id"], {"name": seg["name"]})["area_m2"] = seg[
                        "area_m2"
                    ]
            except (ValetudoError, ValueError, TypeError, KeyError) as err:
                _LOGGER.debug("Map fetch failed for %s: %s", robot["name"], err)
            rt.segments = segments
            rt.online = True
            rt.last_error = None
        except ValetudoError as err:
            rt.online = False
            rt.last_error = str(err)
            _LOGGER.warning("Valetudo robot %s unreachable: %s", robot["name"], err)

    # ======================================================================
    # selection (shared live across devices)
    # ======================================================================
    def set_selection(
        self, rooms: list[str] | None = None, mode: str | None = None, passes: int | None = None
    ) -> None:
        sel = self.data["selection"]
        if rooms is not None:
            valid = {r["id"] for r in self.data["rooms"]}
            sel["rooms"] = [r for r in dict.fromkeys(rooms) if r in valid]
        if mode is not None:
            if mode not in MODES:
                raise HomeAssistantError(f"Unknown mode {mode}")
            sel["mode"] = mode
        if passes is not None:
            sel["passes"] = max(1, min(int(passes), 3))
        self._changed()

    def use_last(self) -> None:
        last = self.data.get("last_used")
        if not last:
            raise HomeAssistantError("No previous job")
        self.set_selection(last["rooms"], last["mode"], last["passes"])

    def robot_busy(self, robot_id: str) -> bool:
        if robot_id in self.jobs:
            return True
        robot = self.robot(robot_id)
        state = self.hass.states.get(robot["entity_id"]) if robot else None
        return bool(state and state.state in BUSY_STATES)

    def effective_mode(self, robot_id: str, mode: str) -> str:
        rt = self.runtime.get(robot_id)
        if not rt or not rt.modes:
            return mode  # robot has no mode control: assume it does what's asked
        for candidate in MODE_FALLBACKS.get(mode, [mode]):
            if candidate in rt.modes:
                return candidate
        return rt.modes[0]

    def plan(self, rooms: list[str], mode: str, passes: int) -> dict[str, dict]:
        """Split a selection into per-robot plans with estimates."""
        plans: dict[str, dict] = {}
        for room_id in rooms:
            robot_id = self.room_robot(room_id)
            if robot_id is None:
                continue
            plans.setdefault(robot_id, {"rooms": []})["rooms"].append(room_id)
        for robot_id, plan in plans.items():
            rt = self.runtime.get(robot_id)
            eff_mode = self.effective_mode(robot_id, mode)
            eff_passes = max(1, min(passes, rt.max_iterations if rt else passes))
            seconds, samples = predictor.estimate(
                self.models.get(robot_id),
                plan["rooms"],
                eff_mode,
                eff_passes,
                self._priors(robot_id, eff_mode),
                DEFAULT_OVERHEAD_SECONDS,
                DEFAULT_PASS_FACTOR,
            )
            plan.update(
                mode=eff_mode,
                passes=eff_passes,
                seconds=round(seconds),
                samples=samples,
                busy=self.robot_busy(robot_id),
            )
        return plans

    # ======================================================================
    # jobs
    # ======================================================================
    async def async_start_selection(
        self, rooms: list[str] | None = None, mode: str | None = None, passes: int | None = None
    ) -> list[str]:
        sel = self.data["selection"]
        rooms = rooms if rooms is not None else list(sel["rooms"])
        mode = mode or sel["mode"]
        passes = passes or sel["passes"]
        plans = {rid: p for rid, p in self.plan(rooms, mode, passes).items() if not p["busy"]}
        if not plans:
            raise HomeAssistantError("Nothing to clean (no rooms selected or robots busy)")

        started: list[str] = []
        errors: list[str] = []
        for robot_id, plan in plans.items():
            try:
                await self._async_start_robot(robot_id, plan, mode)
                started.append(robot_id)
            except (ValetudoError, HomeAssistantError) as err:
                errors.append(f"{self.robot(robot_id)['name']}: {err}")

        if started:
            self.data["last_used"] = {"rooms": rooms, "mode": mode, "passes": passes}
            sel["rooms"] = []
        self._changed()
        if errors:
            raise HomeAssistantError("; ".join(errors))
        return started

    async def _async_start_robot(self, robot_id: str, plan: dict, requested_mode: str) -> None:
        rt = self.runtime[robot_id]
        rooms = sorted(plan["rooms"], key=lambda r: (self.room(r) or {}).get("order", 0))
        segments = [s for room_id in rooms for s in self.room_segments(robot_id, room_id)]
        if not segments:
            raise HomeAssistantError("selected rooms have no segments")
        if rt.modes and plan["mode"] in rt.modes:
            await rt.client.set_mode(plan["mode"])
        await rt.client.clean_segments(segments, plan["passes"], rt.custom_order)

        areas = [self.room_area(robot_id, r) for r in rooms]
        expected = None
        if areas and all(areas):
            expected = sum(areas) * plan["passes"]
            if plan["mode"] == MODE_VACUUM_THEN_MOP:
                expected *= 2
        self.jobs[robot_id] = Job(
            robot_id=robot_id,
            rooms=rooms,
            segments=segments,
            requested_mode=requested_mode,
            mode=plan["mode"],
            passes=plan["passes"],
            predicted=float(plan["seconds"]),
            expected_area_m2=expected,
            created_at=time.time(),
        )

    async def async_control(self, action: str, robot_id: str | None = None) -> None:
        """action: pause | resume | stop (stop = cancel + return to dock)."""
        targets = [robot_id] if robot_id else list(self.jobs)
        if not targets:
            raise HomeAssistantError("No running job")
        errors = []
        for rid in targets:
            rt = self.runtime.get(rid)
            if rt is None:
                continue
            try:
                if action == "pause":
                    await rt.client.basic("pause")
                elif action == "resume":
                    await rt.client.basic("start")
                elif action == "stop":
                    try:
                        await rt.client.basic("stop")
                    except ValetudoError:
                        pass
                    await rt.client.basic("home")
                    self.jobs.pop(rid, None)  # cancelled runs are not recorded
                else:
                    raise HomeAssistantError(f"Unknown action {action}")
            except ValetudoError as err:
                errors.append(f"{self.robot(rid)['name']}: {err}")
        self._changed()
        if errors:
            raise HomeAssistantError("; ".join(errors))

    def _track_entities(self) -> None:
        if self._state_unsub:
            self._state_unsub()
            self._state_unsub = None
        entity_ids = [r["entity_id"] for r in self.data["robots"]]
        if entity_ids:
            self._state_unsub = async_track_state_change_event(
                self.hass, entity_ids, self._async_on_state
            )

    @callback
    def _async_on_state(self, event: Event) -> None:
        entity_id = event.data["entity_id"]
        new_state = event.data.get("new_state")
        old_state = event.data.get("old_state")
        robot = next((r for r in self.data["robots"] if r["entity_id"] == entity_id), None)
        if robot is None or new_state is None:
            return
        if robot["id"] in self.jobs and (old_state is None or old_state.state != new_state.state):
            self.hass.async_create_task(self._async_sync_job(robot["id"], notify=True))
        else:
            self.notify()

    async def _async_sync_job(self, robot_id: str, notify: bool = False) -> None:
        """Feed the job with the robot's real status.

        Valetudo's status flag (RESUMABLE), battery and dock status come from
        the REST API; the HA entity state is the fallback when it's unreachable.
        """
        # serialize per robot so an event-triggered sync and the tick never
        # interleave their reads and writes of the same job
        lock = self._sync_locks.setdefault(robot_id, asyncio.Lock())
        async with lock:
            await self._async_sync_job_locked(robot_id, notify)

    async def _async_sync_job_locked(self, robot_id: str, notify: bool) -> None:
        job = self.jobs.get(robot_id)
        robot = self.robot(robot_id)
        rt = self.runtime.get(robot_id)
        if job is None or robot is None or rt is None:
            return
        if CAP_CURRENT_STATS in rt.capabilities:
            try:
                area = stat_value(
                    await rt.client.current_stats(timeout=STATUS_TIMEOUT), "area"
                )
                if area is not None:
                    job.update_area(area / 10000)
            except ValetudoError:
                pass
        ha_state = self.hass.states.get(robot["entity_id"])
        state = ha_state.state if ha_state else None
        battery = ha_state.attributes.get("battery_level") if ha_state else None
        resumable: bool | None = None
        dock_busy = False
        try:
            status = parse_attributes(await rt.client.state_attributes(timeout=STATUS_TIMEOUT))
        except ValetudoError:
            status = None
        if status and status["value"]:
            state = VALETUDO_TO_HA_STATE.get(status["value"], status["value"])
            if status["flag"] == FLAG_RESUMABLE and not robot.get("reports_resumable"):
                robot["reports_resumable"] = True  # learned: this robot reports it
                self._save()
            if robot.get("reports_resumable"):
                resumable = status["flag"] == FLAG_RESUMABLE
            dock_busy = status["dock"] in DOCK_WASHING_STATES
            if status["battery"] is not None:
                battery = status["battery"]
        if job is not self.jobs.get(robot_id) or state is None:
            return  # job stopped/replaced while we were waiting on the robot
        ev = job.on_state(
            state, time.time(), resumable=resumable, dock_busy=dock_busy, battery=battery
        )
        if ev == EVENT_STUCK:
            self.hass.async_create_task(self._async_notify_stuck(robot, ha_state))
        elif ev == EVENT_UNSTUCK:
            persistent_notification.async_dismiss(self.hass, f"{DOMAIN}_stuck_{robot_id}")
        if notify:
            self._save()
            self.notify()

    async def _async_notify_stuck(self, robot: dict, state: Any) -> None:
        attrs = state.attributes if state is not None else {}
        error = attrs.get("error") or attrs.get("status") or ""
        message = f"{robot['name']} is stuck and needs help. {error}".strip()
        persistent_notification.async_create(
            self.hass, message, title="Vacuum Assistant", notification_id=f"{DOMAIN}_stuck_{robot['id']}"
        )
        service = (self.data["settings"].get("notify_service") or "").strip()
        if service:
            domain, _, name = service.partition(".")
            if not name:
                domain, name = "notify", domain
            try:
                await self.hass.services.async_call(
                    domain, name, {"title": "Vacuum Assistant", "message": message}
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Stuck notification via %s failed: %s", service, err)

    async def _async_tick(self, _now: Any = None) -> None:
        # The interval timer does not wait for us: never run two ticks at once
        # (a slow or offline robot would otherwise stack them up).
        if self._tick_running:
            return
        self._tick_running = True
        try:
            await self._async_tick_inner()
        except Exception:  # noqa: BLE001 - keep the timer alive whatever happens
            _LOGGER.exception("Periodic update failed")
        finally:
            self._tick_running = False

    async def _async_tick_inner(self) -> None:
        now = time.time()
        changed = False
        if now - self._last_refresh > REFRESH_INTERVAL and not self.jobs:
            await self.async_refresh_robots()
        grace = float(self.data["settings"].get("completion_grace", DEFAULT_COMPLETION_GRACE))
        jobs = list(self.jobs.items())
        # robots are polled in parallel; one slow robot doesn't delay the others
        await asyncio.gather(*(self._async_sync_job(rid) for rid, _ in jobs), return_exceptions=True)
        for robot_id, job in jobs:
            if self.jobs.get(robot_id) is not job:
                continue
            result = job.tick(time.time(), grace, START_TIMEOUT)
            if result == RESULT_COMPLETED:
                self._finish_job(job)
                changed = True
            elif result == RESULT_FAILED:
                _LOGGER.warning("Job for %s dropped: %s", robot_id, job.invalid_reason)
                self.jobs.pop(robot_id, None)
                changed = True
        if changed or self.jobs:
            self._save()
            self.notify()

    def _finish_job(self, job: Job) -> None:
        self.jobs.pop(job.robot_id, None)
        if not job.is_valid():
            _LOGGER.info(
                "Run on %s not recorded (%s)", job.robot_id, job.invalid_reason or "incomplete"
            )
            return
        records = self.history.setdefault(job.robot_id, [])
        records.append(
            {
                "ts": job.created_at,
                "rooms": job.rooms,
                "mode": job.mode,
                "passes": job.passes,
                "duration": round(job.duration or 0),
                "predicted": round(job.predicted),
                "area_m2": job.area_m2,
                "stuck_seconds": round(job.stuck_seconds),
                "paused_seconds": round(job.paused_seconds),
                "charging_seconds": round(job.charging_seconds),
            }
        )
        del records[:-MAX_HISTORY_PER_ROBOT]
        self._save_history()
        self._schedule_refit(job.robot_id)

    # ======================================================================
    # prediction
    # ======================================================================
    def _priors(self, robot_id: str, mode: str) -> dict[str, float]:
        rate = DEFAULT_RATE_S_PER_M2.get(mode, DEFAULT_RATE_S_PER_M2[MODE_VACUUM])
        robot = self.robot(robot_id)
        priors = {}
        for room_id in set((robot or {}).get("segment_map", {}).values()):
            area = self.room_area(robot_id, room_id)
            priors[room_id] = area * rate if area else DEFAULT_ROOM_SECONDS
        return priors

    def _schedule_refit(self, robot_id: str) -> None:
        """Refit a robot's prediction model in the executor (CPU-bound work
        must not run on HA's event loop). Calls made while a refit is running
        are coalesced into one more pass."""
        if robot_id in self._refit_running:
            self._refit_dirty.add(robot_id)
            return
        self._refit_running.add(robot_id)
        self.hass.async_create_background_task(
            self._async_refit(robot_id), f"{DOMAIN} refit {robot_id}"
        )

    async def _async_refit(self, robot_id: str) -> None:
        try:
            while True:
                self._refit_dirty.discard(robot_id)
                # inputs are built on the loop (fresh objects), so the executor
                # thread never touches shared state
                records = [predictor.RunRecord.from_dict(r) for r in self.history.get(robot_id, [])]
                modes = {r.mode for r in records} | set(MODES)
                priors = {m: self._priors(robot_id, m) for m in modes}
                model = await self.hass.async_add_executor_job(
                    predictor.fit_robot,
                    records,
                    priors,
                    DEFAULT_OVERHEAD_SECONDS,
                    DEFAULT_PASS_FACTOR,
                )
                if self.robot(robot_id) is not None:
                    self.models[robot_id] = model
                if robot_id not in self._refit_dirty:
                    break
        except Exception:  # noqa: BLE001 - never let a bad fit break the integration
            _LOGGER.exception("Prediction refit failed for %s", robot_id)
        finally:
            self._refit_running.discard(robot_id)
        self.notify()

    # ======================================================================
    # public views
    # ======================================================================
    def _changed(self) -> None:
        self._save()
        self.notify()

    def public_state(self) -> dict:
        now = time.time()
        sel = self.data["selection"]
        plans = self.plan(sel["rooms"], sel["mode"], sel["passes"])
        rooms = []
        for room in sorted(self.data["rooms"], key=lambda r: r.get("order", 0)):
            robot_id = self.room_robot(room["id"])
            if robot_id is None:
                continue  # not cleanable by any robot
            rooms.append(
                {
                    "id": room["id"],
                    "name": room["name"],
                    "floor_id": room.get("floor_id"),
                    "icon": room.get("icon"),
                    "image": room.get("image"),
                    "robot_id": robot_id,
                }
            )
        robots = []
        for robot in self.data["robots"]:
            rt = self.runtime.get(robot["id"])
            st = self.hass.states.get(robot["entity_id"])
            job = self.jobs.get(robot["id"])
            robots.append(
                {
                    "id": robot["id"],
                    "name": robot["name"],
                    "entity_id": robot["entity_id"],
                    "state": st.state if st else "unavailable",
                    "battery": st.attributes.get("battery_level") if st else None,
                    "online": bool(rt and rt.online),
                    "model": rt.model if rt else None,
                    "modes": rt.modes if rt else [],
                    "max_passes": rt.max_iterations if rt else 1,
                    "busy": self.robot_busy(robot["id"]),
                    "job": job.public(now) if job else None,
                }
            )
        total = max((p["seconds"] for p in plans.values()), default=0)
        return {
            "floors": sorted(
                self.data["floors"], key=lambda f: (f.get("level") is None, f.get("level") or 0)
            ),
            "rooms": rooms,
            "robots": robots,
            "selection": sel,
            "last_used": self.data.get("last_used"),
            "settings": {
                "map_refresh": self.data["settings"].get("map_refresh", DEFAULT_MAP_REFRESH)
            },
            "estimate": {"total": total, "robots": plans},
            "now": now,
        }

    def config_view(self) -> dict:
        robots = []
        for robot in self.data["robots"]:
            rt = self.runtime.get(robot["id"])
            robots.append(
                {
                    "id": robot["id"],
                    "name": robot["name"],
                    "entity_id": robot["entity_id"],
                    "url": robot["url"],
                    "online": bool(rt and rt.online),
                    "error": rt.last_error if rt else None,
                    "segments": [
                        {"id": sid, **seg, "room_id": robot["segment_map"].get(sid)}
                        for sid, seg in (rt.segments if rt else {}).items()
                    ],
                }
            )
        return {
            "floors": self.data["floors"],
            "rooms": [
                {**r, "robot_id": self.room_robot(r["id"])}
                for r in sorted(self.data["rooms"], key=lambda r: r.get("order", 0))
            ],
            "robots": robots,
            "icon_presets": ROOM_ICON_PRESETS,
            "settings": self.data["settings"],
        }

    async def async_map(self, robot_id: str) -> dict:
        rt = self.runtime.get(robot_id)
        robot = self.robot(robot_id)
        if not rt or not robot:
            raise HomeAssistantError("Unknown robot")
        try:
            raw_map = await rt.client.map()
            data = await self.hass.async_add_executor_job(normalize_map, raw_map)
        except ValetudoError as err:
            raise HomeAssistantError(str(err)) from err
        for seg in data["segments"]:
            room_id = robot["segment_map"].get(seg["id"])
            room = self.room(room_id) if room_id else None
            seg["room_id"] = room_id
            seg["room_name"] = room["name"] if room else None
        return data

    async def async_stats(self, robot_id: str) -> dict:
        rt = self.runtime.get(robot_id)
        if not rt:
            raise HomeAssistantError("Unknown robot")
        total = current = None
        try:
            if CAP_TOTAL_STATS in rt.capabilities:
                total = await rt.client.total_stats()
            if CAP_CURRENT_STATS in rt.capabilities:
                current = await rt.client.current_stats()
        except ValetudoError as err:
            _LOGGER.debug("Stats fetch failed: %s", err)
        names = {r["id"]: r["name"] for r in self.data["rooms"]}
        records = self.history.get(robot_id, [])
        model = self.models.get(robot_id)
        learned: dict[str, dict[str, int]] = {}
        sample_modes = {r["mode"] for r in records}
        if model:
            for mode, mm in model.modes.items():
                if mode not in sample_modes:
                    continue
                for room_id, secs in mm.rooms.items():
                    if room_id in names:
                        learned.setdefault(names[room_id], {})[mode] = round(secs)
        return {
            "valetudo_total": total,
            "valetudo_current": current,
            "runs": len(records),
            "history": [
                {**r, "room_names": [names.get(x, "?") for x in r["rooms"]]}
                for r in reversed(records[-20:])
            ],
            "pass_factor": model.k if model else DEFAULT_PASS_FACTOR,
            "overheads": {
                m: round(mm.overhead)
                for m, mm in (model.modes.items() if model else [])
                if m in sample_modes
            },
            "learned": learned,
        }
