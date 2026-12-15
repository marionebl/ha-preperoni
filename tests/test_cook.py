"""Cook mode: preperoni.cook_step, sensor.preperoni_cook_step, Cookit follow."""

from datetime import timedelta
from typing import Any

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.preperoni.const import COOKIT_ADDON_URL

from .conftest import call, put, recipe

SID = "11111111-2222-3333-4444-555555555555"
STATE = f"{COOKIT_ADDON_URL}/api/state"
SENSOR = "sensor.preperoni_cook_step"


def steps(*titles: str) -> list[dict[str, Any]]:
    return [{"title": t} for t in titles]


async def seed(hass: HomeAssistant, **extra: Any) -> None:
    await put(
        hass,
        "chunks/0",
        {"recipes": [recipe("r1", "Pasta", steps=steps("Boil", "Drain", "Serve"), **extra)]},
    )


async def cook(hass: HomeAssistant, action: str, **kw: Any) -> Any:
    return await call(hass, "cook_step", {"action": action, **kw})


async def session(hass: HomeAssistant) -> dict[str, Any] | None:
    return (await call(hass, "doc_get", {"path": "state/cook"}))["data"]


async def test_start_then_next(hass: HomeAssistant, setup: Any) -> None:
    await seed(hass)
    res = await cook(hass, "start", recipe_id="r1")
    assert res["step"] == 0 and res["number"] == 1 and res["total"] == 3
    res = await cook(hass, "next")
    assert res["step"] == 1 and res["number"] == 2 and res["text"] == "Drain"
    assert res["speech"] == "Schritt 2 von 3: Drain"
    assert res["recipe_title"] == "Pasta" and res["mode"] == "normal"
    doc = await session(hass)
    assert doc["step"] == 1 and doc["by"] == "voice" and doc["recipe_id"] == "r1"


async def test_clamp_back_repeat_last_step(hass: HomeAssistant, setup: Any) -> None:
    await seed(hass)
    await cook(hass, "start", recipe_id="r1")
    assert (await cook(hass, "back"))["step"] == 0
    assert (await cook(hass, "repeat"))["step"] == 0
    await cook(hass, "next")
    res = await cook(hass, "next")
    assert res["speech"] == "Schritt 3 von 3: Serve Das ist der letzte Schritt."
    assert (await cook(hass, "next"))["step"] == 2


async def test_no_session_raises(hass: HomeAssistant, setup: Any) -> None:
    for action in ("next", "back", "repeat"):
        with pytest.raises(ServiceValidationError, match="No recipe is being cooked."):
            await cook(hass, action)


async def test_start_needs_known_recipe(hass: HomeAssistant, setup: Any) -> None:
    with pytest.raises(ServiceValidationError):
        await cook(hass, "start")
    with pytest.raises(ServiceValidationError):
        await cook(hass, "start", recipe_id="nope")


async def test_stop_deletes(hass: HomeAssistant, setup: Any) -> None:
    await seed(hass)
    await cook(hass, "start", recipe_id="r1")
    await cook(hass, "stop")
    assert await session(hass) is None


async def test_mode_default_and_steps(hass: HomeAssistant, setup: Any) -> None:
    ugr = {"sourceId": SID, "deeplink": "x", "publishedAt": "t"}
    await seed(hass, cookit_steps=steps("A", "B"), normal_steps=steps("N1"), cookit_ugr=ugr)
    res = await cook(hass, "start", recipe_id="r1")
    assert res["mode"] == "cookit" and res["total"] == 2 and res["text"] == "A"
    res = await cook(hass, "start", recipe_id="r1", mode="normal", step=5)
    assert res["mode"] == "normal" and res["total"] == 1 and res["step"] == 0
    # Not published: normal even with cookit_steps.
    await seed(hass, cookit_steps=steps("A", "B"))
    assert (await cook(hass, "start", recipe_id="r1"))["mode"] == "normal"
    assert (await cook(hass, "start", recipe_id="r1"))["total"] == 3  # steps fallback


