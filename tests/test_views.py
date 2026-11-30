"""Recipe views, food_intake contract, entities, today rule."""

import pytest
from freezegun import freeze_time

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .conftest import call, put, recipe

# 2026-11-29 is a Sunday (ISO week 2026-48).
SUN = "2026-11-29T10:00:00+00:00"
MON = "2026-11-23T10:00:00+00:00"
SAT = "2026-11-28T10:00:00+00:00"
ID_A = "aaaaaaaa-0000-4000-8000-000000000001"
ID_B = "bbbbbbbb-0000-4000-8000-000000000002"
ID_C = "cccccccc-0000-4000-8000-000000000003"


async def seed(hass: HomeAssistant) -> None:
    await put(
        hass,
        "chunks/0",
        {
            "recipes": [
                recipe(ID_A, "Potato Soup", tags=["potato"], servings=2),
                recipe(ID_B, "Potato", tags=["potato", "kids"]),
                recipe(ID_C, "Fish Pie", servings=None,
                       ingredients=[{"name": "Cod", "quantity": 150, "unit": "g"},
                                    {"name": "Salt", "quantity": None, "unit": None}]),
            ]
        },
    )


# food_intake contract

async def test_search_contract(hass: HomeAssistant, setup) -> None:
    await seed(hass)
    res = await call(hass, "search", {"query": "potato"})
    assert set(res) == {"recipes"}
    # Exact title first, then the longer substring match.
    assert [r["id"] for r in res["recipes"]] == [ID_B, ID_A]
    assert res["recipes"][1] == {
        "id": ID_A,
        "title": "Potato Soup",
        "servings": 2,
        "ingredients": [{"name": "Flour", "quantity": 200, "unit": "g"}],
    }
    assert [r["id"] for r in (await call(hass, "search", {"query": "SOUP potato"}))["recipes"]] == [ID_A]
    tagged = await call(hass, "search", {"query": "", "tags": ["kids"]})
    assert [r["id"] for r in tagged["recipes"]] == [ID_B]
    assert (await call(hass, "search", {"query": "zzz"}))["recipes"] == []


async def test_search_default_limit_20(hass: HomeAssistant, setup) -> None:
    await put(hass, "chunks/0", {"recipes": [recipe(f"r{i:03}", f"Soup {i}") for i in range(30)]})
    assert len((await call(hass, "search", {"query": "soup"}))["recipes"]) == 20


async def test_get_recipe_contract(hass: HomeAssistant, setup) -> None:
    await seed(hass)
    res = await call(hass, "get_recipe", {"recipe_id": ID_A})
    assert set(res) == {"recipe"}
    assert res["recipe"]["id"] == ID_A and res["recipe"]["tags"] == ["potato"]
    assert "photo" not in res["recipe"]
    with pytest.raises(ServiceValidationError):
        await call(hass, "get_recipe", {"recipe_id": "nope"})


# Views

async def test_patches_and_overlay(hass: HomeAssistant, setup) -> None:
    await seed(hass)
    r = recipe(ID_A, "Potato Soup", servings=2)
    r["liked_at"] = "2026-01-01T00:00:00Z"
    await put(hass, "chunks/1", {"recipes": [r]})  # later chunk replaces same id
    await put(hass, f"patches/{ID_B}", {"title": "Potatoes Deluxe", "tags": ["potato"]})
    await put(hass, "patches/new1", {"title": "Brand New", "ingredients": []})
    await put(hass, "patches/orphan", {"tags": ["fish"]})  # no title, no chunk: ignored
    await put(hass, "state/overlay", {
        "liked": {ID_A: None, ID_B: "2026-02-02T00:00:00Z"},
        "removed": {ID_C: True},
        "servings": {ID_B: 6},
        "prefs": {"portions": 3},
    })
    a = (await call(hass, "get_recipe", {"recipe_id": ID_A}))["recipe"]
    assert a["liked_at"] is None  # overlay null wins
    b = (await call(hass, "get_recipe", {"recipe_id": ID_B}))["recipe"]
    assert (b["title"], b["tags"], b["servings"], b["liked_at"]) == (
        "Potatoes Deluxe", ["potato"], 6, "2026-02-02T00:00:00Z")
    new = (await call(hass, "get_recipe", {"recipe_id": "new1"}))["recipe"]
    assert new["title"] == "Brand New" and new["id"] == "new1"
    with pytest.raises(ServiceValidationError):
        await call(hass, "get_recipe", {"recipe_id": "orphan"})
    # Removed: hidden from search, still readable by id.
    titles = [r["title"] for r in (await call(hass, "search", {"query": ""}))["recipes"]]
    assert "Fish Pie" not in titles and "Brand New" in titles
    assert (await call(hass, "get_recipe", {"recipe_id": ID_C}))["recipe"]["title"] == "Fish Pie"
    assert hass.states.get("sensor.preperoni_recipes").state == "4"
    assert hass.states.get("sensor.preperoni_week").attributes["portions"] == 3


