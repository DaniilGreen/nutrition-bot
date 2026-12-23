"""Вход для помощника на малинке по багрепортам (FR-26.2, D-119).

`docker exec -i <бот> python -m app.bugs`, на stdin JSON, на stdout одна строка JSON:
- `{"id": 42, "text": "Починил: …"}` — цитата репорта и эта строка уходят автору в чат бота,
  репорту ставится `resolved_at`. Уже отвеченный репорт — `already`, второго сообщения нет.
- `{"photo": 42}` — снимок из репорта в base64: токен бота наружу не уходит.

Сетевого входа нет намеренно, как у `app.intake`: кто может `docker exec`, тот и так root.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import sys
from datetime import UTC, datetime
from typing import Any

from app.infrastructure.db.repositories import SqlBugRepo

_PHOTO = re.compile(r"\[скриншот file_id=([\w-]+)\]")
_SERVICE = re.compile(r"\[(?:скриншот )?file_id=[^\]]*\]|🎤")
QUOTE = 90


def quote(note: str) -> str:
    """Чем человеку напомнить его репорт: начало его слов, без служебных меток."""
    said = " ".join(_SERVICE.sub(" ", note).split())
    return said if len(said) <= QUOTE else said[:QUOTE - 1].rstrip() + "…"


async def handle(repo: SqlBugRepo, bot: Any, req: dict[str, Any]) -> dict[str, Any]:
    """Отметка ставится в той же транзакции, что держит строку: не ушло сообщение — исключение,
    вызывающий откатит, и репорт останется открытым."""
    if "photo" in req:
        found = await repo.get(int(req["photo"]))
        m = _PHOTO.search(found.note) if found else None
        if m is None:
            return {"kind": "none"}
        buffer = await bot.download(m[1])
        return {"kind": "photo", "data": base64.b64encode(buffer.read()).decode()}
    text = str(req.get("text") or "").strip()
    if not text or len(text) > 1000:
        return {"kind": "error", "message": "пустой или слишком длинный ответ"}
    found = await repo.get(int(req["id"]), lock=True)
    if found is None:
        return {"kind": "error", "message": "репорта с таким номером нет"}
    if found.resolved_at is not None:
        return {"kind": "already"}
    await repo.resolve(found.id, datetime.now(UTC))
    await bot.send_message(
        found.telegram_id, f"🐛 «{quote(found.note)}»\n\n{text}", parse_mode=None
    )
    return {"kind": "sent"}


async def main() -> None:
    from aiogram import Bot

    from app.config import get_settings
    from app.container import Container
    from app.main_bot import telegram_session

    req = json.loads(sys.stdin.read() or "{}")
    settings = get_settings()
    container = Container.create(settings)
    bot = Bot(token=settings.bot_token, session=telegram_session())
    try:
        async with container.db.session_factory() as session:
            out = await handle(SqlBugRepo(session), bot, req)
            await session.commit()
    finally:
        await bot.session.close()
        await container.db.dispose()
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
