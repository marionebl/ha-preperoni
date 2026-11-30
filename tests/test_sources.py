"""save_source_photos: keep the photos of a photo-imported recipe under www/preperoni/src."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
import voluptuous as vol

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .conftest import call

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100


def b64(raw: bytes = JPEG) -> str:
    return base64.b64encode(raw).decode()


@pytest.fixture
def src(hass: HomeAssistant, tmp_path: Path) -> Path:
    hass.config.config_dir = str(tmp_path)
    return tmp_path / "www/preperoni/src"


async def test_saves_numbered_files_and_returns_urls(hass: HomeAssistant, setup, src: Path) -> None:
    rev = (await call(hass, "doc_get", {"path": "x/y"}))["rev"]
    res = await call(hass, "save_source_photos", {"recipe_id": "photo-ab12", "images": [b64(), b64(JPEG + b"1")]})
    assert res == {
        "urls": ["/local/preperoni/src/photo-ab12/0.jpg", "/local/preperoni/src/photo-ab12/1.jpg"]
    }
    assert (src / "photo-ab12/0.jpg").read_bytes() == JPEG
    assert (src / "photo-ab12/1.jpg").read_bytes() == JPEG + b"1"
    assert not list((src / "photo-ab12").glob("*.part"))
    assert (await call(hass, "doc_get", {"path": "x/y"}))["rev"] == rev  # writes no documents


async def test_a_second_save_replaces_the_first(hass: HomeAssistant, setup, src: Path) -> None:
    await call(hass, "save_source_photos", {"recipe_id": "r1", "images": [b64(), b64(), b64()]})
    await call(hass, "save_source_photos", {"recipe_id": "r1", "images": [b64(JPEG + b"2")]})
    assert sorted(p.name for p in (src / "r1").iterdir()) == ["0.jpg"]
    assert (src / "r1/0.jpg").read_bytes() == JPEG + b"2"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"recipe_id": "../evil", "images": ["QQ=="]}, "does not match"),
        ({"recipe_id": "a/b", "images": ["QQ=="]}, "does not match"),
        ({"recipe_id": "r1", "images": []}, "at least 1"),
        ({"recipe_id": "r1", "images": ["QQ==" ] * 5}, "at most 4"),
        ({"recipe_id": "r1", "images": [b64(), "not base64!!"]}, "base64"),
        ({"recipe_id": "r1", "images": [b64(), base64.b64encode(b"GIF89a....").decode()]}, "JPEG"),
    ],
)
async def test_rejects_bad_input_and_writes_nothing(
    hass: HomeAssistant, setup, src: Path, data: dict, message: str
) -> None:
    with pytest.raises((vol.Invalid, ServiceValidationError), match=message):
        await call(hass, "save_source_photos", data)
    assert not src.exists() or not any(src.rglob("*.jpg"))
