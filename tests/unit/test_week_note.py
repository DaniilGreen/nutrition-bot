"""Вывод недели (FR-53, D-114): сбор фактов, текст, воскресная отправка и кнопка.

Правило целиком — в `app.domain.week_note.demo()` (AC-355…359), оно гоняется своим тестом.
"""
from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.types import Message

from app.application.assistant import Assistant
from app.application.body_scans import BodyScanService
from app.application.entities import Meal, User, WeightLog
from app.application.stats_service import StatsService
from app.application.week_note import WeekNoteService
from app.application.weight_service import WeightService
from app.bot import handlers, reminders
from app.bot.formatters import _runs, format_week_note
from app.bot.keyboards import week_goal_keyboard
from app.domain.goals import Goal
from app.domain.value_objects import Macros
from tests.conftest import _FakeDb
from tests.fakes import (
    InMemoryBodyScanRepo,
    InMemoryMealRepo,
    InMemoryUserRepo,
    InMemoryWeightRepo,
)

CUT = Goal(2095, 164, 71, 200, "cut")
SUN = datetime(2026, 12, 20, 13, 5, tzinfo=UTC)   # воскресенье, 20:05 по Etc/GMT-7


class World:
    """Контейнер на фейках: часы двигаются, данные — на человека."""

    def __init__(self, now: datetime = SUN) -> None:
        self.now = now
        self.db = _FakeDb()
        self.users, self.meals = InMemoryUserRepo(), InMemoryMealRepo()
        self.weights, self.scans = InMemoryWeightRepo(), InMemoryBodyScanRepo()

    def clock(self) -> datetime:
        return self.now

    def body_scans_for(self, session: object) -> BodyScanService:
        stats = StatsService(self.meals, self.users, CUT, self.clock)
        return BodyScanService(self.scans, self.users, self.weights, stats, self.clock)

    def assistant_for(self, session: object) -> tuple[Assistant, InMemoryUserRepo]:
        stats = StatsService(self.meals, self.users, CUT, self.clock)
        return Assistant(  # type: ignore[arg-type]
            None, None, None, WeightService(self.weights, self.clock), stats,
            scans=self.body_scans_for(session)), self.users

    def week_note_for(self, session: object) -> WeekNoteService:
        return WeekNoteService(self.assistant_for(session)[0], self.users,
                               self.body_scans_for(session), self.clock)

    async def person(self, tg: int = 7, *, days: int = 60, kcal: float = 2090,
                     protein: float = 164, kg: float | None = 86.5,
                     feast: dict[date, float] | None = None) -> User:
        user = await self.users.get_or_create(
            telegram_id=tg, name="Д", locale="ru", timezone="Etc/GMT-7")
        self.users._goals[user.id] = CUT  # noqa: SLF001 — без записи в историю «сегодня»
        today = date(2026, 12, 20)
        for i in range(1, days + 1):
            d = today - timedelta(days=i)
            k = (feast or {}).get(d, kcal)
            await self.meals.add(Meal(
                user_id=user.id, eaten_at=datetime(d.year, d.month, d.day, 5, tzinfo=UTC),
                input_type="text", raw_input="еда", source_confidence=1.0,
                totals=Macros(k, protein, 60, 200), items=[]))
        if kg is not None:
            for i in range(0, 60, 3):
                await self.weights.add(WeightLog(
                    user_id=user.id, measured_at=self.now - timedelta(days=i, hours=10),
                    weight_kg=kg))
        return user


class Bot:
    def __init__(self, broken: tuple[int, ...] = ()) -> None:
        self.sent: list[tuple[int, str, object]] = []
        self.broken = broken

    async def send_message(self, chat_id: int, text: str, **kw: object) -> None:
        if chat_id in self.broken:
            raise OSError("сеть")
        self.sent.append((chat_id, text, kw.get("reply_markup")))


def _plain(html: str) -> str:
    return re.sub(r"<[^>]+>", "", html).replace("\u202f", " ")


