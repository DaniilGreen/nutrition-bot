"""Зоны калорий дня: жиросжигание / поддержание / набор (D-106).

Судим день не по «больше цели на 1 ккал», а по тому, что он сделает с весом. Опора — поддержание
(расход за сутки). Его даёт приложение, лучший из источников (`BodyScanService.maintenance`):
  energy — реальный расход из дневника и двух замеров (energy.expenditure, погрешность ≤ 250);
  scan   — свежий замер: обмен × активность;
  goal   — нет замеров: цель / TARGET_FACTORS[цель] — та же формула, что вывела цель из профиля.
Профиль онбординга (пол, рост, возраст) не хранится, поэтому без замера другого пути нет.
С D-107 к замеру добавлен тренд весов (`domain.maintenance`): trend — по весам, blend — смесь
замера и весов; `diverged` — источники разошлись больше чем на 2σ, взяты весы.

Вокруг поддержания коридор ±100 ккал (решение владельца 22.12.2026): день в нём вес не меняет.
Ниже — жиросжигание (дефицит), выше — набор (профицит).

Цвет дня — по зоне относительно цели человека:
  ok   — зона своей цели, ниже неё или не выше дневной цели (своя цель цветом не наказывается);
  warn — поддержание, когда цель похудеть: дефицита нет, но и жир не копится;
  over — набор, когда цель не набор.
Недобор цветом не маркируется (MA-INV-27).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from app.domain.goals import TARGET_FACTORS

if TYPE_CHECKING:
    from app.domain.week import WeekBalance

Zone = Literal["cut", "maintain", "bulk"]
Tone = Literal["ok", "warn", "over"]

BAND = 100  # полуширина коридора поддержания, ккал (владелец: «плюс-минус 100 калорий»)
NAMES = {"cut": "жиросжигание", "maintain": "поддержание", "bulk": "набор"}
OF = {"cut": "жиросжигания", "maintain": "поддержания", "bulk": "набора"}  # «зона …»
SOURCES = ("energy", "scan", "goal", "trend", "blend")


@dataclass(frozen=True, slots=True)
class Zones:
    maintain_kcal: float
    cut_below: float    # ниже — жиросжигание
    bulk_above: float   # выше — набор
    target: str         # cut | maintain | bulk
    source: str = "goal"
    diverged: bool = False  # D-107: замер и весы разошлись, взяты весы
    goal_kcal: float | None = None  # D-112: дневная цель — чтобы сказать, если она вне своей зоны

    @property
    def goal_zone(self) -> Zone | None:
        return None if self.goal_kcal is None else self.zone(self.goal_kcal)

    @property
    def goal_off(self) -> bool:
        """Цель похудеть, а сама цель не в жиросжигании (или набрать — не в наборе)."""
        g = self.goal_zone
        return g is not None and self.target in ("cut", "bulk") and g != self.target

    def zone(self, kcal: float) -> Zone:
        if kcal < self.cut_below:
            return "cut"
        if kcal > self.bulk_above:
            return "bulk"
        return "maintain"

    def tone(self, kcal: float, goal_kcal: float | None = None) -> Tone:
        """Цвет дня. `goal_kcal` — цель ЭТОГО дня: не выше неё — всегда ok, даже если цель
        поставлена выше поддержания (иначе человек «в плане», а число жёлтое)."""
        if goal_kcal is not None and kcal <= goal_kcal:
            return "ok"
        z = self.zone(kcal)
        if z == "bulk" and self.target != "bulk":
            return "over"
        if z == "maintain" and self.target == "cut":
            return "warn"
        return "ok"


def from_goal(goal_kcal: float, target: str | None) -> float:
    """Поддержание, из которого вышла цель: цель = поддержание × коэффициент цели."""
    t = target if target in TARGET_FACTORS else "maintain"
    return goal_kcal / TARGET_FACTORS[t]


def zones(
    goal_kcal: float, target: str | None, maintain_kcal: float | None = None,
    source: str = "goal", diverged: bool = False,
) -> Zones | None:
    """Зоны для цели. `maintain_kcal` — поддержание от приложения; нет — из цели.
    None — цели нет."""
    if goal_kcal <= 0:
        return None
    t = target if target in TARGET_FACTORS else "maintain"
    if maintain_kcal is None or maintain_kcal <= 0:
        maintain_kcal, source = from_goal(goal_kcal, t), "goal"
    m = round(maintain_kcal)
    ok = source in SOURCES
    return Zones(m, m - BAND, m + BAND, t, source if ok else "goal", diverged and ok,
                 float(goal_kcal))


def week_tone(z: Zones | None, w: WeekBalance) -> Tone | None:
    """Цвет недели — тем же правилом, что день: средний вошедший день против зон, цель — средняя
    цель тех же дней (goal_history). +19 ккал за неделю на похудении — всё ещё жиросжигание,
    не «перебор». None — зон нет или ни один день в баланс не вошёл."""
    if z is None or w.counted_days <= 0:
        return None
    return z.tone(w.average_kcal, w.week_goal_kcal / w.counted_days)


def zones_json(z: Zones | None) -> dict[str, object] | None:
    if z is None:
        return None
    return {"maintain_kcal": z.maintain_kcal, "cut_below": z.cut_below,
            "bulk_above": z.bulk_above, "target": z.target, "source": z.source,
            "diverged": z.diverged, "goal_kcal": z.goal_kcal, "goal_zone": z.goal_zone,
            "goal_off": z.goal_off}


def demo() -> None:
    # Владелец 22.12.2026: цель 2095 «похудение», реальный расход 2740 → коридор 2640–2840.
    z = zones(2095, "cut", 2740, "energy")
    assert z is not None and (z.cut_below, z.bulk_above, z.source) == (2640, 2840, "energy"), z
    assert z.tone(2105, 2095) == "ok", "+10 над целью на похудении — всё ещё жиросжигание"
    assert z.zone(2600) == "cut" and z.tone(2600, 2095) == "ok"
    assert z.tone(2700, 2095) == "warn" and z.tone(2841, 2095) == "over"
    assert z.tone(1200, 2095) == "ok", "недобор цветом не маркируется"
    # Без замеров — из цели: 2040 = 2400 × 0.85.
    g = zones(2040, "cut")
    assert g is not None and (g.maintain_kcal, g.cut_below, g.bulk_above, g.source) == (
        2400, 2300, 2500, "goal"), g
    # Цель выше поддержания: в пределах цели — не жёлтый.
    hi = zones(2700, "cut", 2740, "energy")
    assert hi is not None and hi.tone(2690, 2700) == "ok" and hi.tone(2720, 2700) == "warn"
    # Поддержание: красный только за коридором; набор — красного нет вовсе.
    m = zones(1800, "maintain")
    assert m is not None and (m.cut_below, m.bulk_above) == (1700, 1900)
    assert m.tone(1880, 1800) == "ok" and m.tone(1901, 1800) == "over"
    b = zones(2640, "bulk")
    assert b is not None and b.maintain_kcal == 2400 and b.tone(3500, 2640) == "ok"
    # Неизвестная цель — как поддержание; нет цели — нет зон; кривой источник — goal.
    assert zones(2000, None) == zones(2000, "maintain") and zones(0, "cut") is None
    assert zones(2000, "cut", 2500, "??").source == "goal"  # type: ignore[union-attr]
    tr = zones(2095, "cut", 2216, "trend", True)
    assert tr is not None and (tr.cut_below, tr.bulk_above, tr.diverged) == (2116, 2316, True)
    # D-112: цель 2095 при поддержании 2176 — сама в поддержании; при 2570 — в жиросжигании.
    off = zones(2095, "cut", 2176, "trend")
    assert off is not None and off.goal_zone == "maintain" and off.goal_off, off
    on = zones(2095, "cut", 2570, "blend")
    assert on is not None and on.goal_zone == "cut" and not on.goal_off
    assert not zones(1800, "maintain").goal_off  # type: ignore[union-attr]
    assert zones(2300, "bulk", 2400, "energy").goal_off  # type: ignore[union-attr]
    # Неделя — тем же правилом по среднему дню: 2114 при цели 2095 — жиросжигание.
    from types import SimpleNamespace as W
    wk = W(counted_days=1, average_kcal=2114, week_goal_kcal=2095)
    assert week_tone(z, wk) == "ok" and week_tone(None, wk) is None  # type: ignore[arg-type]
    assert week_tone(z, W(counted_days=2, average_kcal=2700, week_goal_kcal=4190)) == "warn"  # type: ignore[arg-type]
    assert week_tone(z, W(counted_days=0, average_kcal=0, week_goal_kcal=0)) is None  # type: ignore[arg-type]
    print("zones ok")


if __name__ == "__main__":
    demo()
