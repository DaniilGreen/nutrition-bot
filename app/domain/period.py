"""Итог периода для «Итогов» (D-108, решения владельца «A, D, F»).

Период — N полных суток, кончая вчера: сегодняшний день ещё не дописан, и «−34 в день» не
должно плавать от каждой записи. Дни делятся так:
  empty   — записей нет;
  partial — записано меньше половины цели (как у расхода и тренда весов, `energy.FULL_DAY_SHARE`):
            такой день не судим, он почти наверняка недописан;
  иначе   — зона дня (`Zones.zone`): cut / maintain / bulk.

Баланс — по полным дням против поддержания зон (D-107): сумма, в среднем за день, дни ниже и
выше. «По дневнику» — сколько вес изменился бы за период: средний полный день × N / 7700. Тем же
числом и линией «ожидали по дневнику» на графике веса, чтобы герой и график не спорили.
Сходится — если весы и дневник разошлись не больше чем на 1 кг: вода и соль гуляют на столько
сами по себе, на любом периоде.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from app.domain.energy import FULL_DAY_SHARE
from app.domain.zones import Zones

KCAL_PER_KG = 7700.0
AGREE_KG = 1.0
START_LOOKBACK_DAYS = 7   # взвешивание «на старте» — последнее до начала, не старше недели


@dataclass(frozen=True, slots=True)
class Day:
    day: date
    kcal: float
    protein: float
    meals: int
    goal_kcal: float

    @property
    def full(self) -> bool:
        return self.meals > 0 and self.kcal >= FULL_DAY_SHARE * self.goal_kcal


@dataclass(frozen=True, slots=True)
class Summary:
    start: date
    end: date
    days: int
    kind: dict[date, str]                 # cut | maintain | bulk | partial | empty
    counts: dict[str, int]
    full_days: int
    kcal_per_day: float | None            # средний полный день
    protein_per_day: float | None
    delta_per_day: float | None           # средний полный день − поддержание
    delta_total: float
    below: tuple[int, float]              # дни ниже поддержания и их сумма
    above: tuple[int, float]
    bulk: tuple[int, float]               # дни набора (выше коридора) и их сумма
    weeks: list[tuple[date, float, int]]  # понедельник, сумма, полных дней
    scale: tuple[date, float, date, float] | None
    diary_kg: float | None
    expected: list[tuple[date, float]] = field(default_factory=list)

    @property
    def scale_kg(self) -> float | None:
        return round(self.scale[3] - self.scale[1], 1) if self.scale else None

    @property
    def agrees(self) -> bool | None:
        if self.scale_kg is None or self.diary_kg is None:
            return None
        return abs(self.scale_kg - self.diary_kg) <= AGREE_KG


def _scale(weights: list[tuple[date, float]], start: date, end: date
           ) -> tuple[date, float, date, float] | None:
    ws = sorted(weights)
    before = [w for w in ws if start - timedelta(days=START_LOOKBACK_DAYS) <= w[0] <= start]
    inside = [w for w in ws if start < w[0] <= end + timedelta(days=1)]
    first = before[-1] if before else (inside[0] if inside else None)
    last = inside[-1] if inside else None
    if first is None or last is None or last[0] <= first[0]:
        return None
    return first[0], first[1], last[0], last[1]


def summarize(days: list[Day], z: Zones, weights: list[tuple[date, float]]) -> Summary:
    """`days` — подряд, старые первыми; `weights` — (местная дата, кг)."""
    m = z.maintain_kcal
    kind: dict[date, str] = {}
    for d in days:
        kind[d.day] = "empty" if d.meals == 0 else ("partial" if not d.full else z.zone(d.kcal))
    counts = {k: sum(1 for v in kind.values() if v == k)
              for k in ("cut", "maintain", "bulk", "partial", "empty")}
    full = [d for d in days if d.full]
    deltas = [d.kcal - m for d in full]
    per_day = sum(deltas) / len(deltas) if deltas else None
    below = [x for x in deltas if x < 0]
    above = [x for x in deltas if x > 0]
    bulk = [d.kcal - m for d in full if kind[d.day] == "bulk"]
    weeks: dict[date, list[float]] = {}
    for d in full:
        weeks.setdefault(d.day - timedelta(days=d.day.weekday()), []).append(d.kcal - m)
    start, end = days[0].day, days[-1].day
    scale = _scale(weights, start, end)
    # «+ 0.0» гасит −0.0: малый дефицит после округления иначе печатается «−0 кг»
    diary = round(per_day * len(days) / KCAL_PER_KG, 1) + 0.0 if per_day is not None else None
    expected: list[tuple[date, float]] = []
    if scale is not None and per_day is not None:
        kg = scale[1]
        expected.append((start, round(kg, 2)))
        for d in days:
            kg += ((d.kcal - m) if d.full else per_day) / KCAL_PER_KG
            expected.append((d.day + timedelta(days=1), round(kg, 2)))
    return Summary(
        start=start, end=end, days=len(days), kind=kind, counts=counts, full_days=len(full),
        kcal_per_day=round(sum(d.kcal for d in full) / len(full)) if full else None,
        protein_per_day=round(sum(d.protein for d in full) / len(full)) if full else None,
        delta_per_day=round(per_day) if per_day is not None else None,
        delta_total=round(sum(deltas)),
        below=(len(below), round(sum(below))), above=(len(above), round(sum(above))),
        bulk=(len(bulk), round(sum(bulk))),
        weeks=[(w, round(sum(xs)), len(xs)) for w, xs in sorted(weeks.items())],
        scale=scale, diary_kg=diary, expected=expected,
    )


# Четыре слова вердикта (Oura): «Хорошо» / «Присмотрись» / «Нужно внимание». Пороги — доля.
WORDS = {"good": "Хорошо", "look": "Присмотрись", "attention": "Нужно внимание"}
THRESHOLDS = {
    "zone": (0.8, 0.6),       # полные дни в зоне своей цели
    "protein": (0.9, 0.75),   # белок в полный день / цель
    "complete": (0.8, 0.6),   # полные дни / все дни
    "accuracy": (0.98, 0.95),  # калории без вопросов / все калории
    "sober": (0.85, 0.6),     # дни без алкоголя / все дни
}


def word(metric: str, share: float) -> str:
    good, look = THRESHOLDS[metric]
    return "good" if share >= good else ("look" if share >= look else "attention")


def demo() -> None:
    from app.domain.zones import zones

    z = zones(2095, "cut", 2216, "trend")
    assert z is not None
    d0 = date(2026, 11, 23)  # понедельник
    kcal = [1900, 2000, 2400, 2250, 0, 800, 2100, 2600]
    days = [Day(d0 + timedelta(days=i), k, 150, 1 if k else 0, 2095) for i, k in enumerate(kcal)]
    s = summarize(days, z, [(d0 - timedelta(days=2), 87.0), (d0 + timedelta(days=8), 86.8)])
    assert s.counts == {"cut": 3, "maintain": 1, "bulk": 2, "partial": 1, "empty": 1}, s.counts
    assert s.full_days == 6 and s.kind[d0 + timedelta(days=5)] == "partial"
    # Сумма −316 −216 +184 +34 −116 +384 = −46; в среднем −8 за полный день.
    assert s.delta_total == -46 and s.delta_per_day == -8, s
    assert s.below == (3, -648) and s.above == (3, 602) and s.bulk == (2, 568)
    assert s.weeks == [(d0, -430, 5), (d0 + timedelta(days=7), 384, 1)], s.weeks
    assert s.scale == (d0 - timedelta(days=2), 87.0, d0 + timedelta(days=8), 86.8)
    assert s.scale_kg == -0.2 and s.agrees is True
    assert s.diary_kg == 0.0 and str(s.diary_kg) == "0.0"   # не «−0.0»
    assert s.expected[0] == (d0, 87.0) and len(s.expected) == 9
    # Без взвешиваний на старте — сравнивать не с чем.
    assert summarize(days, z, [(d0 + timedelta(days=8), 86.8)]).scale is None
    assert word("zone", 0.58) == "attention" and word("protein", 0.8) == "look"
    assert word("complete", 0.87) == "good" and word("accuracy", 0.966) == "look"
    print("period ok")


if __name__ == "__main__":
    demo()
