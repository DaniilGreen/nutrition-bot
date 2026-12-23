"""«⚖️ Вес» — тренд, как в мини-аппе, и взвешивания как записаны (FR-8, D-117, AC-378)."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.application.entities import WeightLog
from app.application.results import DailyStats, MonthReport, WeightTrend
from app.bot.ui import screens
from app.bot.ui.context import DayContext
from app.bot.ui.kit import SAFE, lines_of, text_width
from app.domain import weight_line as wl
from app.domain.goals import Goal, remaining
from app.domain.value_objects import Macros
from app.domain.weight_change import demo, kg, weight_change

GOAL = Goal(2200, 165, 61, 248, "cut")
NOW = datetime.now(UTC).replace(microsecond=0)


def _ctx(points: list[tuple[int, float]]) -> DayContext:
    """points — (дней назад, кг)."""
    logs = [WeightLog(1, NOW - timedelta(days=a), w) for a, w in sorted(points)]  # новые первыми
    tz = ZoneInfo("Europe/Moscow")
    days = wl.day_values((x.measured_at.astimezone(tz).date(), x.weight_kg, True) for x in logs)
    empty = MonthReport(7, 0, 0, Macros(0, 0, 0, 0), None)
    return DayContext(
        today=DailyStats(remaining(Macros(0, 0, 0, 0), GOAL), 0, [], "Europe/Moscow"),
        days=[(date(2026, 10, 19) + timedelta(days=i), 0.0) for i in range(7)],
        goal=GOAL, week7=empty, month=empty,
        weight=WeightTrend(logs, "Europe/Moscow"), products=[],
        weight_kg=logs[0].weight_kg if logs else None, local_hour=12, est_kcal_share=0,
        line=wl.line(days), weighins=logs[::-1], local_day=NOW.astimezone(tz).date(),
    )


def test_domain_demo() -> None:
    demo()


def test_screen_shows_trend_and_raw() -> None:
    """AC-378: крупно тренд, рядом весы как записаны; скачок за день тренд почти не двигает."""
    d = _ctx([(28, 86.8), (14, 86.1), (3, 85.9), (0, 84.2)])
    html = screens.weight(d)
    trend = d.line[-1].kg
    assert trend > 84.2 + 1 and f"<b>{kg(trend)} кг</b> · тренд" in html
    assert "весы 84,2 · сегодня" in html
    assert "<b>86,8</b> кг" in html and "<b>84,2</b> кг" in html  # список — как записано


def test_deltas_match_app_ranges() -> None:
    """AC-378: разницы — те же числа, что `ranges` у `/api/stats/weight`."""
    from app.web.schemas import weight_line_json

    d = _ctx([(120, 91.0), (110, 90.4), (60, 88.0), (50, 87.7), (40, 87.0), (28, 86.8), (0, 85.0)])
    assert d.local_day is not None
    app = weight_line_json(d.line, d.weighins, d.local_day)["ranges"]
    assert d.weight_deltas == [("за месяц", app["30"]), ("за 3 месяца", app["90"]),
                               ("за всё время", app["all"])]
    html = screens.weight(d)
    assert all(f"{name} {kg(v, sign=True)} кг" in html for name, v in d.weight_deltas)


def test_short_history_has_no_month() -> None:
    """AC-378: линии 20 дней — «за месяц» было бы тем же «за всё время» под чужим именем."""
    d = _ctx([(12, 86.0), (0, 85.0)])
    assert [name for name, _ in d.weight_deltas] == ["за всё время"]
    assert "за месяц" not in screens.weight(d)


def test_two_weighins_one_day_is_not_a_trend() -> None:
    d = _ctx([(0, 85.2)])
    d.weight.logs.append(WeightLog(1, d.weight.logs[0].measured_at, 85.6))
    assert "85,2 кг</b> · последний замер, сегодня" in screens.weight(d)
    assert d.weight_deltas == []


def test_evening_weighin_is_yesterday_next_morning() -> None:
    """«Вчера» — по датам, а не по 24 часам: замер в 23:00 наутро уже вчерашний."""
    d = _ctx([(0, 85.2)])
    tz = ZoneInfo("Europe/Moscow")
    d.weight.logs[0].measured_at = datetime(2026, 12, 22, 23, 0, tzinfo=tz)
    d.local_day = date(2026, 12, 23)
    assert d.days_since_weigh_in == 1


def test_single_weigh_in() -> None:
    html = screens.weight(_ctx([(5, 85.2)]))
    assert "85,2 кг</b> · последний замер, 5 дн. назад" in html
    assert "<details>" not in html  # списка из одного замера нет


def test_no_weigh_ins() -> None:
    assert "Вес ещё не записан" in screens.weight(_ctx([]))


def test_lines_fit() -> None:
    html = screens.weight(_ctx([(40, 101.4), (28, 100.0), (0, 99.9)]))
    assert all(text_width(ln) <= SAFE for ln in lines_of(html))


def test_month_change_picks_closest_to_28_days() -> None:
    d = datetime(2026, 9, 1, tzinfo=UTC)
    pts = [(d, 90.0), (d + timedelta(days=5), 89.0), (d + timedelta(days=33), 88.0)]
    ch = weight_change(pts)
    assert ch is not None and ch.month_kg == -1.0  # сравнили с замером 5-го дня (ближе к −28)
    assert ch.period_kg == -2.0
