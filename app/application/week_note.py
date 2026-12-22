"""Use-case: вывод недели (FR-53). Собирает факты, решает домен `week_note`."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from app.application.assistant import Assistant
from app.application.body_scans import BodyScanService
from app.application.entities import User
from app.application.ports import UserRepo
from app.application.stats_service import _require_id
from app.clock import Clock, utcnow
from app.domain import week_note as wn
from app.domain.energy import FULL_DAY_SHARE
from app.domain.goals import TARGET_FACTORS, Goal, set_kcal
from app.domain.maintenance import MORNING_BEFORE
from app.domain.prefs import day_start, sanitize
from app.domain.timeframe import local_date
from app.domain.weight_line import day_values

WEIGHT_BEFORE_DAYS = 14


def _mean(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 1) if xs else None


class WeekNoteService:
    def __init__(
        self, assistant: Assistant, users: UserRepo, scans: BodyScanService, clock: Clock = utcnow
    ) -> None:
        self._a = assistant
        self._users = users
        self._scans = scans
        self._clock = clock

    async def build(self, user: User) -> wn.Note | None:
        facts = await self.facts(user)
        return wn.decide(facts) if facts is not None else None

    async def facts(self, user: User) -> wn.Facts | None:
        """None — полных дней мало: дальше базу не дёргаем, сообщения всё равно не будет."""
        start_h = day_start(user.ui_prefs)
        today = local_date(self._clock(), user.timezone, start_h)
        end = today - timedelta(days=1)
        start = end - timedelta(days=wn.DAYS - 1)
        span = [end - timedelta(days=i) for i in range(wn.FEAST_DAYS)][::-1]
        eaten: dict[date, list[float]] = {}
        for meal in await self._a.meals_by_days(user, span[0], end):
            day = eaten.setdefault(local_date(meal.eaten_at, user.timezone, start_h), [0.0, 0.0])
            day[0] += meal.totals.kcal
            day[1] += meal.totals.protein
        goals = await self._a.goals_by_day(user, span)
        full = [eaten[d] for d in span if d >= start and d in eaten and eaten[d][0] > 0
                and eaten[d][0] >= FULL_DAY_SHARE * goals.get(d, 0.0)]
        if len(full) < wn.MIN_FULL:
            return None
        now, before, weighins = await self._weights(user, today)
        scan = await self._scans.fresh_scan(user)
        fat = None
        if scan is not None and (self._clock() - scan.measured_at).days <= wn.FAT_FRESH_DAYS:
            fat = scan.body_fat_pct
        return wn.Facts(
            start=start, end=end, full_days=len(full),
            kcal=round(sum(x[0] for x in full) / len(full)),
            protein=round(sum(x[1] for x in full) / len(full)),
            goal=await self._a.current_goal(user),
            maintenance=await self._a.maintenance(user),
            weight_now=now, weight_before=before, weighins=weighins,
            feast=wn.feast([(d, eaten[d][0], goals.get(d, 0.0)) for d in span if d in eaten]),
            goal_age_days=await self._goal_age(user),
            bmr=await self._scans.bmr(user),
            fat_pct=fat, target_fat_pct=sanitize(user.ui_prefs)["target_fat_pct"],
        )

    async def _weights(self, user: User, today: date) -> tuple[float | None, float | None, int]:
        start_h, tz = day_start(user.ui_prefs), ZoneInfo(user.timezone)
        logs = (await self._a.weight_trend(user, 200)).logs
        days = day_values(
            (local_date(x.measured_at, user.timezone, start_h), x.weight_kg,
             start_h <= x.measured_at.astimezone(tz).hour < MORNING_BEFORE) for x in logs)
        edge = today - timedelta(days=wn.DAYS)
        recent = [kg for d, kg in days if edge < d <= today]
        older = [kg for d, kg in days if edge - timedelta(days=WEIGHT_BEFORE_DAYS) < d <= edge]
        return _mean(recent), _mean(older), len(recent)

    async def _goal_age(self, user: User) -> int | None:
        """Сколько дней калориям цели. Правка на пару ккал (выравнивание макросов) — не смена;
        первая запись истории — смена: с неё цель и действует."""
        history = await self._users.goal_history(_require_id(user))
        changed = [t for (_, a), (t, b) in zip(history, history[1:], strict=False)
                   if abs(a - b) >= wn.STEP]
        last = changed[-1] if changed else history[0][0] if history else None
        return (self._clock() - last).days if last is not None else None

    async def mark(self, user: User) -> None:
        await self._users.mark_week_note(_require_id(user), self._clock())

    async def apply(self, user: User, was: int, kcal: int, target: str) -> Goal | None:
        """Нажали «Поставить». None — цель уже другая или числа в кнопке не наши."""
        cur = await self._a.current_goal(user)
        if (round(cur.daily_kcal) != was or target not in (cur.target, "maintain")
                or target not in TARGET_FACTORS or kcal < wn.FLOOR - wn.SLACK
                or not 0 < abs(kcal - was) <= wn.MAX_MOVE + wn.STEP):
            return None
        goal = set_kcal(replace(cur, target=target), kcal)
        await self._users.set_goal(_require_id(user), goal, "week")
        return goal
