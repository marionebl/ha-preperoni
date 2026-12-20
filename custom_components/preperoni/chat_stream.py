import asyncio
import logging
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.chat_session import async_get_chat_session

from .ai import chat_request
from .const import AI_TASK_ENTITY, DOMAIN

_LOGGER = logging.getLogger(__name__)


@websocket_api.websocket_command({
    vol.Required("type"): "preperoni/chat",
    vol.Required("kind"): vol.In(["plan", "recipe"]),
    vol.Required("context"): dict,
})
@callback
def subscribe_chat(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    request_id = msg["id"]
    state = hass.states.get(AI_TASK_ENTITY)
    if not hass.config_entries.async_loaded_entries(DOMAIN) or state is None or state.state == STATE_UNAVAILABLE:
        connection.send_error(request_id, "not_ready", "Preperoni or the AI task is unavailable")
        return

    def forward(_log: Any, delta: dict[str, Any]) -> None:
        text = delta.get("content")
        if isinstance(text, str) and text and delta.get("role", "assistant") == "assistant":
            connection.send_event(request_id, {"delta": text})

    async def run() -> None:
        try:
            from homeassistant.components import ai_task, conversation
            from homeassistant.components.ai_task.const import DATA_COMPONENT

            component = hass.data.get(DATA_COMPONENT)
            entity = component.get_entity(AI_TASK_ENTITY) if component else None
            service = hass.services.async_services_for_domain("ai_task").get("generate_data")
            if not entity or not service or not service.schema:
                raise HomeAssistantError("AI task unavailable")
            prompt, structure = chat_request(msg["kind"], msg["context"])
            fields = service.schema(
                {"task_name": "Preperoni chat", "instructions": prompt, "structure": structure}
            )
            task = ai_task.GenDataTask(
                name=fields["task_name"], instructions=prompt, structure=fields["structure"]
            )
            with (
                async_get_chat_session(hass) as session,
                conversation.async_get_chat_log(hass, session, chat_log_delta_listener=forward),
            ):
                async with asyncio.timeout(180):
                    result = await entity.internal_async_generate_data(session, task)
            connection.send_event(request_id, {"result": result.data})
        except Exception:
            _LOGGER.exception("Preperoni chat failed")
            connection.send_event(request_id, {"error": "The AI task failed. Please try again."})

    connection.send_result(request_id)
    worker = hass.async_create_background_task(run(), "Preperoni chat", eager_start=False)
    connection.subscriptions[request_id] = worker.cancel