async def test_sensor(hass: HomeAssistant, setup: Any) -> None:
    assert hass.states.get(SENSOR).state == "idle"
    await seed(hass)
    await cook(hass, "start", recipe_id="r1", step=1)
    state = hass.states.get(SENSOR)
    assert state.state == "2/3"
    assert state.attributes["text"] == "Drain" and state.attributes["recipe_title"] == "Pasta"
    assert state.attributes["number"] == 2 and state.attributes["total"] == 3
    await cook(hass, "stop")
    assert hass.states.get(SENSOR).state == "idle"


# Cookit follow


def cookit_state(number: int, source_id: str = SID) -> dict[str, Any]:
    return {
        "connected": True,
        "state": "run",
        "recipe": {"sourceId": source_id, "title": "Pasta"},
        "step": {"number": number, "total": 3, "text": "x"},
    }


async def tick(hass: HomeAssistant, seconds: int = 11) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def published(hass: HomeAssistant) -> None:
    ugr = {"sourceId": SID, "deeplink": "x", "publishedAt": "t"}
    await seed(hass, cookit_ugr=ugr)


async def test_follow_moves_only_on_cookit_change(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    await published(hass)
    await cook(hass, "start", recipe_id="r1")
    aioclient_mock.get(STATE, json=cookit_state(2))
    await tick(hass)
    doc = await session(hass)
    assert doc["step"] == 1 and doc["mode"] == "cookit" and doc["by"] == "cookit"
    # Manual next stays while the Cookit stays at 2.
    await cook(hass, "next")
    await tick(hass)
    assert (await session(hass))["step"] == 2
    assert "X-Cookit-Control" not in (aioclient_mock.mock_calls[0][3] or {})
    aioclient_mock.clear_requests()
    aioclient_mock.get(STATE, json=cookit_state(1))
    await tick(hass)
    assert (await session(hass))["step"] == 0


async def test_follow_ignores_other_recipe(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    await published(hass)
    await cook(hass, "start", recipe_id="r1")
    aioclient_mock.get(STATE, json=cookit_state(3, source_id="other"))
    await tick(hass)
    assert (await session(hass))["step"] == 0


async def test_no_polling_without_session_or_source(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(STATE, json=cookit_state(2))
    await tick(hass)
    await seed(hass)  # not published
    await cook(hass, "start", recipe_id="r1")
    await tick(hass)
    assert aioclient_mock.call_count == 0


async def test_follow_errors_do_not_raise(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker
) -> None:
    import aiohttp

    await published(hass)
    await cook(hass, "start", recipe_id="r1")
    aioclient_mock.get(STATE, exc=aiohttp.ClientError("down"))
    await tick(hass)
    aioclient_mock.clear_requests()
    aioclient_mock.get(STATE, status=500)
    await tick(hass)
    aioclient_mock.clear_requests()
    aioclient_mock.get(STATE, json={"connected": False, "recipe": None, "step": None})
    await tick(hass)
    assert (await session(hass))["step"] == 0


async def test_follow_stops_after_30_minutes(
    hass: HomeAssistant, setup: Any, aioclient_mock: AiohttpClientMocker, freezer: Any
) -> None:
    await published(hass)
    await cook(hass, "start", recipe_id="r1")
    aioclient_mock.get(STATE, json={"connected": True, "recipe": None, "step": None})
    for _ in range(3):
        freezer.tick(timedelta(seconds=11))
        await tick(hass, 0)
    assert aioclient_mock.call_count == 3
    freezer.tick(timedelta(minutes=31))
    await tick(hass, 0)
    count = aioclient_mock.call_count
    freezer.tick(timedelta(seconds=11))
    await tick(hass, 0)
    assert aioclient_mock.call_count == count
    # A new session write resumes it.
    await cook(hass, "start", recipe_id="r1")
    freezer.tick(timedelta(seconds=11))
    await tick(hass, 0)
    assert aioclient_mock.call_count == count + 1
