"""Typed read views computed from the document collections."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.util import dt as dt_util

from .const import CARRY_FROM, DEFAULT_PORTIONS
from .store import DocStore


def week_key(day: date) -> str:
    """ISO year-week, e.g. 2026-49."""
    year, week, _ = day.isocalendar()
    return f"{year}-{week:02d}"


def _norm_week(key: str) -> str:
    try:
        year, week = key.split("-")
        return f"{int(year)}-{int(week)}"
    except ValueError:
        return key


def pick(mapping: Any, recipe_id: str) -> Any:
    """Plan maps are keyed by the full id or its first 8 characters."""
    if not isinstance(mapping, dict):
        return None
    if recipe_id in mapping:
        return mapping[recipe_id]
    return mapping.get(recipe_id[:8])


def build_recipes(store: DocStore) -> dict[str, dict[str, Any]]:
    """Chunk recipes + patches + overlay."""
    out: dict[str, dict[str, Any]] = {}
    for _, doc in sorted(store.collection("chunks").items()):
        for recipe in doc["data"].get("recipes") or []:
            if isinstance(recipe, dict) and recipe.get("id"):
                out[recipe["id"]] = dict(recipe)
    for doc_id, doc in store.collection("patches").items():
        patch = doc["data"]
        if doc_id in out:
            out[doc_id].update(patch)
        elif patch.get("title"):
            out[doc_id] = dict(patch)
        out.get(doc_id, {})["id"] = doc_id
    overlay = store.data("state", "overlay") or {}
    liked = overlay.get("liked") or {}
    servings = overlay.get("servings") or {}
    for rid, recipe in out.items():
        if rid in liked:
            recipe["liked_at"] = liked[rid]
        if rid in servings:
            recipe["servings"] = servings[rid]
    return out


def raw_servings(store: DocStore) -> dict[str, Any]:
    """Servings as imported. `build_recipes` replaces them with the wanted servings."""
    out: dict[str, Any] = {}
    for _, doc in sorted(store.collection("chunks").items()):
        for recipe in doc["data"].get("recipes") or []:
            if isinstance(recipe, dict) and recipe.get("id"):
                out[recipe["id"]] = recipe.get("servings")
    for doc_id, doc in store.collection("patches").items():
        if "servings" in doc["data"]:
            out[doc_id] = doc["data"]["servings"]
    return out


def portions(store: DocStore) -> int | float:
    """Household size."""
    prefs = (store.data("state", "overlay") or {}).get("prefs") or {}
    value = prefs.get("portions")
    return value if isinstance(value, (int, float)) and value > 0 else DEFAULT_PORTIONS


def scaled_ingredients(
    recipe: dict[str, Any], people: int | float
) -> list[dict[str, Any]]:
    """Amounts are per `servings` (KptnCook: per one portion when missing)."""
    factor = people / (recipe.get("servings") or 1)
    out = []
    for ing in recipe.get("ingredients") or []:
        qty = ing.get("quantity")
        if isinstance(qty, (int, float)) and not isinstance(qty, bool):
            qty = round(qty * factor, 2)
        out.append({"name": ing.get("name"), "quantity": qty, "unit": ing.get("unit")})
    return out


def _local_date(value: Any) -> date | None:
    parsed = dt_util.parse_datetime(value) if isinstance(value, str) else None
    return dt_util.as_local(parsed).date() if parsed else None


def _plan_for(store: DocStore, key: str) -> dict[str, Any] | None:
    want = _norm_week(key)
    for doc_id, doc in store.collection("plans").items():
        if _norm_week(str(doc["data"].get("weekKey") or doc_id)) == want:
            return doc["data"]
    return None


@dataclass
class WeekEntry:
    """One recipe of the current week."""

    id: str
    day: str | None
    status: str | None
    carried: bool


@dataclass
class Snapshot:
    """Everything the entities need, computed once per write."""

    recipes: dict[str, dict[str, Any]]
    week: str
    entries: list[WeekEntry]
    note: str
    portions: int | float
    cooked_today: str | None
    today_choice: str | None
    today_id: str | None = None


def build_snapshot(store: DocStore, today: date | None = None) -> Snapshot:
    """Compute the week and today's recipe."""
    today = today or dt_util.now().date()
    key = week_key(today)
    recipes = build_recipes(store)
    plan = _plan_for(store, key) or {}
    ids = [i for i in plan.get("recipeIds") or [] if isinstance(i, str)]
    entries = [
        WeekEntry(
            i,
            pick(plan.get("days"), i),
            pick(plan.get("status"), i),
            False,
        )
        for i in ids
    ]
    prev = _plan_for(store, week_key(today - timedelta(days=7)))
    if prev and str(prev.get("createdAt") or "")[:10] >= CARRY_FROM:
        for i in prev.get("recipeIds") or []:
            if (
                isinstance(i, str)
                and i not in ids
                and not pick(prev.get("status"), i)
                and not pick(prev.get("days"), i)
            ):
                entries.append(WeekEntry(i, None, None, True))

    snap = Snapshot(
        recipes, key, entries, plan.get("note") or "", portions(store), None, None
    )
    choice = store.data("state", "today") or {}
    if choice.get("date") == today.isoformat():
        snap.today_choice = choice.get("recipeId")
    cooked = plan.get("cookedAt")
    for e in entries:
        if _local_date(pick(cooked, e.id)) == today:
            snap.cooked_today = e.id
            break
    snap.today_id = _today_id(snap, today)
    return snap


def _today_id(snap: Snapshot, today: date) -> str | None:
    if snap.today_choice:
        return snap.today_choice if snap.today_choice in snap.recipes else None
    if snap.cooked_today:
        return snap.cooked_today
    wanted = {5: "sat", 6: "sun"}.get(today.weekday())
    if wanted:
        for e in snap.entries:
            if e.day == wanted and e.status != "discarded":
                return e.id
        return None
    for e in snap.entries:
        if not e.status and not e.day:
            return e.id
    return None
