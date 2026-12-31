"""The recipe document for the e-ink apps."""


from freezegun import freeze_time

from homeassistant.core import HomeAssistant

from .conftest import call, put, recipe

MON = "2026-11-23T10:00:00+00:00"
TUE = "2026-11-24T10:00:00+00:00"
KPTN = "https://mobile.kptncook.com/recipe/pinterest/_/1"


async def path(hass: HomeAssistant) -> str:
    return (await call(hass, "device_link"))["path"]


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
async def test_document(hass: HomeAssistant, setup, hass_client_no_auth) -> None:
    await seed(hass)
    client = await hass_client_no_auth()
    resp = await client.get(await path(hass))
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


async def test_only_the_secret_opens_it(hass: HomeAssistant, setup, hass_client_no_auth) -> None:
    client = await hass_client_no_auth()
    good = await path(hass)
    assert await path(hass) == good
    assert len(good.rsplit("/", 1)[1]) >= 32
    for bad in (good[:-1], good + "x", "/api/preperoni/device/%C3%A4", "/api/preperoni/device/None"):
        assert (await client.get(bad)).status == 404
    await hass.config_entries.async_reload(setup.entry_id)
    assert (await client.get(good)).status == 200
    await hass.config_entries.async_unload(setup.entry_id)
    assert (await client.get(good)).status == 404


async def test_unchanged_costs_nothing(hass: HomeAssistant, setup, hass_client_no_auth) -> None:
    client = await hass_client_no_auth()
    with freeze_time(MON):
        await seed(hass)
        url = await path(hass)
        tag = (await client.get(url)).headers["ETag"]
        same = await client.get(url, headers={"If-None-Match": tag})
        assert same.status == 304 and await same.read() == b""
        await put(hass, "state/today", {"date": "2026-11-23", "recipeId": "w"})
        assert (await client.get(url, headers={"If-None-Match": tag})).status == 200
        tag = (await client.get(url)).headers["ETag"]
    with freeze_time(TUE):
        assert (await client.get(url, headers={"If-None-Match": tag})).status == 200


async def test_gzip(hass: HomeAssistant, setup, hass_client_no_auth) -> None:
    await seed(hass)
    client = await hass_client_no_auth()
    resp = await client.get(await path(hass), headers={"Accept-Encoding": "gzip"})
    assert resp.headers["Content-Encoding"] == "gzip"
    assert len((await resp.json())["recipes"]) == 3
