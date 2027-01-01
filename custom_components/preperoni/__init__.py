"""The Preperoni integration: recipes, photos and meal plan as a document store."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from pathlib import Path

from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from . import ai
from .chat_stream import subscribe_chat
from .const import APP_URL, COOKIT_KEYWORDS, DOMAIN, PANEL_MODULE_URL, PANEL_PATH, PHOTO_URL
from .cookit import publish_cookit
from .device import VIEWS
from .importer import cookit_recipes, import_url, kick_jobs
from .pairing import PAIRING_VIEWS
from .runtime import SAFE_ID, PreperoniConfigEntry, Runtime
from .store import check_collection

STATIC_KEY = f"{DOMAIN}_static_registered"
PHOTO_STATIC_KEY = f"{DOMAIN}_photo_static_registered"
FRONTEND_JS = Path(__file__).parent / "frontend" / "preperoni-panel.js"
PLATFORMS = [Platform.SENSOR, Platform.IMAGE]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PATH = cv.string
SERVICES: dict[str, tuple[vol.Schema, SupportsResponse]] = {
    "doc_get": (vol.Schema({vol.Required("path"): PATH}), SupportsResponse.ONLY),
    "doc_set": (
        vol.Schema({vol.Required("path"): PATH, vol.Required("data"): dict}),
        SupportsResponse.OPTIONAL,
    ),
    # One call for many documents: the page copies thousands through MCP.
    "doc_set_many": (
        vol.Schema(
            {
                vol.Required("docs"): vol.All(
                    [vol.Schema({vol.Required("path"): PATH, vol.Required("data"): dict})],
                    vol.Length(min=1, max=500),
                )
            }
        ),
        SupportsResponse.OPTIONAL,
    ),
    "doc_update": (
        vol.Schema({vol.Required("path"): PATH, vol.Required("data"): dict}),
        SupportsResponse.OPTIONAL,
    ),
    "doc_delete": (vol.Schema({vol.Required("path"): PATH}), SupportsResponse.OPTIONAL),
    "doc_list": (
        vol.Schema(
            {
                vol.Required("collection"): cv.string,
                vol.Optional("offset", default=0): vol.All(int, vol.Range(min=0)),
                vol.Optional("limit", default=100): vol.All(int, vol.Range(min=1, max=200)),
            }
        ),
        SupportsResponse.ONLY,
    ),
    "changes": (
        vol.Schema(
            {
                vol.Required("since_rev"): vol.All(int, vol.Range(min=0)),
                vol.Optional("limit_bytes", default=500000): vol.All(
                    int, vol.Range(min=1)
                ),
            }
        ),
        SupportsResponse.ONLY,
    ),
    "search": (
        vol.Schema(
            {
                vol.Required("query"): cv.string,
                vol.Optional("tags", default=[]): vol.All(cv.ensure_list, [cv.string]),
                vol.Optional("limit", default=20): vol.All(int, vol.Range(min=1, max=200)),
            }
        ),
        SupportsResponse.ONLY,
    ),
    "get_recipe": (vol.Schema({vol.Required("recipe_id"): cv.string}), SupportsResponse.ONLY),
    "download_photos": (vol.Schema({}), SupportsResponse.OPTIONAL),
    "import_url": (
        vol.Schema(
            {
                vol.Required("url"): vol.All(cv.string, vol.Match(r"(?i)^https?://\S+$")),
                vol.Optional("dry_run", default=False): cv.boolean,
            }
        ),
        SupportsResponse.ONLY,
    ),
    "cookit_recipes": (
        vol.Schema({vol.Optional("keyword", default="favorite"): vol.In(COOKIT_KEYWORDS)}),
        SupportsResponse.ONLY,
    ),
    # LLM services (ai_task), see ai.py
    "save_source_photos": (
        vol.Schema(
            {
                vol.Required("recipe_id"): vol.All(cv.string, vol.Match(SAFE_ID)),
                vol.Required("images"): vol.All([cv.string], vol.Length(min=1, max=ai.MAX_IMAGES)),
            }
        ),
        SupportsResponse.ONLY,
    ),
    "chat": (
        vol.Schema({
            vol.Required("kind"): vol.In(["plan", "recipe"]),
            vol.Required("context"): dict,
        }),
        SupportsResponse.ONLY,
    ),
    "prep_guide": (
        vol.Schema(
            {
                vol.Required("week"): cv.string,
                vol.Optional("recipe_ids"): vol.All(cv.ensure_list, [cv.string]),
                vol.Optional("cookit"): cv.boolean,
            }
        ),
        SupportsResponse.OPTIONAL,
    ),
    "cookit_convert": (vol.Schema({vol.Required("recipe_id"): cv.string}), SupportsResponse.OPTIONAL),
    "publish_cookit": (
        vol.Schema(
            {vol.Required("recipe_id"): cv.string, vol.Optional("unpublish", default=False): cv.boolean}
        ),
        SupportsResponse.OPTIONAL,
    ),
    "parse_photo": (
        vol.Schema(
            {
                vol.Required("kind"): vol.In(ai.PHOTO_KINDS),
                vol.Required("images"): vol.All(
                    [cv.string], vol.Length(min=1, max=ai.MAX_IMAGES)
                ),
            }
        ),
        SupportsResponse.ONLY,
    ),
}


def _runtime(hass: HomeAssistant) -> Runtime:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        from homeassistant.exceptions import ServiceValidationError

        raise ServiceValidationError("Preperoni is not set up")
    return entries[0].runtime_data


async def _handle(call: ServiceCall) -> ServiceResponse:
    rt = _runtime(call.hass)
    d: dict[str, Any] = call.data
    store = rt.store
    match call.service:
        case "doc_get":
            return store.get(d["path"])
        case "doc_list":
            return store.list(check_collection(d["collection"]), d["offset"], d["limit"])
        case "changes":
            return store.changes(d["since_rev"], d["limit_bytes"])
        case "search":
            return {"recipes": rt.search(d["query"], d["tags"], d["limit"])}
        case "get_recipe":
            return {"recipe": rt.get_recipe(d["recipe_id"])}
        case "download_photos":
            return rt.start_photos()
        case "import_url":
            return await import_url(rt, d["url"], d["dry_run"])
        case "cookit_recipes":
            return await cookit_recipes(rt, d["keyword"])
        case "save_source_photos":
            return await ai.save_source_photos(call.hass, d["recipe_id"], d["images"])
        case "chat":
            return await ai.chat(call.hass, d["kind"], d["context"])
        case "prep_guide":
            return await ai.prep_guide(rt, d["week"], d.get("recipe_ids"), d.get("cookit"))
        case "cookit_convert":
            return await ai.cookit_convert(rt, d["recipe_id"])
        case "publish_cookit":
            return await publish_cookit(rt, d["recipe_id"], d["unpublish"])
        case "parse_photo":
            return await ai.parse_photo(call.hass, d["kind"], d["images"])
    if call.service == "doc_set":
        rev = store.set(d["path"], d["data"])
    elif call.service == "doc_set_many":
        rev = store.set_many(d["docs"])
    elif call.service == "doc_update":
        rev = store.update(d["path"], d["data"])
    else:
        rev = store.delete(d["path"])
    rt.refresh()
    kick_jobs(rt)
    return {"rev": rev}


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register services (stay available while the entry reloads)."""
    websocket_api.async_register_command(hass, subscribe_chat)
    for view in (*VIEWS, *PAIRING_VIEWS):
        hass.http.register_view(view())
    for name, (schema, response) in SERVICES.items():
        hass.services.async_register(
            DOMAIN, name, _handle, schema=schema, supports_response=response
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: PreperoniConfigEntry) -> bool:
    """Load the store and forward the platforms."""
    # Before 0.14.0 an address with this secret opened the recipes.
    if "device_secret" in entry.data:
        hass.config_entries.async_update_entry(
            entry, data={k: v for k, v in entry.data.items() if k != "device_secret"}
        )
    rt = Runtime(hass, entry)
    await rt.async_start()
    entry.runtime_data = rt
    kick_jobs(rt)  # jobs left pending by a restart
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Static paths cannot be removed; register once per run, not per reload.
    if not hass.data.get(STATIC_KEY):
        hass.data[STATIC_KEY] = True
        await hass.http.async_register_static_paths(
            [StaticPathConfig(PANEL_MODULE_URL, str(FRONTEND_JS), cache_headers=False)]
        )
    if not hass.data.get(PHOTO_STATIC_KEY):
        # Longer prefix than the frontend's /local resource, so it wins for photos.
        # The folder must exist or aiohttp registers nothing.
        photo_dir = rt.photo_dir
        await hass.async_add_executor_job(lambda: photo_dir.mkdir(parents=True, exist_ok=True))
        hass.data[PHOTO_STATIC_KEY] = True
        await hass.http.async_register_static_paths(
            [StaticPathConfig(PHOTO_URL, str(photo_dir), True)]
        )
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
    """Flush pending writes and unload."""
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        frontend.async_remove_panel(hass, PANEL_PATH)
        await entry.runtime_data.store.async_flush()
    return ok
