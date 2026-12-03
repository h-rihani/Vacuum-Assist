"""Websocket API used by the Lovelace card and the sidebar panel."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN, MODES

WS = f"{DOMAIN}/"


def _mgr(hass: HomeAssistant):
    manager = hass.data.get(DOMAIN)
    if manager is None:
        raise HomeAssistantError("Vacuum Assistant is not set up")
    return manager


def _handler(fn):
    """Wrap an async handler: run it, reply with result or error."""

    async def wrapper(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
        try:
            result = await fn(hass, _mgr(hass), msg)
        except HomeAssistantError as err:
            connection.send_error(msg["id"], "failed", str(err))
            return
        connection.send_result(msg["id"], result)

    return wrapper


# ---------------------------------------------------------------- card -------
@websocket_api.websocket_command({vol.Required("type"): WS + "subscribe"})
@callback
def ws_subscribe(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    manager = hass.data.get(DOMAIN)
    if manager is None:
        connection.send_error(msg["id"], "not_ready", "Vacuum Assistant is not set up")
        return

    @callback
    def forward(state: dict) -> None:
        connection.send_message(websocket_api.event_message(msg["id"], state))

    connection.subscriptions[msg["id"]] = manager.add_listener(forward)
    connection.send_result(msg["id"])
    forward(manager.public_state())


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS + "set_selection",
        vol.Optional("rooms"): [str],
        vol.Optional("mode"): vol.In(MODES),
        vol.Optional("passes"): vol.All(int, vol.Range(min=1, max=3)),
    }
)
@websocket_api.async_response
@_handler
async def ws_set_selection(hass, manager, msg):
    manager.set_selection(msg.get("rooms"), msg.get("mode"), msg.get("passes"))


@websocket_api.websocket_command({vol.Required("type"): WS + "use_last"})
@websocket_api.async_response
@_handler
async def ws_use_last(hass, manager, msg):
    manager.use_last()


@websocket_api.websocket_command({vol.Required("type"): WS + "start"})
@websocket_api.async_response
@_handler
async def ws_start(hass, manager, msg):
    return {"started": await manager.async_start_selection()}


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS + "control",
        vol.Required("action"): vol.In(["pause", "resume", "stop"]),
        vol.Optional("robot_id"): str,
    }
)
@websocket_api.async_response
@_handler
async def ws_control(hass, manager, msg):
    await manager.async_control(msg["action"], msg.get("robot_id"))


@websocket_api.websocket_command({vol.Required("type"): WS + "map", vol.Required("robot_id"): str})
@websocket_api.async_response
@_handler
async def ws_map(hass, manager, msg):
    return await manager.async_map(msg["robot_id"])


@websocket_api.websocket_command(
    {vol.Required("type"): WS + "stats", vol.Required("robot_id"): str}
)
@websocket_api.async_response
@_handler
async def ws_stats(hass, manager, msg):
    return await manager.async_stats(msg["robot_id"])


# --------------------------------------------------------------- panel -------
@websocket_api.websocket_command({vol.Required("type"): WS + "config/get"})
@websocket_api.require_admin
@websocket_api.async_response
@_handler
async def ws_config_get(hass, manager, msg):
    return manager.config_view()


@websocket_api.websocket_command({vol.Required("type"): WS + "config/refresh"})
@websocket_api.require_admin
@websocket_api.async_response
@_handler
async def ws_config_refresh(hass, manager, msg):
    await manager.async_refresh_robots()
    return manager.config_view()


@websocket_api.websocket_command(
    {vol.Required("type"): WS + "config/save_room", vol.Required("room"): dict}
)
@websocket_api.require_admin
@websocket_api.async_response
@_handler
async def ws_save_room(hass, manager, msg):
    room = {
        k: v
        for k, v in msg["room"].items()
        if k in ("id", "name", "floor_id", "icon", "image", "order")
    }
    return manager.save_room(room)


@websocket_api.websocket_command(
    {vol.Required("type"): WS + "config/delete_room", vol.Required("room_id"): str}
)
@websocket_api.require_admin
@websocket_api.async_response
@_handler
async def ws_delete_room(hass, manager, msg):
    manager.delete_room(msg["room_id"])


@websocket_api.websocket_command(
    {vol.Required("type"): WS + "config/save_floor", vol.Required("floor"): dict}
)
@websocket_api.require_admin
@websocket_api.async_response
@_handler
async def ws_save_floor(hass, manager, msg):
    floor = {k: v for k, v in msg["floor"].items() if k in ("id", "name", "level")}
    return manager.save_floor(floor)


@websocket_api.websocket_command(
    {vol.Required("type"): WS + "config/delete_floor", vol.Required("floor_id"): str}
)
@websocket_api.require_admin
@websocket_api.async_response
@_handler
async def ws_delete_floor(hass, manager, msg):
    manager.delete_floor(msg["floor_id"])


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS + "config/set_mapping",
        vol.Required("robot_id"): str,
        vol.Required("segment_id"): str,
        vol.Required("target"): vol.Any(None, str),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_handler
async def ws_set_mapping(hass, manager, msg):
    return {"room_id": manager.set_mapping(msg["robot_id"], msg["segment_id"], msg["target"])}


@websocket_api.websocket_command({vol.Required("type"): WS + "config/import_ha"})
@websocket_api.require_admin
@websocket_api.async_response
@_handler
async def ws_import_ha(hass, manager, msg):
    added = manager.import_from_ha()
    manager.notify()
    manager._save()  # noqa: SLF001
    return {"added": added}


@callback
def async_register_websocket(hass: HomeAssistant) -> None:
    for handler in (
        ws_subscribe,
        ws_set_selection,
        ws_use_last,
        ws_start,
        ws_control,
        ws_map,
        ws_stats,
        ws_config_get,
        ws_config_refresh,
        ws_save_room,
        ws_delete_room,
        ws_save_floor,
        ws_delete_floor,
        ws_set_mapping,
        ws_import_ha,
    ):
        websocket_api.async_register_command(hass, handler)
