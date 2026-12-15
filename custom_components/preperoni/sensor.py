"""Sensors: recipe count, current week, today's recipe."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .cook import view as cook_view
from .const import DOMAIN, SIGNAL_UPDATE
from .runtime import PreperoniConfigEntry, Runtime


class PreperoniEntity:
    """Shared wiring: push updates from the runtime."""

    _attr_should_poll = False

    def __init__(self, rt: Runtime, key: str, name: str) -> None:
        self.rt = rt
        self._attr_unique_id = f"{DOMAIN}_{key}"
        self._attr_name = name

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(  # type: ignore[attr-defined]
            async_dispatcher_connect(
                self.hass, SIGNAL_UPDATE, self.async_write_ha_state  # type: ignore[attr-defined]
            )
        )


class RecipesSensor(PreperoniEntity, SensorEntity):
    """Number of recipes plus store and photo progress."""

    _unrecorded_attributes = frozenset({"photos_done", "photos_total", "photos_failed"})

    def __init__(self, rt: Runtime) -> None:
        super().__init__(rt, "recipes", "Preperoni recipes")

    @property
    def native_value(self) -> int:
        return len(self.rt.snapshot.recipes)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "rev": self.rt.store.rev,
            "updated_at": self.rt.store.updated_at,
            **self.rt.photos,
        }


class WeekSensor(PreperoniEntity, SensorEntity):
    """Current ISO week with its recipes."""

    _unrecorded_attributes = frozenset({"recipes"})

    def __init__(self, rt: Runtime) -> None:
        super().__init__(rt, "week", "Preperoni week")

    @property
    def native_value(self) -> str:
        return self.rt.snapshot.week

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snap = self.rt.snapshot
        return {
            "recipes": [
                {
                    "id": e.id,
                    "title": (snap.recipes.get(e.id) or {}).get("title"),
                    "day": e.day,
                    "status": e.status,
                    "carried": e.carried,
                }
                for e in snap.entries
            ],
            "portions": snap.portions,
            "note": snap.note,
        }


class TodaySensor(PreperoniEntity, SensorEntity):
    """Today's recipe; the attributes are the food_intake contract."""

    _unrecorded_attributes = frozenset({"ingredients"})

    def __init__(self, rt: Runtime) -> None:
        super().__init__(rt, "today", "Preperoni today")

    @property
    def native_value(self) -> str | None:
        today = self.rt.today()
        return today["title"] if today else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.rt.today() or {
            "recipe_id": None,
            "title": None,
            "servings": self.rt.snapshot.portions,
            "ingredients": [],
            "image_url": None,
            "week": self.rt.snapshot.week,
        }


class CookStepSensor(PreperoniEntity, SensorEntity):
    """Current cook step as "3/12", or "idle"."""

    _unrecorded_attributes = frozenset({"text"})

    def __init__(self, rt: Runtime) -> None:
        super().__init__(rt, "cook_step", "Preperoni cook step")

    @property
    def native_value(self) -> str:
        v = cook_view(self.rt)
        return f"{v['number']}/{v['total']}" if v else "idle"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        v = cook_view(self.rt) or {}
        return {k: v.get(k) for k in ("recipe_id", "recipe_title", "mode", "number", "total", "text")}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PreperoniConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    rt = entry.runtime_data
    async_add_entities([RecipesSensor(rt), WeekSensor(rt), TodaySensor(rt), CookStepSensor(rt)])
