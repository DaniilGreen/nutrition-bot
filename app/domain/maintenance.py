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

D-112 (тот же день, позже): 42 дня и 8 взвешиваний всё равно мало — праздник и дневные
взвешивания дали 2176 против 2740 у InBody, и весы перебили замер. Теперь:
  окно растёт 42 → 56 → 70 → 84, пока не наберётся 12 дней со взвешиванием;
  день с утренним взвешиванием (до 12:00) берёт только утренние, вес точки 1; день только с
      дневными — их среднее с весом 0,4 (шум ±0,8 кг против ±0,5);
  погрешность — ошибка наклона и разброс дневника вместе (σ среднего полного дня);
  перебить замер (`diverged`) весы могут только при 12+ взвешиваниях, иначе — смесь.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace

KCAL_PER_KG = 7700.0
TREND_DAYS = 42          # стартовое окно (D-107)
MAX_TREND_DAYS = 84      # D-112: окно растёт шагом 14, пока не наберётся TARGET_WEIGHINS
TREND_STEP_DAYS = 14
TARGET_WEIGHINS = 12
TRUST_WEIGHINS = 12      # D-112: с меньшим числом весы не перебивают замер, а смешиваются
DAYTIME_WEIGHT = 0.4     # 0,5² / 0,8²: дневное взвешивание шумит сильнее утреннего
MORNING_BEFORE = 12      # до 12:00 по местному времени (и не раньше начала дня) — «утро»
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
    window_days: int = TREND_DAYS
    daytime: int = 0             # дней, где были только дневные взвешивания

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


def trend_window(ago_days: list[int]) -> int:
    """Окно D-112: 42 дня, а если в нём меньше 12 дней со взвешиванием — +14, до 84.
    `ago_days` — сколько дней назад было каждое взвешивание (0 — сегодня)."""
    days = {d for d in ago_days if d >= 0}
    window = TREND_DAYS
    while window < MAX_TREND_DAYS and sum(1 for d in days if d <= window) < TARGET_WEIGHINS:
        window += TREND_STEP_DAYS
    return window


def weight_trend(
    points: list[tuple[int, float, bool]], *, intake: list[float], window_days: int = TREND_DAYS
) -> Trend:
    """Тренд по точкам (номер дня в окне, кг, утро ли). `intake` — полные дни дневника за окно.

    День с утренним взвешиванием берёт только утренние (вес точки 1), день только с дневными —
    их среднее с весом `DAYTIME_WEIGHT`. Взвешенная регрессия веса по дням; расход = средний
    полный день − наклон × 7700. Погрешность — ошибка наклона × 7700 (не меньше шума весов:
    0,5 кг на утреннее взвешивание) вместе с σ среднего полного дня, не меньше `MIN_TREND_ERROR`."""
    by_day: dict[int, tuple[list[float], list[float]]] = {}
    for d, kg, morning in points:
        am, pm = by_day.setdefault(d, ([], []))
        (am if morning else pm).append(kg)
    pts: list[tuple[int, float, float]] = []
    for d in sorted(by_day):
        am, pm = by_day[d]
        pts.append((d, sum(am) / len(am), 1.0) if am else (d, sum(pm) / len(pm), DAYTIME_WEIGHT))
    n = len(pts)
    daytime = sum(1 for *_, w in pts if w < 1)
    span = pts[-1][0] - pts[0][0] if pts else 0
    full_days = len(intake)
    mean_in = sum(intake) / full_days if full_days else 0.0
    if n < 3 or span <= 0:
        return Trend(n, span, full_days, round(mean_in), None, None, window_days, daytime)
    sw = sum(w for *_, w in pts)
    mx = sum(x * w for x, _, w in pts) / sw
    my = sum(y * w for _, y, w in pts) / sw
    sxx = sum(w * (x - mx) ** 2 for x, _, w in pts)
    slope = sum(w * (x - mx) * (y - my) for x, y, w in pts) / sxx
    ssr = sum(w * (y - (my + slope * (x - mx))) ** 2 for x, y, w in pts)
    se = max(math.sqrt(ssr / (n - 2) / sxx), WEIGHT_NOISE_KG / math.sqrt(sxx))
    sd_in = (math.sqrt(sum((k - mean_in) ** 2 for k in intake) / (full_days - 1))
             if full_days > 1 else 0.0)
    err = max(math.hypot(se * KCAL_PER_KG, sd_in / math.sqrt(full_days) if full_days else 0.0),
              MIN_TREND_ERROR)
    est = None
    if (n >= MIN_WEIGHINS and span >= MIN_SPAN_DAYS and full_days >= MIN_FULL_DAYS
            and err <= MAX_TREND_ERROR):
        est = Estimate(float(round(mean_in - slope * KCAL_PER_KG)), float(round(err)), "trend")
    return Trend(n, span, full_days, round(mean_in), round(slope * 7, 2), est, window_days, daytime)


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
    if on_trend and trend is not None and trend.weighins >= TRUST_WEIGHINS:  # D-112
        return Maintenance(t.kcal, "trend", t.error, "trend", True, False,
                           body, trend, gap, round(sigma))
    wb, wt = 1 / body.error ** 2, 1 / t.error ** 2
    kcal = (body.kcal * wb + t.kcal * wt) / (wb + wt)
    return Maintenance(float(round(kcal)), "blend", float(round(1 / math.sqrt(wb + wt))), "blend",
                       False, False, body, trend, gap, round(sigma))


