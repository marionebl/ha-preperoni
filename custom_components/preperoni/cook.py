"""Cook mode: one shared session in state/cook, voice service, Cookit follow."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .const import COOKIT_ADDON_URL
from .runtime import Runtime

_LOGGER = logging.getLogger(__name__)
PATH = "state/cook"
# Home Connect allows about 1000 calls a day, so poll rarely and give up when idle.
FOLLOW_INTERVAL = timedelta(seconds=10)
FOLLOW_GIVE_UP = timedelta(minutes=30)
TIMEOUT = aiohttp.ClientTimeout(total=10)


def step_list(recipe: dict[str, Any], mode: str) -> list[dict[str, Any]]:
    """The steps of a mode; same rule as the web app."""
    own = recipe.get("cookit_steps" if mode == "cookit" else "normal_steps")
    return own if isinstance(own, list) and own else recipe.get("steps") or []


def view(rt: Runtime) -> dict[str, Any] | None:
    """The running session with its current step, or None."""
    doc = rt.store.data("state", "cook")
    recipe = rt.snapshot.recipes.get((doc or {}).get("recipe_id") or "")
    if doc is None or recipe is None:
        return None
    mode = "cookit" if doc.get("mode") == "cookit" else "normal"
    steps = step_list(recipe, mode)
    if not steps:
        return None
    step = min(max(int(doc.get("step") or 0), 0), len(steps) - 1)
    return {
        "recipe_id": recipe["id"],
        "recipe_title": recipe.get("title"),
        "mode": mode,
        "step": step,
        "number": step + 1,
        "total": len(steps),
        "text": steps[step].get("title") or "",
    }


def _write(rt: Runtime, recipe_id: str, mode: str, step: int, by: str) -> None:
    rt.store.set(
        PATH,
        {
            "recipe_id": recipe_id,
            "mode": mode,
            "step": step,
            "by": by,
            "updated_at": dt_util.utcnow().isoformat(),
        },
    )
    rt.refresh()


def _response(rt: Runtime) -> dict[str, Any]:
    v = view(rt)
    assert v is not None
    speech = f"Schritt {v['number']} von {v['total']}: {v['text']}"
    if v["number"] == v["total"]:
        speech += " Das ist der letzte Schritt."
    return {**v, "speech": speech}


async def cook_step(rt: Runtime, d: dict[str, Any]) -> dict[str, Any]:
    """The preperoni.cook_step service."""
    action = d["action"]
    if action == "start":
        if not d.get("recipe_id"):
            raise ServiceValidationError("recipe_id is needed to start.")
        recipe = rt.get_recipe(d["recipe_id"])
        has_cookit = bool(recipe.get("cookit_steps")) and bool(recipe.get("cookit_ugr"))
        mode = d.get("mode") or ("cookit" if has_cookit else "normal")
        total = len(step_list(recipe, mode))
        if not total:
            raise ServiceValidationError("This recipe has no steps.")
        _write(rt, recipe["id"], mode, min(d.get("step", 0), total - 1), "voice")
    elif action == "stop":
        rt.store.delete(PATH)
        rt.refresh()
        return {}
    else:
        v = view(rt)
        if v is None:
            raise ServiceValidationError("No recipe is being cooked.")
        step = v["step"] + {"next": 1, "back": -1}.get(action, 0)
        if action != "repeat":
            _write(rt, v["recipe_id"], v["mode"], min(max(step, 0), v["total"] - 1), "voice")
    return _response(rt)


class CookitFollow:
    """Moves the session when the Cookit moves to another step."""

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self._last: int | None = None  # the Cookit's own last step number
        self._matched = dt_util.utcnow()

    async def tick(self, _now: Any) -> None:
        rt = self.rt
        doc = rt.store.data("state", "cook")
        recipe = rt.snapshot.recipes.get((doc or {}).get("recipe_id") or "")
        source_id = ((recipe or {}).get("cookit_ugr") or {}).get("sourceId")
        if doc is None or not source_id:
            self._last = None
            return
        now = dt_util.utcnow()
        # Any session write counts as activity, so a new start resumes polling.
        since = dt_util.parse_datetime(doc.get("updated_at") or "") or now
        if now - max(since, self._matched) > FOLLOW_GIVE_UP:
            return
        state = await self._state(rt.hass)
        cookit_recipe = (state or {}).get("recipe") or {}
        number = ((state or {}).get("step") or {}).get("number")
        if cookit_recipe.get("sourceId") != source_id or not isinstance(number, int):
            return
        self._matched = now
        if number != self._last:
            self._last = number
            _write(rt, recipe["id"], "cookit", number - 1, "cookit")

    async def _state(self, hass: HomeAssistant) -> dict[str, Any] | None:
        try:
            async with async_get_clientsession(hass).get(
                f"{COOKIT_ADDON_URL}/api/state", timeout=TIMEOUT
            ) as resp:
                if resp.status != 200:
                    _LOGGER.debug("Cookit add-on state: HTTP %s", resp.status)
                    return None
                data = await resp.json()
                return data if isinstance(data, dict) else None
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
            _LOGGER.debug("Cookit add-on state failed: %s", err)
            return None
