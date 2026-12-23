"""Use-case: новые «Итоги» — итог периода и «Проверь записи» (D-108).

Считает домен (`period`, `categories`, `checks`, `maintenance`); здесь — сбор данных одним
проходом: приёмы за два периода, цели по дням, взвешивания, поддержание. Один запрос на экран,
а не восемь, как у прежних «Итогов» (MA-INV-32: экран не мигает по частям).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from app.application.assistant import Assistant
from app.application.entities import Meal, User, WeightLog
from app.application.ports import ProductRepo, UserRepo
from app.application.stats_service import _require_id
from app.clock import Clock, utcnow
from app.domain import checks as chk
from app.domain import period as per
from app.domain import weight_line as wl
from app.domain.categories import KEYS, classify
from app.domain.maintenance import MORNING_BEFORE, Maintenance
from app.domain.prefs import day_start
from app.domain.timeframe import local_date
from app.domain.zones import Zones
from app.domain.zones import zones as day_zones

CHECK_DAYS = 30
EXAMPLES = 4
VERDICTS = ("ok", "fixed")


@dataclass(frozen=True)
class Category:
    key: str
    kcal: float
    days: int
    examples: list[str]


@dataclass(frozen=True)
class PeriodReport:
    days: int
    zones: Zones
    goal_kcal: float
    goal_protein: float
    target: str
    maintenance: Maintenance | None
    now: per.Summary
    before: per.Summary
    total_kcal: float
    categories: list[Category]
    sober_days: int
    checks: list[chk.Check]
    daily: list[per.Day]
    # Находки тех же суток, что и период: «Точность» делит их на ккал периода (AC-345).
    period_checks: list[chk.Check] = field(default_factory=list)
    # D-113: линия тренда веса по всей истории и последнее взвешивание как записано.
    line: list[wl.Point] = field(default_factory=list)
    last_weight: WeightLog | None = None
    weighins: int = 0                    # дней со взвешиванием с начала периода по сегодня


def _views(meals: list[Meal], names: dict[int, str]) -> list[chk.MealView]:
    return [
        chk.MealView(
            m.id or 0, m.eaten_at, m.input_type, m.raw_input,
            [chk.Item(i.id, i.name_snapshot, i.grams or 0.0, i.macros.kcal,
                      names.get(i.product_id or 0, "")) for i in m.items],
        )
        for m in meals
    ]


def _categories(meals: list[Meal], tz: str, start_h: int) -> tuple[list[Category], int]:
    kcal = {k: 0.0 for k in KEYS}
    days: dict[str, set[date]] = {k: set() for k in KEYS}
    names: dict[str, dict[str, float]] = {k: {} for k in KEYS}
    for m in meals:
        d = local_date(m.eaten_at, tz, start_h)
        for i in m.items:
            c = classify(i.name_snapshot, m.input_type)
            if c == "other" or i.macros.kcal <= 0:
                continue
            kcal[c] += i.macros.kcal
            days[c].add(d)
            short = i.name_snapshot.split(" · ")[0].split(" (")[0].strip().lower()
            short = short if len(short) <= 28 else short[:27].rstrip() + "…"
            names[c][short] = names[c].get(short, 0.0) + i.macros.kcal
    out = [
        Category(k, round(kcal[k]), len(days[k]),
                 [n for n, _ in sorted(names[k].items(), key=lambda x: -x[1])[:EXAMPLES]])
        for k in KEYS
    ]
    return out, len(days["alcohol"])


class PeriodService:
    def __init__(
        self, assistant: Assistant, users: UserRepo, products: ProductRepo, clock: Clock = utcnow
    ) -> None:
        self._a = assistant
        self._users = users
        self._products = products
        self._clock = clock

    def _yesterday(self, user: User) -> date:
        today = local_date(self._clock(), user.timezone, day_start(user.ui_prefs))
        return today - timedelta(days=1)

    async def _days(self, user: User, first: date, last: date, meals: list[Meal]) -> list[per.Day]:
        start_h = day_start(user.ui_prefs)
        span = [first + timedelta(days=i) for i in range((last - first).days + 1)]
        goals = await self._a.goals_by_day(user, span)
        acc: dict[date, list[float]] = {d: [0.0, 0.0, 0] for d in span}
        for m in meals:
            d = local_date(m.eaten_at, user.timezone, start_h)
            if d in acc:
                acc[d][0] += m.totals.kcal
                acc[d][1] += m.totals.protein
                acc[d][2] += 1
        return [per.Day(d, acc[d][0], acc[d][1], int(acc[d][2]), goals.get(d, 0.0)) for d in span]

    async def _checks(self, user: User, meals: list[Meal]) -> list[chk.Check]:
        ids = sorted({i.product_id for m in meals for i in m.items if i.product_id})
        names = await self._products.names(ids)
        marks = await self._users.check_marks(_require_id(user))
        return [c for c in chk.find(_views(meals, names)) if c.key not in marks]

    async def report(self, user: User, days: int) -> PeriodReport | None:
        """Итог `days` полных суток, кончая вчера, и такой же период до него. None — цели нет."""
        end = self._yesterday(user)
        start = end - timedelta(days=days - 1)
        prev = start - timedelta(days=days)
        goal = await self._a.current_goal(user)
        m = await self._a.maintenance(user)
        z = (day_zones(goal.daily_kcal, goal.target) if m is None
             else day_zones(goal.daily_kcal, goal.target, m.kcal, m.source, m.diverged))
        if z is None:
            return None
        meals = await self._a.meals_by_days(user, prev, end)
        start_h = day_start(user.ui_prefs)
        cur = [x for x in meals if local_date(x.eaten_at, user.timezone, start_h) >= start]
        daily = await self._days(user, prev, end, meals)
        line, logs = await self.weight_line(user)
        weights = [(local_date(w.measured_at, user.timezone, start_h), w.weight_kg) for w in logs]
        weighed = {d for d, _ in weights if d >= start}
        now = per.summarize(daily[days:], z, weights)
        before = per.summarize(daily[:days], z, weights)
        cats, alcohol_days = _categories(cur, user.timezone, start_h)
        return PeriodReport(
            days=days, zones=z, goal_kcal=goal.daily_kcal, goal_protein=goal.protein_g,
            target=z.target, maintenance=m, now=now, before=before,
            total_kcal=round(sum(x.totals.kcal for x in cur)), categories=cats,
            # Тот же список, что у экрана «Проверь записи»: 30 дней по сегодня при любом периоде.
            sober_days=days - alcohol_days, checks=await self.checks(user),
            daily=daily[days:], period_checks=await self._checks(user, cur),
            line=line, last_weight=logs[-1] if logs else None, weighins=len(weighed),
        )

    async def weight_line(
        self, user: User, limit: int = 400
    ) -> tuple[list[wl.Point], list[WeightLog]]:
        """Линия тренда веса (D-113) и взвешивания старые → новые. Утро — как у тренда для
        поддержания (D-112): от начала суток до 12:00 по местному времени."""
        logs = sorted((await self._a.weight_trend(user, limit)).logs, key=lambda x: x.measured_at)
        start_h = day_start(user.ui_prefs)
        tz = ZoneInfo(user.timezone)
        pts = [(local_date(x.measured_at, user.timezone, start_h), x.weight_kg,
                start_h <= x.measured_at.astimezone(tz).hour < MORNING_BEFORE) for x in logs]
        return wl.line(wl.day_values(pts)), logs

    def today(self, user: User) -> date:
        return self._yesterday(user) + timedelta(days=1)

    async def checks(self, user: User, days: int = CHECK_DAYS) -> list[chk.Check]:
        end = self._yesterday(user) + timedelta(days=1)   # сегодняшние записи тоже проверяем
        meals = await self._a.meals_by_days(user, end - timedelta(days=days), end)
        return await self._checks(user, meals)

    async def mark(self, user: User, key: str, verdict: str) -> None:
        await self._users.mark_check(_require_id(user), key, verdict)

    async def fix(self, user: User, key: str) -> chk.Check | None:
        """«Поправить» одним нажатием: только вес позиции (правило grams). Правка — та же, что
        руками (`adjust_item`): снапшот масштабируется, история не плывёт (INV-3)."""
        found = next((c for c in await self.checks(user) if c.key == key), None)
        if found is None or found.fix_grams is None or found.item_id is None:
            return None
        changed = await self._a.adjust_item(
            user, found.meal_id, found.item_id, found.fix_grams, how="check"  # вес — от бота
        )
        if changed is None:
            return None
        await self.mark(user, key, "fixed")
        return found
