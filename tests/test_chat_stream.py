import asyncio

import pytest
from types import SimpleNamespace
from unittest.mock import Mock

from homeassistant.components import ai_task
from homeassistant.components.ai_task.const import DATA_COMPONENT

from custom_components.preperoni.const import AI_TASK_ENTITY


@pytest.mark.parametrize("cancel", [True, False])
async def test_chat_before_completion(hass, setup, hass_ws_client, cancel):
    stopped = asyncio.Event()
    resume = asyncio.Event()
    first = '{"recipeIds":["fish",'
    result = {"recipeIds": ["fish", "soup"], "reply": "Done."}

    class StreamingTask(ai_task.AITaskEntity):
        async def _async_generate_data(self, task, chat_log):
            assert task.structure
            assert "Christmas" in task.instructions

            async def stream():
                yield {"role": "assistant"}
                yield {"thinking_content": "private"}
                yield {"content": first}
                try:
                    await resume.wait()
                finally:
                    stopped.set()
                yield {"content": '"soup"],"reply":"Done."}'}

            async for _ in chat_log.async_add_delta_content_stream(self.entity_id, stream()):
                pass
            return ai_task.GenDataTaskResult(conversation_id=chat_log.conversation_id, data=result)

    await ai_task.async_setup(hass, {})
    entity = StreamingTask()
    entity.hass = hass
    entity.entity_id = AI_TASK_ENTITY
    entity.platform = SimpleNamespace(domain="anthropic")
    entity.async_write_ha_state = Mock()
    hass.data[DATA_COMPONENT] = SimpleNamespace(get_entity=lambda _: entity)
    hass.states.async_set(AI_TASK_ENTITY, "unknown")
    client = await hass_ws_client()
    await client.send_json({"id": 1, "type": "preperoni/chat", "kind": "plan", "context": {"user": "Christmas"}})
    try:
        assert (await client.receive_json())["success"]
        event = await asyncio.wait_for(client.receive_json(), 3)
        assert event["event"] == {"delta": first}
        if cancel:
            await client.send_json({"id": 2, "type": "unsubscribe_events", "subscription": 1})
            assert (await client.receive_json())["success"]
            await asyncio.wait_for(stopped.wait(), 3)
            return
    finally:
        resume.set()
    assert "delta" in (await client.receive_json())["event"]
    assert (await client.receive_json())["event"] == {"result": result}
    await client.send_json({"id": 2, "type": "unsubscribe_events", "subscription": 1})
    assert (await client.receive_json())["success"]
