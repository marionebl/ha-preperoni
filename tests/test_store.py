"""Generic document services."""

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .conftest import call, put


async def test_crud(hass: HomeAssistant, setup) -> None:
    assert (await call(hass, "doc_get", {"path": "a/b"}))["exists"] is False
    r = await call(hass, "doc_set", {"path": "a/b", "data": {"x": 1, "y": {"z": 1}}})
    assert r == {"rev": 1}
    got = await call(hass, "doc_get", {"path": "a/b"})
    assert got == {"exists": True, "data": {"x": 1, "y": {"z": 1}}, "rev": 1}
    # Shallow merge: nested dict is replaced, not merged.
    await call(hass, "doc_update", {"path": "a/b", "data": {"y": {"w": 2}, "n": 3}})
    got = await call(hass, "doc_get", {"path": "a/b"})
    assert got["data"] == {"x": 1, "y": {"w": 2}, "n": 3}
    assert got["rev"] == 2
    await call(hass, "doc_update", {"path": "a/new", "data": {"k": 1}})
    assert (await call(hass, "doc_get", {"path": "a/new"}))["exists"]
    assert await call(hass, "doc_delete", {"path": "a/b"}) == {"rev": 4}
    assert (await call(hass, "doc_get", {"path": "a/b"}))["exists"] is False


@pytest.mark.parametrize("path", ["a", "a/b/c", "a/", "/b", "a/b c", "a/é"])
async def test_bad_paths(hass: HomeAssistant, setup, path: str) -> None:
    with pytest.raises(ServiceValidationError):
        await call(hass, "doc_set", {"path": path, "data": {}})


async def test_images_rejected(hass: HomeAssistant, setup) -> None:
    with pytest.raises(ServiceValidationError, match="download_photos"):
        await call(hass, "doc_set", {"path": "images/x", "data": {"u": "data:"}})
    with pytest.raises(ServiceValidationError):
        await call(hass, "doc_update", {"path": "images/x", "data": {}})


async def test_list_paging(hass: HomeAssistant, setup) -> None:
    for i in range(5):
        await put(hass, f"c/d{i}", {"i": i})
    page = await call(hass, "doc_list", {"collection": "c", "offset": 2, "limit": 2})
    assert [d["id"] for d in page["docs"]] == ["d2", "d3"]
    assert page["total"] == 5 and page["rev"] == 5
    assert page["docs"][0]["data"] == {"i": 2} and page["docs"][0]["rev"] == 3
    empty = await call(hass, "doc_list", {"collection": "nope"})
    assert empty["docs"] == [] and empty["total"] == 0
    with pytest.raises(vol_invalid()):
        await call(hass, "doc_list", {"collection": "c", "limit": 201})


def vol_invalid():
    import voluptuous as vol

    return vol.Invalid


async def test_changes_paging_and_tombstones(hass: HomeAssistant, setup) -> None:
    await put(hass, "c/a", {"v": "a" * 100})
    await put(hass, "c/b", {"v": "b" * 100})
    await put(hass, "c/c", {"v": "c" * 100})
    await call(hass, "doc_delete", {"path": "c/b"})  # rev 4

    full = await call(hass, "changes", {"since_rev": 0})
    assert full["more"] is False and full["rev"] == 4
    assert [(c["path"], c["rev"]) for c in full["changes"]] == [
        ("c/a", 1),
        ("c/c", 3),
        ("c/b", 4),
    ]
    assert full["changes"][2]["data"] is None  # tombstone

    # Each change is ~130 bytes: a 150 byte limit yields one per page.
    seen, since, pages = [], 0, 0
    while True:
        page = await call(hass, "changes", {"since_rev": since, "limit_bytes": 150})
        pages += 1
        seen += [c["path"] for c in page["changes"]]
        since = page["rev"]
        if not page["more"]:
            break
    assert seen == ["c/a", "c/c", "c/b"] and pages == 3 and since == 4

    # A tiny limit still makes progress.
    page = await call(hass, "changes", {"since_rev": 0, "limit_bytes": 1})
    assert len(page["changes"]) == 1 and page["more"] is True

    # Re-creating clears the tombstone.
    await put(hass, "c/b", {"v": 1})
    after = await call(hass, "changes", {"since_rev": 4})
    assert after["changes"] == [{"path": "c/b", "data": {"v": 1}, "rev": 5}]
    nothing = await call(hass, "changes", {"since_rev": 5})
    assert nothing == {"rev": 5, "changes": [], "more": False}


async def test_survives_reload(hass: HomeAssistant, setup) -> None:
    await put(hass, "c/a", {"v": 1})
    await call(hass, "doc_delete", {"path": "c/a"})
    await put(hass, "c/b", {"v": 2})
    assert await hass.config_entries.async_reload(setup.entry_id)
    await hass.async_block_till_done()
    assert (await call(hass, "doc_get", {"path": "c/b"}))["data"] == {"v": 2}
    ch = await call(hass, "changes", {"since_rev": 0})
    assert [c["path"] for c in ch["changes"]] == ["c/a", "c/b"] and ch["rev"] == 3


async def test_set_many(hass: HomeAssistant, setup) -> None:
    docs = [{"path": f"t/{i}", "data": {"i": i}} for i in range(3)]
    assert await call(hass, "doc_set_many", {"docs": docs}) == {"rev": 3}
    got = await call(hass, "doc_list", {"collection": "t"})
    assert [d["data"]["i"] for d in got["docs"]] == [0, 1, 2]
    # A rejected path fails the whole call before any write.
    bad = [{"path": "t/9", "data": {}}, {"path": "images/x", "data": {}}]
    with pytest.raises(ServiceValidationError):
        await call(hass, "doc_set_many", {"docs": bad})
    with pytest.raises(ServiceValidationError):
        await call(hass, "doc_set_many", {"docs": [{"path": "t/a b", "data": {}}]})
    assert (await call(hass, "doc_get", {"path": "t/9"}))["exists"] is False
    assert (await call(hass, "changes", {"since_rev": 0}))["rev"] == 3
