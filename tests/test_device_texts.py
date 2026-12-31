"""Recipes in German and English on the e-ink apps."""

import asyncio
import json
from typing import Any

import pytest
from freezegun import freeze_time

from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError

from custom_components.preperoni.const import AI_TASK_ENTITY

from .conftest import call, put, recipe

MON = "2026-11-23T10:00:00+00:00"
COOKIT = [{"title": "Add the knife", "cookitCommand": {"program": "ToolChange", "userInstruction": "x", "tool": "Knife"}},
          {"title": "Chop", "cookitCommand": {"program": "Chopping", "userInstruction": "x", "durationSec": 5,
                                              "speedLevel": 4.5, "lidState": "Closed", "tool": "None"}}]
ANSWER = {
    "title_language": "en", "title": "Nudeln",
    "ingredients_language": "en", "ingredients": [{"name": "Mehl", "unit": "g"}],
    "steps_language": "de", "steps": ["Boil.", "Serve."],
    "cookit_language": "en", "cookit": ["Messer einsetzen", "Hacken"], "unsuitable": "",
}


class Ai:
    def __init__(self) -> None:
        self.asked: list[dict[str, Any]] = []
        self.answer: Any = ANSWER
        self.wait = asyncio.Event()
        self.wait.set()

    async def handle(self, request: Any) -> dict[str, Any]:
        text = request.data["instructions"]
        self.asked.append(json.loads(text[text.index("\n") + 1:]))
        await self.wait.wait()
        if isinstance(self.answer, Exception):
            raise self.answer
        return {"data": self.answer}


@pytest.fixture
async def ai(hass: HomeAssistant, setup) -> Ai:
    fake = Ai()
    hass.services.async_register("ai_task", "generate_data", fake.handle, supports_response=SupportsResponse.ONLY)
    hass.states.async_set(AI_TASK_ENTITY, "unknown")
    await put(hass, "chunks/0", {"recipes": [
        recipe("r1", "Pasta", steps=["Kochen.", "Servieren."], cookit_steps=COOKIT), recipe("r2", "Soup", steps=["Cook."])]})
    await put(hass, "translations_ing/r1", {"ings": [{"name": "Mehl", "unit": "g"}]})
    return fake


async def path(hass: HomeAssistant) -> str:
    return (await call(hass, "device_link"))["path"]


async def shown(client, link: str) -> dict[str, Any]:
    return (await (await client.get(link)).json())["recipes"][0]


async def test_both_languages_of_a_mixed_recipe(hass, ai, hass_client_no_auth) -> None:
    client, link = await hass_client_no_auth(), await path(hass)
    tag = (await client.get(link)).headers["ETag"]
    assert not ai.asked, "nothing is planned"
    assert (await client.post(f"{link}/translate/r1")).status == 200
    assert ai.asked[0]["german"]["ingredients"] == ["Mehl"]
    assert (await client.get(link)).headers["ETag"] != tag
    r = await shown(client, link)
    assert r["title"] == "Pasta" and r["language"] == "de"
    assert r["texts"]["de"] == {
        "title": "Nudeln", "ingredients": [{"name": "Mehl", "unit": "g"}], "steps": ["Kochen.", "Servieren."],
        "cookit": [{"title": "Messer einsetzen", "settings": ["Einsetzen: Messer"]},
                   {"title": "Hacken", "settings": ["5 s", "Stufe 4,5", "Deckel zu"]}], "unsuitable": ""}
    assert r["texts"]["en"] == {
        "title": "Pasta", "ingredients": [{"name": "Flour", "unit": "g"}], "steps": ["Boil.", "Serve."],
        "cookit": [{"title": "Add the knife", "settings": ["Add knife"]},
                   {"title": "Chop", "settings": ["5 s", "Speed 4.5", "Lid closed"]}], "unsuitable": ""}
    # It is done once.
    assert (await client.post(f"{link}/translate/r1")).status == 200
    assert len(ai.asked) == 1


async def test_an_edit_makes_the_translation_old(hass, ai, hass_client_no_auth) -> None:
    client, link = await hass_client_no_auth(), await path(hass)
    await client.post(f"{link}/translate/r1")
    await put(hass, "patches/r1", {"steps": ["Braten.", "Servieren."]})
    r = await shown(client, link)
    assert r["texts"] is None and r["language"] == "de"
    await client.post(f"{link}/translate/r1")
    assert len(ai.asked) == 2 and (await shown(client, link))["texts"]


@pytest.mark.parametrize("bad", [
    {**ANSWER, "steps": ["Boil."]}, {**ANSWER, "title": " "}, {**ANSWER, "ingredients": [{"unit": "g"}]},
    {**ANSWER, "steps_language": "fr"}, HomeAssistantError("busy")])
async def test_a_bad_translation_is_not_stored(hass, ai, hass_client_no_auth, bad) -> None:
    client, link = await hass_client_no_auth(), await path(hass)
    ai.answer = bad
    resp = await client.post(f"{link}/translate/r1")
    assert resp.status == 502 and (await resp.json())["error"]
    assert (await shown(client, link))["texts"] is None


async def test_the_route_needs_the_secret_and_a_recipe(hass, ai, hass_client_no_auth) -> None:
    client, link = await hass_client_no_auth(), await path(hass)
    assert (await client.post(f"{link}x/translate/r1")).status == 404
    assert (await client.post(f"{link}/translate/other")).status == 404
    assert not ai.asked


@freeze_time(MON)
async def test_the_week_is_translated_in_advance_and_once(hass, ai, hass_client_no_auth) -> None:
    await put(hass, "plans/2026-48", {"weekKey": "2026-48", "recipeIds": ["r1", "r2"], "status": {"r2": "cooked"}})
    client, link = await hass_client_no_auth(), await path(hass)
    ai.wait.clear()
    await client.get(link)
    await client.get(link)
    tap = asyncio.create_task(client.post(f"{link}/translate/r1"))
    for _ in range(200):
        await asyncio.sleep(0)  # the clock stands still here
    assert len(ai.asked) == 1, "the tap waits for the task that runs"
    ai.wait.set()
    assert (await tap).status == 200
    assert (await shown(client, link))["texts"]
    assert len(ai.asked) == 1


@freeze_time(MON)
async def test_a_failure_is_not_repeated_without_a_tap(hass, ai, hass_client_no_auth) -> None:
    await put(hass, "plans/2026-48", {"weekKey": "2026-48", "recipeIds": ["r1"]})
    client, link = await hass_client_no_auth(), await path(hass)
    ai.answer = HomeAssistantError("busy")
    for _ in range(3):
        await client.get(link)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert len(ai.asked) == 1
    ai.answer = ANSWER
    assert (await client.post(f"{link}/translate/r1")).status == 200
    assert (await shown(client, link))["texts"]
