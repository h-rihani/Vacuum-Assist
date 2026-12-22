"""Minimal async client for the Valetudo REST API (v2)."""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp

CAP_SEGMENTS = "MapSegmentationCapability"
CAP_OPERATION_MODE = "OperationModeControlCapability"
CAP_BASIC = "BasicControlCapability"
CAP_TOTAL_STATS = "TotalStatisticsCapability"
CAP_CURRENT_STATS = "CurrentStatisticsCapability"


class ValetudoError(Exception):
    """Raised when the robot can't be reached or rejects a request."""


class ValetudoClient:
    """Talks to one robot."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        url: str,
        username: str | None = None,
        password: str | None = None,
        timeout: float = 15,
    ) -> None:
        self._session = session
        self._base = url.rstrip("/")
        self._auth = aiohttp.BasicAuth(username, password or "") if username else None
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def _request(
        self, method: str, path: str, payload: Any = None, timeout: float | None = None
    ) -> Any:
        url = f"{self._base}/api/v2{path}"
        client_timeout = aiohttp.ClientTimeout(total=timeout) if timeout else self._timeout
        try:
            async with self._session.request(
                method, url, json=payload, auth=self._auth, timeout=client_timeout
            ) as resp:
                if resp.status >= 400:
                    text = await resp.text()
                    raise ValetudoError(f"{method} {path} -> {resp.status}: {text[:200]}")
                if resp.content_type == "application/json":
                    return await resp.json()
                return await resp.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise ValetudoError(f"{method} {path} failed: {err}") from err

    # --- info -------------------------------------------------------------
    async def robot_info(self) -> dict:
        return await self._request("GET", "/robot")

    async def capabilities(self) -> list[str]:
        return await self._request("GET", "/robot/capabilities")

    async def map(self) -> dict:
        return await self._request("GET", "/robot/state/map")

    async def state_attributes(self, timeout: float | None = None) -> list[dict]:
        return await self._request("GET", "/robot/state/attributes", timeout=timeout)

    # --- segments ---------------------------------------------------------
    async def segments(self) -> list[dict]:
        return await self._request("GET", f"/robot/capabilities/{CAP_SEGMENTS}")

    async def segment_properties(self) -> dict:
        return await self._request("GET", f"/robot/capabilities/{CAP_SEGMENTS}/properties")

    async def clean_segments(
        self, segment_ids: list[str], iterations: int, custom_order: bool
    ) -> None:
        payload: dict[str, Any] = {
            "action": "start_segment_action",
            "segment_ids": segment_ids,
            "iterations": iterations,
        }
        if custom_order:
            payload["customOrder"] = True
        await self._request("PUT", f"/robot/capabilities/{CAP_SEGMENTS}", payload)

    # --- operation mode ---------------------------------------------------
    async def modes(self) -> list[str]:
        return await self._request("GET", f"/robot/capabilities/{CAP_OPERATION_MODE}/presets")

    async def set_mode(self, mode: str) -> None:
        await self._request(
            "PUT", f"/robot/capabilities/{CAP_OPERATION_MODE}/preset", {"name": mode}
        )

    # --- basic control ----------------------------------------------------
    async def basic(self, action: str) -> None:
        """action: start | stop | pause | home"""
        await self._request("PUT", f"/robot/capabilities/{CAP_BASIC}", {"action": action})

    # --- statistics -------------------------------------------------------
    async def total_stats(self) -> list[dict]:
        return await self._request("GET", f"/robot/capabilities/{CAP_TOTAL_STATS}")

    async def current_stats(self, timeout: float | None = None) -> list[dict]:
        return await self._request(
            "GET", f"/robot/capabilities/{CAP_CURRENT_STATS}", timeout=timeout
        )


def stat_value(stats: list[dict] | None, kind: str) -> float | None:
    """Pick a value (e.g. 'area' in cm2, 'time' in s) out of a stats list."""
    if not isinstance(stats, list):
        return None
    for item in stats:
        if isinstance(item, dict) and item.get("type") == kind:
            try:
                return float(item.get("value"))
            except (TypeError, ValueError):
                return None
    return None


def parse_attributes(attrs: list[dict] | None) -> dict:
    """Extract status value/flag, battery level, dock status, error and operation mode from
    ``/robot/state/attributes``."""
    out: dict = {
        "value": None, "flag": None, "battery": None, "dock": None, "mode": None, "error": None
    }
    if not isinstance(attrs, list):
        return out
    for attr in attrs:
        if not isinstance(attr, dict):
            continue
        cls = attr.get("__class")
        if cls == "StatusStateAttribute" and out["value"] is None:
            out["value"] = attr.get("value")
            out["flag"] = attr.get("flag")
            err = attr.get("error")
            if isinstance(err, dict):  # ValetudoRobotError, only when value is "error"
                severity = err.get("severity") if isinstance(err.get("severity"), dict) else {}
                out["error"] = {
                    "level": severity.get("level"),
                    "subsystem": err.get("subsystem"),
                    "message": err.get("message"),
                }
        elif cls == "BatteryStateAttribute" and out["battery"] is None:
            level = attr.get("level")
            out["battery"] = level if isinstance(level, (int, float)) else None
        elif cls == "DockStatusStateAttribute" and out["dock"] is None:
            out["dock"] = attr.get("value")
        elif (
            cls == "PresetSelectionStateAttribute"
            and attr.get("type") == "operation_mode"
            and out["mode"] is None
        ):
            out["mode"] = attr.get("value")
    return out


FLAG_RESUMABLE = "resumable"
# Valetudo DockStatusStateAttribute values meaning "washing the mop"
DOCK_WASHING_STATES = ("cleaning",)
# Valetudo StatusStateAttribute value -> Home Assistant vacuum state
VALETUDO_TO_HA_STATE = {
    "manual_control": "cleaning",
    "moving": "cleaning",
}
