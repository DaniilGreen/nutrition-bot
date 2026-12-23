"""Слово «баг» — репорт (FR-26.1, AC-381, AC-382) и ответ автору (FR-26.2, AC-383), D-119.

Держим: сообщения идут через настоящий роутер — так видно, что «баг …» перехватывается раньше
разбора еды и вопросов бота, а чужое «баг …» и «багет» проходят мимо.
"""
from __future__ import annotations

import base64
import io
from datetime import UTC, datetime
from types import SimpleNamespace as NS
from typing import Any

import pytest
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Chat, Message, PhotoSize, Update, Voice
from aiogram.types import User as TgUser

from app import bugs
from app.bot import handlers
from app.bot.keyboards import meal_actions_keyboard
from app.bot.states import MealStates
from app.domain.bug_words import bug_text

TG = 100


class _Assistant:
    """Только то, до чего доходит «баг …»: разбор еды отмечаем и дальше не идём."""

    def __init__(self, said: str = "") -> None:
        self.reports: list[tuple[str, int | None]] = []
        self.parsed: list[str] = []
        self.said = said

    async def report_bug(self, user: Any, note: str, *, meal_id: int | None = None) -> None:
        self.reports.append((note, meal_id))

    async def transcribe(self, audio: bytes, filename: str) -> str:
        return self.said

    async def process(self, user: Any, text: str, **_: Any) -> Any:
        self.parsed.append(text)
        raise _Stop

    async def read_photo(self, *_: Any, **__: Any) -> Any:
        self.parsed.append("фото")
        raise _Stop


class _Stop(Exception):
    """Дошло до разбора еды."""


class _Bot(Bot):
    def __init__(self) -> None:
        super().__init__("1:x")
        self.said: list[str] = []

    async def __call__(self, method: Any, request_timeout: int | None = None) -> Any:
        if (text := getattr(method, "text", None)):
            self.said.append(text)
        return NS(message_id=1)

    async def download(self, *_: Any, **__: Any) -> io.BytesIO:
        return io.BytesIO(b"audio")


@pytest.fixture
def feed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(handlers, "get_settings", lambda: NS(bug_users=f"owner,{TG + 1}"))
    storage, bot = MemoryStorage(), _Bot()

    async def run(assistant: _Assistant, *, tg: int = TG, role: str = "owner",
                  state: Any = None, **msg: Any) -> tuple[list[str], str | None]:
        key = StorageKey(bot_id=bot.id, chat_id=tg, user_id=tg)
        await storage.set_state(key, state)
        dp = Dispatcher(storage=storage)
        handlers.router._parent_router = None
        dp.include_router(handlers.router)

        async def services(handler: Any, event: Any, data: dict[str, Any]) -> Any:
            async def commit() -> None: ...
            data |= {"app_user": NS(id=1, telegram_id=tg, role=role, ui_prefs={}),
                     "assistant": assistant, "session": NS(commit=commit),
                     "scans": None, "photos": None}
            return await handler(event, data)

        dp.message.middleware(services)
        message = Message(message_id=5, date=datetime.now(UTC), chat=Chat(id=tg, type="private"),
                          from_user=TgUser(id=tg, is_bot=False, first_name="t"), **msg)
        bot.said.clear()
        try:
            await dp.feed_update(bot, Update(update_id=1, message=message))
        except _Stop:
            pass
        return list(bot.said), await storage.get_state(key)

    return run


@pytest.mark.parametrize("text", [
    "баг: молоко 100 г записал как 2 г", "Это баг, конфета одна, а не две",
    "багрепорт ✅ Записал · 12:21", "🐛 баг-репорт — записал на сегодня",
])
async def test_ac381_репорт_по_первому_слову(feed, text: str) -> None:
    a = _Assistant()
    said, _ = await feed(a, text=text)
    assert a.reports == [(text, None)] and not a.parsed
    assert "напишу сюда" in said[-1]


@pytest.mark.parametrize("text", ["багет с сыром", "у меня баг", "багажник"])
async def test_ac381_еда_остаётся_едой(feed, text: str) -> None:
    a = _Assistant()
    await feed(a, text=text)
    assert not a.reports and a.parsed == [text]


async def test_ac382_второй_участник_да_остальные_нет(feed) -> None:
    a = _Assistant()
    await feed(a, tg=TG + 1, role="user", text="баг, не тот день")
    assert a.reports and not a.parsed
    b = _Assistant()
    await feed(b, tg=TG + 2, role="user", text="баг, не тот день")
    assert not b.reports and b.parsed == ["баг, не тот день"]


