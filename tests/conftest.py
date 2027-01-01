"""Fixtures for the Preperoni tests: a fake Preperoni app (synthetic data only)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from homeassistant.core import HomeAssistant

from custom_components.preperoni import server, views
from custom_components.preperoni.const import DOMAIN

from pytest_homeassistant_custom_component.common import MockConfigEntry

SENSORS = {
    "recipes": {"state": 3, "attributes": {"rev": 7}},
    "week": {"state": "2027-01", "attributes": {"portions": 4}},
    "today": {"state": "Soup", "attributes": {"image_url": None}},
}


class FakeApp:
    """Keeps what it gets, and answers with `answers` by path."""

    def __init__(self) -> None:
        self.got: list[tuple[str, dict[str, str], bytes]] = []
        self.answers: dict[str, web.Response] = {}
        self.chat: list[bytes] = []
        self.chat_waits = asyncio.Event()
        self.link: web.WebSocketResponse | None = None
        self.linked = asyncio.Event()
        # What Home Assistant answers over the link.
        self.replies: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        routes = web.Application()
        routes.router.add_get("/link", self._link)
        routes.router.add_post("/chat", self._chat)
        routes.router.add_route("*", "/{path:.*}", self._other)
        self.server = TestServer(routes)

    async def _link(self, request: web.Request) -> web.WebSocketResponse:
        self.link = link = web.WebSocketResponse()
        await link.prepare(request)
        await link.send_json({"sensors": SENSORS})
        self.linked.set()
        async for message in link:
            self.replies.put_nowait(message.json())
        return link

    async def _chat(self, request: web.Request) -> web.StreamResponse:
        self.got.append((request.path, dict(request.headers), await request.read()))
        answer = web.StreamResponse(headers={"Content-Type": "application/x-ndjson"})
        await answer.prepare(request)
        for part in self.chat:
            await answer.write(part)
        try:
            await self.chat_waits.wait()
        except asyncio.CancelledError:
            self.replies.put_nowait({"chat": "stopped"})
            raise
        return answer

    async def _other(self, request: web.Request) -> web.Response:
        self.got.append((request.path_qs, dict(request.headers), await request.read()))
        return self.answers.get(request.path) or web.json_response({})


@pytest.fixture(autouse=True)
def _enable(enable_custom_integrations: None, socket_enabled: None) -> None:
    """Allow loading custom_components, and the fake app on this machine."""


@pytest.fixture(autouse=True)
def _media(hass: HomeAssistant, tmp_path: Path) -> None:
    """Photo cache in tmp_path/media (the test hass points media at a shared folder)."""
    hass.config.media_dirs = {"local": str(tmp_path / "media")}


@pytest.fixture
async def app(monkeypatch: pytest.MonkeyPatch):
    fake = FakeApp()
    await fake.server.start_server()
    url = str(fake.server.make_url("")).rstrip("/")
    for module in (server, views):
        monkeypatch.setattr(module, "SERVER_URL", url)
    monkeypatch.setattr(server, "RETRY", 0.05)
    yield fake
    fake.chat_waits.set()
    if fake.link:
        await fake.link.close()
    await fake.server.close()


@pytest.fixture
async def setup(hass: HomeAssistant, app: FakeApp) -> MockConfigEntry:
    """A loaded config entry."""
    entry = MockConfigEntry(domain=DOMAIN, title="Preperoni", data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
