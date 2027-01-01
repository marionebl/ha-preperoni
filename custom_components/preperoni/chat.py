"""The chat of the web app: a WebSocket command that sends the answer while it is written."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .ai import is_ready
from .const import DOMAIN
from .server import Server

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
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries or not is_ready(hass):
        connection.send_error(request_id, "not_ready", "Preperoni or the AI task is unavailable")
        return
    server: Server = entries[0].runtime_data

    async def run() -> None:
        try:
            async for event in server.chat(msg["kind"], msg["context"]):
                connection.send_event(request_id, event)
        except Exception:
            _LOGGER.exception("Preperoni chat failed")
            connection.send_event(request_id, {"error": "The AI task failed. Please try again."})

    connection.send_result(request_id)
    worker = hass.async_create_background_task(run(), "Preperoni chat", eager_start=False)
    connection.subscriptions[request_id] = worker.cancel