async def test_ac382_голос_и_снимок(feed) -> None:
    a = _Assistant("Баг, записал две граммы")
    said, _ = await feed(a, voice=Voice(file_id="v1", file_unique_id="u", duration=2))
    assert a.reports == [("🎤 Баг, записал две граммы\n[file_id=v1]", None)] and not a.parsed
    assert "Распознал" in said[0]
    photo = [PhotoSize(file_id="p1", file_unique_id="u", width=90, height=90)]
    b = _Assistant()
    await feed(b, photo=photo, caption="баг: вот что показал")
    assert b.reports == [("баг: вот что показал\n[скриншот file_id=p1]", None)] and not b.parsed
    c = _Assistant()
    await feed(c, photo=photo, caption="багет")
    assert not c.reports and c.parsed == ["фото"]


async def test_ac382_открытый_вопрос_остаётся(feed) -> None:
    a = _Assistant()
    _, state = await feed(a, state=MealStates.awaiting_item_grams, text="баг, спросил дважды")
    assert a.reports and state == MealStates.awaiting_item_grams.state
    # после «🐛 Баг» текст — описание, даже если начат тем же словом: одно сообщение, один репорт
    b = _Assistant()
    _, state = await feed(b, state=MealStates.awaiting_bug, text="баг, не тот день")
    assert len(b.reports) == 1 and state is None


async def test_ac382_одно_слово_спрашивает(feed) -> None:
    a = _Assistant()
    said, state = await feed(a, text="Баг")
    assert not a.reports and state == MealStates.awaiting_bug.state and "Опиши" in said[-1]


async def test_ac382_ответ_на_карточку(feed) -> None:
    a = _Assistant()
    card = Message(message_id=4, date=datetime.now(UTC), chat=Chat(id=TG, type="private"),
                   text="✅ Записал", reply_markup=meal_actions_keyboard(NS(id=77, items=[])))
    await feed(a, text="баг, это не 2 г", reply_to_message=card)
    assert a.reports == [("баг, это не 2 г", 77)]


class _Repo:
    def __init__(self, note: str, resolved: datetime | None = None) -> None:
        self.row = NS(id=42, telegram_id=TG, note=note, resolved_at=resolved)

    async def get(self, bug_id: int, *, lock: bool = False) -> Any:
        return self.row if bug_id == 42 else None

    async def resolve(self, bug_id: int, at: datetime) -> None:
        self.row.resolved_at = at


async def test_ac383_ответ_автору_один_раз() -> None:
    sent: list[tuple[int, str]] = []

    class B:
        async def send_message(self, chat: int, text: str, **kw: Any) -> None:
            assert kw["parse_mode"] is None, "слова репорта — не разметка"
            sent.append((chat, text))

    repo = _Repo("🎤 Баг, молоко <2 г>\n[file_id=v1]")
    out = await bugs.handle(repo, B(), {"id": 42, "text": "Починил: теперь 100 г."})
    assert out == {"kind": "sent"} and repo.row.resolved_at is not None
    assert sent == [(TG, "🐛 «Баг, молоко <2 г>»\n\nПочинил: теперь 100 г.")]
    assert (await bugs.handle(repo, B(), {"id": 42, "text": "ещё"}))["kind"] == "already"
    assert len(sent) == 1
    assert (await bugs.handle(repo, B(), {"id": 42, "text": " "}))["kind"] == "error"
    assert (await bugs.handle(repo, B(), {"id": 7, "text": "x"}))["kind"] == "error"
    assert len(bugs.quote("слово " * 60)) <= bugs.QUOTE


async def test_ac383_не_ушло_значит_не_закрыт() -> None:
    class B:
        async def send_message(self, *_: Any, **__: Any) -> None:
            raise OSError("нет сети")

    with pytest.raises(OSError):  # main не дойдёт до commit — отметка откатится
        await bugs.handle(_Repo("баг"), B(), {"id": 42, "text": "Починил."})


async def test_fr26_2_снимок_из_репорта() -> None:
    class B:
        async def download(self, file_id: str) -> io.BytesIO:
            return io.BytesIO(file_id.encode())

    got = await bugs.handle(_Repo("баг\n[скриншот file_id=AgAC-x_1]"), B(), {"photo": 42})
    assert base64.b64decode(got["data"]) == b"AgAC-x_1"
    assert (await bugs.handle(_Repo("баг"), B(), {"photo": 42})) == {"kind": "none"}


def test_bug_text_none() -> None:
    assert bug_text(None) is None
