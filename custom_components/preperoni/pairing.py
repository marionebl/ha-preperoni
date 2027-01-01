"""Pairs a tablet with a code (device flow, RFC 8628).

The tablet shows a code. Someone who is signed in to Home Assistant types it in
the panel (/meal-plan?pair), and the tablet gets a token of its own.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any

from aiohttp import hdrs, web

from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN, PANEL_PATH

# The address that all tablets had before the pairing. It ends when each of them is paired.
KEY_SECRET = "device_secret"
KEY_TABLETS = "tablets"
# The name is on the page that approves, so a stranger must not choose it.
NAMES = {"kindle": "Kindle", "remarkable": "reMarkable"}
# Without vowels, a code is not a word. Without digits, 0 and O do not mix.
LETTERS = "BCDFGHJKLMNPQRSTVWXZ"
LIFETIME = 600
INTERVAL = 5
# Anyone can ask for a code. This limits the memory they can take.
MAX_WAITING = 50
MAX_BODY = 1024


@dataclass
class Waiting:
    """A tablet that shows a code."""

    user_code: str
    name: str
    ends: float
    token: str | None = None


# By the hash of the device code. A restart ends the wait.
WAITING: HassKey[dict[str, Waiting]] = HassKey(f"{DOMAIN}_pairing")


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _waiting(hass: HomeAssistant) -> dict[str, Waiting]:
    """The codes that have not ended."""
    waiting = hass.data.setdefault(WAITING, {})
    for key in [k for k, w in waiting.items() if w.ends <= time.monotonic()]:
        del waiting[key]
    return waiting


def is_paired(entry: ConfigEntry, request: web.Request) -> bool:
    """The request has the token of a paired tablet."""
    kind, _, token = request.headers.get(hdrs.AUTHORIZATION, "").partition(" ")
    # Hashes are compared, so the time tells nothing about the token.
    return kind == "Bearer" and any(t["token"] == _digest(token) for t in entry.data.get(KEY_TABLETS, []))


def _listed(entry: ConfigEntry) -> list[dict[str, Any]]:
    return [{k: t[k] for k in ("name", "since", "by")} for t in entry.data.get(KEY_TABLETS, [])]


@callback
def _store(hass: HomeAssistant, entry: ConfigEntry, tablets: list[dict[str, Any]]) -> None:
    data = {**entry.data, KEY_TABLETS: tablets}
    if {t["name"] for t in tablets} == set(NAMES.values()):
        data.pop(KEY_SECRET, None)
    hass.config_entries.async_update_entry(entry, data=data)


async def _body(request: web.Request) -> dict[str, Any]:
    """A small JSON object. Anything else is an empty one."""
    if request.content_length is None or request.content_length > MAX_BODY:
        return {}
    try:
        body = json.loads(await request.read())
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


class CodeView(HomeAssistantView):
    """Gives a tablet a code to show."""

    url = "/api/preperoni/pair/code"
    name = "api:preperoni:pair:code"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        name = NAMES.get(str((await _body(request)).get("client_id")))
        if name is None:
            return self.json({"error": "invalid_client"}, status_code=400)
        waiting = _waiting(request.app[KEY_HASS])
        if len(waiting) >= MAX_WAITING:
            return self.json({"error": "temporarily_unavailable"}, status_code=503)
        device_code = secrets.token_urlsafe(32)
        user_code = "".join(secrets.choice(LETTERS) for _ in range(8))
        waiting[_digest(device_code)] = Waiting(user_code, name, time.monotonic() + LIFETIME)
        return self.json({
            "device_code": device_code,
            "user_code": f"{user_code[:4]}-{user_code[4:]}",
            "verification_uri": f"/{PANEL_PATH}?pair",
            "expires_in": LIFETIME,
            "interval": INTERVAL,
        })


class TokenView(HomeAssistantView):
    """Gives a tablet its token after the approval."""

    url = "/api/preperoni/pair/token"
    name = "api:preperoni:pair:token"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        device_code = (await _body(request)).get("device_code")
        tablet = _waiting(request.app[KEY_HASS]).get(_digest(str(device_code)))
        if tablet is None:
            return self.json({"error": "expired_token"}, status_code=400)
        if tablet.token is None:
            return self.json({"error": "authorization_pending"}, status_code=400)
        # The token stays until the code ends, because an answer can get lost on the way.
        return self.json({"access_token": tablet.token, "token_type": "Bearer"})


class TabletsView(HomeAssistantView):
    """For the panel: lists, approves and removes tablets. Needs a login."""

    url = "/api/preperoni/tablets"
    name = "api:preperoni:tablets"

    def _entry(self, request: web.Request) -> ConfigEntry:
        entries = request.app[KEY_HASS].config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise web.HTTPServiceUnavailable
        return entries[0]

    async def get(self, request: web.Request) -> web.Response:
        return self.json(_listed(self._entry(request)))

    async def post(self, request: web.Request) -> web.Response:
        """{"code"} names the tablet, and with "yes" it gets its access. {"remove"} ends it."""
        hass, entry, body = request.app[KEY_HASS], self._entry(request), await _body(request)
        tablets = entry.data.get(KEY_TABLETS, [])
        if name := body.get("remove"):
            _store(hass, entry, [t for t in tablets if t["name"] != name])
            return self.json(_listed(entry))
        typed = "".join(c for c in str(body.get("code")).upper() if c.isalnum())
        tablet = next((w for w in _waiting(hass).values() if w.user_code == typed and not w.token), None)
        if tablet is None:
            return self.json({"message": "No tablet shows this code. A code ends after 10 minutes."}, status_code=404)
        if body.get("yes") is not True:
            return self.json({"name": tablet.name})
        token = secrets.token_urlsafe(32)
        new = {
            "name": tablet.name,
            "token": _digest(token),
            "since": dt_util.utcnow().isoformat(),
            "by": request["hass_user"].name,
        }
        _store(hass, entry, [*(t for t in tablets if t["name"] != tablet.name), new])
        tablet.token = token
        return self.json(_listed(entry))


PAIRING_VIEWS = (CodeView, TokenView, TabletsView)
