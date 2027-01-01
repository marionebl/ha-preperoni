"""Runs the AI tasks of the app. Only code inside Home Assistant can read the text while it is written."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.chat_session import async_get_chat_session

from .const import AI_TASK_ENTITY

MIME_TYPES = {".jpg": "image/jpeg", ".png": "image/png"}
# The app has a shorter limit for each task.
LIMIT = 600


def is_ready(hass: HomeAssistant) -> bool:
    state = hass.states.get(AI_TASK_ENTITY)
    return state is not None and state.state != STATE_UNAVAILABLE


async def run_task(
    hass: HomeAssistant,
    name: str,
    prompt: str,
    structure: dict[str, Any],
    images: list[Path],
    forward: Callable[[str], None],
) -> Any:
    """Run one task and pass its text on while it is written."""
    from homeassistant.components import ai_task, conversation
    from homeassistant.components.ai_task.const import DATA_COMPONENT

    component = hass.data.get(DATA_COMPONENT)
    entity = component.get_entity(AI_TASK_ENTITY) if component else None
    service = hass.services.async_services_for_domain("ai_task").get("generate_data")
    if not is_ready(hass) or not entity or not service or not service.schema:
        raise HomeAssistantError(
            f"AI task entity {AI_TASK_ENTITY} is not available. "
            "Set up the Anthropic integration with an AI task first."
        )
    fields = service.schema({"task_name": name, "instructions": prompt, "structure": structure})
    task = ai_task.GenDataTask(name=name, instructions=prompt, structure=fields["structure"])
    if images:
        task.attachments = [
            conversation.Attachment(media_content_id=i.name, mime_type=MIME_TYPES[i.suffix], path=i) for i in images
        ]

    def listen(_log: Any, delta: dict[str, Any]) -> None:
        text = delta.get("content")
        if isinstance(text, str) and text and delta.get("role", "assistant") == "assistant":
            forward(text)

    with (
        async_get_chat_session(hass) as session,
        conversation.async_get_chat_log(hass, session, chat_log_delta_listener=listen),
    ):
        async with asyncio.timeout(LIMIT):
            result = await entity.internal_async_generate_data(session, task)
    return result.data
