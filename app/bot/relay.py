"""Фраза с малинки как сообщение владельца в этом чате (FR-52).

Помощник @MalinkaPi5_bot кладёт фразу через `python -m app.intake` в папку QUEUE внутри
контейнера. Бот забирает её здесь и прогоняет через свой же диспетчер, как будто владелец
написал её сам: тот же обработчик, карточка, правка и уточнения в этом чате. Сначала в чат
уходит строка «С малинки: …» — видно, что услышано (как транскрипт голоса), и у сообщения
есть настоящий id для ответов обработчика.

Писать в QUEUE может только тот, кто может `docker exec`, а это и так root.
Старше STALE не берём: фраза, пролежавшая 10 минут, уже не то, что человек имеет в виду.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

QUEUE = Path(os.environ.get("INTAKE_QUEUE", "/tmp/intake"))
STALE = 600
EVERY = 1.0


def put(text: str, telegram_id: int, queue: Path = QUEUE) -> Path:
    """Положить фразу (вызывает app.intake). Атомарно: бот не прочтёт половину файла."""
    queue.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = f"{time.time_ns()}.json"
    tmp = queue / f".{name}"
    item = {"text": text, "tg": telegram_id, "at": time.time()}
    tmp.write_text(json.dumps(item, ensure_ascii=False))
    tmp.rename(queue / name)
    return queue / name


def take(queue: Path = QUEUE, now: float | None = None) -> list[dict[str, Any]]:
    """Забрать всё, что лежит, по порядку; файлы удаляются сразу, чтобы не выполнить дважды."""
    if not queue.is_dir():
        return []
    now = time.time() if now is None else now
    out = []
    for f in sorted(queue.glob("[0-9]*.json")):
        try:
            item = json.loads(f.read_text())
        except (OSError, ValueError):
            item = None
        f.unlink(missing_ok=True)
        if item and str(item.get("text") or "").strip() and int(item.get("tg") or 0) \
                and now - float(item.get("at") or 0) < STALE:
            out.append(item)
    return out


async def deliver(bot: Any, dispatcher: Any, item: dict[str, Any]) -> None:
    # Здесь, а не вверху: этот модуль грузит и `app.intake`, а aiogram стоил бы ему ~4 с на фразу.
    from aiogram.types import Chat, Message, Update, User

    text, tg = str(item["text"]).strip()[:1000], int(item["tg"])
    # Без звука: о записи сообщает карточка следом, второе уведомление лишнее.
    shown = await bot.send_message(
        tg, f"С малинки: {text}", parse_mode=None, disable_notification=True
    )
    message = Message(
        message_id=shown.message_id, date=datetime.now(UTC),
        chat=Chat(id=tg, type="private"),
        from_user=User(id=tg, is_bot=False, first_name="owner", language_code="ru"),
        text=text,
    ).as_(bot)
    await dispatcher.feed_update(bot, Update(update_id=0, message=message).as_(bot))


async def relay_loop(bot: Any, dispatcher: Any) -> None:
    """Фоном рядом с поллингом. Сбой одной фразы не останавливает приём следующих."""
    while True:
        for item in take():
            try:
                await deliver(bot, dispatcher, item)
            except Exception:
                log.exception("фраза с малинки не обработана")
        await asyncio.sleep(EVERY)
