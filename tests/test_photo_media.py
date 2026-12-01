"""Photo cache in /media, served at the unchanged /local/preperoni/img URL."""

from pathlib import Path

from homeassistant.core import HomeAssistant

from custom_components.preperoni.const import DOMAIN

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from .conftest import call, put, recipe

IMG = "https://img.example"


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def test_local_url_serves_from_media(hass: HomeAssistant, hass_client, tmp_path: Path) -> None:
    hass.config.config_dir = str(tmp_path)
    media = tmp_path / "media/preperoni/img"
    media.mkdir(parents=True)
    (media / "a.jpg").write_bytes(b"MEDIA-A")
    # Same name in www must not win: the integration's prefix is longer.
    www = tmp_path / "www/preperoni/src"
    www.mkdir(parents=True)
    (www / "s.jpg").write_bytes(b"SRC")
    await _setup(hass)

    client = await hass_client()
    resp = await client.get("/local/preperoni/img/a.jpg")
    assert resp.status == 200
    assert await resp.read() == b"MEDIA-A"
    # The frontend's /local resource is registered and still serves the rest of www.
    resp = await client.get("/local/preperoni/src/s.jpg")
    assert resp.status == 200
    assert await resp.read() == b"SRC"


async def test_download_writes_to_media(
    hass: HomeAssistant, tmp_path: Path, aioclient_mock: AiohttpClientMocker, hass_client
) -> None:
    hass.config.config_dir = str(tmp_path)
    aioclient_mock.get(f"{IMG}/two.jpg", content=b"JPEG-TWO")
    await _setup(hass)
    await put(hass, "chunks/0", {"recipes": [recipe("ok2", "Two", image_url=f"{IMG}/two.jpg")]})
    await call(hass, "download_photos")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (tmp_path / "media/preperoni/img/ok2.jpg").read_bytes() == b"JPEG-TWO"
    assert not (tmp_path / "www/preperoni/img").exists()
    resp = await (await hass_client()).get("/local/preperoni/img/ok2.jpg")
    assert resp.status == 200 and await resp.read() == b"JPEG-TWO"


async def test_uses_configured_local_media_dir(hass: HomeAssistant, tmp_path: Path) -> None:
    hass.config.config_dir = str(tmp_path)
    hass.config.media_dirs = {"local": str(tmp_path / "elsewhere")}
    entry = await _setup(hass)
    assert entry.runtime_data.photo_dir == tmp_path / "elsewhere/preperoni/img"


async def test_old_www_photos_are_moved(hass: HomeAssistant, tmp_path: Path) -> None:
    hass.config.config_dir = str(tmp_path)
    old = tmp_path / "www/preperoni/img"
    old.mkdir(parents=True)
    (old / "ok1.jpg").write_bytes(b"OLD1")
    (old / "dup.jpg").write_bytes(b"OLD-DUP")
    new = tmp_path / "media/preperoni/img"
    new.mkdir(parents=True)
    (new / "dup.jpg").write_bytes(b"NEW-DUP")
    src = tmp_path / "www/preperoni/src/r1"
    src.mkdir(parents=True)
    (src / "0.jpg").write_bytes(b"SOURCE")

    entry = await _setup(hass)
    rt = entry.runtime_data
    assert (new / "ok1.jpg").read_bytes() == b"OLD1"
    assert (new / "dup.jpg").read_bytes() == b"NEW-DUP"  # existing target wins
    assert not old.exists()
    assert (src / "0.jpg").read_bytes() == b"SOURCE"
    assert rt.photo_url("ok1") == "/local/preperoni/img/ok1.jpg"


async def test_reload_does_not_register_twice(hass: HomeAssistant, tmp_path: Path) -> None:
    hass.config.config_dir = str(tmp_path)
    entry = await _setup(hass)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state.value == "loaded"
