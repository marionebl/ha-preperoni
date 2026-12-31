"""Send a recipe to Bosch Cookit through the Cookit add-on."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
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


_LOGGER = logging.getLogger(__name__)


def settings(command: Any) -> list[str]:
    """The settings of the machine for a step. Same labels as `buildBadges` in the web app."""
    if not isinstance(command, dict):
        return []
    program, tool = command.get("program"), command.get("tool")
    tool = None if tool == "None" else tool
    if program == "ToolChange" and tool:
        return [f"{'Remove' if command.get('toolChangeAction') == 'Remove' else 'Add'} {tool.lower()}"]
    if program == "Weighing" and command.get("targetWeightG"):
        return [f"{command['targetWeightG']:g} g"]
    if program == "WeighingVolume" and command.get("targetVolumeMl"):
        return [f"{command['targetVolumeMl']:g} ml"]
    out = []
    if (temperature := command.get("targetTemperatureC")) is not None:
        out.append(f"{temperature:g} °C" if temperature > 0 else "Off")
    if seconds := command.get("durationSec"):
        out.append(f"{seconds:g} s" if seconds < 60 else f"{int(seconds / 60 + 0.5)} min")
    if speed := command.get("speedLevel"):
        out.append(f"Speed {round(speed, 1):g}")
    if tool:
        out.append(tool)
    if lid := command.get("lidState"):
        out.append("Lid closed" if lid == "Closed" else "Lid open")
    if cup := command.get("measuringCupState"):
        out.append("Cup in" if cup == "Inserted" else "Cup out")
    return out


def _signature(recipe: dict[str, Any]) -> str:
    """Changes when the Cookit would cook something else."""
    parts = [recipe.get(k) for k in ("title", "ingredients", "steps", "cookit_steps")]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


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
    signature = _signature(recipe)
    # Uploads from before 0.11.0 have no signature and stay.
    if ugr and ugr.get("signature", signature) == signature:
        return {"sourceId": ugr["sourceId"], "deeplink": ugr["deeplink"]}
    old = ugr
    out = await _send(rt, "POST", "/api/publish", json={"recipe": recipe})
    ugr = {
        "sourceId": out["sourceId"],
        "deeplink": out["deeplink"],
        "publishedAt": dt_util.utcnow().isoformat(),
        "signature": signature,
    }
    rt.store.update(f"patches/{recipe_id}", {"cookit_ugr": ugr})
    rt.refresh()
    if old:
        # The add-on has no update call.
        try:
            await _send(rt, "DELETE", f"/api/publish/{old['sourceId']}")
        except HomeAssistantError as err:
            _LOGGER.warning("The old upload of %s stays in the Cookit cloud: %s", recipe_id, err)
    return {"sourceId": ugr["sourceId"], "deeplink": ugr["deeplink"]}
