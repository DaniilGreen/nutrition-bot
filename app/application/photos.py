"""Снимки у приёмов (D-109) и бланки InBody у замеров (D-110): сохранить при получении,
привязать к записи, отдать владельцу.

Принцип — храни сырой вход: запись можно разобрать заново по самому снимку, а не по пересказу
модели. Хранение не должно ломать запись еды: упал диск — снимка нет, приём пишется как раньше.
"""
from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

from app.application.entities import MealPhoto, User
from app.application.ports import MediaStore, PhotoRepo

log = logging.getLogger(__name__)

KINDS = ("plate", "label", "menu", "scan")
ORPHAN_AFTER = timedelta(days=2)   # брошенная карточка, удалённый приём или замер
PRUNE_BATCH = 20


def _now() -> datetime:
    return datetime.now(UTC)


class PhotoService:
    def __init__(
        self, repo: PhotoRepo, store: MediaStore, clock: Callable[[], datetime] = _now
    ) -> None:
        self._repo = repo
        self._store = store
        self._clock = clock

    async def keep(
        self, user: User, image: bytes, kind: str, *, thumb: bytes | None = None,
        meal_id: int | None = None, tg_file_id: str | None = None,
        tg_unique_id: str | None = None,
    ) -> int | None:
        """Сохранить снимок; id — для привязки, когда приём запишется. None — не вышло."""
        if not image or kind not in KINDS or user.id is None:
            return None
        try:
            await self.prune()
            sha = hashlib.sha256(image).hexdigest()
            base = f"{user.id}/{self._clock():%Y-%m}/{sha}"
            path = base + ".jpg"
            self._store.write(path, image)
            thumb_path = None
            if thumb and thumb != image:
                thumb_path = base + ".t.jpg"
                self._store.write(thumb_path, thumb)
            row = await self._repo.add(MealPhoto(
                user_id=user.id, kind=kind, sha256=sha, path=path, size=len(image),
                thumb_path=thumb_path, meal_id=meal_id, tg_file_id=tg_file_id,
                tg_unique_id=tg_unique_id,
            ))
        except Exception:  # noqa: BLE001 — снимок вторичен, запись еды важнее (D-109)
            log.exception("снимок не сохранён")
            return None
        return row.id

    async def link(self, user: User, photo_id: int | None, meal_id: int | None) -> bool:
        """Привязать снимок к приёму. Чужой или уже привязанный — нет."""
        if not photo_id or not meal_id:
            return False
        photo = await self._repo.get(photo_id)
        if (photo is None or photo.user_id != user.id or photo.kind == "scan"
                or photo.meal_id is not None):
            return False
        await self._repo.link(photo_id, meal_id)
        return True

    async def link_scan(self, user: User, photo_id: int | None, scan_id: int | None) -> bool:
        """Бланк — к сохранённому замеру (D-110). Чужой, не бланк или уже привязанный — нет."""
        if not photo_id or not scan_id:
            return False
        photo = await self._repo.get(photo_id)
        if (photo is None or photo.user_id != user.id or photo.kind != "scan"
                or photo.scan_id is not None):
            return False
        await self._repo.link_scan(photo_id, scan_id)
        return True

    async def by_scans(self, user: User, scan_ids: Sequence[int]) -> dict[int, int]:
        """Замер → его последний снимок: тот же бланк ещё раз обновляет замер (MA-INV-51)."""
        out: dict[int, int] = {}
        if user.id is None:
            return out
        for p in await self._repo.by_scans(user.id, [i for i in scan_ids if i]):
            if p.scan_id is not None and p.id is not None:
                out[p.scan_id] = p.id   # по возрастанию id — последний перезапишет
        return out

    async def by_meals(self, user: User, meal_ids: Sequence[int]) -> dict[int, list[int]]:
        out: dict[int, list[int]] = {}
        if user.id is None:
            return out
        for p in await self._repo.by_meals(user.id, [i for i in meal_ids if i]):
            if p.meal_id is not None and p.id is not None:
                out.setdefault(p.meal_id, []).append(p.id)
        return out

    async def file(self, user: User, photo_id: int, size: str = "full") -> bytes | None:
        """Байты снимка владельцу; чужой и несуществующий — одно None (без подсказки)."""
        photo = await self._repo.get(photo_id)
        if photo is None or photo.user_id != user.id:
            return None
        if size == "thumb" and photo.thumb_path:
            data = self._store.read(photo.thumb_path)
            if data is not None:
                return data
        return self._store.read(photo.path)

    async def prune(self) -> int:
        """Сироты старше двух суток — вон вместе с файлами. Файл с тем же sha у другой строки
        остаётся. ponytail: зовётся из `keep`; без новых снимков сирота живёт до следующего."""
        gone = 0
        for p in await self._repo.orphans(self._clock() - ORPHAN_AFTER, PRUNE_BATCH):
            assert p.id is not None
            for path in (p.path, p.thumb_path):
                if path and not await self._repo.path_used(path, p.id):
                    self._store.remove(path)
            await self._repo.delete(p.id)
            gone += 1
        return gone