async def test_recipes_sensor(hass: HomeAssistant, setup) -> None:
    await seed(hass)
    s = hass.states.get("sensor.preperoni_recipes")
    assert s.state == "3"
    assert s.attributes["rev"] == 1 and s.attributes["updated_at"]
    assert (s.attributes["photos_done"], s.attributes["photos_total"], s.attributes["photos_failed"]) == (0, 0, 0)
    assert hass.states.get("sensor.preperoni_week").attributes["portions"] == 4


def plan(key: str, ids: list[str], **kw) -> dict:
    return {"weekKey": key, "recipeIds": ids, "createdAt": "2026-11-20T08:00:00Z", **kw}


# Today rule

async def test_today_unknown_without_plan(hass: HomeAssistant, setup) -> None:
    await seed(hass)
    s = hass.states.get("sensor.preperoni_today")
    assert s.state == "unknown"


@freeze_time(MON)
async def test_today_first_open_and_contract_attributes(hass: HomeAssistant, setup) -> None:
    await seed(hass)
    await put(hass, "plans/2026-48", plan(
        "2026-48", [ID_A, ID_B, ID_C], status={ID_A[:8]: "cooked"}, days={ID_B: "sat"}))
    await put(hass, "state/overlay", {"prefs": {"portions": 4}})
    s = hass.states.get("sensor.preperoni_today")
    # A has a status, B a day assignment (8-char key works), so C is first open.
    assert s.state == "Fish Pie"
    attrs = s.attributes
    assert attrs["recipe_id"] == ID_C
    assert attrs["title"] == "Fish Pie"
    assert attrs["servings"] == 4  # portions, not recipe servings
    # servings null -> 1, so 150 g per portion x 4.
    assert attrs["ingredients"] == [
        {"name": "Cod", "quantity": 600, "unit": "g"},
        {"name": "Salt", "quantity": None, "unit": None},
    ]
    assert attrs["week"] == "2026-48"
    assert attrs["image_url"] is None


@freeze_time(MON)
async def test_today_scaling_uses_recipe_servings(hass: HomeAssistant, setup) -> None:
    await seed(hass)
    await put(hass, "plans/2026-48", plan("2026-48", [ID_A]))
    # 200 g for 2 servings, 4 portions -> 400.
    ing = hass.states.get("sensor.preperoni_today").attributes["ingredients"]
    assert ing[0]["quantity"] == 400


@freeze_time(MON)
async def test_today_choice_beats_everything(hass: HomeAssistant, setup) -> None:
    await seed(hass)
    await put(hass, "plans/2026-48", plan("2026-48", [ID_A, ID_B]))
    assert hass.states.get("sensor.preperoni_today").attributes["recipe_id"] == ID_A
    await put(hass, "state/today", {"date": "2026-11-23", "recipeId": ID_C})
    assert hass.states.get("sensor.preperoni_today").attributes["recipe_id"] == ID_C
    # A choice for another day is ignored.
    await put(hass, "state/today", {"date": "2026-11-22", "recipeId": ID_C})
    assert hass.states.get("sensor.preperoni_today").attributes["recipe_id"] == ID_A


@freeze_time(MON)
async def test_today_cooked_today(hass: HomeAssistant, setup) -> None:
    await seed(hass)
    await put(hass, "plans/2026-48", plan(
        "2026-48", [ID_A, ID_B], status={ID_B: "cooked"},
        cookedAt={ID_B[:8]: "2026-11-23T15:30:00+00:00"}))
    assert hass.states.get("sensor.preperoni_today").attributes["recipe_id"] == ID_B
    # Cooked yesterday does not count; A is first open again.
    await put(hass, "plans/2026-48", plan(
        "2026-48", [ID_A, ID_B], status={ID_B: "cooked"},
        cookedAt={ID_B: "2026-11-22T15:30:00+00:00"}))
    assert hass.states.get("sensor.preperoni_today").attributes["recipe_id"] == ID_A


