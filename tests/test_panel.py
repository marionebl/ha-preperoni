"""Sidebar panel: registration, removal, static JS."""

from homeassistant.core import HomeAssistant

from custom_components.preperoni.const import APP_URL, PANEL_MODULE_URL


async def test_panel_registered(hass: HomeAssistant, setup) -> None:
    panel = hass.data["frontend_panels"]["meal-plan"]
    assert panel.sidebar_title == "Meal plan"
    assert panel.sidebar_icon == "mdi:silverware-fork-knife"
    assert panel.require_admin is False
    assert panel.config["app_url"] == APP_URL
    custom = panel.config["_panel_custom"]
    assert custom["name"] == "preperoni-panel"
    assert custom["module_url"] == PANEL_MODULE_URL
    assert custom["embed_iframe"] is False


async def test_panel_removed_on_unload_and_reload_works(hass: HomeAssistant, setup) -> None:
    assert await hass.config_entries.async_unload(setup.entry_id)
    await hass.async_block_till_done()
    assert "meal-plan" not in hass.data["frontend_panels"]
    # Second registration of the same static path must not fail.
    assert await hass.config_entries.async_setup(setup.entry_id)
    await hass.async_block_till_done()
    assert "meal-plan" in hass.data["frontend_panels"]


async def test_panel_js_served(hass: HomeAssistant, setup, hass_client) -> None:
    client = await hass_client()
    resp = await client.get(PANEL_MODULE_URL)
    assert resp.status == 200
    assert "preperoni-panel" in await resp.text()