async def _tick(w: World, bot: Bot) -> None:
    await reminders._tick(bot, w, 23, 59, {})  # type: ignore[arg-type]  # noqa: SLF001


async def test_снизить_цель_текст_и_кнопка() -> None:
    """AC-356 сквозь сервис: вес стоит при 2090 ккал → расход ≈ 2090, цель на 200 ниже."""
    w = World()
    user = await w.person()
    note = await w.week_note_for(None).build(user)
    assert note is not None and note.verdict == "lower", note
    assert (note.facts.start, note.facts.end) == (date(2026, 12, 13), date(2026, 12, 19))
    assert (note.facts.full_days, note.facts.kcal, note.facts.weighins) == (7, 2090, 3)
    text = _plain(format_week_note(note))
    assert text.startswith("🧭 Неделя 13–19.12: пора снизить цель")
    assert "В день 2 090 ккал при цели 2 095, белок 164 из 164 г." in text
    assert "Вес 86,5 кг, две недели до того 86,5." in text
    assert "Цель 2 095 → 1 899 ккал: меньше углеводов" in text
    assert text.endswith("На неделю: ничего нового, продолжай так же.")
    button = week_goal_keyboard(note).inline_keyboard[0][0]  # type: ignore[union-attr]
    assert button.text == "✅ Поставить 1\u202f899"   # 1900 в целых граммах — 1899
    assert button.callback_data == "wkgoal:2095:1899:cut"
    # число на кнопке — то, что встанет после нажатия
    assert await _press(w, user, button.callback_data) == "Готово"
    assert (await w.users.get_goal(user.id)).daily_kcal == 1899  # type: ignore[union-attr]


async def test_праздник_оставляет_цель_без_кнопки() -> None:
    """AC-355, AC-357: +3956 ккал за 9–11.12 — причина названа, кнопки нет, дело — белок."""
    w = World()
    big = {date(2026, 12, 9): 3500.0, date(2026, 12, 10): 3400.0, date(2026, 12, 11): 3341.0}
    note = await w.week_note_for(None).build(await w.person(protein=153, feast=big))
    assert note is not None and (note.verdict, note.reason) == ("keep", "feast"), note
    text = _plain(format_week_note(note))
    assert "цель не меняй" in text and "скорее из-за 9–11.12: тогда вышло +3 956 ккал" in text
    assert text.endswith("На неделю: плюс 10 г белка в день.")
    assert week_goal_keyboard(note) is None


def test_дни_праздника_отрезками() -> None:
    d = date(2026, 12, 9)
    assert _runs([d, d + timedelta(days=2)]) == "9.12 и 11.12"
    assert _runs([d, d + timedelta(days=1), d + timedelta(days=6)]) == "9–10.12 и 15.12"
    assert _runs([date(2026, 12, 31), date(2027, 1, 1)]) == "31.12–1.01"


async def test_без_взвешиваний_вывод_по_еде() -> None:
    """AC-359: весов нет — цель не трогаем, строки «Вес» нет, дело — взвеситься."""
    w = World()
    note = await w.week_note_for(None).build(await w.person(kg=None))
    assert note is not None and note.reason == "few_weighins"
    text = _plain(format_week_note(note))
    assert "\nВес" not in text and "взвешиваний мало" in text and "взвесься два раза" in text


async def test_правка_цели_на_пару_ккал_не_смена() -> None:
    """История целей полна правок 2096 → 2095: срок цели они не обнуляют."""
    w = World()
    user = await w.person()
    w.users.history[user.id] = [
        (SUN - timedelta(days=90), 2280.0, "manual"), (SUN - timedelta(days=60), 2096.0, "manual"),
        (SUN - timedelta(days=2), 2095.0, "manual")]
    facts = await w.week_note_for(None).facts(user)
    assert facts is not None and facts.goal_age_days == 60
    # AC-363: единственная запись истории — с неё цель и действует
    w.users.history[user.id] = [(SUN - timedelta(days=3), 2095.0, "manual")]
    facts = await w.week_note_for(None).facts(user)
    assert facts is not None and facts.goal_age_days == 3


