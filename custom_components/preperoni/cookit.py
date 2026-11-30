"""Send a recipe to Bosch Cookit through the Cookit add-on."""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .const import COOKIT_ADDON_URL
from .runtime import Runtime

TIMEOUT = aiohttp.ClientTimeout(total=30)
# The add-on accepts control calls only with both headers, DELETE included.
HEADERS = {"X-Cookit-Control": "1", "Content-Type": "application/json"}
ERRORS = {
    401: "The Cookit add-on is not connected. Log in to Cookit in the add-on first.",
    403: "Cookit control is off. Turn it on in the add-on options.",
    429: "The Cookit add-on hit its rate limit. Try again in a few minutes.",
    # Write routes answer 503 without a Home Connect login.
    503: "The Cookit add-on is not connected. Log in to Cookit in the add-on first.",
}


async def _send(rt: Runtime, method: str, path: str, **kw: Any) -> Any:
    session = async_get_clientsession(rt.hass)
    try:
        async with session.request(
            method, f"{COOKIT_ADDON_URL}{path}", headers=HEADERS, timeout=TIMEOUT, **kw
        ) as resp:
            if resp.status >= 400:
                raise HomeAssistantError(
                    ERRORS.get(resp.status, f"The Cookit add-on failed: HTTP {resp.status}")
                )
            return await resp.json() if resp.status == 200 else None
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise HomeAssistantError(f"Cannot reach the Cookit add-on: {err}") from err


async def publish_cookit(rt: Runtime, recipe_id: str, unpublish: bool) -> dict[str, Any]:
    """Upload the recipe, or delete its upload. The result is stored in patches/<id>."""
    recipe = rt.get_recipe(recipe_id)
    ugr = recipe.get("cookit_ugr")
    if unpublish:
        if ugr:
            await _send(rt, "DELETE", f"/api/publish/{ugr['sourceId']}")
            rt.store.update(f"patches/{recipe_id}", {"cookit_ugr": None})
            rt.refresh()
        return {}
    # The add-on has no update call, so an upload is kept until it is unpublished.
    if ugr:
        return {"sourceId": ugr["sourceId"], "deeplink": ugr["deeplink"]}
    out = await _send(rt, "POST", "/api/publish", json={"recipe": recipe})
    ugr = {
        "sourceId": out["sourceId"],
        "deeplink": out["deeplink"],
        "publishedAt": dt_util.utcnow().isoformat(),
    }
    rt.store.update(f"patches/{recipe_id}", {"cookit_ugr": ugr})
    rt.refresh()
    return {"sourceId": ugr["sourceId"], "deeplink": ugr["deeplink"]}
