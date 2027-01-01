"""The connection to the Preperoni app, which has all data and rules."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from aiohttp import ClientError, ClientResponse, ClientTimeout, WSMsgType

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.json import json_bytes
from homeassistant.util.json import json_loads

from . import ai
from .const import ATTACHMENT_SUBDIR, SERVER_URL, SIGNAL_UPDATE

_LOGGER = logging.getLogger(__name__)
# An AI task can take minutes. The app limits each one.
TIMEOUT = ClientTimeout(total=900, sock_connect=10)
JSON = {"Content-Type": "application/json"}
RETRY = 5

type PreperoniConfigEntry = ConfigEntry[Server]


class Server:
    """Sends calls to the app, shows its sensors, and runs its AI tasks."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.session = async_get_clientsession(hass)
        # State and attributes by sensor. The app sends them after each change.
        self.sensors: dict[str, dict[str, Any]] = {}
        self.ready = asyncio.Event()
        self._tasks: dict[int, asyncio.Task[None]] = {}

    def media(self, folder: str) -> Path:
        base = self.hass.config.media_dirs.get("local") or self.hass.config.path("media")
        return Path(base) / folder

    async def call(self, service: str, data: dict[str, Any]) -> Any:
        """Run a service in the app."""
        try:
            async with self.session.post(
                f"{SERVER_URL}/service/{service}", data=json_bytes(data), headers=JSON, timeout=TIMEOUT
            ) as resp:
                return await _result(resp)
        except (ClientError, TimeoutError) as err:
            raise HomeAssistantError(f"Cannot reach the Preperoni app: {err}") from err

    async def chat(self, kind: str, context: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        """The events of a chat answer."""
        body = json_bytes({"kind": kind, "context": context})
        async with self.session.post(f"{SERVER_URL}/chat", data=body, headers=JSON, timeout=TIMEOUT) as resp:
            if resp.status != 200:
                await _result(resp)
            # A result can be longer than the line limit of aiohttp.
            rest = b""
            async for chunk in resp.content.iter_any():
                *lines, rest = (rest + chunk).split(b"\n")
                for line in lines:
                    yield json_loads(line)

    async def run(self) -> None:
        """Keep the connection. The app can restart at any time."""
        while True:
            try:
                await self._listen()
            except (ClientError, TimeoutError) as err:
                _LOGGER.debug("No connection to the Preperoni app: %s", err)
            finally:
                for task in self._tasks.values():
                    task.cancel()
            await asyncio.sleep(RETRY)

    async def _listen(self) -> None:
        async with self.session.ws_connect(f"{SERVER_URL}/link", heartbeat=30, max_msg_size=0) as link:
            async for message in link:
                if message.type is not WSMsgType.TEXT:
                    continue
                data = json_loads(message.data)
                if "sensors" in data:
                    self.sensors = data["sensors"]
                    self.ready.set()
                    async_dispatcher_send(self.hass, SIGNAL_UPDATE)
                elif "ask" in data:
                    number = data["ask"]
                    task = self.hass.async_create_background_task(self._ask(link, data), "preperoni_ai_task")
                    self._tasks[number] = task
                    task.add_done_callback(lambda _, number=number: self._tasks.pop(number, None))
                elif task := self._tasks.get(data.get("cancel")):
                    task.cancel()

    async def _ask(self, link: Any, request: dict[str, Any]) -> None:
        number = request["ask"]
        parts: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        async def send() -> None:
            while True:
                part = await parts.get()
                await link.send_str(json_bytes({"ask": number, **part}).decode())
                if "delta" not in part:
                    return

        async def answer() -> None:
            folder = self.media(ATTACHMENT_SUBDIR)
            try:
                result = await ai.run_task(
                    self.hass,
                    request["name"],
                    request["prompt"],
                    request["structure"],
                    [folder / name for name in request["images"]],
                    lambda text: parts.put_nowait({"delta": text}),
                )
                parts.put_nowait({"result": result})
            except Exception as err:  # noqa: BLE001 - the app waits for an answer
                _LOGGER.warning("%s failed", request["name"], exc_info=err)
                parts.put_nowait({"error": str(err) or type(err).__name__})

        try:
            await asyncio.gather(send(), answer())
        except ClientError as err:
            _LOGGER.debug("The answer of %s is lost: %s", request["name"], err)


async def _result(resp: ClientResponse) -> Any:
    """The JSON of the answer, or the error of the app."""
    try:
        body = json_loads(await resp.read())
    except ValueError:
        body = None
    if resp.status == 200:
        return body
    error = body.get("error") if isinstance(body, dict) else None
    if resp.status == 400:
        raise ServiceValidationError(error or "The Preperoni app refused the request")
    raise HomeAssistantError(error or f"The Preperoni app failed: HTTP {resp.status}")
