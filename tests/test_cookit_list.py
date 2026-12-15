"""Cookit imports by source id and the cookit_recipes list service."""

import json
from pathlib import Path
from typing import Any

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.preperoni.const import COOKIT_ADDON_URL, COOKIT_RECIPE_URL

from .conftest import call, put, recipe

SOURCE_ID = "11111111-2222-3333-4444-555555555555"
CANON = f"https://eu.services.home-connect.com/discover-webapp/recipes/{SOURCE_ID}"
DETAIL = json.loads((Path(__file__).parent / "fixtures" / "cookit_recipe.json").read_text())
LIST_URL = f"{COOKIT_ADDON_URL}/api/recipe-list"


def requested(mock: AiohttpClientMocker) -> list[str]:
    return [str(url) for _, url, _, _ in mock.mock_calls]


# Import by canonical URL


async def test_canonical_url_prefix() -> None:
    assert COOKIT_RECIPE_URL == "https://eu.services.home-connect.com/discover-webapp/recipes/"


async def test_canonical_import_skips_page(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{COOKIT_ADDON_URL}/api/recipes/{SOURCE_ID}", json=DETAIL)
    res = await call(hass, "import_url", {"url": CANON})
    r = res["recipe"]
    assert res["existing"] is False
    assert r["title"] == "Pulled pork" and r["url"] == CANON
    assert r["cookit_native"] is True and r["cookit_source_id"] == SOURCE_ID
    assert requested(aioclient_mock) == [f"{COOKIT_ADDON_URL}/api/recipes/{SOURCE_ID}"]
    assert (await call(hass, "doc_get", {"path": f"patches/{r['id']}"}))["exists"]


async def test_canonical_import_second_time_is_existing(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{COOKIT_ADDON_URL}/api/recipes/{SOURCE_ID}", json=DETAIL)
    first = await call(hass, "import_url", {"url": CANON})
    second = await call(hass, "import_url", {"url": CANON + "/"})
    assert second["existing"] is True and second["recipe"]["id"] == first["recipe"]["id"]
    assert aioclient_mock.call_count == 1


async def test_dedup_by_cookit_source_id(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    other = "https://home-connect.recipes/x4acvmk8/pulled-pork"
    await put(hass, "chunks/0", {"recipes": [recipe("r1", "Old", url=other, cookit_source_id=SOURCE_ID)]})
    res = await call(hass, "import_url", {"url": CANON})
    assert res["existing"] is True and res["recipe"]["id"] == "r1"
    assert aioclient_mock.call_count == 0


async def test_removed_recipe_does_not_dedup(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    await put(hass, "chunks/0", {"recipes": [recipe("r1", "Old", cookit_source_id=SOURCE_ID)]})
    await put(hass, "state/overlay", {"removed": {"r1": True}})
    aioclient_mock.get(f"{COOKIT_ADDON_URL}/api/recipes/{SOURCE_ID}", json=DETAIL)
    res = await call(hass, "import_url", {"url": CANON})
    assert res["existing"] is False and res["recipe"]["id"] != "r1"


async def test_canonical_import_not_connected(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{COOKIT_ADDON_URL}/api/recipes/{SOURCE_ID}", status=401)
    with pytest.raises(HomeAssistantError, match="not connected"):
        await call(hass, "import_url", {"url": CANON})


# cookit_recipes


async def test_list_maps_previews(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    await put(hass, "chunks/0", {"recipes": [
        recipe("r1", "By id", cookit_source_id="aaa"),
        recipe("r2", "By url", url="https://eu.services.home-connect.com/discover-webapp/recipes/bbb/"),
        recipe("r3", "Gone", cookit_source_id="ccc"),
    ]})
    await put(hass, "state/overlay", {"removed": {"r3": True}})
    aioclient_mock.get(LIST_URL, json={"total": 7, "recipes": [
        {"id": "aaa", "title": "A", "previewImage": "https://img/a.jpg"},
        {"id": "bbb", "title": "B", "image": "https://img/b.jpg"},
        {"id": "ccc", "title": "C", "image": {"url": "https://img/c.jpg"}},
        {"id": "ddd", "title": "D", "imageUrl": "https://img/d.jpg"},
        {"id": "eee", "title": "E", "previewImage": 5, "image": {"url": 3}},
        {"title": "No id"},
        {"id": 12, "title": "Numeric id"},
    ]})
    res = await call(hass, "cookit_recipes")
    assert res["total"] == 7
    assert aioclient_mock.mock_calls[0][1].query == {"keyword": "favorite"}
    base = COOKIT_RECIPE_URL
    assert res["recipes"] == [
        {"source_id": "aaa", "title": "A", "image_url": "https://img/a.jpg", "url": base + "aaa", "recipe_id": "r1"},
        {"source_id": "bbb", "title": "B", "image_url": "https://img/b.jpg", "url": base + "bbb", "recipe_id": "r2"},
        {"source_id": "ccc", "title": "C", "image_url": "https://img/c.jpg", "url": base + "ccc", "recipe_id": None},
        {"source_id": "ddd", "title": "D", "image_url": "https://img/d.jpg", "url": base + "ddd", "recipe_id": None},
        {"source_id": "eee", "title": "E", "image_url": None, "url": base + "eee", "recipe_id": None},
    ]


async def test_list_keyword_passed(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(LIST_URL, json={"recipes": [], "total": 0})
    assert await call(hass, "cookit_recipes", {"keyword": "mycookbook"}) == {"recipes": [], "total": 0}
    assert aioclient_mock.mock_calls[0][1].query == {"keyword": "mycookbook"}


async def test_list_rejects_unknown_keyword(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    with pytest.raises(Exception, match="keyword"):
        await call(hass, "cookit_recipes", {"keyword": "everything"})
    assert aioclient_mock.call_count == 0


async def test_list_not_connected(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(LIST_URL, status=401)
    with pytest.raises(HomeAssistantError, match="not connected"):
        await call(hass, "cookit_recipes")


async def test_list_old_addon(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(LIST_URL, status=404)
    with pytest.raises(HomeAssistantError, match="Update the Cookit add-on to 0.3.3 or later"):
        await call(hass, "cookit_recipes")


async def test_list_other_status(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(LIST_URL, status=502)
    with pytest.raises(HomeAssistantError, match="returned HTTP 502"):
        await call(hass, "cookit_recipes")


async def test_list_unreachable(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    import aiohttp

    aioclient_mock.get(LIST_URL, exc=aiohttp.ClientError("boom"))
    with pytest.raises(HomeAssistantError, match="Cannot reach the Cookit add-on"):
        await call(hass, "cookit_recipes")
