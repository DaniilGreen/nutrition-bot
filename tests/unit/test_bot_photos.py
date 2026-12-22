"""Снимки в боте (D-109): превью — размер Telegram ≥ 240 px, сбой превью не теряет снимок."""
from __future__ import annotations

import asyncio
import io
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.types import PhotoSize

from app.application.entities import User
from app.application.photos import PhotoService
from app.application.results import MealLogged
from app.bot import handlers
from tests.fakes import InMemoryPhotoRepo, MemoryMedia
from tests.unit.test_bot_photo import _State
from tests.unit.test_bot_week_scan import SCAN, _callback

pytestmark = pytest.mark.asyncio
ME = User(telegram_id=1, name="я", locale="ru", timezone="UTC", id=1)


def _size(w: int) -> PhotoSize:
    return PhotoSize(file_id=f"f{w}", file_unique_id=f"u{w}", width=w, height=w)


class _Bot:
    def __init__(self, fail: bool = False) -> None:
        self.asked: list[str] = []
        self.fail = fail

    async def download(self, p: PhotoSize):
        self.asked.append(p.file_id)
        if self.fail:
            raise TimeoutError("сеть")
        return io.BytesIO(b"small" + p.file_id.encode())


async def test_превью_берёт_размер_от_240_и_снимок_с_ним():
    bot = _Bot()
    sizes = [_size(90), _size(320), _size(800), _size(1280)]
    task = handlers._thumb_task(bot, sizes)
    svc = PhotoService(InMemoryPhotoRepo(), MemoryMedia())
    pid = await handlers._keep_photo(svc, ME, b"full", "plate", sizes[-1], task)
    assert bot.asked == ["f320"]
    row = await svc._repo.get(pid)
    assert row.tg_file_id == "f1280" and row.tg_unique_id == "u1280"
    assert await svc.file(ME, pid, "thumb") == b"smallf320"
    # Только крупный размер — превью не качаем вовсе.
    assert handlers._thumb_task(_Bot(), [_size(1280)]) is None


async def test_сбой_превью_не_теряет_снимок():
    sizes = [_size(320), _size(1280)]
    task = handlers._thumb_task(_Bot(fail=True), sizes)
    svc = PhotoService(InMemoryPhotoRepo(), MemoryMedia())
    pid = await handlers._keep_photo(svc, ME, b"full", "plate", sizes[-1], task)
    assert pid is not None and await svc.file(ME, pid, "thumb") == b"full"


async def test_без_сервиса_превью_отменено_и_привязка_только_записанному():
    task = handlers._thumb_task(_Bot(), [_size(320), _size(1280)])
    assert await handlers._keep_photo(None, ME, b"full", "plate", _size(1280), task) is None
    await asyncio.sleep(0)
    assert task.cancelled() or task.done()
    repo = InMemoryPhotoRepo()
    svc = PhotoService(repo, MemoryMedia())
    pid = await svc.keep(ME, b"full", "label")
    await handlers._link_photo(svc, ME, pid, SimpleNamespace())          # не приём — нет
    assert repo.rows[pid].meal_id is None
    meal = SimpleNamespace(id=42)
    await handlers._link_photo(svc, ME, pid, MealLogged(meal=meal, remaining=None))
    assert repo.rows[pid].meal_id == 42


async def test_бланк_привязывается_к_сохранённому_замеру():
    """AC-334 в боте: снимок бланка едет в FSM и на «Сохранить» привязывается к замеру."""
    repo = InMemoryPhotoRepo()
    svc = PhotoService(repo, MemoryMedia())
    pid = await handlers._keep_photo(svc, ME, b"blank", "scan", _size(1280), None)
    scans = AsyncMock()
    scans.save.return_value = (replace(SCAN, id=7), False)
    scans.overview.return_value = SimpleNamespace(proposal=None)
    state = _State({"scan": SCAN, "date_state": "ok", "photo_id": pid})
    await handlers.on_scan_btn(_callback("scan:save"), ME, AsyncMock(), state, scans, svc)
    assert repo.rows[pid].scan_id == 7 and repo.rows[pid].meal_id is None
    assert state.cleared
