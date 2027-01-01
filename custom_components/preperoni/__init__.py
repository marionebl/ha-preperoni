"""Connects Home Assistant to the Preperoni app: services, sensors, AI tasks and the panel."""

from __future__ import annotations

import asyncio
from pathlib import Path

from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .chat import subscribe_chat
from .const import APP_URL, DOMAIN, PANEL_MODULE_URL, PANEL_PATH, PHOTO_SUBDIR, PHOTO_URL
from .server import PreperoniConfigEntry, Server
from .views import TabletsView, TabletView

STATIC_KEY = f"{DOMAIN}_static_registered"
FRONTEND_JS = Path(__file__).parent / "frontend" / "preperoni-panel.js"
WAIT_FOR_APP = 10
PLATFORMS = [Platform.SENSOR, Platform.IMAGE]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

ONLY, OPTIONAL = SupportsResponse.ONLY, SupportsResponse.OPTIONAL
# The app checks the fields.
SERVICES = {
    "doc_get": ONLY,
    "doc_set": OPTIONAL,
    "doc_set_many": OPTIONAL,
    "doc_update": OPTIONAL,
    "doc_delete": OPTIONAL,
    "doc_list": ONLY,
    "changes": ONLY,
    "search": ONLY,
    "get_recipe": ONLY,
    "download_photos": OPTIONAL,
    "import_url": ONLY,
    "cookit_recipes": ONLY,
    "save_source_photos": ONLY,
    "chat": ONLY,
    "prep_guide": OPTIONAL,
    "cookit_convert": OPTIONAL,
    "publish_cookit": OPTIONAL,
    "parse_photo": ONLY,
}


async def _handle(call: ServiceCall) -> ServiceResponse:
    entries = call.hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise ServiceValidationError("Preperoni is not set up, or its app does not run")
    return await entries[0].runtime_data.call(call.service, call.data)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register services (stay available while the entry reloads)."""
    websocket_api.async_register_command(hass, subscribe_chat)
    hass.http.register_view(TabletView())
    hass.http.register_view(TabletsView())
    for name, response in SERVICES.items():
        hass.services.async_register(DOMAIN, name, _handle, supports_response=response)
    return True


async def _serve_files(hass: HomeAssistant, photos: Path) -> None:
    """The panel and the photos. These paths cannot be removed, so once per run."""
    if hass.data.get(STATIC_KEY):
        return
    hass.data[STATIC_KEY] = True
    # aiohttp registers nothing for a folder that is missing.
    await hass.async_add_executor_job(lambda: photos.mkdir(parents=True, exist_ok=True))
    await hass.http.async_register_static_paths([
        StaticPathConfig(PANEL_MODULE_URL, str(FRONTEND_JS), cache_headers=False),
        StaticPathConfig(PHOTO_URL, str(photos), cache_headers=True),
    ])


async def async_setup_entry(hass: HomeAssistant, entry: PreperoniConfigEntry) -> bool:
    """Connect to the app. Home Assistant tries again while the app does not answer."""
    server = Server(hass)
    connection = entry.async_create_background_task(hass, server.run(), "preperoni_connection")
    try:
        async with asyncio.timeout(WAIT_FOR_APP):
            await server.ready.wait()
    except TimeoutError as err:
        connection.cancel()
        raise ConfigEntryNotReady("The Preperoni app does not answer. Is it installed and started?") from err
    entry.runtime_data = server
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await _serve_files(hass, server.media(PHOTO_SUBDIR))
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_PATH,
        webcomponent_name="preperoni-panel",
        sidebar_title="Meal plan",
        sidebar_icon="mdi:silverware-fork-knife",
        module_url=PANEL_MODULE_URL,
        embed_iframe=False,
        require_admin=False,
        config={"app_url": APP_URL},
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: PreperoniConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        frontend.async_remove_panel(hass, PANEL_PATH)
    return ok
