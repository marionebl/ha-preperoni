"""Passes requests of the web app and of the tablets on to the app."""

from __future__ import annotations

import logging

from aiohttp import ClientError, hdrs, web

from homeassistant.components.http import KEY_HASS, HomeAssistantView

from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN, SERVER_URL
from .server import TIMEOUT

_LOGGER = logging.getLogger(__name__)
REQUEST_HEADERS = (hdrs.AUTHORIZATION, hdrs.CONTENT_TYPE, hdrs.CONTENT_LENGTH, hdrs.IF_NONE_MATCH)
ANSWER_HEADERS = (hdrs.CONTENT_TYPE, hdrs.ETAG, hdrs.CACHE_CONTROL)


async def _forward(request: web.Request, headers: dict[str, str]) -> web.StreamResponse:
    """404 while the app is away: a tablet then keeps its token and its recipes."""
    entries = request.app[KEY_HASS].config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise web.HTTPNotFound
    url = f"{SERVER_URL}{request.raw_path}"
    data = request.content if request.method == "POST" and request.can_read_body else None
    try:
        async with entries[0].runtime_data.session.request(
            request.method, url, headers=headers, data=data, timeout=TIMEOUT
        ) as resp:
            out = {name: resp.headers[name] for name in ANSWER_HEADERS if name in resp.headers}
            # A 401 as a response: as an exception, Home Assistant counts it as a failed login.
            if "ndjson" not in resp.content_type:
                answer = web.Response(status=resp.status, headers=out, body=await resp.read())
                if resp.content_type == "application/json":
                    answer.enable_compression()
                return answer
            stream = web.StreamResponse(status=resp.status, headers=out)
            await stream.prepare(request)
            async for chunk in resp.content.iter_any():
                await stream.write(chunk)
            await stream.write_eof()
            return stream
    except (ClientError, TimeoutError) as err:
        _LOGGER.warning("The Preperoni app does not answer: %s", err)
        raise web.HTTPNotFound from err


def _headers(request: web.Request) -> dict[str, str]:
    return {name: request.headers[name] for name in REQUEST_HEADERS if name in request.headers}


class TabletView(HomeAssistantView):
    """For the e-ink apps. They have no login here: the app checks the token of a paired tablet."""

    url = "/api/preperoni/device/paired"
    extra_urls = [url + "/{path:.+}", "/api/preperoni/pair/{path:code|token}"]
    name = "api:preperoni:tablet"
    requires_auth = False

    async def get(self, request: web.Request, path: str = "") -> web.StreamResponse:
        if path == "groceries":
            return await self._groceries(request)
        return await _forward(request, _headers(request))

    async def post(self, request: web.Request, path: str = "") -> web.StreamResponse:
        if path == "groceries":
            return await self._groceries(request)
        return await _forward(request, _headers(request))

    async def _groceries(self, request: web.Request) -> web.Response:
        token = request.headers.get(hdrs.AUTHORIZATION)
        if not token:
            return web.Response(status=401)
        check = request.clone(method="GET", rel_url=self.url)
        paired = await _forward(check, {hdrs.AUTHORIZATION: token})
        if paired.status != 200:
            return web.Response(status=paired.status)

        call = request.app[KEY_HASS].services.async_call
        target = {"entity_id": "todo.shopping_list"}
        change = None
        if request.method == "POST":
            if request.content_type != "application/json":
                raise web.HTTPUnsupportedMediaType
            try:
                change = await request.json()
            except ValueError as err:
                raise web.HTTPBadRequest from err
            if not isinstance(change, dict) or set(change) not in ({"add"}, {"complete"}):
                raise web.HTTPBadRequest
            value = next(iter(change.values()))
            if not isinstance(value, str) or not value.strip() or len(value) > 512:
                raise web.HTTPBadRequest

        try:
            if change and "add" in change:
                await call("todo", "add_item", {**target, "item": value.strip()}, blocking=True)
                return web.Response(status=204)
            result = await call(
                "todo", "get_items", {**target, "status": ["needs_action"]},
                blocking=True, return_response=True,
            )
            if not result or "items" not in result.get("todo.shopping_list", {}):
                raise web.HTTPServiceUnavailable
            items = [item for item in result["todo.shopping_list"]["items"] if item.get("status") == "needs_action"]
            if change:
                if not any(item.get("uid") == value for item in items):
                    raise web.HTTPConflict
                await call("todo", "update_item", {**target, "item": value, "status": "completed"}, blocking=True)
                return web.Response(status=204)
        except HomeAssistantError as err:
            raise web.HTTPServiceUnavailable from err
        if request.query.get("details") == "1":
            data = [{"uid": item["uid"], "summary": item["summary"]} for item in items]
        else:
            data = [item["summary"] for item in items]
        return web.json_response(data, headers={hdrs.CACHE_CONTROL: "private, no-store"})


class TabletsView(HomeAssistantView):
    """Lists, approves and removes tablets. Needs a login."""

    url = "/api/preperoni/tablets"
    name = "api:preperoni:tablets"

    async def get(self, request: web.Request) -> web.StreamResponse:
        return await _forward(request, {})

    async def post(self, request: web.Request) -> web.StreamResponse:
        headers = {k: v for k, v in _headers(request).items() if k != hdrs.AUTHORIZATION}
        return await _forward(request, {**headers, "X-Signed-In-As": request["hass_user"].name or ""})
