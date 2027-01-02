"""The connection to the app: services, sensors, AI tasks, the chat and the tablets."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aiohttp import web

from homeassistant.components import ai_task
from homeassistant.components.ai_task.const import DATA_COMPONENT
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.preperoni.const import AI_TASK_ENTITY, DOMAIN

from pytest_homeassistant_custom_component.common import MockConfigEntry

PAPER = "/api/preperoni/device/paired"
TABLETS = "/api/preperoni/tablets"


async def call(hass: HomeAssistant, service: str, data: dict) -> dict:
    return await hass.services.async_call(DOMAIN, service, data, blocking=True, return_response=True)


@pytest.fixture
async def writer(hass: HomeAssistant):
    """An AI that writes a start, and the end only after `go_on`."""
    fake = SimpleNamespace(go_on=asyncio.Event(), stopped=asyncio.Event(), task=None)

    class Writer(ai_task.AITaskEntity):
        async def _async_generate_data(self, task, chat_log):
            fake.task = task

            async def stream():
                yield {"role": "assistant"}
                yield {"thinking_content": "private"}
                yield {"content": '{"reply":'}
                try:
                    await fake.go_on.wait()
                finally:
                    fake.stopped.set()
                yield {"content": '"Done."}'}

            async for _ in chat_log.async_add_delta_content_stream(self.entity_id, stream()):
                pass
            return ai_task.GenDataTaskResult(conversation_id=chat_log.conversation_id, data={"reply": "Done."})

    await ai_task.async_setup(hass, {})
    entity = Writer()
    entity.hass = hass
    entity.entity_id = AI_TASK_ENTITY
    entity.platform = SimpleNamespace(domain="anthropic")
    entity.async_write_ha_state = Mock()
    hass.data[DATA_COMPONENT] = SimpleNamespace(get_entity=lambda _: entity)
    hass.states.async_set(AI_TASK_ENTITY, "unknown")
    return fake


TASK = {"ask": 1, "name": "Chat", "prompt": "Say done", "structure": {"reply": {"selector": {"text": {}}}}, "images": []}


async def test_a_service_goes_to_the_app(hass: HomeAssistant, app, setup) -> None:
    app.answers["/service/doc_get"] = web.json_response({"exists": True, "rev": 7})
    assert await call(hass, "doc_get", {"path": "a/b"}) == {"exists": True, "rev": 7}
    path, _, body = app.got[-1]
    assert (path, json.loads(body)) == ("/service/doc_get", {"path": "a/b"})


@pytest.mark.parametrize(
    ("status", "error"), [(400, ServiceValidationError), (502, HomeAssistantError), (500, HomeAssistantError)]
)
async def test_an_error_of_the_app(hass: HomeAssistant, app, setup, status, error) -> None:
    app.answers["/service/search"] = web.json_response({"error": "No soup"}, status=status)
    with pytest.raises(HomeAssistantError, match="No soup") as raised:
        await call(hass, "search", {"query": ""})
    assert type(raised.value) is error


async def test_sensors_follow_the_app_and_a_new_connection(hass: HomeAssistant, app, setup) -> None:
    assert hass.states.get("sensor.preperoni_today").state == "Soup"
    assert hass.states.get("sensor.preperoni_week").attributes["portions"] == 4
    await app.link.send_json({"sensors": {"recipes": {"state": 9, "attributes": {"rev": 8}}}})
    while hass.states.get("sensor.preperoni_recipes").state != "9":
        await asyncio.sleep(0.01)
    app.linked.clear()
    await app.link.close()
    await asyncio.wait_for(app.linked.wait(), 5)
    while hass.states.get("sensor.preperoni_recipes").state != "3":
        await asyncio.sleep(0.01)


async def test_waits_for_the_app(hass: HomeAssistant, app, hass_client_no_auth, monkeypatch) -> None:
    monkeypatch.setattr("custom_components.preperoni.server.SERVER_URL", "http://127.0.0.1:1")
    monkeypatch.setattr("custom_components.preperoni.WAIT_FOR_APP", 0.1)
    entry = MockConfigEntry(domain=DOMAIN, title="Preperoni", data={})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    with pytest.raises(ServiceValidationError, match="does not run"):
        await call(hass, "doc_get", {"path": "a/b"})
    # A 401 would end the pairing of a tablet.
    assert (await (await hass_client_no_auth()).get(PAPER)).status == 404


async def test_an_ai_task_sends_its_text_while_it_is_written(hass: HomeAssistant, app, setup, writer) -> None:
    await app.link.send_json({**TASK, "images": ["x.jpg"]})
    assert await asyncio.wait_for(app.replies.get(), 5) == {"ask": 1, "delta": '{"reply":'}
    image = writer.task.attachments[0]
    assert image.mime_type == "image/jpeg"
    assert str(image.path).endswith("media/preperoni/tmp/x.jpg")
    writer.go_on.set()
    assert await app.replies.get() == {"ask": 1, "delta": '"Done."}'}
    assert await app.replies.get() == {"ask": 1, "result": {"reply": "Done."}}


async def test_the_app_stops_an_ai_task(hass: HomeAssistant, app, setup, writer) -> None:
    await app.link.send_json(TASK)
    await asyncio.wait_for(app.replies.get(), 5)
    await app.link.send_json({"cancel": 1})
    await asyncio.wait_for(writer.stopped.wait(), 5)


async def test_an_ai_task_without_ai(hass: HomeAssistant, app, setup) -> None:
    await app.link.send_json(TASK)
    reply = await asyncio.wait_for(app.replies.get(), 5)
    assert "not available" in reply["error"]


async def test_the_chat_of_the_web_app(hass: HomeAssistant, app, setup, writer, hass_ws_client) -> None:
    client = await hass_ws_client()
    ask = {"type": "preperoni/chat", "kind": "plan", "context": {"user": "Christmas"}}
    # The app can send half a line.
    app.chat = [b'{"delta":"a"}\n{"del', b'ta":"b"}\n']
    await client.send_json({"id": 1, **ask})
    assert (await client.receive_json())["success"]
    assert (await client.receive_json())["event"] == {"delta": "a"}
    assert (await client.receive_json())["event"] == {"delta": "b"}
    assert json.loads(app.got[-1][2]) == {"kind": "plan", "context": {"user": "Christmas"}}
    await client.send_json({"id": 2, "type": "unsubscribe_events", "subscription": 1})
    assert (await client.receive_json())["success"]
    assert await asyncio.wait_for(app.replies.get(), 5) == {"chat": "stopped"}
    hass.states.async_set(AI_TASK_ENTITY, "unavailable")
    await client.send_json({"id": 3, **ask})
    assert (await client.receive_json())["error"]["code"] == "not_ready"


async def test_groceries_require_a_paired_tablet(hass: HomeAssistant, app, setup, hass_client_no_auth) -> None:
    from homeassistant.core import SupportsResponse

    calls = []

    async def groceries(call):
        calls.append(call.data["entity_id"])
        return {"todo.shopping_list": {"items": [
            {"summary": "Pears", "status": "needs_action", "uid": "private"},
            {"summary": "Milk", "status": "completed"},
        ]}}

    hass.services.async_register("todo", "get_items", groceries, supports_response=SupportsResponse.ONLY)
    client = await hass_client_no_auth()
    url = f"{PAPER}/groceries"
    headers = {"Authorization": "Bearer t"}
    assert (await client.get(url)).status == 401
    app.answers[PAPER] = web.Response(status=401)
    assert (await client.get(url, headers=headers)).status == 401
    assert not calls
    app.answers[PAPER] = web.json_response({"recipes": []})
    answer = await client.get(url, headers=headers)
    assert await answer.json() == ["Pears"]
    assert calls == ["todo.shopping_list"]
    assert app.got[-1][1]["Authorization"] == "Bearer t"


async def test_grocery_edits(hass: HomeAssistant, app, setup, hass_client_no_auth) -> None:
    from homeassistant.core import SupportsResponse

    writes = []

    async def record(call):
        writes.append((call.service, call.data))

    async def items(call):
        return {"todo.shopping_list": {"items": [
            {"summary": "Pears", "status": "needs_action", "uid": uid} for uid in ("a", "b")
        ]}}

    hass.services.async_register("todo", "get_items", items, supports_response=SupportsResponse.ONLY)
    hass.services.async_register("todo", "add_item", record)
    hass.services.async_register("todo", "update_item", record)
    client = await hass_client_no_auth()
    url = f"{PAPER}/groceries"
    headers = {"Authorization": "Bearer t"}

    async def send(body, status=200):
        app.answers[PAPER] = web.json_response({}, status=status)
        return (await client.post(url, headers=headers, json=body)).status

    assert await send({"add": "Milk"}, 401) == 401
    assert await send({"add": " "}) == 400
    assert await send({"complete": "missing"}) == 409
    assert not writes
    assert await send({"add": " Milk "}) == 204
    assert await send({"complete": "b"}) == 204
    assert writes == [
        ("add_item", {"entity_id": "todo.shopping_list", "item": "Milk"}),
        ("update_item", {"entity_id": "todo.shopping_list", "item": "b", "status": "completed"}),
    ]


async def test_tablets_go_to_the_app_without_a_login(hass: HomeAssistant, app, setup, hass_client_no_auth) -> None:
    client = await hass_client_no_auth()
    app.answers[f"{PAPER}/picture/a/b"] = web.Response(body=b"png", headers={"ETag": '"1"', "X-Other": "1"})
    answer = await client.get(f"{PAPER}/picture/a/b?w=1&h=2", headers={"Authorization": "Bearer t", "Cookie": "c=1"})
    assert (await answer.read(), answer.headers["ETag"]) == (b"png", '"1"')
    assert "X-Other" not in answer.headers
    path, headers, _ = app.got[-1]
    assert (path, headers["Authorization"]) == (f"{PAPER}/picture/a/b?w=1&h=2", "Bearer t")
    assert "Cookie" not in headers
    app.answers[PAPER] = web.Response(status=401)
    assert (await client.get(PAPER)).status == 401
    await client.post("/api/preperoni/pair/code", json={"client_id": "kindle"})
    assert app.got[-1][2] == b'{"client_id": "kindle"}'
    before = len(app.got)
    for other in ("/api/preperoni/pair/other", "/api/preperoni/service/doc_list", "/api/preperoni/link"):
        assert (await client.get(other)).status == 404
    assert (await client.get(TABLETS)).status == 401
    assert (await client.post(TABLETS, json={"code": "A"}, headers={"X-Signed-In-As": "Me"})).status == 401
    assert len(app.got) == before


async def test_a_person_approves_a_tablet(hass: HomeAssistant, app, setup, hass_client) -> None:
    client = await hass_client()
    await client.post(TABLETS, json={"code": "A"}, headers={"X-Signed-In-As": "Somebody else"})
    path, headers, body = app.got[-1]
    assert (path, body) == (TABLETS, b'{"code": "A"}')
    assert headers["X-Signed-In-As"] == "Mock User"
    # The login of a person stays in Home Assistant.
    assert "Authorization" not in headers
