"""Vacuum Assistant: room-based cleaning for Valetudo robots."""

from __future__ import annotations

import hashlib
from pathlib import Path

import voluptuous as vol

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import (
    DOMAIN,
    FRONTEND_FILE,
    MODES,
    PANEL_COMPONENT,
    PANEL_URL_PATH,
    URL_BASE,
)
from .manager import VacuumAssistantManager
from .websocket import async_register_websocket

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type VAConfigEntry = ConfigEntry[VacuumAssistantManager]


def _frontend_url(hass: HomeAssistant) -> str:
    return hass.data[f"{DOMAIN}_frontend_url"]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the card/panel bundle once per HA run."""
    path = Path(__file__).parent / "frontend"
    bundle = path / FRONTEND_FILE
    digest = await hass.async_add_executor_job(
        lambda: hashlib.md5(bundle.read_bytes()).hexdigest()[:8]  # noqa: S324
    )
    await hass.http.async_register_static_paths(
        [StaticPathConfig(URL_BASE, str(path), cache_headers=False)]
    )
    url = f"{URL_BASE}/{FRONTEND_FILE}?v={digest}"
    hass.data[f"{DOMAIN}_frontend_url"] = url
    # Load the card on every dashboard without a manual Lovelace resource.
    frontend.add_extra_js_url(hass, url)
    async_register_websocket(hass)
    _register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: VAConfigEntry) -> bool:
    manager = VacuumAssistantManager(hass)
    await manager.async_load()
    entry.runtime_data = manager
    hass.data[DOMAIN] = manager
    await manager.async_run()

    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_URL_PATH,
        webcomponent_name=PANEL_COMPONENT,
        module_url=_frontend_url(hass),
        sidebar_title="Vacuum Assistant",
        sidebar_icon="mdi:robot-vacuum",
        require_admin=True,
        config={},
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: VAConfigEntry) -> bool:
    frontend.async_remove_panel(hass, PANEL_URL_PATH)
    await entry.runtime_data.async_unload()
    hass.data.pop(DOMAIN, None)
    return True


def _manager(hass: HomeAssistant) -> VacuumAssistantManager:
    from homeassistant.exceptions import HomeAssistantError

    manager = hass.data.get(DOMAIN)
    if manager is None:
        raise HomeAssistantError("Vacuum Assistant is not set up")
    return manager


def _resolve_rooms(manager: VacuumAssistantManager, values: list[str]) -> list[str]:
    """Accept room ids or (case-insensitive) room names."""
    by_name = {r["name"].lower(): r["id"] for r in manager.data["rooms"]}
    ids = {r["id"] for r in manager.data["rooms"]}
    out = []
    for value in values:
        if value in ids:
            out.append(value)
        elif value.lower() in by_name:
            out.append(by_name[value.lower()])
    return out


def _register_services(hass: HomeAssistant) -> None:
    async def start(call: ServiceCall) -> None:
        manager = _manager(hass)
        rooms = call.data.get("rooms")
        await manager.async_start_selection(
            _resolve_rooms(manager, rooms) if rooms else None,
            call.data.get("mode"),
            call.data.get("passes"),
        )

    async def control(call: ServiceCall) -> None:
        manager = _manager(hass)
        robot_id = None
        if entity_id := call.data.get("entity_id"):
            robot = next(
                (r for r in manager.data["robots"] if r["entity_id"] == entity_id), None
            )
            robot_id = robot["id"] if robot else None
        await manager.async_control(call.service, robot_id)

    hass.services.async_register(
        DOMAIN,
        "start",
        start,
        schema=vol.Schema(
            {
                vol.Optional("rooms"): vol.All(cv.ensure_list, [cv.string]),
                vol.Optional("mode"): vol.In(MODES),
                vol.Optional("passes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=3)),
            }
        ),
    )
    control_schema = vol.Schema({vol.Optional("entity_id"): cv.entity_id})
    for name in ("pause", "resume", "stop"):
        hass.services.async_register(DOMAIN, name, control, schema=control_schema)
