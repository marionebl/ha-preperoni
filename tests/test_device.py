"""The recipe document for the e-ink apps."""


from freezegun import freeze_time

from homeassistant.core import HomeAssistant

from .conftest import DEVICE, put, recipe

MON = "2026-11-23T10:00:00+00:00"
TUE = "2026-11-24T10:00:00+00:00"
KPTN = "https://mobile.kptncook.com/recipe/pinterest/_/1"


async def seed(hass: HomeAssistant) -> None:
    await put(
        hass,
        "chunks/0",
        {
            "recipes": [
                recipe("k", "Curry", url=KPTN, servings=2, total_time_min=30, tags=["green"],
                       steps=[{"title": "Chop.", "imageUrl": "x"}, "Fry.", {"title": ""}]),
                recipe("w", "Pie", url="https://example.com/pie", servings=4,
                       ingredients=[{"raw": "1 pinch salt", "name": None, "quantity": None, "unit": None}]),
                recipe("n", "Soup", url="https://example.com/soup", servings=None),
                recipe("gone", "Removed", url=KPTN),
            ]
        },
    )
    await put(hass, "state/overlay", {
        "removed": {"gone": "2026-01-01"}, "servings": {"w": 6}, "prefs": {"portions": 3}})
    await put(hass, "plans/2026-48", {"weekKey": "2026-48", "recipeIds": ["w", "k", "gone"],
                                      "status": {"w": "cooked"}, "createdAt": "2026-11-22T10:00:00Z"})


@freeze_time(MON)
async def test_document(hass: HomeAssistant, setup, tablet) -> None:
    await seed(hass)
    client = await tablet()
    resp = await client.get(DEVICE)
    assert resp.status == 200
    doc = await resp.json()
    assert doc["week"] == "2026-48" and doc["today"] == "k"
    assert [(e["id"], e["status"]) for e in doc["plan"]] == [("w", "cooked"), ("k", None)]
    by_id = {r["id"]: r for r in doc["recipes"]}
    assert set(by_id) == {"k", "w", "n"}
    assert by_id["k"] == {
        "id": "k", "title": "Curry", "minutes": 30, "base": 1, "portions": 3, "tags": ["green"],
        "ingredients": [{"name": "Flour", "quantity": 200, "unit": "g"}],
        "steps": [{"title": "Chop.", "image": None, "settings": []}, {"title": "Fry.", "image": None, "settings": []}],
        "image": None, "cookit": None, "language": None, "texts": None,
    }
    # The wanted servings of the overlay never replace what the amounts are written for.
    assert (by_id["w"]["base"], by_id["w"]["portions"]) == (4, 6)
    assert by_id["w"]["ingredients"] == [{"name": "1 pinch salt", "quantity": None, "unit": None}]
    assert by_id["n"]["base"] == 2


async def test_only_a_token_opens_it(hass: HomeAssistant, setup, tablet, hass_client_no_auth) -> None:
    client, stranger = await tablet(), await hass_client_no_auth()
    for bad in ("Bearer goo", "Bearer goodx", "Bearer ", "Basic good", "good", ""):
        assert (await stranger.get(DEVICE, headers={"Authorization": bad})).status == 401
    assert (await stranger.get("/api/preperoni/device/other")).status == 404
    await hass.config_entries.async_reload(setup.entry_id)
    assert (await client.get(DEVICE)).status == 200
    await hass.config_entries.async_unload(setup.entry_id)
    assert (await client.get(DEVICE)).status == 404


async def test_unchanged_costs_nothing(hass: HomeAssistant, setup, tablet) -> None:
    client = await tablet()
    with freeze_time(MON):
        await seed(hass)
        url = DEVICE
        tag = (await client.get(url)).headers["ETag"]
        same = await client.get(url, headers={"If-None-Match": tag})
        assert same.status == 304 and await same.read() == b""
        await put(hass, "state/today", {"date": "2026-11-23", "recipeId": "w"})
        assert (await client.get(url, headers={"If-None-Match": tag})).status == 200
        tag = (await client.get(url)).headers["ETag"]
    with freeze_time(TUE):
        assert (await client.get(url, headers={"If-None-Match": tag})).status == 200


async def test_gzip(hass: HomeAssistant, setup, tablet) -> None:
    await seed(hass)
    client = await tablet()
    resp = await client.get(DEVICE, headers={"Accept-Encoding": "gzip"})
    assert resp.headers["Content-Encoding"] == "gzip"
    assert len((await resp.json())["recipes"]) == 3
