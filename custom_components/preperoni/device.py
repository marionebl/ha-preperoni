"""One read-only document with all recipes, for the e-ink apps.

A device has no Home Assistant login. A secret in the address opens this
document and nothing else.
"""

from __future__ import annotations

import hmac
import secrets
from typing import Any

from aiohttp import hdrs, web

from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .runtime import Runtime
from .views import raw_servings

URL = "/api/preperoni/device/{secret}"
KEY_SECRET = "device_secret"
# Raise it when the shape changes, so that devices fetch again.
FORMAT = 1


def device_path(hass: HomeAssistant, entry: ConfigEntry) -> str:
    """The address of the document; creates the secret at first use."""
    secret = entry.data.get(KEY_SECRET)
    if not secret:
        secret = secrets.token_urlsafe(32)
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, KEY_SECRET: secret}
        )
    return URL.format(secret=secret)


def _base_servings(recipe: dict[str, Any], servings: Any) -> int | float:
    """What the amounts are written for. Same rule as `baseServings` in the web app."""
    if "kptncook.com" in str(recipe.get("url") or ""):
        return 1
    return servings if isinstance(servings, (int, float)) and servings > 0 else 2


def _steps(recipe: dict[str, Any]) -> list[str]:
    titles = [
        s.get("title") if isinstance(s, dict) else s for s in recipe.get("steps") or []
    ]
    return [t for t in titles if isinstance(t, str) and t.strip()]


def build_document(rt: Runtime) -> dict[str, Any]:
    """Recipes, this week and today."""
    snap = rt.snapshot
    overlay = rt.store.data("state", "overlay") or {}
    removed = overlay.get("removed") or {}
    wanted = overlay.get("servings") or {}
    written = raw_servings(rt.store)
    recipes = [
        {
            "id": rid,
            "title": r.get("title") or "Untitled",
            "minutes": r.get("total_time_min") or r.get("active_time_min"),
            "base": _base_servings(r, written.get(rid)),
            "portions": wanted.get(rid) or snap.portions,
            "tags": r.get("tags") or [],
            "ingredients": [
                {
                    "name": i.get("name") or i.get("raw") or "",
                    "quantity": i.get("quantity"),
                    "unit": i.get("unit"),
                }
                for i in r.get("ingredients") or []
            ],
            "steps": _steps(r),
        }
        for rid, r in snap.recipes.items()
        if not removed.get(rid)
    ]
    known = {r["id"] for r in recipes}
    return {
        "week": snap.week,
        "today": snap.today_id if snap.today_id in known else None,
        "plan": [
            {"id": e.id, "day": e.day, "status": e.status}
            for e in snap.entries
            if e.id in known and e.status != "discarded"
        ],
        "recipes": recipes,
    }


class DeviceView(HomeAssistantView):
    """Serves the document to whoever knows the secret."""

    url = URL
    name = "api:preperoni:device"
    requires_auth = False

    async def get(self, request: web.Request, secret: str) -> web.Response:
        hass = request.app[KEY_HASS]
        for entry in hass.config_entries.async_loaded_entries(DOMAIN):
            expected = entry.data.get(KEY_SECRET)
            if expected and hmac.compare_digest(secret.encode(), expected.encode()):
                return self._answer(request, entry.runtime_data)
        return web.Response(status=404)

    def _answer(self, request: web.Request, rt: Runtime) -> web.Response:
        # "Today" and the week change with the date, without a new revision.
        tag = f'"{FORMAT}-{rt.store.rev}-{dt_util.now().date().isoformat()}"'
        headers = {hdrs.ETAG: tag, hdrs.CACHE_CONTROL: "private, no-cache"}
        if request.headers.get(hdrs.IF_NONE_MATCH) == tag:
            return web.Response(status=304, headers=headers)
        response = self.json(build_document(rt), headers=headers)
        response.enable_compression()
        return response
