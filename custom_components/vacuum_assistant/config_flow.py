"""Config & options flow for Vacuum Assistant."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    DEFAULT_COMPLETION_GRACE,
    DEFAULT_MAP_REFRESH,
    DOMAIN,
    MAX_MAP_REFRESH,
    MIN_MAP_REFRESH,
)
from .valetudo import ValetudoClient, ValetudoError

NEW_ROOM = "__new__"
UNASSIGNED = "__none__"


class VacuumAssistantConfigFlow(ConfigFlow, domain=DOMAIN):
    """Single-instance setup; robots are added from the options flow."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if user_input is not None:
            return self.async_create_entry(title="Vacuum Assistant", data={})
        return self.async_show_form(step_id="user")

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return VacuumAssistantOptionsFlow()


class VacuumAssistantOptionsFlow(OptionsFlow):
    """Manage robots, segment mapping and settings."""

    def __init__(self) -> None:
        self._entity_id: str | None = None
        self._robot_id: str | None = None

    @property
    def manager(self):
        return self.config_entry.runtime_data

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        options = [
            "add_robot",
            "robot_alias",
            "robot_camera",
            "map_segments",
            "remove_robot",
            "settings",
        ]
        if not self.manager.data["robots"]:
            options = ["add_robot", "settings"]
        return self.async_show_menu(step_id="init", menu_options=options)

    # ------------------------------------------------------------ add robot --
    async def async_step_add_robot(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._entity_id = user_input["entity_id"]
            return await self.async_step_robot_connection()
        configured = [r["entity_id"] for r in self.manager.data["robots"]]
        return self.async_show_form(
            step_id="add_robot",
            data_schema=vol.Schema(
                {
                    vol.Required("entity_id"): selector.EntitySelector(
                        selector.EntitySelectorConfig(domain="vacuum", exclude_entities=configured)
                    )
                }
            ),
        )

    def _guess_url(self, entity_id: str) -> str:
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry and entry.device_id:
            device = dr.async_get(self.hass).async_get(entry.device_id)
            if device and device.configuration_url:
                return device.configuration_url.rstrip("/")
        return "http://"

    async def async_step_robot_connection(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        assert self._entity_id
        state = self.hass.states.get(self._entity_id)
        default_name = state.name if state else self._entity_id
        if user_input is not None:
            client = ValetudoClient(
                async_get_clientsession(self.hass),
                user_input["url"],
                user_input.get("username"),
                user_input.get("password"),
            )
            try:
                await client.robot_info()
            except ValetudoError:
                errors["base"] = "cannot_connect"
            else:
                try:
                    robot = await self.manager.async_add_robot(
                        self._entity_id,
                        user_input["url"].rstrip("/"),
                        user_input.get("username"),
                        user_input.get("password"),
                        user_input.get("name") or default_name,
                    )
                except HomeAssistantError:
                    errors["base"] = "already_configured"
                else:
                    self._robot_id = robot["id"]
                    self.manager.set_robot_camera(robot["id"], user_input.get("camera_entity"))
                    return await self.async_step_map_robot()
        return self.async_show_form(
            step_id="robot_connection",
            data_schema=vol.Schema(
                {
                    vol.Required("name", default=default_name): str,
                    vol.Required("url", default=self._guess_url(self._entity_id)): str,
                    vol.Optional("username"): str,
                    vol.Optional("password"): selector.TextSelector(
                        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                    ),
                    **_camera_fields(_guess_camera(self.hass, self._entity_id)),
                }
            ),
            errors=errors,
            description_placeholders={"entity": self._entity_id},
        )

    # --------------------------------------------------------- map segments --
    def _robot_selector_schema(self) -> vol.Schema:
        return vol.Schema(
            {
                vol.Required("robot_id"): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            {"value": r["id"], "label": r["name"]}
                            for r in self.manager.data["robots"]
                        ]
                    )
                )
            }
        )

    async def async_step_map_segments(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._robot_id = user_input["robot_id"]
            return await self.async_step_map_robot()
        return self.async_show_form(step_id="map_segments", data_schema=self._robot_selector_schema())

    async def async_step_map_robot(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        manager = self.manager
        robot_id = self._robot_id
        assert robot_id
        robot = manager.robot(robot_id)
        segments = manager.runtime[robot_id].segments
        errors: dict[str, str] = {}

        def field(seg_id: str) -> str:
            return f"{segments[seg_id]['name']} (#{seg_id})"

        if user_input is not None:
            for seg_id in segments:
                value = user_input.get(field(seg_id), UNASSIGNED)
                target = None if value == UNASSIGNED else value
                try:
                    manager.set_mapping(robot_id, seg_id, target)
                except HomeAssistantError:
                    errors[field(seg_id)] = "room_taken"
            if not errors:
                return self.async_create_entry(data={})

        if not segments:
            return self.async_abort(reason="no_segments")

        room_options = [{"value": UNASSIGNED, "label": "— Unassigned —"}]
        room_options.append({"value": NEW_ROOM, "label": "➕ New room (use segment name)"})
        for room in sorted(manager.data["rooms"], key=lambda r: r["name"].lower()):
            owner = manager.room_robot(room["id"])
            if owner and owner != robot_id:
                continue  # rooms belong to a single robot
            room_options.append({"value": room["id"], "label": room["name"]})

        schema: dict = {}
        for seg_id, seg in sorted(segments.items(), key=lambda kv: kv[1]["name"].lower()):
            current = robot["segment_map"].get(seg_id) or _guess_room(manager, robot_id, seg["name"]) or UNASSIGNED
            schema[vol.Required(field(seg_id), default=current)] = selector.SelectSelector(
                selector.SelectSelectorConfig(options=room_options, mode=selector.SelectSelectorMode.DROPDOWN)
            )
        return self.async_show_form(
            step_id="map_robot",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={"robot": robot["name"]},
        )

    # ----------------------------------------------------------- robot alias --
    async def async_step_robot_alias(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._robot_id = user_input["robot_id"]
            return await self.async_step_robot_alias_edit()
        return self.async_show_form(step_id="robot_alias", data_schema=self._robot_selector_schema())

    async def async_step_robot_alias_edit(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        robot = self.manager.robot(self._robot_id)
        if robot is None:
            return self.async_abort(reason="unknown_robot")
        if user_input is not None:
            self.manager.set_robot_alias(self._robot_id, user_input.get("alias"))
            return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="robot_alias_edit",
            data_schema=vol.Schema(
                {vol.Optional("alias", description={"suggested_value": robot["name"]}): str}
            ),
            description_placeholders={"entity": robot["entity_id"]},
        )

    # ---------------------------------------------------------- robot camera --
    async def async_step_robot_camera(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._robot_id = user_input["robot_id"]
            return await self.async_step_robot_camera_edit()
        return self.async_show_form(step_id="robot_camera", data_schema=self._robot_selector_schema())

    async def async_step_robot_camera_edit(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        robot = self.manager.robot(self._robot_id)
        if robot is None:
            return self.async_abort(reason="unknown_robot")
        if user_input is not None:
            self.manager.set_robot_camera(self._robot_id, user_input.get("camera_entity"))
            return self.async_create_entry(data={})
        # pre-filled only: the user can clear it to use the built-in map
        current = robot.get("camera_entity") or _guess_camera(self.hass, robot["entity_id"])
        return self.async_show_form(
            step_id="robot_camera_edit",
            data_schema=vol.Schema(_camera_fields(current)),
            description_placeholders={"robot": robot["name"]},
        )

    # --------------------------------------------------------- remove robot --
    async def async_step_remove_robot(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self.manager.remove_robot(user_input["robot_id"])
            return self.async_create_entry(data={})
        return self.async_show_form(step_id="remove_robot", data_schema=self._robot_selector_schema())

    # -------------------------------------------------------------- settings --
    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        settings = self.manager.data["settings"]
        if user_input is not None:
            settings["notify_service"] = user_input.get("notify_service", "").strip()
            settings["completion_grace"] = int(user_input["completion_grace"])
            settings["map_refresh"] = int(user_input["map_refresh"])
            self.manager._changed()  # noqa: SLF001
            return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="settings",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        "notify_service",
                        description={"suggested_value": settings.get("notify_service", "")},
                    ): str,
                    vol.Required(
                        "completion_grace",
                        default=settings.get("completion_grace", DEFAULT_COMPLETION_GRACE),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(min=30, max=900, step=10, unit_of_measurement="s")
                    ),
                    vol.Required(
                        "map_refresh",
                        default=settings.get("map_refresh", DEFAULT_MAP_REFRESH),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=MIN_MAP_REFRESH, max=MAX_MAP_REFRESH, step=1, unit_of_measurement="s"
                        )
                    ),
                }
            ),
        )


def _guess_room(manager, robot_id: str, segment_name: str) -> str | None:
    """Pre-select a room whose name matches the Valetudo segment name."""
    name = (segment_name or "").strip().lower()
    for room in manager.data["rooms"]:
        owner = manager.room_robot(room["id"])
        if room["name"].strip().lower() == name and owner in (None, robot_id):
            return room["id"]
    return None


def _camera_fields(suggested: str | None) -> dict:
    """Optional camera entity (shared by add/edit steps)."""
    return {
        vol.Optional("camera_entity", description={"suggested_value": suggested}): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="camera")
        ),
    }


def _guess_camera(hass, vacuum_entity_id: str) -> str | None:
    """Suggest the camera that renders this vacuum's map, e.g. MQTT Vacuum
    Camera's ``camera.<vacuum>_camera``. Returns None when nothing matches."""
    obj = vacuum_entity_id.split(".", 1)[-1]
    cameras = hass.states.async_entity_ids("camera")
    for candidate in (f"camera.{obj}_camera", f"camera.{obj}"):
        if candidate in cameras:
            return candidate
    matches = [c for c in cameras if obj in c.split(".", 1)[-1]]
    return matches[0] if len(matches) == 1 else None
