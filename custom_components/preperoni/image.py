"""Image of today's recipe."""

from __future__ import annotations

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN, PHOTO_SUBDIR, PHOTO_URL, SIGNAL_UPDATE
from .server import PreperoniConfigEntry, Server


class TodayImage(ImageEntity):
    """The local photo when downloaded, else the original URL."""

    _attr_should_poll = False
    _attr_name = "Preperoni today"
    _attr_content_type = "image/jpeg"

    def __init__(self, hass: HomeAssistant, server: Server) -> None:
        super().__init__(hass)
        self.server = server
        self._attr_unique_id = f"{DOMAIN}_today_image"
        self._key: tuple[str | None, str | None] | None = None
        self._local: str | None = None
        self._sync()

    def _sync(self) -> None:
        today = self.server.sensors["today"]["attributes"]
        url = today["image_url"]
        local = url and url.startswith(f"{PHOTO_URL}/")
        key = (today["recipe_id"], url if local else None)
        if key != self._key:
            self._key = key
            self._attr_image_last_updated = dt_util.utcnow()
        self._local = url.removeprefix(f"{PHOTO_URL}/") if local else None
        self._attr_image_url = None if local else url

    @callback
    def _update(self) -> None:
        self._sync()
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._update))

    async def async_image(self) -> bytes | None:
        if self._local is not None:
            file = self.server.media(PHOTO_SUBDIR) / self._local
            return await self.hass.async_add_executor_job(file.read_bytes)
        return await super().async_image()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PreperoniConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([TodayImage(hass, entry.runtime_data)])
