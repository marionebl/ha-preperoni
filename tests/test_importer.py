"""import_url: JSON-LD, Cookit add-on, AI fallback, existing URLs, dry run."""

import json
from pathlib import Path
from typing import Any

import pytest

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.preperoni.const import AI_TASK_ENTITY, COOKIT_ADDON_URL
from custom_components.preperoni.importer import (
    parse_duration,
    parse_ingredient,
)

from .conftest import call, put, recipe

FIX = Path(__file__).parent / "fixtures"
PAGE = "https://food.example/pfannkuchen"
SOURCE_ID = "11111111-2222-3333-4444-555555555555"
COOKIT_URL = "https://home-connect.recipes/x4acvmk8/veggie-poke-bowl"


def fixture(name: str) -> str:
    return (FIX / name).read_text()


async def import_url(hass: HomeAssistant, url: str, **kw: Any) -> dict[str, Any]:
    return await call(hass, "import_url", {"url": url, **kw})


def fake_ai(hass: HomeAssistant, data: Any) -> list[ServiceCall]:
    """Register ai_task.generate_data and record its calls."""
    calls: list[ServiceCall] = []

    async def handler(c: ServiceCall) -> dict[str, Any]:
        calls.append(c)
        return {"conversation_id": "c1", "data": data}

    hass.services.async_register(
        "ai_task", "generate_data", handler, supports_response=SupportsResponse.ONLY
    )
    return calls


# Parsers


@pytest.mark.parametrize(
    ("raw", "name", "qty", "unit"),
    [
        ("1 lb baby potatoes, halved", "baby potatoes, halved", 1, "lb"),
        ("½ cup chopped onion", "chopped onion", 0.5, "cup"),
        ("1 1/2 cups flour", "flour", 1.5, "cups"),
        ("2 Zwiebel", "Zwiebel", 2, None),
        ("Salz", "Salz", None, None),
        ("2 - 3 Stange Staudensellerie", "Staudensellerie", 2, "Stange"),
        ("2 EL Rapsöl", "Rapsöl", 2, "EL"),
        ("1 TL getrockneter Rosmarin", "getrockneter Rosmarin", 1, "TL"),
        ("0.5 Bd. frische Petersilie", "frische Petersilie", 0.5, "Bd."),
        ("0,5 l Milch", "Milch", 0.5, "l"),
        ("300 g Schweinefilet", "Schweinefilet", 300, "g"),
        ("200g spaghetti", "spaghetti", 200, "g"),
    ],
)
def test_parse_ingredient(raw: str, name: str, qty: float | None, unit: str | None) -> None:
    assert parse_ingredient(raw) == {"raw": raw, "name": name, "quantity": qty, "unit": unit}


@pytest.mark.parametrize(
    ("iso", "minutes"),
    [("PT15M", 15), ("PT1H5M", 65), ("P0DT0H45M", 45), ("PT0M", 0), ("1 hour", None), (None, None)],
)
def test_parse_duration(iso: Any, minutes: int | None) -> None:
    assert parse_duration(iso) == minutes


# Fixture pages


