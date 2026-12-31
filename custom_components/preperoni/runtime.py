"""Runtime state: store, cached views, photo download."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_change

from .const import OLD_PHOTO_DIR, PHOTO_SUBDIR, PHOTO_URL, SIGNAL_UPDATE
from .store import DocStore
from .views import Snapshot, build_snapshot, scaled_ingredients

_LOGGER = logging.getLogger(__name__)
SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,200}$")
CONCURRENCY = 2

type PreperoniConfigEntry = ConfigEntry[Runtime]


def search_view(recipe: dict[str, Any]) -> dict[str, Any]:
    """The contract shape food_intake reads."""
    return {
        "id": recipe["id"],
        "title": recipe.get("title"),
        "servings": recipe.get("servings"),
        "ingredients": [
            {"name": i.get("name"), "quantity": i.get("quantity"), "unit": i.get("unit")}
            for i in recipe.get("ingredients") or []
        ],
    }


def write_atomic(folder: Path, name: str, body: bytes) -> None:
    """Write through a .part file so a reader never sees half an image."""
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{name}.part"
    tmp.write_bytes(body)
    tmp.replace(folder / name)


class Runtime:
    """Holds the store, the cached snapshot and photo progress."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.store = DocStore(hass)
        self.snapshot: Snapshot
        self.photos = {"photos_done": 0, "photos_total": 0, "photos_failed": 0}
        self._photo_files: set[str] = set()
        self._downloading = False
        # Import jobs run one at a time; `jobs` holds their tasks by job id.
        self.job_lock = asyncio.Lock()
        self.jobs: dict[str, asyncio.Task[None]] = {}
        # Per recipe: what was written on an e-ink tablet, and the last edit.
        self.ink: dict[str, dict[str, Any]] = {}
        # Translations that run, by recipe id, and those that failed.
        self.translating: dict[str, asyncio.Task[None]] = {}
        self.week_texts: asyncio.Task[None] | None = None
        self.failed_texts: set[str] = set()
        # A secret that leaks must not start many AI tasks.
        self.texts_at_once = asyncio.Semaphore(2)

    @property
    def photo_dir(self) -> Path:
        media = self.hass.config.media_dirs.get("local") or self.hass.config.path("media")
        return Path(media) / PHOTO_SUBDIR

    async def async_start(self) -> None:
        """Load data, index photos, recompute at midnight."""
        await self.store.async_load()
        self._photo_files = await self.hass.async_add_executor_job(self._scan_photos)
        if await self.hass.async_add_executor_job(self._old_dir().is_dir):
            self.entry.async_create_background_task(
                self.hass, self._move_old_photos(), "preperoni_photo_move"
            )
        self.snapshot = build_snapshot(self.store)
        self.entry.async_on_unload(
            async_track_time_change(
                self.hass, self._midnight, hour=0, minute=0, second=0
            )
        )

    def _scan_photos(self) -> set[str]:
        d = self.photo_dir
        return {p.name for p in d.iterdir()} if d.is_dir() else set()

    def _old_dir(self) -> Path:
        return Path(self.hass.config.path(OLD_PHOTO_DIR))

    async def _move_old_photos(self) -> None:
        """Move the pre-0.4.0 cache from /config/www to the media folder."""
        moved = await self.hass.async_add_executor_job(self._move_old)
        if moved:
            _LOGGER.info("Moved %d recipe photos to %s", moved, self.photo_dir)
            self.refresh()

    def _move_old(self) -> int:
        """File by file, so the disk never holds the cache twice. Runs in an executor."""
        old, new = self._old_dir(), self.photo_dir
        new.mkdir(parents=True, exist_ok=True)
        moved = 0
        for src in sorted(old.iterdir()):
            if not src.is_file():
                continue
            dst = new / src.name
            if dst.exists():
                src.unlink()  # the target copy wins
                continue
            # /config and /media are different mounts: copy, then delete. Go
            # through .part so a crash never leaves a truncated photo behind.
            part = new / f"{src.name}.part"
            shutil.move(src, part)
            part.replace(dst)
            self._photo_files.add(src.name)
            moved += 1
        try:
            old.rmdir()
        except OSError:
            _LOGGER.debug("Old photo folder %s is not empty, kept", old)
        return moved

    @callback
    def _midnight(self, _now: Any) -> None:
        self.refresh()

    @callback
    def refresh(self) -> None:
        """Recompute views and notify entities."""
        self.snapshot = build_snapshot(self.store)
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    def photo_url(self, recipe_id: str) -> str | None:
        """Local URL when the file exists."""
        name = f"{recipe_id}.jpg"
        return f"{PHOTO_URL}/{name}" if name in self._photo_files else None

    # Typed reads

    def search(
        self, query: str, tags: list[str], limit: int
    ) -> list[dict[str, Any]]:
        q = query.strip().lower()
        words = q.split()
        hits: list[tuple[int, int, str, dict[str, Any]]] = []
        removed = (self.store.data("state", "overlay") or {}).get("removed") or {}
        for r in self.snapshot.recipes.values():
            title = str(r.get("title") or "")
            low = title.lower()
            if removed.get(r["id"]) or not all(w in low for w in words):
                continue
            if tags and not set(tags) <= set(r.get("tags") or []):
                continue
            rank = 0 if low == q else 1 if q and q in low else 2
            hits.append((rank, len(title), low, r))
        hits.sort(key=lambda h: h[:3])
        return [search_view(h[3]) for h in hits[:limit]]

    def get_recipe(self, recipe_id: str) -> dict[str, Any]:
        recipe = self.snapshot.recipes.get(recipe_id)
        if recipe is None:
            raise ServiceValidationError(f"Unknown recipe: {recipe_id}")
        out = dict(recipe)
        if photo := self.photo_url(recipe_id):
            out["photo"] = photo
        return out

    def today(self) -> dict[str, Any] | None:
        """Today's recipe with scaled ingredients, or None."""
        snap = self.snapshot
        recipe = snap.recipes.get(snap.today_id or "")
        if recipe is None:
            return None
        return {
            "recipe_id": recipe["id"],
            "title": recipe.get("title"),
            "servings": snap.portions,
            "ingredients": scaled_ingredients(recipe, snap.portions),
            "image_url": self.photo_url(recipe["id"]) or recipe.get("image_url"),
            "week": snap.week,
        }

    # Photos

    def _targets(self) -> list[tuple[str, str]]:
        out = []
        removed = (self.store.data("state", "overlay") or {}).get("removed") or {}
        for rid, r in self.snapshot.recipes.items():
            if not SAFE_ID.match(rid) or removed.get(rid):
                continue
            pairs = [(r.get("image_url"), f"{rid}.jpg")]
            for n, step in enumerate(r.get("steps") or []):
                pairs.append((step.get("imageUrl"), f"{rid}-s{n}.jpg"))
            out += [
                (u, name)
                for u, name in pairs
                if isinstance(u, str) and u.startswith(("http://", "https://"))
            ]
        return out

    def start_photos(self) -> dict[str, Any]:
        """Start the background download unless one is running."""
        if self._downloading:
            return {"started": False, **self.photos}
        targets = self._targets()
        self._downloading = True
        self.photos = {
            "photos_done": 0,
            "photos_total": len(targets),
            "photos_failed": 0,
        }
        self.entry.async_create_background_task(
            self.hass, self._download(targets), "preperoni_photos"
        )
        return {"started": True, **self.photos}

    async def _download(self, targets: list[tuple[str, str]]) -> None:
        session = async_get_clientsession(self.hass)
        sem = asyncio.Semaphore(CONCURRENCY)

        async def one(url: str, name: str) -> None:
            async with sem:
                try:
                    if name in self._photo_files:
                        pass
                    else:
                        async with session.get(url) as resp:
                            if resp.status != 200:
                                raise ValueError(f"HTTP {resp.status}")
                            body = await resp.read()
                        await self.hass.async_add_executor_job(self._write, name, body)
                        self._photo_files.add(name)
                    self.photos["photos_done"] += 1
                except Exception as err:  # noqa: BLE001 - one bad image must not stop the rest
                    _LOGGER.debug("Photo %s failed: %s", name, err)
                    self.photos["photos_failed"] += 1
                self.refresh()

        try:
            await asyncio.gather(*(one(u, n) for u, n in targets))
        finally:
            self._downloading = False
            self.refresh()

    def _write(self, name: str, body: bytes) -> None:
        write_atomic(self.photo_dir, name, body)

    async def jobs_idle(self) -> None:
        """Wait until no import job is running (tests use this)."""
        while running := [t for t in self.jobs.values() if not t.done()]:
            await asyncio.gather(*running, return_exceptions=True)
