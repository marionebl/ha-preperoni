"""LLM-backed services: prep_guide, cookit_convert, parse_photo (ai_task is faked)."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest
import voluptuous as vol
from voluptuous_openapi import convert

from homeassistant.const import CONF_DESCRIPTION, CONF_SELECTOR
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import llm, selector

from custom_components.preperoni import ai as ai_mod
from custom_components.preperoni.const import AI_TASK_ENTITY

from .conftest import call, put, recipe

ID_A = "aaaaaaaa-0000-4000-8000-000000000001"
ID_B = "bbbbbbbb-0000-4000-8000-000000000002"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100
URI = "media-source://media_source/local/"


class FakeAI:
    """Stands in for ai_task.generate_data and records what it got."""

    def __init__(self, media_dir: Path) -> None:
        self.calls: list[dict[str, Any]] = []
        self.files_seen: list[list[bytes]] = []
        self.reply: Any = {"data": {}}
        self.media_dir = media_dir

    async def handle(self, call: ServiceCall) -> Any:
        self.calls.append(dict(call.data))
        seen = []
        for att in call.data.get("attachments") or []:
            rel = att["media_content_id"].removeprefix(URI)
            seen.append((self.media_dir / rel).read_bytes())
        self.files_seen.append(seen)
        reply = self.reply.pop(0) if isinstance(self.reply, list) else self.reply
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def ai(hass: HomeAssistant, tmp_path: Path) -> FakeAI:
    hass.config.media_dirs = {"local": str(tmp_path)}
    fake = FakeAI(tmp_path)
    hass.services.async_register(
        "ai_task", "generate_data", fake.handle, supports_response=SupportsResponse.ONLY
    )
    hass.states.async_set(AI_TASK_ENTITY, "unknown")
    return fake


# Copied from homeassistant/components/ai_task/__init__.py (HA 2026.2): importing that
# package needs hassil, which the test env does not have.
STRUCTURE_FIELD_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_DESCRIPTION): str,
        vol.Optional("required"): bool,
        vol.Required(CONF_SELECTOR): selector.validate_selector,
    }
)


def _validate_structure_fields(value: dict[str, Any]) -> vol.Schema:
    fields = {}
    for k, v in value.items():
        field_class = vol.Required if v.get("required", False) else vol.Optional
        fields[field_class(k, description=v.get(CONF_DESCRIPTION))] = selector.selector(
            v[CONF_SELECTOR]
        )
    return vol.Schema(fields, extra=vol.PREVENT_EXTRA)


def json_schema(structure: dict[str, Any]) -> dict[str, Any]:
    """Validate like the real ai_task service does, then convert like Anthropic."""
    schema = vol.All(vol.Schema({str: STRUCTURE_FIELD_SCHEMA}), _validate_structure_fields)(
        structure
    )
    return convert(schema, custom_serializer=llm.selector_serializer)


def tmp_files(tmp_path: Path) -> list[Path]:
    d = tmp_path / "preperoni" / "tmp"
    return list(d.iterdir()) if d.exists() else []


# prep_guide

PHASES = {
    "phases": [
        {
            "name": "Chopping",
            "steps": [
                {
                    "instruction": "Dice 3 onions",
                    "recipeIds": [ID_A, ID_B],
                    "shared": True,
                    "ingredientKeys": ["onion"],
                    "breakdown": [
                        {"recipeId": ID_A, "detail": "2 onions"},
                        {"recipeId": ID_B, "detail": "1 onion"},
                    ],
                },
                {"instruction": "Boil rice", "recipeIds": [ID_A]},
            ],
        }
    ]
}


def optional_count(schema: Any) -> int:
    """Optional properties in a JSON schema, counted the way the Anthropic API counts them."""
    if isinstance(schema, list):
        return sum(optional_count(s) for s in schema)
    if not isinstance(schema, dict):
        return 0
    props = schema.get("properties") or {}
    own = len(set(props) - set(schema.get("required") or []))
    return own + sum(optional_count(v) for k, v in schema.items() if k != "required")


@pytest.mark.parametrize(
    "name",
    ["PREP_STRUCTURE", "COOKIT_STRUCTURE", "COOKIT_TEXT_STRUCTURE", "PHOTO_RECIPE_STRUCTURE"],
)
def test_structures_stay_under_the_anthropic_optional_limit(name: str) -> None:
    # The API rejects schemas with more than 24 optional parameters.
    assert optional_count(json_schema(getattr(ai_mod, name))) <= 24


@pytest.mark.parametrize("name", ["COOKIT_STRUCTURE", "COOKIT_TEXT_STRUCTURE"])
def test_cookit_structures_have_no_optional_fields(name: str) -> None:
    # Live HA: optional fields in step lists gave "Schema is too complex" or steps cut off mid-string.
    assert optional_count(json_schema(getattr(ai_mod, name))) == 0


async def seed_week(hass: HomeAssistant, prefs: dict[str, Any] | None = None) -> None:
    await put(
        hass,
        "chunks/0",
        {
            "recipes": [
                recipe(ID_A, "Potato Soup", steps=[{"title": "Peel", "imageUrl": "http://x/1.jpg"}]),
                recipe(ID_B, "Fish Pie"),
            ]
        },
    )
    await put(hass, "plans/2026-49", {"weekKey": "2026-49", "recipeIds": [ID_A, ID_B]})
    await put(
        hass,
        "state/overlay",
        {"servings": {ID_A: 3}, "prefs": {"portions": 2, **(prefs or {})}},
    )


async def test_prep_guide_writes_and_returns_guide(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    await seed_week(hass)
    ai.reply = {"data": PHASES}
    res = await call(hass, "prep_guide", {"week": "2026-49"})

    (sent,) = ai.calls
    assert sent["entity_id"] == AI_TASK_ENTITY
    assert sent["task_name"]
    assert "Potato Soup" in sent["instructions"] and ID_B in sent["instructions"]
    assert "http://x/1.jpg" in sent["instructions"]
    assert "Cookit" in sent["instructions"]  # cookitPrep defaults to on
    assert "attachments" not in sent
    props = json_schema(sent["structure"])["properties"]["phases"]
    assert props["type"] == "array"
    assert {"instruction", "recipeIds", "shared", "breakdown"} <= set(
        props["items"]["properties"]["steps"]["items"]["properties"]
    )

    assert res["recipeIds"] == [ID_A, ID_B]
    # household 2, cookit on, overlay servings per recipe (empty when unset)
    assert res["sig"] == "2|1|3|"
    assert res["createdAt"].startswith("20")
    step = res["phases"][0]["steps"][0]
    assert step["breakdown"][0] == {"recipeId": ID_A, "detail": "2 onions"}
    # Missing fields are filled in.
    assert res["phases"][0]["steps"][1] == {
        "instruction": "Boil rice",
        "recipeIds": [ID_A],
        "shared": False,
        "ingredientKeys": [],
        "imageUrl": None,
        "breakdown": [],
    }
    stored = await call(hass, "doc_get", {"path": "guides/2026-49"})
    assert stored["data"] == res


async def test_prep_guide_cookit_off(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    await seed_week(hass, {"cookitPrep": False})
    ai.reply = {"data": PHASES}
    res = await call(hass, "prep_guide", {"week": "2026-49"})
    assert "Cookit" not in ai.calls[0]["instructions"]
    assert res["sig"] == "2|0|3|"


async def test_prep_guide_recipe_ids_picks_meals(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    await seed_week(hass)
    ai.reply = {"data": PHASES}
    res = await call(hass, "prep_guide", {"week": "2026-49", "recipe_ids": [ID_B]})
    prompt = ai.calls[0]["instructions"]
    assert "Fish Pie" in prompt and "Potato Soup" not in prompt
    assert res["recipeIds"] == [ID_B]
    # The cache key follows the selection: household 2, cookit on, servings of ID_B (unset).
    assert res["sig"] == "2|1|"
    stored = await call(hass, "doc_get", {"path": "guides/2026-49"})
    assert stored["data"]["recipeIds"] == [ID_B]


async def test_prep_guide_recipe_ids_keep_plan_order(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    await seed_week(hass)
    ai.reply = {"data": PHASES}
    res = await call(hass, "prep_guide", {"week": "2026-49", "recipe_ids": [ID_B, ID_A]})
    assert res["recipeIds"] == [ID_A, ID_B]


async def test_prep_guide_recipe_ids_must_be_in_plan(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    await seed_week(hass)
    with pytest.raises(ServiceValidationError, match="not in the plan"):
        await call(hass, "prep_guide", {"week": "2026-49", "recipe_ids": [ID_A, "nope"]})
    with pytest.raises(ServiceValidationError, match="at least one"):
        await call(hass, "prep_guide", {"week": "2026-49", "recipe_ids": []})
    assert ai.calls == []


async def test_prep_guide_cookit_param_wins_over_prefs(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    await seed_week(hass)  # prefs: cookit on by default
    ai.reply = {"data": PHASES}
    res = await call(hass, "prep_guide", {"week": "2026-49", "cookit": False})
    assert "Cookit" not in ai.calls[0]["instructions"]
    assert res["sig"] == "2|0|3|"

    await seed_week(hass, {"cookitPrep": False})
    res = await call(hass, "prep_guide", {"week": "2026-49", "cookit": True})
    assert "Cookit" in ai.calls[1]["instructions"]
    assert res["sig"] == "2|1|3|"


async def test_prep_guide_needs_plan(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    with pytest.raises(ServiceValidationError, match="2026-50"):
        await call(hass, "prep_guide", {"week": "2026-50"})
    assert ai.calls == []


async def test_prep_guide_bad_output_writes_nothing(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    await seed_week(hass)
    ai.reply = {"data": {"phases": "nope"}}
    with pytest.raises(HomeAssistantError, match="phases"):
        await call(hass, "prep_guide", {"week": "2026-49"})
    assert (await call(hass, "doc_get", {"path": "guides/2026-49"}))["exists"] is False


async def test_missing_entity_is_clear(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    await seed_week(hass)
    hass.states.async_remove(AI_TASK_ENTITY)
    with pytest.raises(HomeAssistantError, match=AI_TASK_ENTITY):
        await call(hass, "prep_guide", {"week": "2026-49"})
    assert ai.calls == []


async def test_failed_call_is_wrapped(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    await seed_week(hass)
    ai.reply = HomeAssistantError("model overloaded")
    with pytest.raises(HomeAssistantError, match="model overloaded"):
        await call(hass, "prep_guide", {"week": "2026-49"})
    assert (await call(hass, "doc_get", {"path": "guides/2026-49"}))["exists"] is False


# cookit_convert

CMD = {"program": "Sweating", "userInstruction": "Sweat onions", "targetTemperatureC": 120}


def flat(title: str, cmd: dict[str, Any] | None = None, **step: Any) -> dict[str, Any]:
    """A step as the AI returns it: every field set, 0 / "None" / "" where it does not apply."""
    out: dict[str, Any] = {
        "title": title, "imageUrl": "", "ingredientNames": [], "program": "Manual",
        "userInstruction": "", "targetTemperatureC": 0, "speedLevel": 0, "durationSec": 0,
        "tool": "None", "lidState": "None", "measuringCupState": "None", "exitCriteria": "None",
        "toolChangeAction": "None", "targetWeightG": 0, "targetVolumeMl": 0, "conversionFactor": 0,
        "hintText": "", "userInstructionDuringOperation": "",
    }
    return {**out, **(cmd or {}), **step}


async def seed_steps(hass: HomeAssistant, **extra: Any) -> None:
    await put(
        hass,
        "chunks/0",
        {
            "recipes": [
                recipe(
                    ID_A,
                    "Curry",
                    steps=["Chop onions", {"title": "Simmer", "ingredientNames": ["Onion"]}],
                    **extra,
                )
            ]
        },
    )


async def test_cookit_convert_normal_to_cookit(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    await seed_steps(hass)
    ai.reply = {
        "data": {
            "native": "normal",
            "converted": [
                flat("Cookit: sweat onions", CMD),
                flat("Serve", ingredientNames=["Onion"]),
            ],
        }
    }
    res = await call(hass, "cookit_convert", {"recipe_id": ID_A})

    (sent,) = ai.calls
    assert sent["entity_id"] == AI_TASK_ENTITY
    assert "Curry" in sent["instructions"] and "Chop onions" in sent["instructions"]
    assert "160" in sent["instructions"] and "ONE COMPONENT" in sent["instructions"]
    props = json_schema(sent["structure"])["properties"]
    assert {"native", "converted", "unsuitableForCookit"} <= set(props)
    step = props["converted"]["items"]["properties"]
    assert "Sweating" in step["program"]["enum"] and "Manual" in step["program"]["enum"]

    original = [
        {"title": "Chop onions", "imageUrl": None, "ingredientNames": [], "cookitCommand": None},
        {"title": "Simmer", "imageUrl": None, "ingredientNames": ["Onion"], "cookitCommand": None},
    ]
    assert res["normal_steps"] == original
    assert res["cookit_steps"][0]["cookitCommand"] == CMD
    # Program Manual means a manual step.
    assert res["cookit_steps"][1] == {
        "title": "Serve", "imageUrl": None, "ingredientNames": ["Onion"], "cookitCommand": None,
    }
    assert res["cookit_unsuitable"] == 0 and res["cookit_unsuitable_reason"] is None
    patch = (await call(hass, "doc_get", {"path": f"patches/{ID_A}"}))["data"]
    assert patch["cookit_steps"] == res["cookit_steps"]
    assert patch["normal_steps"] == original
    assert patch["cookit_unsuitable"] == 0
    # The merged recipe view sees the patch.
    assert (await call(hass, "get_recipe", {"recipe_id": ID_A}))["recipe"]["cookit_steps"]


async def test_cookit_convert_keeps_existing_normal_steps(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    keep = [{"title": "Old", "imageUrl": None, "ingredientNames": []}]
    await seed_steps(hass, normal_steps=keep)
    ai.reply = {"data": {"native": "normal", "converted": [flat("C")]}}
    res = await call(hass, "cookit_convert", {"recipe_id": ID_A})
    assert res["normal_steps"] == keep
    # Not written again: the recipe already has them.
    assert "normal_steps" not in (await call(hass, "doc_get", {"path": f"patches/{ID_A}"}))["data"]


async def test_cookit_convert_native_cookit_and_unsuitable(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    await seed_steps(hass)
    ai.reply = [
        {"data": {"native": "cookit", "converted": [flat("Pan fry")]}},
        {"data": {"structuredCookitSteps": [flat("Cookit: x", CMD)]}},
    ]
    res = await call(hass, "cookit_convert", {"recipe_id": ID_A})
    assert res["normal_steps"][0]["title"] == "Pan fry"
    assert res["cookit_steps"][0]["cookitCommand"] == CMD
    # Text-only Cookit steps get a second call that only structures them.
    assert len(ai.calls) == 2
    assert "COOKIT-NATIVE-TEXT" in ai.calls[1]["instructions"]
    assert set(json_schema(ai.calls[1]["structure"])["properties"]) == {"structuredCookitSteps"}

    ai.reply = {
        "data": {
            "native": "normal",
            "unsuitableForCookit": True,
            "unsuitableReason": "Needs oven baking",
            "converted": [flat("Bake")],
        }
    }
    res = await call(hass, "cookit_convert", {"recipe_id": ID_A})
    assert res["cookit_unsuitable"] == 1
    assert res["cookit_unsuitable_reason"] == "Needs oven baking"


async def test_cookit_convert_rejects_hot_commands(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    await seed_steps(hass)
    hot = {**CMD, "targetTemperatureC": 200}
    ai.reply = {"data": {"native": "normal", "converted": [flat("x", hot)]}}
    with pytest.raises(HomeAssistantError, match="160"):
        await call(hass, "cookit_convert", {"recipe_id": ID_A})
    assert (await call(hass, "doc_get", {"path": f"patches/{ID_A}"}))["exists"] is False


async def test_cookit_convert_drops_unset_values(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    await seed_steps(hass)
    step = flat("Blend", {"program": "Pureeing", "speedLevel": 8, "durationSec": 30, "tool": "Knife"})
    ai.reply = {"data": {"native": "normal", "unsuitableForCookit": False, "unsuitableReason": "",
                         "converted": [step]}}
    res = await call(hass, "cookit_convert", {"recipe_id": ID_A})
    # An empty userInstruction falls back to the title, so the step stays a Cookit step.
    assert res["cookit_steps"][0]["cookitCommand"] == {
        "program": "Pureeing", "userInstruction": "Blend", "speedLevel": 8, "durationSec": 30, "tool": "Knife",
    }
    assert res["cookit_unsuitable_reason"] is None


async def test_cookit_convert_unknown_or_stepless(hass: HomeAssistant, setup, ai: FakeAI) -> None:
    with pytest.raises(ServiceValidationError, match="Unknown recipe"):
        await call(hass, "cookit_convert", {"recipe_id": "nope"})
    await put(hass, "chunks/0", {"recipes": [recipe(ID_B, "Empty")]})
    with pytest.raises(ServiceValidationError, match="no steps"):
        await call(hass, "cookit_convert", {"recipe_id": ID_B})
    assert ai.calls == []


# parse_photo

def b64(raw: bytes = JPEG) -> str:
    return base64.b64encode(raw).decode()


async def test_parse_photo_recipe(hass: HomeAssistant, setup, ai: FakeAI, tmp_path: Path) -> None:
    ai.reply = {
        "data": {
            "title": "Pancakes",
            "ingredients": ["200 g flour", "2 eggs"],
            "servings": 4,
            "steps": [{"text": "Mix.", "ingredientNames": ["flour"]}],
        }
    }
    rev = (await call(hass, "doc_get", {"path": "x/y"}))["rev"]
    res = await call(hass, "parse_photo", {"kind": "recipe", "images": [b64(), b64(JPEG + b"1")]})

    (sent,) = ai.calls
    assert sent["entity_id"] == AI_TASK_ENTITY
    assert "printed" in sent["instructions"]
    atts = sent["attachments"]
    assert len(atts) == 2
    assert all(
        a["media_content_id"].startswith(URI + "preperoni/tmp/")
        and a["media_content_id"].endswith(".jpg")
        and a["media_content_type"] == "image/jpeg"
        for a in atts
    )
    assert ai.files_seen[0] == [JPEG, JPEG + b"1"]
    assert tmp_files(tmp_path) == []
    assert {"title", "ingredients", "steps"} <= set(json_schema(sent["structure"])["properties"])

    assert res == {
        "title": "Pancakes",
        "ingredients": ["200 g flour", "2 eggs"],
        "servings": 4,
        "activeTimeMin": None,
        "totalTimeMin": None,
        "steps": [
            {"title": "Mix.", "imageUrl": None, "ingredientNames": ["flour"], "cookitCommand": None}
        ],
    }
    # Writes nothing.
    assert (await call(hass, "doc_get", {"path": "x/y"}))["rev"] == rev


async def test_parse_photo_cleans_up_on_error(hass: HomeAssistant, setup, ai: FakeAI, tmp_path: Path) -> None:
    ai.reply = HomeAssistantError("boom")
    with pytest.raises(HomeAssistantError, match="boom"):
        await call(hass, "parse_photo", {"kind": "recipe", "images": [b64(), b64()]})
    assert len(ai.files_seen[0]) == 2
    assert tmp_files(tmp_path) == []


async def test_parse_photo_falls_back_to_config_media(hass: HomeAssistant, setup, ai: FakeAI, tmp_path: Path) -> None:
    hass.config.media_dirs = {}
    media = Path(hass.config.path("media"))
    ai.media_dir = media
    ai.reply = {"data": {"title": "Pancakes"}}
    await call(hass, "parse_photo", {"kind": "recipe", "images": [b64()]})
    assert ai.files_seen[0] == [JPEG]
    assert not list((media / "preperoni" / "tmp").iterdir())


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"kind": "recipe", "images": []}, "at least 1"),
        ({"kind": "recipe", "images": ["QQ=="] * 5}, "at most 4"),
        ({"kind": "soup", "images": ["QQ=="]}, "must be one of"),
        ({"kind": "fridge", "images": ["QQ=="]}, "must be one of"),
        ({"kind": "inventory", "images": ["QQ=="]}, "must be one of"),
        ({"kind": "recipe", "images": ["not base64!!"]}, "base64"),
        ({"kind": "recipe", "images": [base64.b64encode(b"GIF89a....").decode()]}, "JPEG"),
        ({"kind": "recipe", "images": [base64.b64encode(JPEG + b"0" * 4_200_000).decode()]}, "4 MB"),
    ],
)
async def test_parse_photo_validates_images(
    hass: HomeAssistant, setup, ai: FakeAI, tmp_path: Path, data: dict, message: str
) -> None:
    with pytest.raises((vol.Invalid, ServiceValidationError), match=message):
        await call(hass, "parse_photo", data)
    assert ai.calls == [] and tmp_files(tmp_path) == []


def test_prep_sig_writes_whole_floats_like_javascript():
    # The page builds the same key with JS String(), which prints 3.0 as "3".
    from custom_components.preperoni.ai import prep_sig

    assert prep_sig({"portions": 4.0}, {"a": 3.0, "b": 2.5}, ["a", "b"]) == "4|1|3|2.5"


async def test_cookit_convert_asks_for_one_weighing_step_per_ingredient(
    hass: HomeAssistant, setup, ai: FakeAI
) -> None:
    await seed_steps(
        hass,
        servings=4,
        ingredients=[
            {"raw": "1 Zwiebel", "name": "Zwiebel", "quantity": 1, "unit": None},
            {"raw": "500 ml Brühe", "name": "Brühe", "quantity": 500, "unit": "ml"},
        ],
    )
    ai.reply = {"data": {"native": "normal", "converted": [flat("C")]}}
    await call(hass, "cookit_convert", {"recipe_id": ID_A})

    prompt = ai.calls[0]["instructions"]
    # Amounts as written for the recipe's own servings, since the upload keeps those servings.
    assert "Servings: 4" in prompt
    assert "- 1 Zwiebel" in prompt and "- 500 ml Brühe" in prompt
    assert "ONE INGREDIENT PER WEIGHING STEP" in prompt
    # The old closing line forbade extra steps.
    assert "Keep the same number of steps" not in prompt


async def test_cookit_convert_keeps_during_text_only_for_a_parallel_task(
    hass: HomeAssistant, setup, ai: FakeAI
) -> None:
    await seed_steps(hass)
    sweat = {"program": "Sweating", "userInstruction": "Zwiebel und Erbsen andünsten", "durationSec": 330}
    stew = {"program": "Stewing", "userInstruction": "Suppe köcheln lassen", "durationSec": 600}
    ai.reply = {
        "data": {
            "native": "normal",
            "converted": [
                # Restates the step: the Cookit shows it twice, so it goes.
                flat("Zwiebel und Erbsen andünsten", sweat,
                     userInstructionDuringOperation="Zwiebel und Erbsen 5–6 Min. andünsten"),
                flat("Suppe ca. 10 Min. köcheln lassen", stew,
                     userInstructionDuringOperation="Suppe ca. 10 Min. köcheln"),
                # A task for the cook while the bowl runs stays.
                flat("Suppe köcheln lassen", stew,
                     userInstructionDuringOperation="Währenddessen Brot in Scheiben schneiden"),
            ],
        }
    }
    res = await call(hass, "cookit_convert", {"recipe_id": ID_A})

    during = [s["cookitCommand"].get("userInstructionDuringOperation") for s in res["cookit_steps"]]
    assert during == [None, None, "Währenddessen Brot in Scheiben schneiden"]
    rules = ai.calls[0]["instructions"]
    assert "userInstructionDuringOperation" in rules and "never restate" in rules.lower()


@pytest.mark.parametrize("kind", ["plan", "recipe"])
async def test_chat(hass: HomeAssistant, setup, ai: FakeAI, kind: str) -> None:
    ai.reply = {"data": {"reply": "Try roast potatoes."}}
    result = await call(hass, "chat", {"kind": kind, "context": {"user": "Christmas dinner"}})
    assert result == ai.reply["data"]
    request = ai.calls[0]
    assert "Christmas dinner" in request["instructions"]
    assert "reply" in request["structure"]
    assert ("recipeIds" in request["structure"]) == (kind == "plan")
    assert ("ingredients" in request["structure"]) == (kind == "recipe")
    for field in request["structure"].values():
        STRUCTURE_FIELD_SCHEMA(field)