async def test_json_ld_page(hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(PAGE, text=fixture("jsonld_recipe.html"))
    res = await import_url(hass, PAGE)
    r = res["recipe"]
    assert res["existing"] is False
    assert r["title"] == "Pfannkuchen & Apfelmus"
    assert r["url"] == PAGE
    assert r["image_url"] == "https://img.example/pan.jpg"
    assert (r["servings"], r["active_time_min"], r["total_time_min"]) == (4, 10, 65)
    assert r["tags"] == [] and r["liked_at"] is None
    assert r["created_at"] and r["parsed_at"]
    assert [(i["name"], i["quantity"], i["unit"]) for i in r["ingredients"]] == [
        ("Mehl", 200, "g"), ("Milch", 0.5, "cup"), ("Eier", 2, None), ("Salz", None, None),
    ]
    assert [s["title"] for s in r["steps"]] == [
        "Teig anruehren.", "Ausbacken.", "Mit Apfelmus anrichten."
    ]
    assert r["steps"][1]["imageUrl"] == "https://img.example/s2.jpg"
    # Written as a patch and visible through the merged view.
    stored = (await call(hass, "doc_get", {"path": f"patches/{r['id']}"}))["data"]
    assert stored == r
    assert (await call(hass, "get_recipe", {"recipe_id": r["id"]}))["recipe"]["title"] == r["title"]
    ua = aioclient_mock.mock_calls[0][3]["User-Agent"]
    assert "Mozilla" in ua


async def test_graph_page(hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(PAGE, text=fixture("graph_recipe.html"))
    r = (await import_url(hass, PAGE))["recipe"]
    assert r["title"] == "Gulasch"
    assert r["image_url"] == "https://img.example/g.jpg"
    assert (r["servings"], r["active_time_min"], r["total_time_min"]) == (6, None, 45)
    assert [s["title"] for s in r["steps"]] == ["Fleisch anbraten.", "Mit Wasser abloeschen."]
    assert r["ingredients"][1] == {
        "raw": "2 EL Paprikapulver", "name": "Paprikapulver", "quantity": 2, "unit": "EL"
    }


async def test_ai_fallback(hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(PAGE, text=fixture("plain_page.html"))
    calls = fake_ai(hass, {
        "title": "Omas Kuchen", "servings": 8, "active_time_min": 20, "total_time_min": 60,
        "ingredients": ["3 Eier", "200 g Zucker"], "steps": ["Alles verruehren.", "Backen."],
    })
    res = await import_url(hass, PAGE)
    r = res["recipe"]
    assert (r["title"], r["servings"], r["active_time_min"], r["total_time_min"]) == ("Omas Kuchen", 8, 20, 60)
    assert r["ingredients"][1] == {"raw": "200 g Zucker", "name": "Zucker", "quantity": 200, "unit": "g"}
    assert [s["title"] for s in r["steps"]] == ["Alles verruehren.", "Backen."]
    assert r["image_url"] is None

    (c,) = calls
    assert c.data["entity_id"] == AI_TASK_ENTITY
    assert c.data["task_name"]
    assert "Man nehme 3 Eier" in c.data["instructions"]
    assert "var x" not in c.data["instructions"] and "<p>" not in c.data["instructions"]
    assert set(c.data["structure"]) == {
        "title", "servings", "active_time_min", "total_time_min", "ingredients", "steps"
    }


async def test_ai_text_is_capped(hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(PAGE, text="<body><p>" + "x" * 100_000 + "</p></body>")
    calls = fake_ai(hass, {"title": "T", "ingredients": ["1 Ei"], "steps": []})
    await import_url(hass, PAGE, dry_run=True)
    assert len(calls[0].data["instructions"]) < 32_000


async def test_ai_structure_matches_ha_schema() -> None:
    # Same checks as ai_task's service schema (importing it needs hassil).
    from homeassistant.helpers import selector

    from custom_components.preperoni.importer import AI_STRUCTURE

    for field in AI_STRUCTURE.values():
        assert set(field) <= {"description", "required", "selector"}
        selector.validate_selector(field["selector"])
        selector.selector(field["selector"])


async def test_ai_unusable_result_fails(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(PAGE, text=fixture("plain_page.html"))
    fake_ai(hass, {"title": "Nothing", "ingredients": [], "steps": []})
    with pytest.raises(HomeAssistantError, match="No recipe"):
        await import_url(hass, PAGE)
    assert (await call(hass, "doc_list", {"collection": "patches"}))["total"] == 0


async def test_ai_service_missing_fails(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(PAGE, text=fixture("plain_page.html"))
    with pytest.raises(HomeAssistantError, match="ai_task"):
        await import_url(hass, PAGE)


async def test_fetch_error(hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(PAGE, status=404)
    with pytest.raises(HomeAssistantError, match="404"):
        await import_url(hass, PAGE)


# Cookit


async def test_cookit_url(hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(COOKIT_URL, text=fixture("cookit_share_card.html"))
    aioclient_mock.get(
        f"{COOKIT_ADDON_URL}/api/recipes/{SOURCE_ID}", json=json.loads(fixture("cookit_recipe.json"))
    )
    res = await import_url(hass, COOKIT_URL)
    r = res["recipe"]
    assert r["title"] == "Pulled pork" and r["url"] == COOKIT_URL
    assert r["servings"] == 6
    assert (r["active_time_min"], r["total_time_min"]) == (13, 985)  # seconds to minutes
    assert r["image_url"].startswith("https://media3.bsh-group.com/")
    assert [(i["quantity"], i["unit"], i["name"]) for i in r["ingredients"][:3]] == [
        (4, None, "pork neck (approx. 250 g each)"),
        (1, "tsp", "curry powder"),
        (1, "tbsp", "coarse salt"),
    ]
    assert r["ingredients"][3] == {"raw": "clingfilm", "name": "clingfilm", "quantity": None, "unit": None}
    assert [s["title"] for s in r["steps"]][:2] == ["Insert the universal knife.", "Add to the pot"]
    assert r["cookit_native"] is True and r["cookit_source_id"] == SOURCE_ID
    assert (await call(hass, "doc_get", {"path": f"patches/{r['id']}"}))["exists"]


async def test_cookit_not_connected(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(COOKIT_URL, text=fixture("cookit_share_card.html"))
    aioclient_mock.get(
        f"{COOKIT_ADDON_URL}/api/recipes/{SOURCE_ID}", status=401, json={"connected": False}
    )
    with pytest.raises(HomeAssistantError, match="not connected"):
        await import_url(hass, COOKIT_URL)


async def test_cookit_share_card_without_source_id(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(COOKIT_URL, text="<html>no link</html>")
    with pytest.raises(HomeAssistantError, match="source id"):
        await import_url(hass, COOKIT_URL)


# Existing and dry run


@pytest.mark.parametrize(
    "again",
    [PAGE, PAGE + "/", PAGE + "?utm_source=x#top", "HTTP://Food.Example/pfannkuchen"],
)
async def test_existing_url(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker, again: str
) -> None:
    await put(hass, "chunks/0", {"recipes": [recipe("r1", "Old", url=PAGE)]})
    rev = (await call(hass, "doc_get", {"path": "chunks/0"}))["rev"]
    res = await import_url(hass, again)
    assert res["existing"] is True and res["recipe"]["id"] == "r1"
    assert aioclient_mock.call_count == 0
    assert (await call(hass, "doc_list", {"collection": "patches"}))["total"] == 0
    assert (await call(hass, "changes", {"since_rev": rev}))["changes"] == []


async def test_existing_found_in_patch(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(PAGE, text=fixture("jsonld_recipe.html"))
    first = await import_url(hass, PAGE)
    second = await import_url(hass, PAGE)
    assert second["existing"] is True and second["recipe"]["id"] == first["recipe"]["id"]
    assert aioclient_mock.call_count == 1


async def test_removed_recipe_does_not_block(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    await put(hass, "chunks/0", {"recipes": [recipe("r1", "Old", url=PAGE)]})
    await put(hass, "state/overlay", {"removed": {"r1": "2026-11-01T00:00:00Z"}})
    aioclient_mock.get(PAGE, text=fixture("jsonld_recipe.html"))
    res = await import_url(hass, PAGE)
    assert res["existing"] is False and res["recipe"]["id"] != "r1"


async def test_dry_run_writes_nothing(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(PAGE, text=fixture("jsonld_recipe.html"))
    rev = (await call(hass, "changes", {"since_rev": 0}))["rev"]
    res = await import_url(hass, PAGE, dry_run=True)
    assert res["existing"] is False and res["recipe"]["title"] == "Pfannkuchen & Apfelmus"
    assert (await call(hass, "doc_list", {"collection": "patches"}))["total"] == 0
    assert (await call(hass, "changes", {"since_rev": 0}))["rev"] == rev
    assert hass.states.get("sensor.preperoni_recipes").state == "0"


async def test_new_import_updates_sensor(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(PAGE, text=fixture("jsonld_recipe.html"))
    await import_url(hass, PAGE)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.preperoni_recipes").state == "1"
