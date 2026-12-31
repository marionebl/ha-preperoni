"""Pictures and handwriting for the e-ink apps."""

import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from homeassistant.components import ai_task
from homeassistant.components.ai_task.const import DATA_COMPONENT

from custom_components.preperoni.const import AI_TASK_ENTITY

from .conftest import call, put, recipe
from .test_device import KPTN, path

PNG = b"\x89PNG\r\n\x1a\nthe page"
STEPS = [{"title": "Tofu in Würfel schneiden.", "imageUrl": "https://img.example.com/1.jpg"},
         {"title": "Reis kochen.", "imageUrl": "https://img.example.com/2.jpg"}]


def jpeg(size, mode="RGB", kind="JPEG"):
    out = io.BytesIO()
    image = Image.linear_gradient("L").resize(size).convert(mode)
    image.save(out, kind)
    return out.getvalue()


class Agent(ai_task.AITaskEntity):
    """Streams the text of `data`, in two parts."""

    data: dict
    fail = False
    during = None

    async def _async_generate_data(self, task, chat_log):
        self.task, self.page = task, task.attachments[0].path.read_bytes()
        text = json.dumps(self.data, ensure_ascii=False)
        cut = text.index('"reply"') + 12 if '"reply"' in text else 1
        if self.during:
            await self.during()
        if self.fail:
            raise RuntimeError("secret details")

        async def stream():
            yield {"role": "assistant"}
            yield {"content": text[:cut]}
            yield {"content": text[cut:]}

        async for _ in chat_log.async_add_delta_content_stream(self.entity_id, stream()):
            pass
        return ai_task.GenDataTaskResult(conversation_id=chat_log.conversation_id, data=self.data)


@pytest.fixture
async def agent(hass, setup):
    await put(hass, "chunks/0", {"recipes": [recipe("k", "Curry", url=KPTN, servings=2, steps=STEPS,
              ingredients=[{"name": "Tofu", "raw": "100 g Tofu", "quantity": 100, "unit": "g"}])]})
    await ai_task.async_setup(hass, {})
    entity = Agent()
    entity.hass = hass
    entity.entity_id = AI_TASK_ENTITY
    entity.platform = SimpleNamespace(domain="anthropic")
    entity.async_write_ha_state = Mock()
    hass.data[DATA_COMPONENT] = SimpleNamespace(get_entity=lambda _: entity)
    hass.states.async_set(AI_TASK_ENTITY, "unknown")
    return entity


async def write(hass, client, body=PNG, rid="k"):
    resp = await client.post(f"{await path(hass)}/ink/{rid}?portions=3", data=body)
    return resp.status, [json.loads(x) for x in (await resp.text()).splitlines()] if resp.status == 200 else None


async def current(hass):
    return (await call(hass, "get_recipe", {"recipe_id": "k"}))["recipe"]


EDIT = {"writing": "Kichererbsen statt Tofu", "reply": "Ich ersetze den Tofu.",
        "ingredients": [{"name": "Kichererbsen", "quantity": 120, "unit": "g"}],
        "steps": ["Kichererbsen abtropfen lassen.", "Reis kochen."]}


async def test_an_edit_is_saved_and_undone(hass, agent, hass_client_no_auth):
    client = await hass_client_no_auth()
    old = await current(hass)
    agent.data = EDIT
    status, lines = await write(hass, client)
    assert status == 200
    assert lines == [{"reply": EDIT["reply"]}, {"result": {"reply": EDIT["reply"], "changed": True}}]
    assert agent.page == PNG and not agent.task.attachments[0].path.exists()
    assert "3 portions" in agent.task.instructions and '"servings":1' in agent.task.instructions
    new = await current(hass)
    assert new["ingredients"] == [{"name": "Kichererbsen", "quantity": 120, "unit": "g", "raw": "120 g Kichererbsen"}]
    # The unchanged step keeps its picture, the new one has none.
    assert new["steps"] == [{"title": "Kichererbsen abtropfen lassen."}, STEPS[1]]
    undo = f"{await path(hass)}/undo/k"
    assert (await client.post(undo)).status == 204
    assert await current(hass) == old
    assert (await client.post(undo)).status == 409


async def test_a_newer_edit_prevents_undo(hass, agent, hass_client_no_auth):
    client = await hass_client_no_auth()
    agent.data = EDIT
    await write(hass, client)
    await call(hass, "doc_update", {"path": "patches/k", "data": {"title": "Mine"}})
    assert (await client.post(f"{await path(hass)}/undo/k")).status == 409
    assert (await current(hass))["title"] == "Mine"


async def test_a_question_changes_nothing_and_is_remembered(hass, agent, hass_client_no_auth):
    client = await hass_client_no_auth()
    old = await current(hass)
    agent.data = {"writing": "Wie viel Reis?", "reply": 'Etwa 60 g "Basmati".'}
    assert (await write(hass, client))[1][-1] == {"result": {"reply": agent.data["reply"], "changed": False}}
    # The same recipe again is not an edit.
    agent.data = {"writing": "ok", "reply": "Gut.", "steps": [s["title"] for s in STEPS],
                  "ingredients": [{"name": "Tofu", "quantity": 100, "unit": "g"}]}
    assert not (await write(hass, client))[1][-1]["result"]["changed"]
    assert "Wie viel Reis?" in agent.task.instructions
    assert await current(hass) == old


async def test_a_tick_gets_no_reply(hass, agent, hass_client_no_auth):
    agent.data = {"writing": "", "reply": ""}
    assert (await write(hass, await hass_client_no_auth()))[1] == [{"result": {"reply": "", "changed": False}}]


