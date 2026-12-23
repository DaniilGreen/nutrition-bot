"""Линия тренда веса: «Итоги» мини-аппа (D-113) и «⚖️ Вес» в боте (D-117).

EWMA по дням, α = 0,1: Tₙ = Tₙ₋₁ + α · (Wₙ − Tₙ₋₁). Вес дня — утренние взвешивания, если они
есть (как у тренда для поддержания, D-112), иначе среднее за день. Дыру до 14 дней заполняет
прямая между соседними взвешиваниями: без сетки по дням EWMA на редких взвешиваниях дёргалась бы
от каждого. После дыры длиннее линия начинается заново с первого взвешивания (`restart`): тянуть
вес через месяц пустоты — выдумывать его.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta

ALPHA = 0.1
MAX_GAP_DAYS = 14
RANGES = (30, 90, 180)   # разницы за 1 / 3 / 6 месяцев; «всё время» — вся линия


@dataclass(frozen=True, slots=True)
class Point:
    day: date
    kg: float
    restart: bool = False   # первая точка после дыры длиннее MAX_GAP_DAYS


def day_values(points: Iterable[tuple[date, float, bool]]) -> list[tuple[date, float]]:
    """(день, кг, утро ли) → вес дня: среднее утренних, без них — среднее всех."""
    by: dict[date, tuple[list[float], list[float]]] = {}
    for d, kg, morning in points:
        am, pm = by.setdefault(d, ([], []))
        (am if morning else pm).append(kg)
    out = []
    for d in sorted(by):
        am, pm = by[d]
        xs = am or pm
        out.append((d, sum(xs) / len(xs)))
    return out


def line(days: list[tuple[date, float]], *, alpha: float = ALPHA,
         max_gap: int = MAX_GAP_DAYS) -> list[Point]:
    """Тренд на каждый день от первого взвешивания до последнего (дни по возрастанию)."""
    out: list[Point] = []
    t = 0.0
    prev: tuple[date, float] | None = None
    for d, kg in days:
        gap = (d - prev[0]).days if prev else 0
        if prev is None or gap > max_gap:
            t = kg
            out.append(Point(d, round(t, 2), restart=prev is not None))
        else:
            for i in range(1, gap + 1):
                w = prev[1] + (kg - prev[1]) * i / gap
                t += alpha * (w - t)
                out.append(Point(prev[0] + timedelta(days=i), round(t, 2)))
        prev = (d, kg)
    return out


def change(pts: list[Point], start: date, end: date | None = None) -> float | None:
    """Тренд в конце минус тренд в начале отрезка. Меньше двух дней линии — None."""
    xs = [p for p in pts if p.day >= start and (end is None or p.day <= end)]
    if len(xs) < 2:
        return None
    return round(xs[-1].kg - xs[0].kg, 1)


def ranges(pts: list[Point], today: date) -> dict[str, float | None]:
    """Разница тренда за 30 / 90 / 180 дней и всё время — одна для аппки и бота (D-117)."""
    if not pts:
        return {}
    out = {str(d): change(pts, today - timedelta(days=d)) for d in RANGES}
    out["all"] = change(pts, pts[0].day)
    return out


def segments(pts: list[Point]) -> list[list[Point]]:
    """Линия, разрезанная на дырах (`restart`): через них её не ведут."""
    out: list[list[Point]] = []
    for p in pts:
        if p.restart or not out:
            out.append([])
        out[-1].append(p)
    return out


def demo() -> None:
    d0 = date(2026, 11, 1)
    raw = [(d0, 87.0, True), (d0 + timedelta(days=10), 86.0, True),
           (d0 + timedelta(days=12), 86.2, True), (d0 + timedelta(days=12), 86.9, False),
           (d0 + timedelta(days=32), 84.0, True)]
    days = day_values(raw)
    assert days[2] == (d0 + timedelta(days=12), 86.2), days   # утро важнее вечера
    pts = line(days)
    assert [p.day for p in pts[:13]] == [d0 + timedelta(days=i) for i in range(13)]
    assert pts[1].kg == 86.99, pts[1]                          # 87 + 0,1 · (86,9 − 87)
    assert pts[13].restart and pts[13].kg == 84.0 and pts[13].day == d0 + timedelta(days=32)
    assert len(pts) == 14                                       # в дыре точек нет
    assert change(pts, d0) == round(84.0 - 87.0, 1)
    assert change(pts, d0 + timedelta(days=20), d0 + timedelta(days=30)) is None
    assert 86.2 < pts[12].kg < 87.0, pts[12]                    # тренд отстаёт от весов
    only_pm = day_values([(d0, 86.4, False), (d0, 86.8, False)])
    assert only_pm == [(d0, 86.6)], only_pm
    assert line([]) == [] and change([], d0) is None
    assert [len(s) for s in segments(pts)] == [13, 1] and segments([]) == []
    r = ranges(pts, d0 + timedelta(days=32))
    assert r["all"] == -3.0 and r["30"] == change(pts, d0 + timedelta(days=2)), r
    assert ranges([], d0) == {}
    print("weight_line: ok", pts[12])


if __name__ == "__main__":
    demo()