@freeze_time(SAT)
async def test_today_saturday(hass: HomeAssistant, setup) -> None:
    await seed(hass)
    await put(hass, "plans/2026-48", plan(
        "2026-48", [ID_A, ID_B, ID_C], days={ID_B[:8]: "sat", ID_C: "sun"}))
    assert hass.states.get("sensor.preperoni_today").attributes["recipe_id"] == ID_B


@freeze_time(SUN)
async def test_today_sunday_and_none(hass: HomeAssistant, setup) -> None:
    await seed(hass)
    await put(hass, "plans/2026-48", plan(
        "2026-48", [ID_A, ID_B, ID_C], days={ID_B: "sat", ID_C: "sun", ID_A: "sun-dessert"}))
    assert hass.states.get("sensor.preperoni_today").attributes["recipe_id"] == ID_C
    # Weekend without an assignment: nothing, even though A has no status.
    await put(hass, "plans/2026-48", plan("2026-48", [ID_A], days={}))
    assert hass.states.get("sensor.preperoni_today").state == "unknown"


@freeze_time(SUN)
async def test_today_weekend_skips_discarded(hass: HomeAssistant, setup) -> None:
    await seed(hass)
    await put(hass, "plans/2026-48", plan(
        "2026-48", [ID_A, ID_B, ID_C], days={ID_C: "sun", ID_A: "sun"},
        status={ID_C: "discarded"}))
    assert hass.states.get("sensor.preperoni_today").attributes["recipe_id"] == ID_A
    await put(hass, "plans/2026-48", plan(
        "2026-48", [ID_C], days={ID_C: "sun"}, status={ID_C: "discarded"}))
    assert hass.states.get("sensor.preperoni_today").state == "unknown"


@freeze_time(MON)
async def test_carry_over(hass: HomeAssistant, setup) -> None:
    await seed(hass)
    # Previous week: A cooked, B has a day, C is open and carries over.
    await put(hass, "plans/2026-47", plan(
        "2026-47", [ID_A, ID_B, ID_C], status={ID_A: "cooked"}, days={ID_B[:8]: "sat"}))
    week = hass.states.get("sensor.preperoni_week")
    assert week.state == "2026-48"
    assert week.attributes["recipes"] == [
        {"id": ID_C, "title": "Fish Pie", "day": None, "status": None, "carried": True}]
    assert hass.states.get("sensor.preperoni_today").attributes["recipe_id"] == ID_C
    # Current plan comes first, carried after.
    await put(hass, "plans/2026-48", plan("2026-48", [ID_B], days={ID_B: "sun"}, note="hi"))
    week = hass.states.get("sensor.preperoni_week")
    assert [(r["id"], r["carried"]) for r in week.attributes["recipes"]] == [(ID_B, False), (ID_C, True)]
    assert week.attributes["note"] == "hi"
    # Previous plan older than the cut-off does not carry.
    await put(hass, "plans/2026-47", plan(
        "2026-47", [ID_C], createdAt="2026-11-06T23:00:00Z"))
    week = hass.states.get("sensor.preperoni_week")
    assert [r["id"] for r in week.attributes["recipes"]] == [ID_B]


async def test_midnight_recompute(hass: HomeAssistant, freezer) -> None:
    from unittest.mock import patch

    from pytest_homeassistant_custom_component.common import MockConfigEntry

    freezer.move_to(MON)
    entry = MockConfigEntry(domain="preperoni", data={})
    entry.add_to_hass(hass)
    with patch(
        "custom_components.preperoni.runtime.async_track_time_change"
    ) as track:
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # Registered for local 00:00:00.
    from homeassistant.core import is_callback

    assert is_callback(track.call_args.args[1])  # a lambda would run in a thread
    assert track.call_args.kwargs == {"hour": 0, "minute": 0, "second": 0}
    await seed(hass)
    await put(hass, "plans/2026-48", plan("2026-48", [ID_A], days={ID_A: "sat"}))
    assert hass.states.get("sensor.preperoni_today").state == "unknown"
    # The day rolls over to Saturday with no write in between.
    freezer.move_to(SAT)
    track.call_args.args[1](None)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.preperoni_today").attributes["recipe_id"] == ID_A


async def test_image_entity(hass: HomeAssistant, setup) -> None:
    await put(hass, "chunks/0", {"recipes": [recipe(ID_A, "A", image_url="https://img.example/a.jpg")]})
    with freeze_time(MON):
        await put(hass, "plans/2026-48", plan("2026-48", [ID_A]))
    state = hass.states.get("image.preperoni_today")
    assert state is not None
    assert hass.states.get("sensor.preperoni_today").attributes["image_url"] == "https://img.example/a.jpg"
