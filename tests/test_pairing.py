"""A tablet gets its access with a code that someone approves in Home Assistant."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from custom_components.preperoni import pairing

from .conftest import old_address
from .test_device import seed

DOCUMENT = "/api/preperoni/device/paired"
TABLETS = "/api/preperoni/tablets"


async def ask(client, name="kindle") -> dict:
    resp = await client.post("/api/preperoni/pair/code", json={"client_id": name})
    assert resp.status == 200
    return await resp.json()


async def poll(client, code) -> tuple[int, dict]:
    resp = await client.post("/api/preperoni/pair/token", json={"device_code": code["device_code"]})
    return resp.status, await resp.json()


async def pair(client, user, name="kindle") -> dict[str, str]:
    """The header of a tablet with access."""
    code = await ask(client, name)
    assert (await user.post(TABLETS, json={"code": code["user_code"], "yes": True})).status == 200
    status, answer = await poll(client, code)
    assert status == 200
    return {"Authorization": f"Bearer {answer['access_token']}"}


async def test_the_way_to_the_recipes(hass: HomeAssistant, setup, hass_client, hass_client_no_auth) -> None:
    await seed(hass)
    client, user = await hass_client_no_auth(), await hass_client()
    code = await ask(client)
    assert code["verification_uri"] == "/meal-plan?pair" and len(code["user_code"]) == 9
    assert await poll(client, code) == (400, {"error": "authorization_pending"})
    assert await (await user.post(TABLETS, json={"code": code["user_code"]})).json() == {"name": "Kindle"}
    assert (await poll(client, code))[0] == 400, "the name alone approves nothing"
    typed = code["user_code"].lower().replace("-", " ")
    (tablet,) = await (await user.post(TABLETS, json={"code": typed, "yes": True})).json()
    assert tablet["name"] == "Kindle" and "token" not in tablet
    status, answer = await poll(client, code)
    assert status == 200 and (await poll(client, code))[1] == answer, "an answer can get lost"
    header = {"Authorization": f"Bearer {answer['access_token']}"}
    resp = await client.get(DOCUMENT, headers=header)
    assert resp.status == 200 and len((await resp.json())["recipes"]) == 3
    assert (await client.post(f"{DOCUMENT}/undo/k", headers=header)).status == 409
    assert answer["access_token"] not in str(setup.data), "only the hash is stored"
    assert (await user.post(TABLETS, json={"code": code["user_code"], "yes": True})).status == 404, "a code works once"
    await hass.config_entries.async_reload(setup.entry_id)
    assert (await client.get(DOCUMENT, headers=header)).status == 200
    await hass.config_entries.async_unload(setup.entry_id)
    assert (await client.get(DOCUMENT, headers=header)).status == 404, "not 401: the tablet keeps its token"


async def test_nobody_else_gets_in(hass: HomeAssistant, setup, hass_client_no_auth, caplog) -> None:
    await seed(hass)
    client = await hass_client_no_auth()
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Bearer "}, {"Authorization": "x"}):
        assert (await client.get(DOCUMENT, headers=headers)).status == 401
        assert (await client.post(f"{DOCUMENT}/ink/k", headers=headers, data=b"x")).status == 401
        assert (await client.get(f"{DOCUMENT}/picture/k/x?w=9&h=9", headers=headers)).status == 401
    assert "Login attempt" not in caplog.text, "a tablet that was removed must not get its address banned"
    code = await ask(client)
    assert (await client.get(TABLETS)).status == 401
    assert (await client.post(TABLETS, json={"code": code["user_code"], "yes": True})).status == 401
    assert (await poll(client, code))[1] == {"error": "authorization_pending"}
    assert (await poll(client, {"device_code": None}))[1] == {"error": "expired_token"}
    for body in (b"", b"[]", b"no json", b'{"client_id": "x"}', b'{"client_id": "kindle", "a": "' + b"x" * 2000 + b'"}'):
        assert (await client.post("/api/preperoni/pair/code", data=body)).status == 400


async def test_codes_end_and_are_limited(hass: HomeAssistant, setup, hass_client, hass_client_no_auth, monkeypatch) -> None:
    client, user = await hass_client_no_auth(), await hass_client()
    now = [1000.0]
    monkeypatch.setattr(pairing.time, "monotonic", lambda: now[0])
    codes = [await ask(client) for _ in range(pairing.MAX_WAITING)]
    assert (await client.post("/api/preperoni/pair/code", json={"client_id": "kindle"})).status == 503
    now[0] += pairing.LIFETIME
    assert await poll(client, codes[0]) == (400, {"error": "expired_token"})
    assert (await user.post(TABLETS, json={"code": codes[0]["user_code"], "yes": True})).status == 404
    await ask(client)


async def test_removal_and_second_pairing_end_the_token(hass: HomeAssistant, setup, hass_client, hass_client_no_auth) -> None:
    client, user = await hass_client_no_auth(), await hass_client()
    first = await pair(client, user)
    other = await pair(client, user, "remarkable")
    second = await pair(client, user)
    status = [(await client.get(DOCUMENT, headers=h)).status for h in (first, other, second)]
    assert status == [401, 200, 200]
    left = await (await user.post(TABLETS, json={"remove": "Kindle"})).json()
    assert [t["name"] for t in left] == ["reMarkable"] and await (await user.get(TABLETS)).json() == left
    status = [(await client.get(DOCUMENT, headers=h)).status for h in (second, other)]
    assert status == [401, 200]


async def test_the_old_address_ends_with_the_last_pairing(hass: HomeAssistant, setup, hass_client, hass_client_no_auth) -> None:
    client, user = await hass_client_no_auth(), await hass_client()
    old = old_address(hass)
    assert (await client.get(old)).status == 200
    await pair(client, user, "remarkable")
    assert (await client.get(old)).status == 200, "the Kindle still needs it"
    await pair(client, user)
    assert (await client.get(old)).status == 404
    await user.post(TABLETS, json={"remove": "Kindle"})
    assert (await client.get(old)).status == 404 and "device_secret" not in setup.data
