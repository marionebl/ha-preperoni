"""Sensors: recipe count, current week, today's recipe."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, SIGNAL_UPDATE
from .server import PreperoniConfigEntry, Server


class PreperoniSensor(SensorEntity):
    """Shows what the app sends."""

    _attr_should_poll = False
    key: str

    def __init__(self, server: Server) -> None:
        self.server = server
        self._attr_unique_id = f"{DOMAIN}_{self.key}"
        self._attr_name = f"Preperoni {self.key}"

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self.async_write_ha_state))

    @property
    def native_value(self) -> Any:
        return self.server.sensors[self.key]["state"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.server.sensors[self.key]["attributes"]


class RecipesSensor(PreperoniSensor):
    """Number of recipes, and the progress of the photo download."""

    key = "recipes"
    _unrecorded_attributes = frozenset({"photos_done", "photos_total", "photos_failed"})


class WeekSensor(PreperoniSensor):
    """Current ISO week with its recipes."""

    key = "week"
    _unrecorded_attributes = frozenset({"recipes"})


class TodaySensor(PreperoniSensor):
    """Today's recipe. The food_intake integration reads the attributes."""

    key = "today"
    _unrecorded_attributes = frozenset({"ingredients"})


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PreperoniConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities(sensor(entry.runtime_data) for sensor in (RecipesSensor, WeekSensor, TodaySensor))