@pytest.mark.parametrize("bad", [
    {"steps": ["Only steps."]},
    {"steps": [" "], "ingredients": [{"name": "a"}]},
    {"steps": ["a"], "ingredients": [{"name": "a", "quantity": -1}]},
    {"steps": ["a"], "ingredients": [{"quantity": 1}]},
])
async def test_a_broken_edit_is_not_saved(hass, agent, hass_client_no_auth, bad):
    old = await current(hass)
    agent.data = {"writing": "x", "reply": "Ja.", **bad}
    assert "error" in (await write(hass, await hass_client_no_auth()))[1][-1]
    assert await current(hass) == old


async def test_failures(hass, agent, hass_client_no_auth):
    client = await hass_client_no_auth()
    agent.data = EDIT

    async def edit():
        await call(hass, "doc_update", {"path": "patches/k", "data": {"title": "Mine"}})

    agent.during = edit
    assert (await write(hass, client))[1][-1] == {"error": "The recipe changed. Please try again."}
    assert (await current(hass))["steps"] == STEPS
    agent.during, agent.fail = None, True
    lines = (await write(hass, client))[1]
    assert "secret details" not in json.dumps(lines) and "error" in lines[-1]
    assert (await write(hass, client, b"<html>"))[0] == 400
    assert (await write(hass, client, PNG + bytes(3 << 20)))[0] == 413
    assert (await write(hass, client, rid="nope"))[0] == 404


async def test_pictures(hass, agent, hass_client_no_auth, aioclient_mock):
    client = await hass_client_no_auth()
    good = await path(hass)
    doc = await (await client.get(good)).json()
    keys = [s["image"] for s in doc["recipes"][0]["steps"]]
    assert all(keys) and doc["recipes"][0]["image"] is None
    aioclient_mock.get(STEPS[0]["imageUrl"], content=jpeg((800, 800)))
    aioclient_mock.get(STEPS[1]["imageUrl"], content=jpeg((300, 900), "RGBA", "PNG"))
    for key in keys:
        resp = await client.get(f"{good}/picture/k/{key}?w=312&h=234")
        assert resp.status == 200
        with Image.open(io.BytesIO(await resp.read())) as image:
            assert image.size == (312, 234)
            grays = {c for _, c in image.convert("RGB").getcolors(99999)}
            assert 8 < len(grays) <= 16 and all(r == g == b and r % 17 == 0 for r, g, b in grays)
    assert (await client.get(f"{good}/picture/k/0000?w=1&h=1")).status == 404
    for size in ("", "?w=0&h=5", "?w=99999&h=5", "?w=a&h=5"):
        assert (await client.get(f"{good}/picture/k/{keys[0]}{size}")).status == 400
    aioclient_mock.clear_requests()
    aioclient_mock.get(STEPS[0]["imageUrl"], content=b"no picture")
    assert (await client.get(f"{good}/picture/k/{keys[0]}?w=9&h=9")).status == 502
    aioclient_mock.clear_requests()
    aioclient_mock.get(STEPS[0]["imageUrl"], status=404)
    assert (await client.get(f"{good}/picture/k/{keys[0]}?w=9&h=9")).status == 502


async def test_the_stored_photo_is_the_cover(hass, agent, setup, hass_client_no_auth):
    rt = setup.runtime_data
    await hass.async_add_executor_job(rt._write, "k.jpg", jpeg((400, 300)))
    rt._photo_files.add("k.jpg")
    client = await hass_client_no_auth()
    good = await path(hass)
    key = (await (await client.get(good)).json())["recipes"][0]["image"]
    assert (await client.get(f"{good}/picture/k/{key}?w=40&h=30")).status == 200


async def test_every_route_needs_the_secret(hass, agent, hass_client_no_auth):
    client = await hass_client_no_auth()
    bad = (await path(hass))[:-1]
    assert (await client.get(f"{bad}/picture/k/x?w=1&h=1")).status == 404
    assert (await client.post(f"{bad}/ink/k", data=PNG)).status == 404
    assert (await client.post(f"{bad}/undo/k")).status == 404


async def test_one_task_at_a_time(hass, agent, hass_client_no_auth):
    client = await hass_client_no_auth()
    running, most = 0, 0

    async def count():
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.05)
        running -= 1

    agent.during, agent.data = count, {"writing": "a", "reply": "b"}
    await asyncio.gather(*(write(hass, client) for _ in range(3)))
    assert most == 1


async def test_handwriting_becomes_text(hass, agent, hass_client_no_auth):
    client = await hass_client_no_auth()
    old = await current(hass)
    address = f"{await path(hass)}/text"
    agent.data = {"text": " K\u00fcrbis\n suppe "}
    resp = await client.post(address, data=PNG)
    assert resp.status == 200 and await resp.json() == {"text": "K\u00fcrbis suppe"}
    assert agent.page == PNG and not agent.task.attachments[0].path.exists()
    assert await current(hass) == old
    agent.fail = True
    resp = await client.post(address, data=PNG)
    assert resp.status == 502 and "secret" not in await resp.text()


async def test_text_needs_the_secret_and_a_small_png(hass, agent, hass_client_no_auth):
    client = await hass_client_no_auth()
    address = await path(hass)
    assert (await client.post(f"{address[:-1]}/text", data=PNG)).status == 404
    assert (await client.post(f"{address}/text", data=b"GIF89a")).status == 400
    assert (await client.post(f"{address}/text", data=PNG + bytes(2 * 1024 * 1024))).status == 413
    assert not hasattr(agent, "task")
