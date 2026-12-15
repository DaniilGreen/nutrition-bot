"""Прогрев часового кэша разбора (D-99): чтение кэша продлевает его на час и стоит в 40 раз
дешевле новой записи, поэтому не даём ему остыть между записями еды."""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from app.infrastructure.db.models import LlmSpendORM
from app.infrastructure.db.repositories import SqlProductRepo
from app.infrastructure.spend_meter import SpendMeter

log = logging.getLogger(__name__)

PURPOSE = "nlu_warm"
EVERY = timedelta(minutes=50)  # 10 мин запаса до часа: тик раз в минуту и повтор после сбоя
TTL = timedelta(hours=1)
# Запись префикса ≈ 40 чтений; 40 прогревов по 50 мин — 33 ч. Дольше молчат — греть дороже.
IDLE = timedelta(hours=33)


def due(real: datetime | None, warmed: datetime | None, now: datetime) -> bool:
    """`real` — последний разбор сообщения человека, `warmed` — последний прогрев."""
    if real is None or now - real > IDLE:
        return False
    since = now - max(real, warmed or real)
    return EVERY <= since < TTL  # старше часа — кэш остыл, его запишет первое сообщение


async def tick(nlu: Any, sessions: Any, now: datetime) -> None:
    last = func.max(LlmSpendORM.created_at)
    async with sessions() as session:
        real, warmed = (await session.execute(select(
            last.filter(LlmSpendORM.purpose == "nlu"),
            last.filter(LlmSpendORM.purpose == PURPOSE),
        ))).one()
        if not due(real, warmed, now):
            return
        keys = await SqlProductRepo(session).all_keys()
    await nlu.warm(keys, SpendMeter(sessions, PURPOSE))


async def run_warm_loop(nlu: Any, sessions: Any) -> None:
    while True:
        try:
            await tick(nlu, sessions, datetime.now(UTC))
        except Exception:  # noqa: BLE001 — не прогрели: следующая запись просто дороже
            log.warning("прогрев кэша разбора не удался", exc_info=True)
        await asyncio.sleep(60)
