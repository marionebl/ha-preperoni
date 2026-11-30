"""Import jobs: the page writes jobs/<id>, HA imports and removes or fails them."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from .conftest import call, put

PAGE = "https://food.example/pfannkuchen"
FIX = Path(__file__).parent / "fixtures"


def job(url: str = PAGE, **kw: Any) -> dict[str, Any]:
    return {"type": "import-url", "url": url, "status": "pending", "createdAt": "2026-11-30T10:00:00Z", **kw}


async def get(hass: HomeAssistant, path: str) -> dict[str, Any]:
    return await call(hass, "doc_get", {"path": path})


async def idle(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await entry.runtime_data.jobs_idle()
    await hass.async_block_till_done()


async def test_pending_job_imports_and_is_removed(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(PAGE, text=(FIX / "jsonld_recipe.html").read_text())
    await put(hass, "jobs/j1", job())
    await idle(hass, setup)

    assert (await get(hass, "jobs/j1"))["exists"] is False
    patches = (await call(hass, "doc_list", {"collection": "patches"}))["docs"]
    assert [p["data"]["url"] for p in patches] == [PAGE]
    # The recipe lands before the job goes, so the page never has a gap.
    changes = (await call(hass, "changes", {"since_rev": 0}))["changes"]
    patch_rev = next(c["rev"] for c in changes if c["path"].startswith("patches/"))
    job_rev = next(c["rev"] for c in changes if c["path"] == "jobs/j1")
    assert patch_rev < job_rev


async def test_failed_job_keeps_the_error_and_retry_runs_again(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(PAGE, status=404)
    await put(hass, "jobs/j1", job())
    await idle(hass, setup)

    failed = (await get(hass, "jobs/j1"))["data"]
    assert failed["status"] == "failed" and failed["error"]
    assert failed["url"] == PAGE
    assert (await call(hass, "doc_list", {"collection": "patches"}))["total"] == 0

    aioclient_mock.clear_requests()
    aioclient_mock.get(PAGE, text=(FIX / "jsonld_recipe.html").read_text())
    await put(hass, "jobs/j1", job())  # Retry: the page sets it pending again.
    await idle(hass, setup)
    assert (await get(hass, "jobs/j1"))["exists"] is False
    assert (await call(hass, "doc_list", {"collection": "patches"}))["total"] == 1


async def test_other_jobs_are_left_alone(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await put(hass, "jobs/done", job(status="done"))
    await put(hass, "jobs/failed", job(status="failed", error="x"))
    await put(hass, "jobs/other", job(type="something-else"))
    await idle(hass, setup)
    assert aioclient_mock.call_count == 0
    assert (await call(hass, "doc_list", {"collection": "jobs"}))["total"] == 3


async def test_job_dismissed_while_running_is_not_recreated(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(PAGE, status=500)
    await put(hass, "jobs/j1", job())
    await call(hass, "doc_delete", {"path": "jobs/j1"})
    await idle(hass, setup)
    assert (await get(hass, "jobs/j1"))["exists"] is False


async def test_pending_job_left_from_before_a_restart_runs_on_start(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(PAGE, text=(FIX / "jsonld_recipe.html").read_text())
    setup.runtime_data.store.set("jobs/j1", job())  # no service call, so nothing kicks it
    assert await hass.config_entries.async_reload(setup.entry_id)
    await hass.async_block_till_done()
    await idle(hass, setup)
    assert (await get(hass, "jobs/j1"))["exists"] is False
    assert (await call(hass, "doc_list", {"collection": "patches"}))["total"] == 1
