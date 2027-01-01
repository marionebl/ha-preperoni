"""Fixtures for Preperoni tests (synthetic data only)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from homeassistant.core import HomeAssistant

from custom_components.preperoni.const import DOMAIN

from pytest_homeassistant_custom_component.common import MockConfigEntry


@pytest.fixture(autouse=True)
def _enable(enable_custom_integrations: None) -> None:
    """Allow loading custom_components."""


@pytest.fixture(autouse=True)
def _media(hass: HomeAssistant, tmp_path: Path) -> None:
    """Photo cache in tmp_path/media (the test hass points media at a shared folder)."""
    hass.config.media_dirs = {"local": str(tmp_path / "media")}


@pytest.fixture
async def setup(hass: HomeAssistant) -> MockConfigEntry:
    """A loaded config entry."""
    entry = MockConfigEntry(domain=DOMAIN, title="Preperoni", data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def recipe(rid: str, title: str, **kw: Any) -> dict[str, Any]:
    """A synthetic recipe."""
    return {
        "id": rid,
        "title": title,
        "servings": kw.pop("servings", 2),
        "tags": kw.pop("tags", []),
        "ingredients": kw.pop(
            "ingredients",
            [{"raw": "x", "name": "Flour", "quantity": 200, "unit": "g"}],
        ),
        "steps": kw.pop("steps", []),
        "image_url": kw.pop("image_url", None),
        "liked_at": None,
        **kw,
    }


DEVICE = "/api/preperoni/device/paired"


@pytest.fixture
def tablet(hass: HomeAssistant, hass_client_no_auth):
    """A client with the token of a paired tablet."""
    async def paired():
        entry = hass.config_entries.async_entries(DOMAIN)[0]
        known = {"name": "Kindle", "token": hashlib.sha256(b"good").hexdigest(), "since": "", "by": ""}
        hass.config_entries.async_update_entry(entry, data={**entry.data, "tablets": [known]})
        client = await hass_client_no_auth()
        client.session.headers["Authorization"] = "Bearer good"
        return client
    return paired


async def call(hass: HomeAssistant, service: str, data: dict | None = None) -> Any:
    """Call a service and return its response."""
    return await hass.services.async_call(
        DOMAIN, service, data or {}, blocking=True, return_response=True
    )


async def put(hass: HomeAssistant, path: str, data: dict) -> None:
    """doc_set shortcut."""
    await call(hass, "doc_set", {"path": path, "data": data})
