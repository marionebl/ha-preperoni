"""Image of today's recipe."""

from __future__ import annotations

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN, SIGNAL_UPDATE
from .runtime import PreperoniConfigEntry, Runtime


class TodayImage(ImageEntity):
    """The local photo when downloaded, else the original URL."""

    _attr_should_poll = False
    _attr_name = "Preperoni today"
    _attr_content_type = "image/jpeg"

    def __init__(self, hass: HomeAssistant, rt: Runtime) -> None:
        super().__init__(hass)
        self.rt = rt
        self._attr_unique_id = f"{DOMAIN}_today_image"
        self._key: tuple | None = None
        self._sync()

    def _sync(self) -> None:
        today = self.rt.today()
        rid = today["recipe_id"] if today else None
        local = self.rt.photo_url(rid) if rid else None
        key = (rid, local)
        if key != self._key:
            self._key = key
            self._attr_image_last_updated = dt_util.utcnow()
        self._local = self.rt.photo_dir / f"{rid}.jpg" if local else None
        self._attr_image_url = None if local or not today else today["image_url"]

    @callback
    def _update(self) -> None:
        self._sync()
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._update)
        )

    async def async_image(self) -> bytes | None:
        if self._local is not None:
            return await self.hass.async_add_executor_job(self._local.read_bytes)
        return await super().async_image()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PreperoniConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([TodayImage(hass, entry.runtime_data)])
