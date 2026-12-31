"""publish_cookit: upload to the Cookit add-on, store cookit_ugr, unpublish, errors."""

from typing import Any

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.preperoni.const import COOKIT_ADDON_URL

from .conftest import call, put, recipe

SOURCE_ID = "11111111-2222-3333-4444-555555555555"
LINK = "https://home-connect.recipes/open?sourceId=" + SOURCE_ID
PUBLISH = f"{COOKIT_ADDON_URL}/api/publish"


async def publish(hass: HomeAssistant, rid: str = "r1", **kw: Any) -> Any:
    return await call(hass, "publish_cookit", {"recipe_id": rid, **kw})


async def seed(hass: HomeAssistant, **extra: Any) -> None:
    await put(hass, "chunks/0", {"recipes": [recipe("r1", "Pasta", **extra)]})


async def test_publish_stores_ugr(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    await seed(hass)
    aioclient_mock.post(PUBLISH, json={"sourceId": SOURCE_ID, "deeplink": LINK})
    res = await publish(hass)
    assert res == {"sourceId": SOURCE_ID, "deeplink": LINK}
    method, _, body, headers = aioclient_mock.mock_calls[0]
    assert body["recipe"]["id"] == "r1" and body["recipe"]["title"] == "Pasta"
    assert headers["X-Cookit-Control"] == "1"
    ugr = (await call(hass, "doc_get", {"path": "patches/r1"}))["data"]["cookit_ugr"]
    assert ugr["sourceId"] == SOURCE_ID and ugr["deeplink"] == LINK and ugr["publishedAt"]
    # The merged recipe view now carries it.
    assert (await call(hass, "get_recipe", {"recipe_id": "r1"}))["recipe"]["cookit_ugr"] == ugr


async def test_publish_again_returns_stored(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    await seed(hass)
    aioclient_mock.post(PUBLISH, json={"sourceId": SOURCE_ID, "deeplink": LINK})
    await publish(hass)
    assert await publish(hass) == {"sourceId": SOURCE_ID, "deeplink": LINK}
    assert aioclient_mock.call_count == 1


async def test_a_changed_recipe_replaces_its_upload(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    await seed(hass)
    aioclient_mock.post(PUBLISH, json={"sourceId": SOURCE_ID, "deeplink": LINK})
    await publish(hass)
    await call(hass, "doc_update", {"path": "patches/r1", "data": {"cookit_steps": [{"title": "New"}]}})
    aioclient_mock.clear_requests()
    aioclient_mock.post(PUBLISH, json={"sourceId": "new", "deeplink": "new-link"})
    aioclient_mock.delete(f"{PUBLISH}/{SOURCE_ID}", status=404)  # already gone in the Cookit cloud
    assert await publish(hass) == {"sourceId": "new", "deeplink": "new-link"}
    assert [c[0] for c in aioclient_mock.mock_calls] == ["POST", "DELETE"]
    assert (await publish(hass))["sourceId"] == "new"
    assert aioclient_mock.call_count == 2


async def test_unpublish(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    await seed(hass)
    aioclient_mock.post(PUBLISH, json={"sourceId": SOURCE_ID, "deeplink": LINK})
    aioclient_mock.delete(f"{PUBLISH}/{SOURCE_ID}", status=204)
    await publish(hass)
    assert await publish(hass, unpublish=True) == {}
    assert aioclient_mock.mock_calls[-1][0] == "DELETE"
    assert aioclient_mock.mock_calls[-1][3]["X-Cookit-Control"] == "1"
    # The add-on rejects a control DELETE without a JSON content type.
    assert aioclient_mock.mock_calls[-1][3]["Content-Type"] == "application/json"
    recipe_view = (await call(hass, "get_recipe", {"recipe_id": "r1"}))["recipe"]
    assert not recipe_view.get("cookit_ugr")


async def test_unpublish_without_upload_does_nothing(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    await seed(hass)
    assert await publish(hass, unpublish=True) == {}
    assert aioclient_mock.call_count == 0


async def test_unknown_recipe(hass: HomeAssistant, setup: Any) -> None:
    with pytest.raises(HomeAssistantError, match="Unknown recipe"):
        await publish(hass, "nope")


@pytest.mark.parametrize(
    ("status", "text"),
    [
        (401, "not connected"),
        (403, "control is off"),
        (429, "rate limit"),
        (503, "not connected"),
        (500, "HTTP 500"),
    ],
)
async def test_errors(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker, status: int, text: str
) -> None:
    await seed(hass)
    aioclient_mock.post(PUBLISH, status=status, json={"connected": False})
    with pytest.raises(HomeAssistantError, match=text):
        await publish(hass)
    assert not (await call(hass, "get_recipe", {"recipe_id": "r1"}))["recipe"].get("cookit_ugr")


async def test_unpublish_error_keeps_ugr(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    await seed(hass)
    aioclient_mock.post(PUBLISH, json={"sourceId": SOURCE_ID, "deeplink": LINK})
    aioclient_mock.delete(f"{PUBLISH}/{SOURCE_ID}", status=403)
    await publish(hass)
    with pytest.raises(HomeAssistantError, match="control is off"):
        await publish(hass, unpublish=True)
    assert (await call(hass, "get_recipe", {"recipe_id": "r1"}))["recipe"]["cookit_ugr"]


async def test_unreachable_addon(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    import aiohttp

    await seed(hass)
    aioclient_mock.post(PUBLISH, exc=aiohttp.ClientError("boom"))
    with pytest.raises(HomeAssistantError, match="Cookit add-on"):
        await publish(hass)
