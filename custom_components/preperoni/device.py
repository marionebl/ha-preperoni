"""The recipes, their pictures and handwriting on them, for the e-ink apps.

A device has no Home Assistant login. The token of a paired tablet opens these
routes and nothing else (pairing.py). Until each tablet is paired, the secret
address from before the pairing opens them too.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import logging
from typing import Any

from aiohttp import ClientError, hdrs, web
from PIL import Image, ImageOps

from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from . import ai, texts
from .const import DOMAIN
from .cookit import publish_cookit, settings
from .ink import Changed, answer, read, undo
from .pairing import KEY_SECRET, is_paired
from .runtime import Runtime
from .views import raw_servings

URL = "/api/preperoni/device/{secret}"
# In place of the secret: the request has a token.
PAIRED = "paired"
# Raise it when the shape changes, so that devices fetch again.
FORMAT = 4
MAX_PAGE = 2 * 1024 * 1024
MAX_SIDE = 1200
WRITING_LOCK = f"{DOMAIN}_writing"

_LOGGER = logging.getLogger(__name__)


def _base_servings(recipe: dict[str, Any], servings: Any) -> int | float:
    """What the amounts are written for. Same rule as `baseServings` in the web app."""
    if "kptncook.com" in str(recipe.get("url") or ""):
        return 1
    return servings if isinstance(servings, (int, float)) and servings > 0 else 2


def _key(source: str) -> str:
    return hashlib.sha256(source.encode()).hexdigest()[:16]


def _web(url: Any) -> str | None:
    return url if isinstance(url, str) and url.startswith(("http://", "https://")) else None


def _steps(raw: Any, language: str = "en") -> list[dict[str, Any]]:
    steps = [s if isinstance(s, dict) else {"title": s} for s in raw or []]
    return [
        {
            "title": s["title"],
            "image": _key(url) if (url := _web(s.get("imageUrl"))) else None,
            "settings": settings(s.get("cookitCommand"), language),
        }
        for s in steps
        if isinstance(s.get("title"), str) and s["title"].strip()
    ]


def _cookit(recipe: dict[str, Any]) -> dict[str, Any] | None:
    """The steps for the Cookit, or why it cannot cook this. None: not converted yet."""
    if recipe.get("cookit_unsuitable"):
        reason = recipe.get("cookit_unsuitable_reason") or "The Cookit cannot cook this recipe."
        return {"steps": [], "unsuitable": reason}
    steps = _steps(recipe.get("cookit_steps"))
    return {"steps": steps, "unsuitable": None} if steps else None


def _cover(rt: Runtime, recipe: dict[str, Any]) -> str | None:
    """The address of the photo, or the id when only a file on this server exists."""
    return _web(recipe.get("image_url")) or (recipe["id"] if rt.photo_url(recipe["id"]) else None)


def _texts(rt: Runtime, raw: dict[str, Any], recipe: dict[str, Any]) -> dict[str, Any]:
    """Both languages with the settings of the Cookit. `texts` is None until the recipe is translated."""
    language, both = texts.stored(rt, recipe)
    if both:
        both = {
            lang: {**text, "cookit": [
                {"title": title, "settings": step["settings"]}
                for title, step in zip(text["cookit"], _steps(raw.get("cookit_steps"), lang), strict=False)
            ]}
            for lang, text in both.items()
        }
    return {"language": language, "texts": both}


def _build(rt: Runtime, rid: str, r: dict[str, Any], portions: Any, servings: Any) -> dict[str, Any]:
    recipe = {
        "id": rid,
        "title": r.get("title") or "Untitled",
        "minutes": r.get("total_time_min") or r.get("active_time_min"),
        "base": _base_servings(r, servings),
        "portions": portions,
        "tags": r.get("tags") or [],
        "ingredients": [
            {
                "name": i.get("name") or i.get("raw") or "",
                "quantity": i.get("quantity"),
                "unit": i.get("unit"),
            }
            for i in r.get("ingredients") or []
        ],
        "steps": _steps(r.get("normal_steps") or r.get("steps")),
        "cookit": _cookit(r),
        "image": _key(cover) if (cover := _cover(rt, r)) else None,
    }
    return {**recipe, **_texts(rt, r, recipe)}


def build_document(rt: Runtime) -> dict[str, Any]:
    """Recipes, this week and today."""
    snap = rt.snapshot
    overlay = rt.store.data("state", "overlay") or {}
    removed = overlay.get("removed") or {}
    wanted = overlay.get("servings") or {}
    written = raw_servings(rt.store)
    recipes = [
        _build(rt, rid, r, wanted.get(rid) or snap.portions, written.get(rid))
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


def _translate_week(rt: Runtime) -> None:
    snap = rt.snapshot
    ids = dict.fromkeys([snap.today_id, *(e.id for e in snap.entries if not e.status)])
    texts.translate_week(rt, [_build(rt, i, snap.recipes[i], None, None) for i in ids if i in snap.recipes])


async def _picture(hass: HomeAssistant, rt: Runtime, recipe: dict[str, Any], key: str) -> bytes | None:
    """The original of a picture of this recipe."""
    cover = _cover(rt, recipe)
    if cover and _key(cover) == key and rt.photo_url(recipe["id"]):
        return await hass.async_add_executor_job((rt.photo_dir / f"{recipe['id']}.jpg").read_bytes)
    steps = [s for kind in ("steps", "normal_steps", "cookit_steps") for s in recipe.get(kind) or []]
    urls = [cover, *(s.get("imageUrl") for s in steps if isinstance(s, dict))]
    url = next((u for u in map(_web, urls) if u and _key(u) == key), None)
    if not url:
        return None
    async with asyncio.timeout(30), async_get_clientsession(hass).get(url) as resp:
        resp.raise_for_status()
        return await resp.read()


def _for_paper(body: bytes, size: tuple[int, int]) -> bytes:
    """Cropped to the size, in the 16 grays of e-ink, as a PNG."""
    with Image.open(io.BytesIO(body)) as image:
        image.draft("RGB", size)
        picture = ImageOps.exif_transpose(image)
        if picture.has_transparency_data:
            picture = picture.convert("RGBA")
            picture = Image.alpha_composite(Image.new("RGBA", picture.size, "white"), picture)
        gray = ImageOps.autocontrast(ImageOps.fit(picture.convert("RGB"), size).convert("L"), cutoff=1)
    grays = Image.new("P", (1, 1))
    grays.putpalette([v * 17 for v in range(16) for _ in range(3)])
    out = io.BytesIO()
    gray.convert("RGB").quantize(palette=grays, dither=Image.Dither.FLOYDSTEINBERG).save(out, "PNG", bits=4)
    return out.getvalue()


class NotPaired(web.HTTPException):
    """Not HTTPUnauthorized: Home Assistant counts that one as a failed login and can ban the address."""

    status_code = 401


def _runtime(request: web.Request, secret: str) -> Runtime:
    """The recipes, or 401 without a good token, or 404 without the secret."""
    for entry in request.app[KEY_HASS].config_entries.async_loaded_entries(DOMAIN):
        if secret == PAIRED:
            if is_paired(entry, request):
                return entry.runtime_data
            raise NotPaired
        expected = entry.data.get(KEY_SECRET)
        if expected and hmac.compare_digest(secret.encode(), expected.encode()):
            return entry.runtime_data
    raise web.HTTPNotFound


def _recipe(rt: Runtime, recipe_id: str) -> dict[str, Any]:
    recipe = rt.snapshot.recipes.get(recipe_id)
    if recipe is None:
        raise web.HTTPNotFound
    return recipe


class DeviceView(HomeAssistantView):
    """Serves the document."""

    url = URL
    name = "api:preperoni:device"
    requires_auth = False

    async def get(self, request: web.Request, secret: str) -> web.Response:
        rt = _runtime(request, secret)
        _translate_week(rt)
        # "Today" and the week change with the date, without a new revision.
        tag = f'"{FORMAT}-{rt.store.rev}-{dt_util.now().date().isoformat()}"'
        headers = {hdrs.ETAG: tag, hdrs.CACHE_CONTROL: "private, no-cache"}
        if request.headers.get(hdrs.IF_NONE_MATCH) == tag:
            return web.Response(status=304, headers=headers)
        response = self.json(build_document(rt), headers=headers)
        response.enable_compression()
        return response


class PictureView(HomeAssistantView):
    """A photo of a recipe or of a step, ready for an e-ink screen."""

    url = URL + "/picture/{recipe_id}/{key}"
    name = "api:preperoni:device:picture"
    requires_auth = False

    async def get(self, request: web.Request, secret: str, recipe_id: str, key: str) -> web.Response:
        rt = _runtime(request, secret)
        recipe = _recipe(rt, recipe_id)
        try:
            width, height = (int(request.query[side]) for side in ("w", "h"))
        except (KeyError, ValueError):
            raise web.HTTPBadRequest from None
        if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE):
            raise web.HTTPBadRequest
        hass = request.app[KEY_HASS]
        try:
            body = await _picture(hass, rt, recipe, key)
            if body is None:
                return web.Response(status=404)
            png = await hass.async_add_executor_job(_for_paper, body, (width, height))
        except (ClientError, TimeoutError, OSError, ValueError, Image.DecompressionBombError) as err:
            _LOGGER.debug("Picture %s of %s failed: %s", key, recipe_id, err)
            return web.Response(status=502)
        return web.Response(body=png, content_type="image/png")


class InkView(HomeAssistantView):
    """The agent reads a page with handwriting. The answer is one JSON object a line."""

    url = URL + "/ink/{recipe_id}"
    name = "api:preperoni:device:ink"
    requires_auth = False

    async def post(self, request: web.Request, secret: str, recipe_id: str) -> web.StreamResponse:
        rt = _runtime(request, secret)
        recipe = _recipe(rt, recipe_id)
        page = bytearray()
        async for chunk in request.content.iter_chunked(65536):
            page += chunk
            if len(page) > MAX_PAGE:
                raise web.HTTPRequestEntityTooLarge(max_size=MAX_PAGE, actual_size=len(page))
        if not page.startswith(b"\x89PNG\r\n\x1a\n"):
            raise web.HTTPBadRequest
        hass = request.app[KEY_HASS]
        base = _base_servings(recipe, raw_servings(rt.store).get(recipe_id))
        try:
            shown = float(request.query.get("portions", base))
        except ValueError:
            raise web.HTTPBadRequest from None

        response = web.StreamResponse(headers={hdrs.CONTENT_TYPE: "application/x-ndjson"})
        await response.prepare(request)
        sends: list[asyncio.Task[None]] = []

        def line(event: dict[str, Any]) -> bytes:
            return json.dumps(event, ensure_ascii=False).encode() + b"\n"

        def say(reply: str) -> None:
            sends.append(hass.async_create_task(response.write(line({"reply": reply}))))

        # One at a time: a token that leaks must not start many AI tasks.
        lock = hass.data.setdefault(WRITING_LOCK, asyncio.Lock())
        try:
            async with lock:
                event = {"result": await answer(hass, rt, recipe_id, bytes(page), shown, base, say)}
        except Changed as err:
            event = {"error": str(err)}
        except Exception as err:  # noqa: BLE001 - the tablet needs an answer
            _LOGGER.log(
                logging.WARNING if isinstance(err, (HomeAssistantError, TimeoutError)) else logging.ERROR,
                "The agent could not answer the handwriting", exc_info=err)
            event = {"error": "The agent could not answer. Please try again."}
        await asyncio.gather(*sends)
        await response.write(line(event))
        await response.write_eof()
        return response


class TextView(HomeAssistantView):
    """Turns handwriting into typed text for a text field."""

    url = URL + "/text"
    name = "api:preperoni:device:text"
    requires_auth = False

    async def post(self, request: web.Request, secret: str) -> web.Response:
        _runtime(request, secret)
        page = bytearray()
        async for chunk in request.content.iter_chunked(65536):
            page += chunk
            if len(page) > MAX_PAGE:
                raise web.HTTPRequestEntityTooLarge(max_size=MAX_PAGE, actual_size=len(page))
        if not page.startswith(b"\x89PNG\r\n\x1a\n"):
            raise web.HTTPBadRequest
        hass = request.app[KEY_HASS]
        try:
            # One at a time, as in InkView.
            async with hass.data.setdefault(WRITING_LOCK, asyncio.Lock()):
                return self.json({"text": await read(hass, bytes(page))})
        except Exception as err:  # noqa: BLE001 - the tablet needs an answer
            _LOGGER.log(
                logging.WARNING if isinstance(err, (HomeAssistantError, TimeoutError)) else logging.ERROR,
                "The handwriting could not be read", exc_info=err)
            return self.json({"error": "The handwriting could not be read."}, status_code=502)


class UndoView(HomeAssistantView):
    """Takes back the last edit that handwriting made."""

    url = URL + "/undo/{recipe_id}"
    name = "api:preperoni:device:undo"
    requires_auth = False

    async def post(self, request: web.Request, secret: str, recipe_id: str) -> web.Response:
        rt = _runtime(request, secret)
        _recipe(rt, recipe_id)
        return web.Response(status=204 if undo(rt, recipe_id) else 409)


class CookitView(HomeAssistantView):
    """Writes the steps for the Cookit, or uploads the recipe to its cloud."""

    url = URL + "/cookit/{recipe_id}/{action:convert|send}"
    name = "api:preperoni:device:cookit"
    requires_auth = False

    async def post(self, request: web.Request, secret: str, recipe_id: str, action: str) -> web.Response:
        rt = _runtime(request, secret)
        _recipe(rt, recipe_id)
        try:
            # One at a time, as in InkView.
            async with request.app[KEY_HASS].data.setdefault(WRITING_LOCK, asyncio.Lock()):
                if action == "convert":
                    await ai.cookit_convert(rt, recipe_id)
                    cookit = _cookit(_recipe(rt, recipe_id)) or {}
                    return self.json({"unsuitable": cookit.get("unsuitable")})
                return self.json({"link": (await publish_cookit(rt, recipe_id, False))["deeplink"]})
        except (HomeAssistantError, TimeoutError) as err:
            _LOGGER.warning("Cookit %s of %s failed: %s", action, recipe_id, err)
            return self.json({"error": str(err) or "Home Assistant took too long."}, status_code=502)


class TranslateView(HomeAssistantView):
    """Translates a recipe. The next document has it in both languages."""

    url = URL + "/translate/{recipe_id}"
    name = "api:preperoni:device:translate"
    requires_auth = False

    async def post(self, request: web.Request, secret: str, recipe_id: str) -> web.Response:
        rt = _runtime(request, secret)
        recipe = _build(rt, recipe_id, _recipe(rt, recipe_id), None, None)
        try:
            await texts.translate(rt, recipe)
        except (HomeAssistantError, TimeoutError) as err:
            _LOGGER.warning("Translation of %s failed: %s", recipe_id, err)
            return self.json({"error": str(err) or "Home Assistant took too long."}, status_code=502)
        return self.json({})


VIEWS = (DeviceView, PictureView, InkView, TextView, UndoView, CookitView, TranslateView)
