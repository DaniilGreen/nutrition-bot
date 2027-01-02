"""Фраза с малинки (FR-52): очередь в контейнере, бот прогоняет её как сообщение владельца."""
from __future__ import annotations

import asyncio
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any

from app import intake
from app.bot import relay

OWNER = 351362942


def test_фраза_ложится_и_забирается_по_порядку(tmp_path: Path) -> None:
    relay.put("гречка 200 г", OWNER, tmp_path)
    relay.put("кофе с молоком", OWNER, tmp_path)
    got = relay.take(tmp_path)
    assert [g["text"] for g in got] == ["гречка 200 г", "кофе с молоком"] and got[0]["tg"] == OWNER
    assert relay.take(tmp_path) == [], "дважды не выполняем"


def test_старое_и_битое_не_берём(tmp_path: Path) -> None:
    relay.put("кофе", OWNER, tmp_path)
    (tmp_path / "1.json").write_text("{не json")
    assert relay.take(tmp_path, now=time.time() + relay.STALE + 1) == []
    assert list(tmp_path.glob("*.json")) == []


def test_вход_ждёт_бота(tmp_path: Path) -> None:
    assert intake.handle(OWNER, {"text": "кофе"}, tmp_path, wait=0)["kind"] == "queued"
    relay.take(tmp_path)
    picker = threading.Timer(0.3, relay.take, args=(tmp_path,))
    picker.start()
    assert intake.handle(OWNER, {"text": "кофе"}, tmp_path, wait=3)["kind"] == "taken"
    no_owner = intake.handle(None, {"text": "кофе"}, tmp_path)
    assert no_owner["kind"] == "error", "без владельца не пишем"
    assert intake.handle(OWNER, {"text": " "}, tmp_path)["kind"] == "error"


def test_бот_прогоняет_фразу_как_сообщение_владельца() -> None:
    sent: list[Any] = []

    class Bot:
        async def send_message(self, chat_id: int, text: str, **kw: Any) -> Any:
            assert kw["disable_notification"], "звук только у карточки"
            sent.append((chat_id, text))
            return NS(message_id=77)

    class Dp:
        async def feed_update(self, bot: Any, update: Any) -> None:
            sent.append(update.message)

    asyncio.run(relay.deliver(Bot(), Dp(), {"text": "гречка 200 г", "tg": OWNER}))
    assert sent[0] == (OWNER, "С малинки: гречка 200 г")
    m = sent[1]
    assert m.text == "гречка 200 г" and m.from_user.id == OWNER
    assert m.chat.id == OWNER and m.message_id == 77


def test_вход_не_грузит_aiogram() -> None:
    """Вход запускается заново на каждую фразу: aiogram добавлял ~4 с ожидания."""
    code = "import sys, app.intake, app.config, app.container; sys.exit('aiogram' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], timeout=60).returncode == 0
