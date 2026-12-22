"""Зоны калорий дня (D-106, AC-318…AC-322): жиросжигание / поддержание / набор вместо «больше
цели на 1 ккал — красный». Только фейки, без БД и без модели."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.application.body_scans import BodyScanService
from app.application.entities import User
from app.bot.shots import DG, OK, WA, evening_svg, num, week_svg
from app.bot.ui import blocks
from app.bot.ui.screens import _cell, _week_seg
from app.bot.ui.widgets import zone_field
from app.domain.body_scan import BodyScan
from app.domain.goals import Goal, Remaining
from app.domain.value_objects import Macros
from app.domain.week import WeekBalance, WeekDay
from app.domain.zones import zones
from app.web.schemas import remaining_json, week_json

# Владелец 22.12.2026: цель 2095 «похудение», реальный расход 2740 → коридор 2640–2840.
CUT = Goal(2095, 164, 71, 200, "cut")
Z = zones(2095, "cut", 2740, "energy")


def _ctx(kcal: float, z=Z) -> SimpleNamespace:
    rem = Remaining(Macros(kcal, 150, 60, 200), CUT)
    return SimpleNamespace(today=SimpleNamespace(remaining=rem), goal=CUT, zones=z,
                           logged7=7, avg7_kcal=2000)


def _bright(svg: str, color: str) -> int:
    """Сколько раз цвет стоит НЕ приглушённой полосой зоны: число, точка, процент."""
    return svg.count(f'fill="{color}"') - svg.count(f'fill="{color}" fill-opacity="0.45"')


def _evening(kcal: float) -> str:
    return evening_svg({"dl": "пн, 21 дек", "e": [kcal, 150, 60, 200],
                        "g": [2095, 164, 71, 200], **zone_field(Z, kcal, 2095), "nt": []})


def test_небольшой_перебор_на_похудении_не_красный() -> None:
    """AC-318: +10 над целью на похудении — зона жиросжигания: число не красное, жира нет."""
    f = zone_field(Z, 2105, 2095)
    assert f == {"kc": "", "zn": [2640, 2840, 2740, "cut", "ok"]}
    svg = _evening(2105)
    assert _bright(svg, DG) == 0 and "зона жиросжигания" in svg
    assert f"{num(2640)}–{num(2840)}" in svg
    note = blocks.over_note(_ctx(2105))
    assert "зоне жиросжигания" in note and "до поддержания ещё 535" in note
    assert "жировой" not in note
    # Неделя: день выше цели, но в зоне цели — зелёная клетка, «в цели» считается.
    assert _cell(2105, 2095, over=True, zones=Z) == "ok"
    assert _cell(2105, 2095, over=True) == "over", "без зон — прежнее правило"


def test_поддержание_жёлтое_набор_красный() -> None:
    """AC-319: поддержание при похудении — жёлтый, набор — красный; жир — сверх поддержания."""
    assert zone_field(Z, 2700, 2095)["kc"] == "--wa"
    assert zone_field(Z, 2900, 2095)["kc"] == "--dg"
    assert _bright(_evening(2900), DG) > 0 and "зона набора" in _evening(2900)
    assert _bright(_evening(2700), WA) > 0 and _bright(_evening(2700), DG) == 0
    assert "+160 ккал сверх поддержания" in blocks.over_note(_ctx(2900))  # 2900 − 2740
    assert "зоне поддержания" in blocks.over_note(_ctx(2700))
    assert _cell(2700, 2095, over=True, zones=Z) == "warn"
    assert _cell(2900, 2095, over=True, zones=Z) == "over"
    assert _cell(900, 2095, over=False, zones=Z) == "low"
    # Полоса недели: жёлтый — поддержание, недописанный день — пустым (хитмап месяца — свой).
    assert _week_seg("warn")[1] == "🟨" and _week_seg("low")[1] == "⬜"
    # Набор при цели «набор» — не красный; поддержание при цели «поддержание» — не жёлтый.
    bulk = zones(3000, "bulk", 2740, "energy")
    keep = zones(2740, "maintain", 2740, "energy")
    assert bulk is not None and bulk.tone(3200, 3000) == "ok"
    assert keep is not None and keep.tone(2800, 2740) == "ok" and keep.tone(2900, 2740) == "over"


def test_картинка_недели_с_зонами() -> None:
    """AC-320: «📈 Итоги» — полосы зон фоном, цвет столбика по зоне, легенда и источник."""
    days = [["пн 15", 1, 2105, 150, 60, 200, 2095, 0, 0],   # выше цели — зелёный
            ["вт 16", 4, 2700, 150, 60, 200, 2095, 0, 0],   # поддержание — жёлтый
            ["ср 17", 3, 2950, 150, 60, 200, 2095, 0, 0],   # набор — красный
            ["чт 18", 2, 800, 50, 20, 90, 2095, 1, 0]]      # меньше половины — нейтральный
    days += [[f"д {i}", 0, 0, 0, 0, 0, 2095, 0, 1] for i in range(3)]
    d = {"t": "15–21 дек", "h": "перебор 300 ккал", "c": days, "k": [1, 3],
         "a": [2100, 150, 60, 200], "g": [2095, 164, 71, 200], "al": "В среднем за 3 дн.",
         "tl": "", "zn": [2640, 2840, 2740, "cut", "energy"]}
    svg = week_svg(d)
    for color in (OK, WA, DG):
        assert f'fill="{color}"' in svg
    # подпись идёт через `fit`, а он сводит узкий пробел тысяч к обычному
    assert "жиросжигание" in svg and "реальный расход" in svg and "2 640–2 840" in svg
    old = week_svg({**d, "zn": None, "c": [[*c[:1], 3 if c[1] else 0, *c[2:]] for c in days]})
    assert "жиросжигание" not in old and "перебор" in old  # старые данные — прежний вид


def test_аппка_получает_зоны() -> None:
    """AC-321: день, неделя и ряд несут зоны и цвет дня от сервера — аппка их не выводит сама."""
    t = remaining_json(Remaining(Macros(2105, 0, 0, 0), CUT), Z)
    assert t["kcal_tone"] == "ok" and t["kcal_zones"]["bulk_above"] == 2840
    assert t["kcal_zones"]["source"] == "energy"
    assert "kcal_tone" not in remaining_json(Remaining(Macros(2105, 0, 0, 0), CUT))
    d0 = date(2026, 12, 21)
    w = WeekBalance(d0, d0, d0, 2095, 2095, 2950, 855, 1, 1, 0, 0,
                    [WeekDay(d0, 2950, True, 2095), WeekDay(d0, None, False, 2095),
                     WeekDay(d0, 2105, True, 2095), WeekDay(d0, 2700, True, 2800)],
                    0, None, False, "over")
    j = json.loads(json.dumps(week_json(w, Z)))
    assert j["zones"]["cut_below"] == 2640
    assert [x["tone"] for x in j["days"]] == ["over", None, "ok", "ok"]  # 2700 ≤ цели дня 2800
    assert week_json(w)["zones"] is None


def _user() -> User:
    return User(id=1, telegram_id=1, name="Д", locale="ru", timezone="Etc/GMT-7",
                ui_prefs={"activity": "medium"})


def _service(scans: list[BodyScan], now: datetime, eaten: float) -> BodyScanService:
    from tests.fakes import InMemoryBodyScanRepo, InMemoryUserRepo, InMemoryWeightRepo

    repo = InMemoryBodyScanRepo()
    repo.scans = list(scans)

    async def kcal_by_day(user, a, b):
        return {a + timedelta(days=i): eaten for i in range((b - a).days + 1)}

    async def goals_by_day(user, days):
        return {d: 2095 for d in days}

    stats = SimpleNamespace(kcal_by_day=kcal_by_day, goals_by_day=goals_by_day)
    return BodyScanService(repo, InMemoryUserRepo(), InMemoryWeightRepo(), stats, lambda: now)


SCAN = BodyScan(measured_at=datetime(2026, 12, 9, 3, 0, tzinfo=UTC), weight_kg=91.8,
                body_fat_kg=19.8, fat_free_kg=72.0, body_fat_pct=21.6, user_id=1,
                height_cm=180, age=30, sex="male")


async def test_поддержание_лучший_источник() -> None:
    """AC-322: реальный расход → обмен свежего замера × активность → из цели."""
    now = datetime(2026, 12, 22, 3, 0, tzinfo=UTC)
    user = _user()
    # Два замера за 77 дней, жир −2.3 кг, дневник полный: расход ≈ 2125 + 2.3×9400/77.
    first = replace(SCAN, measured_at=SCAN.measured_at - timedelta(days=77),
                    body_fat_kg=22.1, fat_free_kg=72.0)
    m = await _service([first, SCAN], now, 2125).maintenance(user)
    assert m is not None and m.source == "energy" and 2390 <= m.kcal <= 2420, m
    assert m.calibrating, "весов нет — тренд копит взвешивания"
    # Один свежий замер — обмен по InBody (Каннингем от БЖМ 72) × 1.375.
    one = await _service([SCAN], now, 2125).maintenance(user)
    assert one is not None and (one.kcal, one.source) == (
        round((370 + 21.6 * 72.0) * 1.375), "scan"), one
    # Замер старше 180 дней и без замеров — None: поддержание возьмут из цели.
    old = replace(SCAN, measured_at=now - timedelta(days=200))
    assert await _service([old], now, 2125).maintenance(user) is None
    assert await _service([], now, 2125).maintenance(user) is None


async def test_ассистент_берёт_поддержание_у_замеров() -> None:
    """AC-322: Assistant.zones — один вход; нет сервиса замеров — поддержание из цели."""
    from app.application.assistant import Assistant
    from app.domain import maintenance as maint

    m = maint.choose(maint.body_estimate(2740, "energy", 170), None, None)
    a = Assistant(*[None] * 5, scans=SimpleNamespace(maintenance=AsyncMock(return_value=m)))
    z = await a.zones(_user(), CUT)
    assert z is not None and (z.cut_below, z.bulk_above, z.source) == (2640, 2840, "energy")
    b = Assistant(*[None] * 5)
    g = await b.zones(_user(), CUT)
    assert g is not None and g.source == "goal" and g.maintain_kcal == round(2095 / 0.85)


def _weighed(service: BodyScanService, now: datetime, kgs: list[tuple[int, float]]) -> None:
    from app.application.entities import WeightLog

    for days_ago, kg in kgs:
        service._weights._logs.append(  # noqa: SLF001
            WeightLog(user_id=1, measured_at=now - timedelta(days=days_ago), weight_kg=kg))


async def test_поддержание_по_весам_и_гистерезис() -> None:
    """AC-324 (D-107): весы и InBody сходятся — смесь; разошлись больше 2σ — весы и пометка,
    режим запомнен; назад к смеси — только при разрыве меньше 1,5σ; весов мало — «калибруется»."""
    now = datetime(2026, 12, 22, 3, 0, tzinfo=UTC)
    user = _user()
    first = replace(SCAN, measured_at=SCAN.measured_at - timedelta(days=77),
                    body_fat_kg=22.1, fat_free_kg=72.0)
    # Вес стоит при дневнике 2125 → по весам 2125 ± 187 (шум весов), InBody 2410 ± 170:
    # разрыв 285 < 2σ (505).
    flat = [(d, 86.0) for d in (1, 4, 8, 12, 16, 20, 24)]
    s = _service([first, SCAN], now, 2125)
    _weighed(s, now, flat)
    m = await s.maintenance(user)
    assert m is not None and m.source == "blend" and not m.diverged, m
    assert 2125 < m.kcal < 2410 and user.maint_mode == "blend"
    # Вес растёт 0,3 кг/нед при том же дневнике → по весам ~1794, разрыв 616 > 2σ. Семь
    # взвешиваний — весы замер не перебивают, смесь (D-112, AC-343); двенадцать — весы и пометка.
    up7 = [(d, 86.0 + 0.043 * (24 - d)) for d in (1, 4, 8, 12, 16, 20, 24)]
    s = _service([first, SCAN], now, 2125)
    _weighed(s, now, up7)
    b7 = await s.maintenance(user)
    assert b7 is not None and b7.source == "blend" and not b7.diverged, b7
    assert b7.trend is not None and b7.trend.window_days == 84, b7.trend
    up = [(d, 86.0 + 0.043 * (24 - d)) for d in (1, 3, 5, 7, 9, 11, 13, 15, 17, 19, 21, 24)]
    s = _service([first, SCAN], now, 2125)
    _weighed(s, now, up)
    d = await s.maintenance(user)
    assert d is not None and d.source == "trend" and d.diverged and 1780 <= d.kcal <= 1810, d
    assert d.trend is not None and d.trend.window_days == 42
    assert user.maint_mode == "trend"
    z = zones(2095, "cut", d.kcal, d.source, d.diverged)
    assert z is not None and zones_json_ok(z)
    # Весов мало — замер и «калибруется», режим не трогаем.
    s = _service([first, SCAN], now, 2125)
    _weighed(s, now, flat[:3])
    c = await s.maintenance(user)
    assert c is not None and c.calibrating and c.source == "energy" and user.maint_mode == "trend"
    # Замера нет — одни весы.
    s = _service([], now, 2125)
    _weighed(s, now, flat)
    t = await s.maintenance(user)
    assert t is not None and t.source == "trend" and not t.diverged


async def test_поддержание_владельца_после_d112() -> None:
    """AC-342 (D-112): 8 взвешиваний за 42 дня, 5 из них днём, праздник в окне — раньше весы
    перебивали InBody. Окно растёт до 84 дней, дневные взвешивания весят меньше утренних, утро
    дня побеждает вечер того же дня — и выходит смесь, а цель снова в жиросжигании."""
    from app.application.entities import WeightLog
    from app.domain import maintenance as maint

    now = datetime(2026, 12, 22, 7, 0, tzinfo=UTC)   # 14:00 по Вьетнаму
    user = _user()
    # (дней назад, час по местному, кг): ряд того же вида, что у владельца (не его записи):
    # редкие взвешивания, дыра в 3,5 недели, половина — днём или вечером.
    w = [(84, 10, 91.3), (74, 10, 89.2), (73, 16, 89.9), (66, 9, 88.1), (58, 15, 89.8),
         (57, 14, 89.6), (31, 16, 87.2), (20, 10, 86.3), (15, 11, 85.5), (14, 13, 86.1),
         (6, 10, 86.5), (3, 17, 86.9), (1, 10, 86.3), (1, 18, 86.4), (0, 14, 86.8)]
    s = _service([], now, 2136)
    day0 = datetime(2026, 12, 22, tzinfo=UTC)
    for ago, hour, kg in w:
        s._weights._logs.append(WeightLog(  # noqa: SLF001
            user_id=1, measured_at=day0 - timedelta(days=ago) + timedelta(hours=hour - 7),
            weight_kg=kg))
    t = await s.trend(user)
    assert t.window_days == 84 and t.weighins == 14 and t.daytime == 7, t
    assert t.estimate is not None and 2450 <= t.estimate.kcal <= 2560, t
    m = maint.choose(maint.body_estimate(2740, "energy", 170), t, "trend")
    assert m is not None and m.source == "blend" and 2540 <= m.kcal <= 2620, m
    z = zones(2095, "cut", m.kcal, m.source, m.diverged)
    assert z is not None and z.goal_zone == "cut" and not z.goal_off   # AC-344
    old = zones(2095, "cut", 2176, "trend", True)
    assert old is not None and old.goal_zone == "maintain" and old.goal_off


def zones_json_ok(z) -> bool:
    from app.domain.zones import zones_json

    j = zones_json(z)
    return j is not None and j["diverged"] is True and j["source"] == "trend"


def test_неделя_сверх_цели_в_зоне_не_перебор() -> None:
    """AC-323: неделя чуть выше плана, а средний день в зоне жиросжигания — «сверх цели», не
    «перебор»: ни жёлтого героя, ни бейджа. Средний день в поддержании — прежний «перебор»."""
    from app.bot.ui import screens
    from app.bot.ui.kit import SAFE
    from app.bot.ui.widgets import week_strip
    from app.domain.zones import week_tone
    from tests.unit.test_ui_widths import _week_lines, week_ctx

    zw = zones(2176, "cut", 2740, "energy")  # цель недели фикстуры 2176
    d = replace(week_ctx([2190, 2180, 400, None, None, None, None], 2), zones=zw)
    w = d.week_bal
    assert w is not None and round(w.balance_kcal) == 18 and w.verdict == "over"
    assert week_tone(zw, w) == "ok"

    v = screens.week_view(d)
    assert not isinstance(v, str) and not v.over and v.sub.startswith("жиросжигание ✅ · ")
    html = screens.week(d)
    assert "<h2>сверх цели 18 ккал</h2><p>жиросжигание ✅<br>" in html
    assert "перебор" not in html
    for line, width in _week_lines(html):
        assert width <= SAFE, f"{width:.0f} > {SAFE}: {line}"
    assert "сверх цели 18 ккал" in blocks.week_balance(d)
    sun = replace(d, week_bal=replace(w, today=w.end))
    assert "в среднем зона жиросжигания" in blocks.week_balance(sun)

    s = week_strip(w, w.today, zw)
    assert s is not None and s[0] == "Сверх цели за неделю" and s[2] == 0
    assert "сверх цели 18" in s[4]
    old = week_strip(w, w.today)
    assert old is not None and old[0] == "Перебор за неделю" and old[2] == 1, "без зон — как было"

    j = week_json(w, zw)
    assert (j["tone"], j["zone"]) == ("ok", "cut")
    assert (week_json(w)["tone"], week_json(w)["zone"]) == (None, None)

    # Средний день 2700 — поддержание при похудении: это уже перебор, жёлтый.
    hot = replace(week_ctx([2700, 2700, 400, None, None, None, None], 2), zones=zw)
    assert hot.week_bal is not None and week_tone(zw, hot.week_bal) == "warn"
    hv = screens.week_view(hot)
    assert not isinstance(hv, str) and hv.over and "перебор" in hv.hero
