"""Вход для помощника на малинке (FR-52): фраза владельца уходит в его же чат с этим ботом.

Запуск внутри контейнера бота: `docker exec -i <bot> python -m app.intake`, на stdin
`{"text": "..."}`, на stdout одна строка JSON. Фраза ложится в очередь (`app.bot.relay`),
а процесс бота прогоняет её через свой диспетчер как сообщение владельца: тот же
`Assistant.process`, карточка «Записал», правка ответом и уточнения в этом чате.

Сетевого входа нет намеренно: API пускает только с initData, а давать помощнику токен бота
незачем. Кто может `docker exec`, тот и так root. Пишем только владельцу (роль `owner`).

Выход: `taken` — бот забрал фразу; `queued` — лежит, но бот не забрал за WAIT секунд
(не запущен?); `error` — пустая фраза или владелец не найден.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

from app.bot import relay

WAIT = 8.0


def handle(
    owner: int | None, req: dict[str, Any], queue: Path = relay.QUEUE, wait: float = WAIT
) -> dict[str, Any]:
    if not owner:
        return {"kind": "error", "message": "владелец не найден"}
    text = str(req.get("text") or "").strip()
    if not text or len(text) > 1000:
        return {"kind": "error", "message": "пустая или слишком длинная фраза"}
    f = relay.put(text, owner, queue)
    end = time.monotonic() + wait
    while f.exists() and time.monotonic() < end:
        time.sleep(0.2)
    return {"kind": "queued" if f.exists() else "taken"}


async def owner_id() -> int | None:
    """Telegram id единственного владельца или None: двоих не угадываем."""
    from app.config import get_settings
    from app.container import Container

    container = Container.create(get_settings())
    try:
        async with container.db.session_factory() as session:
            _, users = container.assistant_for(session)
            owners = [u for u in await users.list_active() if u.role == "owner"]
    finally:
        await container.db.dispose()
    return owners[0].telegram_id if len(owners) == 1 else None


def main() -> None:
    req = json.loads(sys.stdin.read() or "{}")
    print(json.dumps(handle(asyncio.run(owner_id()), req), ensure_ascii=False))


if __name__ == "__main__":
    main()
