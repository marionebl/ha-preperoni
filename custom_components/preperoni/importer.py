"""Recipe import from a URL: JSON-LD first, Cookit add-on, then ai_task."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .const import AI_TASK_ENTITY, COOKIT_ADDON_URL, COOKIT_HOST, COOKIT_RECIPE_URL
from .runtime import Runtime

_LOGGER = logging.getLogger(__name__)
FETCH_TIMEOUT = aiohttp.ClientTimeout(total=15)
# Some sites block clients without a browser-like agent.
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)
AI_TEXT_LIMIT = 30_000
# Same id shape as the Cookit add-on accepts.
COOKIT_PAGE = re.compile(re.escape(COOKIT_RECIPE_URL) + r"([A-Za-z0-9-]{1,64})/?(?:[?#].*)?")
SOURCE_ID = re.compile(
    r"sourceId=([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)

AI_STRUCTURE: dict[str, Any] = {
    "title": {"description": "The recipe title", "required": True, "selector": {"text": {}}},
    "servings": {
        "description": "Number of servings, if the page says",
        "selector": {"number": {"min": 1, "max": 1000, "mode": "box"}},
    },
    "active_time_min": {
        "description": "Active or prep time in minutes, if the page says",
        "selector": {"number": {"min": 0, "max": 100000, "mode": "box"}},
    },
    "total_time_min": {
        "description": "Total time in minutes, if the page says",
        "selector": {"number": {"min": 0, "max": 100000, "mode": "box"}},
    },
    "ingredients": {
        "description": "Ingredient lines exactly as they appear on the page",
        "required": True,
        "selector": {"text": {"multiple": True}},
    },
    "steps": {
        "description": "Cooking steps in order, one string per step",
        "required": True,
        "selector": {"text": {"multiple": True}},
    },
}

# Parser for ingredient lines

_FRACTIONS = {"½": 0.5, "¼": 0.25, "¾": 0.75, "⅓": 1 / 3, "⅔": 2 / 3, "⅛": 0.125}
_FR = "".join(_FRACTIONS)
_NUM = rf"\d+\s+\d+/\d+|\d+/\d+|\d+(?:[.,]\d+)?[{_FR}]?|[{_FR}]"
_QTY = re.compile(
    rf"^({_NUM})(?:\s*[-–—]\s*(?:{_NUM})|\s+(?:to|bis)\s+(?:{_NUM}))?\s*(.*)$", re.S
)
_UNITS = {
    u.lower()
    for u in (
        "g kg mg ml l dl cl oz lb lbs tsp tbsp cup cups teaspoon teaspoons tablespoon "
        "tablespoons pound pounds ounce ounces pinch clove cloves can cans package "
        "packages pkg bunch stalk stalks stick sticks slice slices leaf leaves sheet "
        "sheets sprig sprigs box pint quart gallon handful dash piece pieces stk "
        "EL TL Bd. Msp. Prise Prisen Bund Stange Stangen Stück Zehe Zehen Scheibe "
        "Scheiben Pkg. Pck. Pk. Becher Dose Dosen Glas"
    ).split()
}


def _number(text: str) -> float:
    for ch, val in _FRACTIONS.items():
        if text.endswith(ch):
            return (float(text[:-1].replace(",", ".")) if text[:-1] else 0) + val
        if text == ch:
            return val
    parts = text.split()
    if "/" in parts[-1]:
        top, bottom = parts[-1].split("/")
        return sum(float(p) for p in parts[:-1]) + int(top) / int(bottom)
    return float(text.replace(",", "."))


def parse_ingredient(raw: str) -> dict[str, Any]:
    """Split a line into quantity, unit and name (range: lower bound)."""
    qty: float | None = None
    rest = raw.strip()
    if m := _QTY.match(rest):
        qty, rest = _number(m.group(1)), m.group(2)
        qty = int(qty) if qty == int(qty) else round(qty, 4)
    unit: str | None = None
    head, _, tail = rest.partition(" ")
    if tail.strip() and head.lower().rstrip(",") in _UNITS:
        unit, rest = head.rstrip(","), tail.strip()
        if rest.lower().startswith("of "):
            rest = rest[3:]
    return {"raw": raw, "name": rest or raw.strip(), "quantity": qty, "unit": unit}


def parse_duration(iso: Any) -> int | None:
    """ISO-8601 duration to whole minutes (seconds are dropped)."""
    if not isinstance(iso, str):
        return None
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:\d+(?:\.\d+)?S)?)?", iso)
    if not m or not any(m.groups()):
        return None
    days, hours, minutes = (int(g or 0) for g in m.groups())
    return days * 1440 + hours * 60 + minutes


# HTML

_SKIP = {"script", "style", "noscript", "template", "svg"}


class _Page(HTMLParser):
    """Collects JSON-LD blocks, og:image and the visible text."""

    def __init__(self) -> None:
        super().__init__()
        self.ld: list[str] = []
        self.og_image: str | None = None
        self._text: list[str] = []
        self._skip = 0
        self._in_ld = False
        self._ld_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "script" and (a.get("type") or "").lower() == "application/ld+json":
            self._in_ld, self._ld_buf = True, []
        if tag == "meta" and a.get("property") == "og:image" and not self.og_image:
            self.og_image = a.get("content") or None
        if tag in _SKIP:
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._in_ld:
            self.ld.append("".join(self._ld_buf))
            self._in_ld = False
        if tag in _SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._in_ld:
            self._ld_buf.append(data)
        elif not self._skip:
            self._text.append(data)

    @property
    def text(self) -> str:
        return re.sub(r"\s+", " ", " ".join(self._text)).strip()


def _page(html: str) -> _Page:
    page = _Page()
    page.feed(html)
    page.close()
    return page


def _clean(value: Any) -> str:
    return unescape(re.sub(r"<[^>]+>", "", value)).strip() if isinstance(value, str) else ""


# schema.org Recipe

def _find_recipe(data: Any) -> dict[str, Any] | None:
    if isinstance(data, list):
        return next((r for item in data if (r := _find_recipe(item))), None)
    if not isinstance(data, dict):
        return None
    types = data.get("@type")
    if types == "Recipe" or (isinstance(types, list) and "Recipe" in types):
        return data
    return _find_recipe(data.get("@graph"))


def _image(value: Any) -> str | None:
    if isinstance(value, str):
        return value or None
    if isinstance(value, list):
        return next((i for v in value if (i := _image(v))), None)
    if isinstance(value, dict):
        return _image(value.get("url"))
    return None


def _servings(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, list):
        return next((n for v in value if (n := _servings(v)) is not None), None)
    if isinstance(value, str) and (m := re.match(r"\s*(\d+)", value)):
        return int(m.group(1))
    return None


def _steps(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, str):
        return [_step(line) for line in re.split(r"[\r\n]+|<br\s*/?>", value) if _clean(line)]
    if isinstance(value, list):
        return [s for item in value for s in _steps(item)]
    if isinstance(value, dict):
        if "itemListElement" in value:  # HowToSection
            return _steps(value["itemListElement"])
        text = _clean(value.get("text")) or _clean(value.get("name"))
        return [_step(text, _image(value.get("image")))] if text else []
    return []


def _step(text: str, image: str | None = None) -> dict[str, Any]:
    return {"title": _clean(text), "imageUrl": image, "ingredientNames": []}


def _from_json_ld(html: str) -> dict[str, Any] | None:
    """The first Recipe block that lists ingredients, as a raw recipe."""
    page = _page(html)
    for block in page.ld:
        try:
            data = _find_recipe(json.loads(block))
        except ValueError:
            continue
        ings = data.get("recipeIngredient") if data else None
        lines = [_clean(i) for i in ings if _clean(i)] if isinstance(ings, list) else []
        if data and lines:
            return {
                "title": _clean(data.get("name")) or "Untitled Recipe",
                "ingredients": lines,
                "servings": _servings(data.get("recipeYield")),
                "active_time_min": parse_duration(data.get("prepTime")),
                "total_time_min": parse_duration(data.get("totalTime")),
                "image_url": _image(data.get("image")) or page.og_image,
                "steps": _steps(data.get("recipeInstructions")),
            }
    return None


# Cookit recipe-details to raw recipe

_COOKIT_UNITS = {
    "weight": "g", "liquidVolume": "ml", "kg": "kg", "l": "l", "piece": "",
    "tablespoon": "tbsp", "teaspoon": "tsp", "pinch": "pinch", "bunch": "bunch",
    "stalk": "stalk", "stick": "stick", "slice": "slice", "leaf": "leaf",
    "sheet": "sheet", "branch": "sprig", "knife tip": "pinch", "casket": "box",
    "cup": "cup", "none": "",
}


def _minutes(seconds: Any) -> int | None:
    return round(seconds / 60) if isinstance(seconds, (int, float)) else None


def _cookit_line(ing: dict[str, Any]) -> str:
    qty = (ing.get("amount") or "").strip()
    name = (ing.get("description") or "").strip()
    if not qty:
        return name
    unit = _COOKIT_UNITS.get(ing.get("unit", ""), ing.get("unit", ""))
    return " ".join(p for p in (qty, unit, name) if p)


def map_cookit(detail: dict[str, Any]) -> dict[str, Any]:
    """Map Cookit recipe-details JSON (first variant) to a raw recipe."""
    variants = detail.get("variants") or []
    if not variants:
        raise HomeAssistantError("The Cookit recipe has no variants")
    v = variants[0]
    basics = v.get("basics") or {}
    recipe = detail.get("recipe") or {}
    steps = [
        {
            "title": (s.get("description") or "").strip() or (s.get("title") or "").strip(),
            "imageUrl": None,
            "ingredientNames": [(i.get("description") or "").strip() for i in s.get("ingredients") or []],
        }
        for s in v.get("steps") or []
    ]
    native = (
        "CookProcessor" in (recipe.get("productTypes") or [])
        or recipe.get("type") == "Cookit Recipe"
        or any(
            st.get("targetApplianceType") == "CookProcessor"
            for var in variants
            for s in var.get("steps") or []
            for st in s.get("settings") or []
        )
    )
    return {
        "title": recipe.get("title") or "Untitled Recipe",
        "ingredients": [
            line
            for lst in v.get("ingredientLists") or []
            for i in lst.get("ingredients") or []
            if (line := _cookit_line(i))
        ],
        "servings": basics.get("numberOfServings"),
        "active_time_min": _minutes(basics.get("preparationTime")),
        "total_time_min": _minutes(basics.get("totalTime")),
        "image_url": recipe.get("previewImage"),
        "steps": steps,
        "cookit_native": native,
    }


# Fetching

async def _get_text(hass: HomeAssistant, url: str, what: str) -> str:
    session = async_get_clientsession(hass)
    try:
        async with session.get(
            url, headers={"User-Agent": USER_AGENT}, timeout=FETCH_TIMEOUT
        ) as resp:
            if resp.status != 200:
                raise HomeAssistantError(f"{what} returned HTTP {resp.status}")
            return await resp.text()
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise HomeAssistantError(f"Could not fetch {what}: {err}") from err


async def _cookit_detail(hass: HomeAssistant, source_id: str) -> dict[str, Any]:
    session = async_get_clientsession(hass)
    try:
        async with session.get(
            f"{COOKIT_ADDON_URL}/api/recipes/{source_id}", timeout=FETCH_TIMEOUT
        ) as resp:
            if resp.status == 401:
                raise HomeAssistantError(
                    "The Cookit add-on is not connected. Connect it in the add-on, then try again."
                )
            if resp.status != 200:
                raise HomeAssistantError(f"The Cookit add-on returned HTTP {resp.status}")
            detail: dict[str, Any] = await resp.json()
            return detail
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise HomeAssistantError(f"Cannot reach the Cookit add-on: {err}") from err


async def cookit_recipes(rt: Runtime, keyword: str) -> dict[str, Any]:
    """The saved Cookit recipes of a list, with the id of each one already imported."""
    session = async_get_clientsession(rt.hass)
    try:
        async with session.get(
            f"{COOKIT_ADDON_URL}/api/recipe-list", params={"keyword": keyword}, timeout=FETCH_TIMEOUT
        ) as resp:
            if resp.status == 401:
                raise HomeAssistantError(
                    "The Cookit add-on is not connected. Connect it in the add-on, then try again."
                )
            if resp.status == 404:
                raise HomeAssistantError("Update the Cookit add-on to 0.3.3 or later.")
            if resp.status != 200:
                raise HomeAssistantError(f"The Cookit add-on returned HTTP {resp.status}")
            body: dict[str, Any] = await resp.json()
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise HomeAssistantError(f"Cannot reach the Cookit add-on: {err}") from err

    removed = (rt.store.data("state", "overlay") or {}).get("removed") or {}
    by_source: dict[str, str] = {}
    by_url: dict[str, str] = {}
    for r in rt.snapshot.recipes.values():
        if removed.get(r["id"]):
            continue
        if r.get("cookit_source_id"):
            by_source.setdefault(str(r["cookit_source_id"]), r["id"])
        if r.get("url"):
            by_url.setdefault(normalize_url(str(r["url"])), r["id"])
    recipes = []
    for p in body.get("recipes") or []:
        sid = p.get("id")
        if not isinstance(sid, str):
            continue
        url = f"{COOKIT_RECIPE_URL}{sid}"
        recipes.append(
            {
                "source_id": sid,
                "title": p.get("title"),
                "image_url": _preview_image(p),
                "url": url,
                "recipe_id": by_source.get(sid) or by_url.get(normalize_url(url)),
            }
        )
    return {"recipes": recipes, "total": body.get("total", len(recipes))}


def _preview_image(preview: dict[str, Any]) -> str | None:
    # The preview's image field name is not documented, so try the likely ones.
    for key in ("previewImage", "image", "imageUrl"):
        value = preview.get(key)
        if isinstance(value, dict):
            value = value.get("url")
        if isinstance(value, str) and value:
            return value
    return None


async def _from_ai(hass: HomeAssistant, url: str, html: str) -> dict[str, Any]:
    text = _page(html).text[:AI_TEXT_LIMIT]
    if not hass.services.has_service("ai_task", "generate_data"):
        raise HomeAssistantError("The ai_task.generate_data service is not available")
    try:
        res = await hass.services.async_call(
            "ai_task",
            "generate_data",
            {
                "task_name": "Extract recipe",
                "entity_id": AI_TASK_ENTITY,
                "instructions": (
                    "Extract the recipe from this web page text. Keep ingredient lines "
                    f"and steps in the page language. Page URL: {url}\n\n{text}"
                ),
                "structure": AI_STRUCTURE,
            },
            blocking=True,
            return_response=True,
        )
    except HomeAssistantError as err:
        raise HomeAssistantError(f"The ai_task call failed: {err}") from err
    data = (res or {}).get("data")
    data = data if isinstance(data, dict) else {}
    lines = [_clean(i) for i in data.get("ingredients") or [] if _clean(i)]
    if not data.get("title") or not lines:
        raise HomeAssistantError("No recipe found on the page")
    return {
        "title": _clean(data["title"]),
        "ingredients": lines,
        "servings": _servings(data.get("servings")),
        "active_time_min": _minutes_or_none(data.get("active_time_min")),
        "total_time_min": _minutes_or_none(data.get("total_time_min")),
        "image_url": _page(html).og_image,
        "steps": [_step(s) for s in data.get("steps") or [] if _clean(s)],
    }


def _minutes_or_none(value: Any) -> int | None:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    return int(value) if ok else None


# Entry point

def normalize_url(url: str) -> str:
    """Key for "same page": scheme, www, tracking params and trailing slash ignored."""
    p = urlsplit(url.strip())
    query = sorted(
        (k, v)
        for k, v in parse_qsl(p.query)
        if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid"}
    )
    host = (p.hostname or "").removeprefix("www.")
    return f"{host}{p.path.rstrip('/')}" + (f"?{urlencode(query)}" if query else "")


async def import_url(rt: Runtime, url: str, dry_run: bool) -> dict[str, Any]:
    """Import a recipe; returns {recipe, existing}."""
    key = normalize_url(url)
    page_id = m.group(1) if (m := COOKIT_PAGE.fullmatch(url.strip())) else None
    removed = (rt.store.data("state", "overlay") or {}).get("removed") or {}
    for r in rt.snapshot.recipes.values():
        if removed.get(r["id"]):
            continue
        if (r.get("url") and normalize_url(str(r["url"])) == key) or (
            page_id and r.get("cookit_source_id") == page_id
        ):
            return {"recipe": r, "existing": True}

    hass = rt.hass
    extra: dict[str, Any] = {}
    if page_id:
        # The id is in the URL, so the add-on alone is enough: no page fetch.
        raw = map_cookit(await _cookit_detail(hass, page_id))
        extra = {"cookit_native": raw.pop("cookit_native"), "cookit_source_id": page_id}
    elif urlsplit(url).hostname == COOKIT_HOST:
        html = await _get_text(hass, url, "the page")
        m = SOURCE_ID.search(html)
        if not m:
            raise HomeAssistantError("The Cookit page has no source id")
        raw = map_cookit(await _cookit_detail(hass, m.group(1)))
        extra = {"cookit_native": raw.pop("cookit_native"), "cookit_source_id": m.group(1)}
    else:
        html = await _get_text(hass, url, "the page")
        raw = _from_json_ld(html) or await _from_ai(hass, url, html)

    now = dt_util.utcnow().isoformat()
    recipe = {
        "id": str(uuid.uuid4()),
        "url": url,
        "title": raw["title"],
        "image_url": raw["image_url"],
        "servings": raw["servings"],
        "active_time_min": raw["active_time_min"],
        "total_time_min": raw["total_time_min"],
        "tags": [],
        "created_at": now,
        "parsed_at": now,
        "liked_at": None,
        "ingredients": [parse_ingredient(line) for line in raw["ingredients"]],
        "steps": raw["steps"],
        **extra,
    }
    if not dry_run:
        rt.store.set(f"patches/{recipe['id']}", recipe)
        rt.refresh()
    return {"recipe": recipe, "existing": False}


# Import jobs: the page writes jobs/<id>; HA imports it, then removes it or marks it failed.

JOB_TYPE = "import-url"


async def run_job(rt: Runtime, job_id: str) -> None:
    """Import one pending job. The recipe is written before the job goes, so the page has no gap."""
    path = f"jobs/{job_id}"
    async with rt.job_lock:
        job = rt.store.data("jobs", job_id)
        if not job or job.get("status") != "pending":
            return
        try:
            await import_url(rt, str(job.get("url")), False)
        except Exception as err:  # noqa: BLE001 - any failure belongs on the card
            _LOGGER.debug("Import job %s failed: %s", job_id, err)
            # A dismissed job stays gone.
            if rt.store.data("jobs", job_id) is not None:
                rt.store.update(path, {"status": "failed", "error": str(err) or "Import failed"})
        else:
            rt.store.delete(path)
        rt.refresh()


def kick_jobs(rt: Runtime) -> None:
    """Start a task for each pending import job that is not running yet."""
    # A task can start at once and change the collection, so iterate over a copy.
    rt.jobs = {j: t for j, t in rt.jobs.items() if not t.done()}
    for job_id, doc in list(rt.store.collection("jobs").items()):
        data = doc["data"]
        if data.get("type") == JOB_TYPE and data.get("status") == "pending" and job_id not in rt.jobs:
            task = rt.entry.async_create_background_task(
                rt.hass, run_job(rt, job_id), f"preperoni_job_{job_id}"
            )
            rt.jobs[job_id] = task
