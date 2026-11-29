"""Generic document store: one Store per collection plus a meta Store."""

from __future__ import annotations

import json
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import SEGMENT

VERSION = 1
SAVE_DELAY = 1  # seconds; the chunks collection is large
# Small data-URL copies; photos come from download_photos instead.
REJECTED = {"images"}


def split_path(path: str) -> tuple[str, str]:
    """Validate "<collection>/<doc_id>"."""
    parts = path.split("/")
    if len(parts) != 2 or not all(SEGMENT.match(p) for p in parts):
        raise ServiceValidationError(f"Invalid document path: {path}")
    return parts[0], parts[1]


def check_collection(name: str) -> str:
    """Validate a collection name."""
    if not SEGMENT.match(name):
        raise ServiceValidationError(f"Invalid collection: {name}")
    return name


class DocStore:
    """Documents {collection: {id: {data, rev}}} with a global rev and tombstones."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._meta = Store[dict[str, Any]](hass, VERSION, "preperoni")
        self._stores: dict[str, Store[dict[str, Any]]] = {}
        self.docs: dict[str, dict[str, dict[str, Any]]] = {}
        self.rev = 0
        self.updated_at: str | None = None
        self.tombstones: dict[str, int] = {}

    async def async_load(self) -> None:
        """Load all collections."""
        meta = await self._meta.async_load() or {}
        self.rev = meta.get("rev", 0)
        self.updated_at = meta.get("updated_at")
        self.tombstones = meta.get("tombstones", {})
        for name in meta.get("collections", []):
            self.docs[name] = await self._store(name).async_load() or {}

    def _store(self, name: str) -> Store[dict[str, Any]]:
        if name not in self._stores:
            self._stores[name] = Store(self._hass, VERSION, f"preperoni.{name}")
        return self._stores[name]

    def _save_meta(self, delay: bool = True) -> Any:
        data = lambda: {  # noqa: E731
            "rev": self.rev,
            "updated_at": self.updated_at,
            "collections": sorted(self.docs),
            "tombstones": self.tombstones,
        }
        if delay:
            self._meta.async_delay_save(data, SAVE_DELAY)
            return None
        return self._meta.async_save(data())

    async def async_flush(self) -> None:
        """Write everything now (on unload)."""
        await self._save_meta(delay=False)
        for name, docs in self.docs.items():
            await self._store(name).async_save(docs)

    def _touch(self, collection: str) -> int:
        self.rev += 1
        self.updated_at = dt_util.utcnow().isoformat()
        coll = self.docs[collection]
        self._store(collection).async_delay_save(lambda: coll, SAVE_DELAY)
        self._save_meta()
        return self.rev

    def get(self, path: str) -> dict[str, Any]:
        """Return {exists, data, rev}."""
        col, doc_id = split_path(path)
        doc = self.docs.get(col, {}).get(doc_id)
        if doc is None:
            return {"exists": False, "data": None, "rev": self.rev}
        return {"exists": True, "data": doc["data"], "rev": doc["rev"]}

    def data(self, collection: str, doc_id: str) -> dict[str, Any] | None:
        """Internal read without validation."""
        doc = self.docs.get(collection, {}).get(doc_id)
        return doc["data"] if doc else None

    def collection(self, name: str) -> dict[str, dict[str, Any]]:
        """Internal read of a whole collection."""
        return self.docs.get(name, {})

    def _write(self, path: str, data: dict[str, Any], merge: bool) -> int:
        col, doc_id = split_path(path)
        if col in REJECTED:
            raise ServiceValidationError(
                f"Collection '{col}' is not stored; use download_photos for photos"
            )
        coll = self.docs.setdefault(col, {})
        if merge:
            data = {**(coll.get(doc_id) or {"data": {}})["data"], **data}
        rev = self._touch(col)
        coll[doc_id] = {"data": data, "rev": rev}
        self.tombstones.pop(path, None)
        return rev

    def set(self, path: str, data: dict[str, Any]) -> int:
        """Replace a document."""
        return self._write(path, data, merge=False)

    def set_many(self, docs: list[dict[str, Any]]) -> int:
        """Replace several documents; checks every path before the first write."""
        for d in docs:
            if split_path(d["path"])[0] in REJECTED:
                raise ServiceValidationError(
                    f"Collection '{d['path']}' is not stored; use download_photos for photos"
                )
        rev = self.rev
        for d in docs:
            rev = self._write(d["path"], d["data"], merge=False)
        return rev

    def update(self, path: str, data: dict[str, Any]) -> int:
        """Shallow top-level merge (creates when missing)."""
        return self._write(path, data, merge=True)

    def delete(self, path: str) -> int:
        """Delete and remember a tombstone."""
        col, doc_id = split_path(path)
        coll = self.docs.get(col, {})
        if doc_id not in coll:
            return self.rev
        rev = self._touch(col)
        del coll[doc_id]
        self.tombstones[path] = rev
        return rev

    def list(self, collection: str, offset: int, limit: int) -> dict[str, Any]:
        """Page through a collection in id order."""
        coll = self.docs.get(check_collection(collection), {})
        ids = sorted(coll)
        return {
            "docs": [
                {"id": i, "data": coll[i]["data"], "rev": coll[i]["rev"]}
                for i in ids[offset : offset + limit]
            ],
            "total": len(ids),
            "rev": self.rev,
        }

    def changes(self, since_rev: int, limit_bytes: int) -> dict[str, Any]:
        """Documents and tombstones newer than since_rev, ordered by rev."""
        found = [
            {"path": f"{c}/{i}", "data": d["data"], "rev": d["rev"]}
            for c, docs in self.docs.items()
            for i, d in docs.items()
            if d["rev"] > since_rev
        ]
        found += [
            {"path": p, "data": None, "rev": r}
            for p, r in self.tombstones.items()
            if r > since_rev
        ]
        found.sort(key=lambda c: c["rev"])
        out: list[dict[str, Any]] = []
        size = 0
        for ch in found:
            size += len(json.dumps(ch, separators=(",", ":")))
            if out and size > limit_bytes:
                # Resume point is the last delivered rev.
                return {"rev": out[-1]["rev"], "changes": out, "more": True}
            out.append(ch)
        return {"rev": self.rev, "changes": out, "more": False}
