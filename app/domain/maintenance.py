"""Поддержание по двум источникам: замер InBody и тренд весов (D-107).

Зоны дня (D-106) стоят на одном числе — сколько человек тратит в сутки. Источников два,
и у каждого своя слабость:
  body  — замер InBody: реальный расход между двумя замерами (`energy`, ±170 на 77 днях) или
          обмен свежего замера × активность (`scan`, ±12 %: шаг коэффициента активности);
  trend — тренд весов за 42 дня: средний полный день по дневнику минус наклон веса × 7700.
          Он в «единицах дневника»: если бот недосчитывает, тренд недосчитывает так же, и зоны
          сходятся с весами, а не с лабораторией.

Правило (решение владельца 22.12.2026):
  тренда ещё нет (меньше 6 взвешиваний, окно короче 14 дней, меньше 21 полного дня,
      погрешность больше 400) → замер, пометка «калибруется»;
  источники сходятся → средневзвешенное по обратным дисперсиям (`blend`);
  разошлись больше чем на 2σ → тренд весов и пометка (`trend`, diverged): одно из двух
      врёт, а не просто неточно, и весы ближе к тому, что человек видит;
  гистерезис: в смесь возвращаемся, только когда разрыв меньше 1,5σ. Без него число
      прыгало бы между 2216 и 2500 от каждого взвешивания у порога.
  замера нет → один тренд; нет ничего → None (зоны возьмут поддержание из цели).

σ разрыва — √(σ_body² + σ_trend²): обе погрешности независимы.

Почему 42 дня, а не 28 (проверено на данных владельца 22.12.2026, раз в 3–5 дней на весах):
окно 28 дней в один день давало 1803, за три дня до того — 2184: шесть точек, и одна точка
на краю окна двигает наклон на 400 ккал. Окно 42 дня за последние четыре дня — 2214…2232.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

KCAL_PER_KG = 7700.0
TREND_DAYS = 42
MIN_WEIGHINS = 6
MIN_SPAN_DAYS = 14
MIN_FULL_DAYS = 21
MAX_TREND_ERROR = 400.0
# Шесть точек недооценивают разброс: вес гуляет на воде и соли на ±0,5 кг от дня ко дню, и
# регрессия по почти ровной линии назвала бы погрешность в десятки ккал. Нижняя граница —
# этот шум на каждом взвешивании (σ наклона ≥ 0,5 / √Sxx) и не меньше 100 ккал.
WEIGHT_NOISE_KG = 0.5
MIN_TREND_ERROR = 100.0
SCAN_ERROR_SHARE = 0.12
DIVERGE_SIGMA = 2.0
RETURN_SIGMA = 1.5
MODES = ("blend", "trend")


@dataclass(frozen=True, slots=True)
class Estimate:
    kcal: float
    error: float      # 1σ, ккал
    source: str       # energy | scan | trend


@dataclass(frozen=True, slots=True)
class Trend:
    """Тренд весов за окно. `estimate` None — данных пока мало (что именно — в полях)."""

    weighins: int
    span_days: int
    full_days: int
    intake_kcal: float           # средний полный день по дневнику
    slope_kg_week: float | None
    estimate: Estimate | None

    @property
    def ready(self) -> bool:
        return self.estimate is not None


@dataclass(frozen=True, slots=True)
class Maintenance:
    kcal: float
    source: str                  # energy | scan | trend | blend
    error: float | None
    mode: str | None             # состояние гистерезиса: blend | trend; None — сравнивать не с чем
    diverged: bool               # источники разошлись, взят тренд весов
    calibrating: bool            # тренд ещё копит взвешивания
    body: Estimate | None
    trend: Trend | None
    gap_kcal: float | None       # замер − тренд
    gap_sigma: float | None      # σ разрыва

    @property
    def thresholds(self) -> tuple[int, int] | None:
        """(«разошлись» 2σ, «сошлись снова» 1,5σ) в ккал. None — сравнивать не с чем."""
        if self.gap_sigma is None:
            return None
        return round(DIVERGE_SIGMA * self.gap_sigma), round(RETURN_SIGMA * self.gap_sigma)


def body_estimate(kcal: float, source: str, error: float | None = None) -> Estimate:
    """Замер как оценка: у `energy` своя погрешность, у `scan` — доля от числа."""
    err = error if error else kcal * SCAN_ERROR_SHARE
    return Estimate(float(round(kcal)), float(round(err)), source)


def weight_trend(
    points: list[tuple[int, float]], *, intake_kcal: float, full_days: int
) -> Trend:
    """Тренд по точкам (номер дня в окне, кг). Несколько замеров за день — среднее за день.

    Линейная регрессия веса по дням; расход = средний полный день − наклон × 7700.
    Погрешность — стандартная ошибка наклона × 7700, не меньше шума весов и `MIN_TREND_ERROR`."""
    by_day: dict[int, list[float]] = {}
    for d, kg in points:
        by_day.setdefault(d, []).append(kg)
    xs = sorted(by_day)
    ys = [sum(by_day[x]) / len(by_day[x]) for x in xs]
    n = len(xs)
    span = xs[-1] - xs[0] if xs else 0
    intake = round(intake_kcal)
    if n < 3 or span <= 0:
        return Trend(n, span, full_days, intake, None, None)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sxx
    ssr = sum((y - (my + slope * (x - mx))) ** 2 for x, y in zip(xs, ys, strict=True))
    se = max(math.sqrt(ssr / (n - 2) / sxx), WEIGHT_NOISE_KG / math.sqrt(sxx))
    err = max(se * KCAL_PER_KG, MIN_TREND_ERROR)
    est = None
    if (n >= MIN_WEIGHINS and span >= MIN_SPAN_DAYS and full_days >= MIN_FULL_DAYS
            and err <= MAX_TREND_ERROR):
        est = Estimate(float(round(intake_kcal - slope * KCAL_PER_KG)), float(round(err)), "trend")
    return Trend(n, span, full_days, intake, round(slope * 7, 2), est)


def choose(body: Estimate | None, trend: Trend | None, mode: str | None) -> Maintenance | None:
    """Поддержание по правилу D-107. `mode` — прошлое состояние гистерезиса (users.maint_mode)."""
    t = trend.estimate if trend is not None else None
    if body is None and t is None:
        return None
    if t is None:
        assert body is not None
        return Maintenance(body.kcal, body.source, body.error, mode, False, True,
                           body, trend, None, None)
    if body is None:
        return Maintenance(t.kcal, "trend", t.error, mode, False, False, None, trend, None, None)
    sigma = math.hypot(body.error, t.error)
    gap = body.kcal - t.kcal
    z = abs(gap) / sigma
    on_trend = z >= RETURN_SIGMA if mode == "trend" else z > DIVERGE_SIGMA
    if on_trend:
        return Maintenance(t.kcal, "trend", t.error, "trend", True, False,
                           body, trend, gap, round(sigma))
    wb, wt = 1 / body.error ** 2, 1 / t.error ** 2
    kcal = (body.kcal * wb + t.kcal * wt) / (wb + wt)
    return Maintenance(float(round(kcal)), "blend", float(round(1 / math.sqrt(wb + wt))), "blend",
                       False, False, body, trend, gap, round(sigma))


def demo() -> None:
    # Владелец 22.12.2026: InBody 2740 ± 170, тренд весов 2227 ± 186 → разрыв 513 > 2σ (504).
    body = body_estimate(2740, "energy", 170)
    tr = Trend(7, 30, 37, 2192, -0.03, Estimate(2227, 186, "trend"))
    m = choose(body, tr, None)
    assert m is not None
    assert (m.kcal, m.source, m.diverged, m.mode) == (2227, "trend", True, "trend")
    assert m.gap_sigma == 252 and m.thresholds == (504, 378), m  # назад к смеси — при < 1,5σ
    # Сошлись: смесь по обратным дисперсиям ближе к точному источнику.
    near = choose(body, Trend(8, 27, 26, 2400, 0.0, Estimate(2600, 186, "trend")), None)
    assert near is not None and near.source == "blend" and 2600 < near.kcal < 2740, near
    assert near.error is not None and near.error < 170
    # Гистерезис: 1,8σ — со смеси остаёмся на смеси, с тренда остаёмся на тренде.
    gap18 = Trend(8, 27, 26, 2300, 0.0, Estimate(2740 - 1.8 * 252, 186, "trend"))
    assert choose(body, gap18, "blend").source == "blend"  # type: ignore[union-attr]
    assert choose(body, gap18, "trend").source == "trend"  # type: ignore[union-attr]
    gap14 = Trend(8, 27, 26, 2300, 0.0, Estimate(2740 - 1.4 * 252, 186, "trend"))
    assert choose(body, gap14, "trend").source == "blend"  # type: ignore[union-attr]
    # Тренд копит взвешивания — замер и пометка; нет замера — один тренд; нет ничего — None.
    few = Trend(4, 10, 20, 2200, None, None)
    c = choose(body, few, "trend")
    assert c is not None and c.calibrating and c.source == "energy" and c.mode == "trend"
    only = choose(None, tr, None)
    assert only is not None and only.source == "trend" and not only.diverged
    assert choose(None, few, None) is None and choose(None, None, None) is None
    # Обмен × активность — погрешность 12 %.
    assert body_estimate(2500, "scan").error == 300
    # Регрессия: −0,5 кг за 21 день при дневнике 2000 → расход 2000 + 0,5×7700/21 ≈ 2183.
    pts = [(0, 90.0), (4, 89.9), (8, 89.8), (11, 89.75), (15, 89.6), (21, 89.5), (21, 89.5)]
    w = weight_trend(pts, intake_kcal=2000, full_days=30)
    assert w.ready and w.weighins == 6 and w.estimate is not None, w
    assert 2170 <= w.estimate.kcal <= 2200 and w.estimate.error == 227, w  # шум 0,5 / √287
    assert not weight_trend(pts[:4], intake_kcal=2000, full_days=30).ready
    assert not weight_trend(pts, intake_kcal=2000, full_days=20).ready
    print("maintenance ok")


if __name__ == "__main__":
    demo()
