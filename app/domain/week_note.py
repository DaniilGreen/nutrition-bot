"""Вывод недели (FR-53, D-114): менять ли цель по калориям и что одно поправить.

Предложение цели — поддержание (D-107, D-112) × множитель цели. Всё остальное здесь — причины
его НЕ делать: вес за неделю шумит сильнее, чем её дефицит, и совет по шуму хуже молчания.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta

from app.domain.energy import KCAL_PER_KG_WEIGHT
from app.domain.goals import TARGET_FACTORS, Goal, set_kcal
from app.domain.maintenance import Estimate, Maintenance, Trend

DAYS = 7
MIN_FULL = 4            # меньше полных дней — дневник не ведут, молчим
STEP = 50               # цель круглым числом
MAX_MOVE = 200          # за один раз
MIN_DIFF = 100.0
SIGMAS = 1.5
FLOOR = 1200.0          # как `week.FLOOR_NO_SCAN`: ниже совет вреден для взрослого
SLACK = 5               # цель от целых граммов расходится с круглой на пару ккал: 1900 → 1899
MIN_WEEK_WEIGHINS = 2   # одно взвешивание за неделю — шум, а не вес
WEIGHT_MOVES = 0.3      # кг между окнами: меньше — «вес стоит»
OFF_GOAL = 0.05
WINDOW_GAP_DAYS = 10.5  # между серединами «7 дней» и «двух недель до них»
WAIT_DAYS = 21          # столько весу нужно, чтобы ответить на новую цель
WAIT_RAISE_DAYS = 6     # подъём вне похудения — шагами раз в неделю
FEAST_DAYS = 14
FEAST_SHARE = 1.3
FEAST_KCAL = 1500.0
FAT_FRESH_DAYS = 45
LOW_PROTEIN = 0.95


@dataclass(frozen=True, slots=True)
class Feast:
    days: tuple[date, ...]
    surplus: float          # сверх цели за эти дни


@dataclass(frozen=True, slots=True)
class Facts:
    start: date
    end: date               # вчера: сегодняшний день ещё не дописан
    full_days: int
    kcal: float             # среднее полных дней
    protein: float
    goal: Goal
    maintenance: Maintenance | None
    weight_now: float | None      # 7 дней по сегодня
    weight_before: float | None   # две недели до них
    weighins: int                 # дней со взвешиванием за эти 7
    feast: Feast | None = None
    goal_age_days: int | None = None  # None — цель не меняли
    bmr: float | None = None
    fat_pct: float | None = None      # только по замеру не старше FAT_FRESH_DAYS
    target_fat_pct: float | None = None

    @property
    def weight_change(self) -> float | None:
        if self.weight_now is None or self.weight_before is None:
            return None
        return round(self.weight_now - self.weight_before, 1)


@dataclass(frozen=True, slots=True)
class Note:
    facts: Facts
    verdict: str            # keep | lower | raise | finish
    reason: str             # maintenance | fat | few_weighins | over_goal | feast | fresh_goal
    #                         | working | wait
    tip: str                # weigh | protein | log | none
    proposed: Goal | None = None
    protein_gap: int = 0    # для tip == "protein"


def feast(days: list[tuple[date, float, float]]) -> Feast | None:
    """Праздник за окно: (день, ккал, цель) выше 1,3 цели, вместе от 1500 ккал сверх неё."""
    big = [(d, k - g) for d, k, g in days if g > 0 and k > FEAST_SHARE * g]
    total = sum(x for _, x in big)
    return Feast(tuple(d for d, _ in big), float(round(total))) if total >= FEAST_KCAL else None


def _goal(f: Facts, kcal: float, target: str) -> Goal | None:
    """Цель в одном шаге от нынешней, круглая и не ниже пола. None — двигаться некуда."""
    now = f.goal.daily_kcal
    floor = max(f.bmr or 0.0, FLOOR)
    x = min(max(kcal, now - MAX_MOVE), now + MAX_MOVE)
    x = round(x / STEP) * STEP
    if x < floor:
        x = -(-floor // STEP) * STEP     # вверх до шага
    if abs(x - now) < STEP or (x > now) != (kcal > now):
        return None
    return set_kcal(replace(f.goal, target=target), x)


def _steady_reason(f: Facts) -> str:
    """Почему цель не трогаем, когда предлагать нечего."""
    ch = f.weight_change
    if ch is None:
        return "few_weighins"
    good = {"cut": ch <= -WEIGHT_MOVES, "bulk": ch >= WEIGHT_MOVES}.get(
        f.goal.target, abs(ch) < WEIGHT_MOVES)
    if good:
        return "working"
    if f.goal.target != "bulk" and f.kcal > f.goal.daily_kcal * (1 + OFF_GOAL):
        return "over_goal"
    if f.goal.target != "bulk" and f.feast is not None:
        return "feast"
    return "wait"


def _verdict(f: Facts) -> tuple[str, str, Goal | None]:
    g, m, ch = f.goal, f.maintenance, f.weight_change
    if (g.target == "cut" and m is not None and f.fat_pct is not None
            and f.target_fat_pct is not None and f.fat_pct <= f.target_fat_pct):
        up = _goal(f, m.kcal, "maintain")
        if up is not None and up.daily_kcal > g.daily_kcal:
            return "finish", "fat", up
    if m is None or m.trend is None or not m.trend.ready or ch is None:
        return "keep", "few_weighins", None
    factor = TARGET_FACTORS.get(g.target, 1.0)
    want = m.kcal * factor
    diff = want - g.daily_kcal
    if abs(diff) < max(MIN_DIFF, SIGMAS * (m.error or 0.0) * factor):
        return "keep", _steady_reason(f), None
    if diff < 0:
        ok = (ch > -WEIGHT_MOVES and f.feast is None
              and f.kcal <= g.daily_kcal * (1 + OFF_GOAL))
    else:
        # «Быстрее задуманного» — сверх планового темпа, а не просто «падает»: −0,4 кг при
        # дефиците 15 % — это план (AC-362).
        planned = (1 - factor) * m.kcal * WINDOW_GAP_DAYS / KCAL_PER_KG_WEIGHT
        slow_enough = ch > -(planned + WEIGHT_MOVES) if g.target == "cut" else ch >= WEIGHT_MOVES
        ok = (not slow_enough and f.feast is None
              and abs(f.kcal - g.daily_kcal) <= g.daily_kcal * OFF_GOAL)
    new = _goal(f, want, g.target) if ok else None
    if new is None:
        return "keep", _steady_reason(f), None
    if f.weighins < MIN_WEEK_WEIGHINS:
        return "keep", "few_weighins", None
    wait = WAIT_RAISE_DAYS if diff > 0 and g.target != "cut" else WAIT_DAYS
    if f.goal_age_days is not None and f.goal_age_days < wait:
        return "keep", "fresh_goal", None
    return ("lower" if diff < 0 else "raise"), "maintenance", new


def decide(f: Facts) -> Note | None:
    """None — полных дней мало, сообщения нет."""
    if f.full_days < MIN_FULL or f.goal.daily_kcal <= 0:
        return None
    verdict, reason, new = _verdict(f)
    gap = f.goal.protein_g - f.protein
    if reason == "few_weighins":
        tip = "weigh"
    elif f.protein < LOW_PROTEIN * f.goal.protein_g:
        tip = "protein"
    elif f.full_days < DAYS:
        tip = "log"
    else:
        tip = "weigh" if f.weighins < 2 else "none"
    return Note(f, verdict, reason, tip, new,
                max(5, round(gap / 5) * 5) if tip == "protein" else 0)


def demo() -> None:
    d0 = date(2026, 12, 13)
    cut = Goal(2095, 164, 71, 200, "cut")

    def m(kcal: float, err: float, ready: bool = True) -> Maintenance:
        t = Trend(12, 80, 70, 2100, 0.0, Estimate(kcal, err, "trend") if ready else None)
        return Maintenance(kcal, "blend", err, "blend", False, not ready, None, t, None, None)

    party = feast([(date(2026, 12, 9), 4000, 2095), (date(2026, 12, 10), 2400, 2095),
                   (date(2026, 12, 11), 3838, 2095)])
    assert party is not None and len(party.days) == 2 and party.surplus == 3648, party
    assert feast([(d0, 3000, 2095)]) is None                     # один день — 905, не праздник

    # AC-355: неделя 13–19.12.2026.
    own = Facts(d0, d0 + timedelta(days=6), 6, 2003, 155, cut, m(2571, 86), 86.7, 85.8, 2, party,
                40, 1925, 18.6, 12)
    n = decide(own)
    assert n is not None and (n.verdict, n.reason, n.tip, n.protein_gap, n.proposed) == (
        "keep", "feast", "protein", 10, None), n

    # AC-356: вес стоит, дневник ровный, расход по весам ниже.
    flat = replace(own, kcal=2090, maintenance=m(2250, 100), weight_now=86.5, weight_before=86.6,
                   feast=None, bmr=1850)
    low = decide(flat)
    assert low is not None and low.verdict == "lower" and low.proposed is not None, low
    assert abs(low.proposed.daily_kcal - 1900) <= 4, low.proposed
    assert (low.proposed.protein_g, low.proposed.fat_g, low.proposed.target) == (164, 71, "cut")

    # AC-363: одно взвешивание за неделю — не предлагаем, просим взвеситься.
    one = decide(replace(flat, weighins=1))
    assert one is not None and (one.verdict, one.reason, one.tip, one.proposed) == (
        "keep", "few_weighins", "weigh", None), one

    # AC-357: любая из причин оставляет цель.
    for f, why in (
        (replace(flat, feast=party), "feast"), (replace(flat, goal_age_days=5), "fresh_goal"),
        (replace(flat, kcal=2300), "over_goal"), (replace(flat, weight_now=86.0), "working"),
        (replace(flat, maintenance=m(2250, 200)), "wait"),
    ):
        k = decide(f)
        assert k is not None and (k.verdict, k.reason, k.proposed) == ("keep", why, None), (why, k)

    # Не дальше 200 за раз и не ниже обмена.
    far = decide(replace(flat, maintenance=m(1900, 60), bmr=None))
    assert far is not None and far.proposed is not None
    assert abs(far.proposed.daily_kcal - 1900) <= 4, far.proposed
    bound = decide(replace(flat, maintenance=m(1900, 60), bmr=1960))
    assert bound is not None and bound.proposed is not None
    assert abs(bound.proposed.daily_kcal - 2000) <= 4, bound.proposed
    stuck = decide(replace(flat, maintenance=m(1900, 60), bmr=2095))
    assert stuck is not None and stuck.verdict == "keep", stuck

    # AC-358: жир у цели → поддержание шагами по 200.
    done = decide(replace(own, maintenance=m(2500, 86), fat_pct=11.8))
    assert done is not None and done.verdict == "finish" and done.proposed is not None, done
    assert done.proposed.target == "maintain" and abs(done.proposed.daily_kcal - 2300) <= 4
    nxt = decide(replace(own, goal=done.proposed, kcal=2290, maintenance=m(2500, 86), fat_pct=11.8,
                         feast=None, weight_now=86.0, weight_before=86.0, goal_age_days=7))
    assert nxt is not None and nxt.verdict == "raise" and nxt.proposed is not None, nxt
    assert abs(nxt.proposed.daily_kcal - 2500) <= 4

    # Похудение идёт слишком быстро: поднять. Вес стоит — «ешь больше» не говорим.
    fast = replace(flat, maintenance=m(2900, 90), weight_now=85.2, weight_before=86.6)
    up = decide(fast)
    assert up is not None and up.verdict == "raise", up
    assert decide(replace(fast, weight_now=86.6)).verdict == "keep"  # type: ignore[union-attr]

    # AC-362: праздничная неделя и плановый темп — не повод поднимать.
    after = decide(replace(own, kcal=2447, protein=110, maintenance=m(2630, 86),
                           weight_now=85.7, weight_before=86.1))
    assert after is not None and (after.verdict, after.reason) == ("keep", "working"), after
    calm = decide(replace(flat, maintenance=m(2630, 86), weight_now=85.7, weight_before=86.1))
    assert calm is not None and calm.verdict == "keep", calm
    assert decide(replace(fast, feast=party)).verdict == "keep"  # type: ignore[union-attr]
    assert decide(replace(fast, kcal=2300)).verdict == "keep"  # type: ignore[union-attr]

    # AC-359: весов мало.
    for f in (replace(flat, maintenance=m(2250, 100, ready=False)),
              replace(flat, maintenance=None), replace(flat, weight_before=None)):
        few = decide(f)
        assert few is not None and (few.verdict, few.reason, few.tip) == (
            "keep", "few_weighins", "weigh"), few

    assert decide(replace(own, full_days=3)) is None
    six = decide(replace(own, full_days=6, protein=160))
    assert six is not None and six.tip == "log"
    assert decide(replace(own, full_days=7, protein=160)).tip == "none"  # type: ignore[union-attr]
    print("week_note: ок")


if __name__ == "__main__":
    demo()
