"""Вход для помощника на малинке (FR-52): фраза владельца → тот же `Assistant.process`, что у чата.

Запуск внутри контейнера бота: `docker exec -i <bot> python -m app.intake`, на stdin JSON,
на stdout одна строка JSON. Сетевого входа нет намеренно: API пускает только с подписью
Telegram (initData), а давать помощнику токен бота незачем. Кто может `docker exec`, тот и так root.

Пишем только владельцу (роль `owner`), не тому, кого назвал вызывающий. Черновик между вызовами
не хранится: ответ на уточнение приходит вместе с той же фразой, и разбор идёт заново.

Вход:  {"text": "...", "answer": null | "<вес порции или вариант>"}  или  {"undo": <meal_id>}
Выход: как у POST /api/meals (`logged`, `clarify`, `weight`, `unknown`), плюс `deleted` / `error`.
"""
from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from app.application.results import (
    ClarificationNeeded,
    MealLogged,
    VariantClarificationNeeded,
    WeightLogged,
)
from app.web.schemas import clarify_json, logged_json


def render(result: Any, tz: str) -> dict[str, Any]:
    if isinstance(result, MealLogged):
        return logged_json(result, tz)
    if isinstance(result, (ClarificationNeeded, VariantClarificationNeeded)):
        kind = "variant" if isinstance(result, VariantClarificationNeeded) else "portion"
        return clarify_json(result, "", kind)
    if isinstance(result, WeightLogged):
        return {"kind": "weight", "weight_kg": result.log.weight_kg, "delta_kg": result.delta_kg}
    say = getattr(result, "say", None) or getattr(result, "reason", None)
    return {"kind": "unknown", "message": say or "Не понял, что записать."}


async def handle(assistant: Any, owner: Any, req: dict[str, Any]) -> dict[str, Any]:
    """Одна просьба помощника. Без БД и сети: assistant и владелец приходят готовыми."""
    if owner is None:
        return {"kind": "error", "message": "владелец не найден"}
    if "undo" in req:
        gone = await assistant.delete_meal(owner, int(req["undo"]))
        return {"kind": "deleted" if gone.meal else "not_found", "id": int(req["undo"])}
    text = str(req.get("text") or "").strip()
    if not text or len(text) > 1000:
        return {"kind": "error", "message": "пустая или слишком длинная фраза"}
    result = await assistant.process(owner, text, input_type="text")
    answer = str(req.get("answer") or "").strip()
    if answer and isinstance(result, VariantClarificationNeeded):
        if answer not in result.options:
            return {"kind": "error", "message": "такого варианта не предлагали"}
        result = await assistant.resolve_clarification(
            owner, result.draft, result.item_index, answer, raw_input=text
        )
    elif answer and isinstance(result, ClarificationNeeded):
        result = await assistant.answer_portion(
            owner, result.draft, result.item_index, answer, raw_input=text
        )
    return render(result, owner.timezone)


async def main() -> None:
    from app.config import get_settings
    from app.container import Container

    req = json.loads(sys.stdin.read() or "{}")
    container = Container.create(get_settings())
    try:
        async with container.db.session_factory() as session:
            assistant, users = container.assistant_for(session)
            owners = [u for u in await users.list_active() if u.role == "owner"]
            try:
                out = await handle(assistant, owners[0] if len(owners) == 1 else None, req)
                await session.commit()
            except Exception:
                await session.rollback()
                raise
    finally:
        await container.db.dispose()
    print(json.dumps(out, ensure_ascii=False, default=str))


if __name__ == "__main__":
    asyncio.run(main())
