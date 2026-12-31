"""The Cookit on the e-ink apps: steps, conversion and upload."""

from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .conftest import call, put, recipe

FRY = {"program": "Sweating", "userInstruction": "Fry", "targetTemperatureC": 130, "durationSec": 300,
       "speedLevel": 3, "tool": "Stirrer", "lidState": "Closed", "measuringCupState": "TakenOut"}
STEPS = [
    {"title": "Weigh the onions", "cookitCommand": {"program": "Weighing", "userInstruction": "x", "targetWeightG": 200}},
    {"title": "Add the knife", "cookitCommand": {"program": "ToolChange", "userInstruction": "x", "tool": "Knife"}},
    {"title": "Fry", "imageUrl": "https://example.com/fry.jpg", "cookitCommand": FRY},
    {"title": "Chop", "cookitCommand": {"program": "Chopping", "userInstruction": "x", "durationSec": 5, "speedLevel": 4.5, "tool": "None"}},
    {"title": "Serve", "cookitCommand": None},
]


async def seed(hass: HomeAssistant, **extra) -> str:
    await put(hass, "chunks/0", {"recipes": [recipe("r1", "Pasta", steps=["Cook."], **extra)]})
    return (await call(hass, "device_link"))["path"]


async def shown(client, path: str) -> dict:
    return (await (await client.get(path)).json())["recipes"][0]


async def test_steps_with_the_settings_of_the_machine(hass: HomeAssistant, setup, hass_client_no_auth) -> None:
    path = await seed(hass, cookit_steps=STEPS, normal_steps=[{"title": "Cook in a pan."}],
                      cookit_ugr={"sourceId": "s", "deeplink": "homeconnect://openRecipe?sourceId=s"})
    client = await hass_client_no_auth()
    r = await shown(client, path)
    assert [s["title"] for s in r["steps"]] == ["Cook in a pan."]
    assert r["cookit"]["unsuitable"] is None and r["cookit"]["link"] == "homeconnect://openRecipe?sourceId=s"
    assert [s["settings"] for s in r["cookit"]["steps"]] == [
        ["200 g"], ["Add knife"],
        ["130 °C", "5 min", "Speed 3", "Stirrer", "Lid closed", "Cup out"], ["5 s", "Speed 4.5"], []]
    key = r["cookit"]["steps"][2]["image"]
    with patch("custom_components.preperoni.device.async_get_clientsession") as session:
        session.return_value.get.side_effect = TimeoutError
        # 502: the picture of a Cookit step is known, only its server is not there.
        assert (await client.get(f"{path}/picture/r1/{key}?w=10&h=10")).status == 502


async def test_a_dish_that_the_cookit_cannot_cook(hass: HomeAssistant, setup, hass_client_no_auth) -> None:
    path = await seed(hass, cookit_steps=[{"title": "Bake"}], cookit_unsuitable=1, cookit_unsuitable_reason="Needs an oven.")
    r = await shown(await hass_client_no_auth(), path)
    assert r["cookit"] == {"steps": [], "unsuitable": "Needs an oven.", "link": None}


@pytest.mark.parametrize(("action", "service", "result", "answer"), [
    ("convert", "ai.cookit_convert", {"cookit_steps": []}, {}),
    ("send", "publish_cookit", {"sourceId": "s", "deeplink": "homeconnect://x"}, {"link": "homeconnect://x"}),
])
async def test_actions(hass: HomeAssistant, setup, hass_client_no_auth, action, service, result, answer) -> None:
    path = await seed(hass)
    client = await hass_client_no_auth()
    with patch(f"custom_components.preperoni.device.{service}", AsyncMock(return_value=result)) as run:
        resp = await client.post(f"{path}/cookit/r1/{action}")
        assert resp.status == 200 and await resp.json() == answer
        assert run.await_args.args[1] == "r1"
        run.side_effect = HomeAssistantError("The Cookit add-on is not connected.")
        resp = await client.post(f"{path}/cookit/r1/{action}")
        assert resp.status == 502 and await resp.json() == {"error": "The Cookit add-on is not connected."}
        assert run.await_count == 2
        assert (await client.post(f"{path}/cookit/other/{action}")).status == 404
        assert (await client.post(f"{path}x/cookit/r1/{action}")).status == 404
        assert (await client.post(f"{path}/cookit/r1/start")).status == 404
        assert run.await_count == 2