def demo() -> None:
    # D-107: InBody 2740 ± 170, весы 2227 ± 186 → разрыв 513 > 2σ (504). При 12 взвешиваниях —
    # весы и пометка; при 7 (D-112) — смесь: шумный источник не отменяет точный.
    body = body_estimate(2740, "energy", 170)
    tr = Trend(12, 30, 37, 2192, -0.03, Estimate(2227, 186, "trend"))
    m = choose(body, tr, None)
    assert m is not None
    assert (m.kcal, m.source, m.diverged, m.mode) == (2227, "trend", True, "trend")
    assert m.gap_sigma == 252 and m.thresholds == (504, 378), m  # назад к смеси — при < 1,5σ
    few_w = choose(body, replace(tr, weighins=7), None)
    assert few_w is not None and few_w.source == "blend" and not few_w.diverged, few_w
    assert few_w.mode == "blend" and 2227 < few_w.kcal < 2740
    # Сошлись: смесь по обратным дисперсиям ближе к точному источнику.
    near = choose(body, Trend(8, 27, 26, 2400, 0.0, Estimate(2600, 186, "trend")), None)
    assert near is not None and near.source == "blend" and 2600 < near.kcal < 2740, near
    assert near.error is not None and near.error < 170
    # Гистерезис: 1,8σ — со смеси остаёмся на смеси, с тренда остаёмся на тренде.
    gap18 = Trend(12, 27, 26, 2300, 0.0, Estimate(2740 - 1.8 * 252, 186, "trend"))
    assert choose(body, gap18, "blend").source == "blend"  # type: ignore[union-attr]
    assert choose(body, gap18, "trend").source == "trend"  # type: ignore[union-attr]
    gap14 = Trend(12, 27, 26, 2300, 0.0, Estimate(2740 - 1.4 * 252, 186, "trend"))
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
    # Регрессия: −0,5 кг за 21 день при дневнике 2000 ровно → расход ≈ 2183; утро, вес 1.
    pts = [(0, 90.0, True), (4, 89.9, True), (8, 89.8, True), (11, 89.75, True),
           (15, 89.6, True), (21, 89.5, True), (21, 89.5, True)]
    w = weight_trend(pts, intake=[2000.0] * 30)
    assert w.ready and w.weighins == 6 and w.estimate is not None, w
    assert 2170 <= w.estimate.kcal <= 2200 and w.estimate.error == 227, w  # шум 0,5 / √287
    assert not weight_trend(pts[:4], intake=[2000.0] * 30).ready
    assert not weight_trend(pts, intake=[2000.0] * 20).ready
    # Разброс дневника входит в погрешность: праздник 4600 среди дней по 2000.
    party = weight_trend(pts, intake=[2000.0] * 29 + [4600.0])
    assert party.estimate is not None and party.estimate.error > 227, party
    # Утро побеждает вечер того же дня; день только с вечерним — вес 0,4.
    mixed = weight_trend([(0, 90.0, True), (0, 91.0, False), (5, 89.0, False), (9, 89.5, True)],
                         intake=[2000.0] * 30)
    assert mixed.weighins == 3 and mixed.daytime == 1, mixed
    # Окно: 8 взвешиваний за 42 дня, 12 набираются только к 84 → 84; к 70 → 70; 12 за 42 → 42.
    assert trend_window([1, 3, 6, 9, 14, 20, 30, 40, 50, 60, 75, 80]) == 84
    assert trend_window([1, 3, 6, 9, 14, 20, 30, 40, 50, 55, 60, 66]) == 70
    assert trend_window(list(range(0, 40, 3))) == 42
    assert trend_window([1, 3, 6, 9, 14, 20, 30, 40, 45, 50, 52, 54]) == 56
    assert trend_window([]) == MAX_TREND_DAYS
    print("maintenance ok")


if __name__ == "__main__":
    demo()