async def test_одно_взвешивание_за_неделю_цель_не_предлагаем() -> None:
    """AC-363: всё за снижение, но за 7 дней на весах были раз — просим взвеситься."""
    w = World()
    user = await w.person()
    week_ago = SUN - timedelta(days=7)
    w.weights._logs = [x for x in w.weights._logs  # noqa: SLF001
                       if x.measured_at <= week_ago or x.measured_at >= SUN - timedelta(days=1)]
    note = await w.week_note_for(None).build(user)
    assert note is not None and note.facts.weighins == 1
    assert (note.verdict, note.reason, note.tip) == ("keep", "few_weighins", "weigh"), note
    assert week_goal_keyboard(note) is None


async def test_одно_сообщение_в_воскресенье() -> None:
    """AC-360: повтор тика и рестарт — одно сообщение; отметка в базе стоит до отправки."""
    w, bot = World(), Bot()
    await w.person()
    await _tick(w, bot)
    await _tick(w, bot)
    assert [c for c, *_ in bot.sent] == [7]
    w.now = SUN + timedelta(days=7)
    await _tick(w, bot)          # дневник за новую неделю пуст — молчим
    assert len(bot.sent) == 1


@pytest.mark.parametrize("now", [SUN - timedelta(days=1), SUN - timedelta(hours=1),
                                 SUN + timedelta(days=1)])
async def test_не_воскресенье_или_рано(now: datetime) -> None:
    w, bot = World(now), Bot()
    await w.person()
    await _tick(w, bot)
    assert bot.sent == []


async def test_дневник_не_ведут_молчим() -> None:
    w, bot = World(), Bot()
    await w.person(days=3)
    await _tick(w, bot)
    assert bot.sent == []


async def test_сбой_отправки_не_повторяется_и_не_мешает_другим() -> None:
    w, bot = World(), Bot(broken=(7,))
    await w.person(7)
    await w.person(8)
    await _tick(w, bot)
    await _tick(w, bot)
    assert [c for c, *_ in bot.sent] == [8]
    assert w.db.session.rollbacks == 1


async def _press(w: World, user: User, data: str) -> str:
    message = AsyncMock(spec=Message)
    message.edit_reply_markup, message.answer = AsyncMock(), AsyncMock()
    cb = SimpleNamespace(data=data, answer=AsyncMock(), message=message)
    await handlers.on_week_goal(cb, user, w.db.session, w)  # type: ignore[arg-type]
    message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)
    return cb.answer.await_args.args[0]


async def test_кнопка_ставит_цель_один_раз() -> None:
    """AC-361: белок и жир те же, источник `week`; повтор и чужие числа цель не трогают."""
    w = World()
    user = await w.person()
    assert await _press(w, user, "wkgoal:2095:1899:cut") == "Готово"
    goal = await w.users.get_goal(user.id)
    assert goal is not None and abs(goal.daily_kcal - 1900) <= 4
    assert (goal.protein_g, goal.fat_g, goal.target) == (164, 71, "cut")
    assert w.users.history[user.id][-1][2] == "week" and w.db.session.commits == 1
    was = round(goal.daily_kcal)
    for bad in ("wkgoal:2095:1900:cut", f"wkgoal:{was}:900:cut", f"wkgoal:{was}:5000:cut",
                f"wkgoal:{was}:1950:bulk", f"wkgoal:{was}:x:cut", "wkgoal:1"):
        assert "устарела" in await _press(w, user, bad), bad
    assert await w.users.get_goal(user.id) == goal
    assert await _press(w, user, f"wkgoal:{was}:2100:maintain") == "Готово"
    after = await w.users.get_goal(user.id)
    assert after is not None and after.target == "maintain"
    # пол 1200 в целых граммах выходит 1198 — такая кнопка тоже наша
    w.users._goals[user.id] = Goal(1398, 101, 50, 136, "cut")  # noqa: SLF001
    assert await _press(w, user, "wkgoal:1398:1198:cut") == "Готово"
