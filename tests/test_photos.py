"""download_photos."""

from pathlib import Path

from homeassistant.core import HomeAssistant

from custom_components.preperoni.const import DOMAIN

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from .conftest import call, put, recipe

IMG = "https://img.example"


async def test_download_photos(
    hass: HomeAssistant, tmp_path: Path, aioclient_mock: AiohttpClientMocker
) -> None:
    hass.config.config_dir = str(tmp_path)
    img_dir = tmp_path / "media/preperoni/img"
    img_dir.mkdir(parents=True)
    (img_dir / "ok1.jpg").write_bytes(b"old")  # exists: must be skipped

    aioclient_mock.get(f"{IMG}/two.jpg", content=b"JPEG-TWO")
    aioclient_mock.get(f"{IMG}/step.jpg", content=b"JPEG-STEP")
    aioclient_mock.get(f"{IMG}/gone.jpg", status=404)

    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await put(hass, "chunks/0", {"recipes": [
        recipe("ok1", "One", image_url=f"{IMG}/one.jpg"),
        recipe("ok2", "Two", image_url=f"{IMG}/two.jpg",
               steps=[{"title": "s0", "imageUrl": None}, {"title": "s1", "imageUrl": f"{IMG}/step.jpg"}]),
        recipe("bad", "Gone", image_url=f"{IMG}/gone.jpg"),
        recipe("none", "No image"),
    ]})

    res = await call(hass, "download_photos")
    assert res["started"] is True and res["photos_total"] == 4
    await hass.async_block_till_done(wait_background_tasks=True)

    attrs = hass.states.get("sensor.preperoni_recipes").attributes
    assert (attrs["photos_done"], attrs["photos_total"], attrs["photos_failed"]) == (3, 4, 1)
    assert (img_dir / "ok1.jpg").read_bytes() == b"old"
    assert (img_dir / "ok2.jpg").read_bytes() == b"JPEG-TWO"
    assert (img_dir / "ok2-s1.jpg").read_bytes() == b"JPEG-STEP"
    assert not (img_dir / "bad.jpg").exists()
    assert not list(img_dir.glob("*.part"))
    requested = [str(c[1]) for c in aioclient_mock.mock_calls]
    assert f"{IMG}/one.jpg" not in requested  # existing file was not fetched

    assert (await call(hass, "get_recipe", {"recipe_id": "ok2"}))["recipe"]["photo"] == "/local/preperoni/img/ok2.jpg"
    assert "photo" not in (await call(hass, "get_recipe", {"recipe_id": "bad"}))["recipe"]


async def test_today_uses_local_photo(hass: HomeAssistant, tmp_path: Path) -> None:
    from freezegun import freeze_time

    hass.config.config_dir = str(tmp_path)
    (tmp_path / "media/preperoni/img").mkdir(parents=True)
    (tmp_path / "media/preperoni/img/ok1.jpg").write_bytes(b"IMG")
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    with freeze_time("2026-11-23T10:00:00+00:00"):
        await put(hass, "chunks/0", {"recipes": [recipe("ok1", "One", image_url=f"{IMG}/one.jpg")]})
        await put(hass, "plans/2026-48", {"weekKey": "2026-48", "recipeIds": ["ok1"]})
        attrs = hass.states.get("sensor.preperoni_today").attributes
        assert attrs["image_url"] == "/local/preperoni/img/ok1.jpg"
        rt = entry.runtime_data
        assert (await hass.async_add_executor_job(rt.photo_dir.joinpath("ok1.jpg").read_bytes)) == b"IMG"
        entity = hass.data["image"].get_entity("image.preperoni_today")
        assert await entity.async_image() == b"IMG"
