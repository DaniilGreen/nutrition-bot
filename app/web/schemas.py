"""Превращение доменных объектов в JSON. Одно место на весь API, чтобы форма
ответа не расползлась по обработчикам.

Здесь только раскладка полей: ни одного расчёта КБЖУ (INV-1), ни одного
обращения к репозиториям.
"""
from __future__ import annotations

from datetime import date, timedelta
from math import ceil
from typing import Any
from zoneinfo import ZoneInfo

from app.application.body_scans import GoalProposal, Overview
from app.application.entities import Meal, MealItem, User
from app.application.period import PeriodReport
from app.application.results import MealSession
from app.domain import energy
from app.domain import weight_line as wl
from app.domain.body_scan import SEGMENTS, BodyScan, Change
from app.domain.checks import Check
from app.domain.goals import ACTIVITY_FACTORS, TARGET_FACTORS, Goal, Remaining
from app.domain.maintenance import MIN_WEIGHINS, TRUST_WEIGHINS, Maintenance
from app.domain.period import THRESHOLDS, Summary, word
from app.domain.timeframe import local_date
from app.domain.week import WeekBalance
from app.domain.zones import Zones, week_tone, zones_json


def goal_json(goal: Goal) -> dict[str, Any]:
    return {
        "kcal": goal.daily_kcal,
        "protein_g": goal.protein_g,
        "fat_g": goal.fat_g,
        "carb_g": goal.carb_g,
        "target": goal.target,
    }


def user_json(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "name": user.name,
        "timezone": user.timezone,
        "onboarded": user.onboarded_at is not None,
    }


def item_json(item: MealItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "name": item.name_snapshot,
        "grams": round(item.grams, 1),
        "kcal": round(item.macros.kcal, 1),
        "protein_g": round(item.macros.protein, 1),
        "fat_g": round(item.macros.fat, 1),
        "carb_g": round(item.macros.carb, 1),
        "product_id": item.product_id,
        # D-116.1: правка веса выучила штуку каталога — фронт скажет об этом в тосте.
        "learned_piece_g": item.learned_piece_g,
        "piece_was_g": item.piece_was_g,
        # INV-13: «≈» рисует фронт по этому флагу. Скрыть его нельзя —
        # пользователь обязан видеть, где цифра оценочная.
        "is_estimate": item.is_estimate,
        # FR-22: цифры назвал сам человек — ни каталог, ни модель. Бот метит
        # такие строки «📋», аппка обязана вести себя так же на тех же данных.
        "is_stated": item.product_id is None and not item.is_estimate,
    }


def meal_json(meal: Meal, tz: str) -> dict[str, Any]:
    local = meal.eaten_at.astimezone(ZoneInfo(tz))
    return {
        "id": meal.id,
        "at": local.strftime("%H:%M"),
        "at_iso": local.isoformat(),
        "input_type": meal.input_type,
        "raw_input": meal.raw_input,
        "kcal": round(meal.totals.kcal, 1),
        "protein_g": round(meal.totals.protein, 1),
        "fat_g": round(meal.totals.fat, 1),
        "carb_g": round(meal.totals.carb, 1),
        "estimated": any(i.is_estimate for i in meal.items),
        "template_name": meal.template_name,  # FR-39.2: набор — бейдж в карточке, кнопка скрыта
        "items": [item_json(i) for i in meal.items],
    }


def session_json(index: int, s: MealSession, tz: str) -> dict[str, Any]:
    """«Приём пищи» (FR-47, MA-INV-79): какие записи и их сумма. Группу считает сервер."""
    zone = ZoneInfo(tz)
    start, end = s.start.astimezone(zone), s.end.astimezone(zone)
    return {
        "index": index,
        "start": start.strftime("%H:%M"),
        "end": end.strftime("%H:%M"),
        "start_iso": start.isoformat(),
        "end_iso": end.isoformat(),
        "meal_ids": s.meal_ids,
        "records": len(s.meals),
        "kcal": round(s.totals.kcal, 1),
        "protein_g": round(s.totals.protein, 1),
        "fat_g": round(s.totals.fat, 1),
        "carb_g": round(s.totals.carb, 1),
        "estimated": s.estimated,
        "template_name": s.meals[0].template_name if len(s.meals) == 1 else None,
    }


def remaining_json(rem: Remaining, z: Zones | None = None) -> dict[str, Any]:
    """Верхняя панель Е (§6.2): крупно то, что ещё можно, а не что съедено. `z` — зоны дня
    (D-106): цвет числа и шкала. Без них (ответы на правки) полей нет — аппка всё равно
    перечитывает день, а старое правило «выше цели» у неё запасное."""
    out = {
        "kcal": round(rem.consumed.kcal, 1),
        "protein_g": round(rem.consumed.protein, 1),
        "fat_g": round(rem.consumed.fat, 1),
        "carb_g": round(rem.consumed.carb, 1),
        "kcal_left": rem.kcal_left,
        "protein_left": rem.protein_left,
        "fat_left": rem.fat_left,
        "carb_left": rem.carb_left,
    }
    if z is not None:  # D-106: цвет числа — по зоне дня, а не «больше цели на 1 ккал»
        out["kcal_tone"] = z.tone(rem.consumed.kcal, rem.goal.daily_kcal)
        out["kcal_zones"] = zones_json(z)
    return out


def logged_json(result: Any, tz: str) -> dict[str, Any]:
    """Ответ на успешную запись: сам приём + остаток дня, чтобы фронт не ходил
    за днём второй раз (§7.2)."""
    return {
        "kind": "logged",
        "meal": meal_json(result.meal, tz),
        "totals": remaining_json(result.remaining),
        # D-111: то же сообщение про другие дни — приёмы там; тост называет их день и ккал.
        "also": [
            {"day_offset": offset, "meal": meal_json(m, tz)}
            for offset, m in getattr(result, "also", [])
        ],
        # D-115.5: это прежняя запись — новой не появилось; фронт говорит «уже записано».
        "duplicate": bool(getattr(result, "duplicate", False)),
    }


def clarify_json(result: Any, draft_id: str, kind: str) -> dict[str, Any]:
    """Уточнение. Черновик наружу не отдаётся — только его идентификатор (§7.1)."""
    return {
        "kind": "clarify",
        # "portion" — ждём вес, вариантов нет и быть не может.
        # "variant" — ждём выбор из предложенных замен имени.
        "ask": kind,
        "draft_id": draft_id,
        "item_name": result.item_name,
        "options": list(getattr(result, "options", []) or []),
    }


def product_json(p: Any, uses: int, usual_grams: float | None = None) -> dict[str, Any]:
    """Карточка продукта. `source` наружу нужен: он объясняет, почему цифре
    можно верить — этикетка это не то же, что оценка модели.

    `usual_grams` — привычная граммовка человека; без неё тап по строке
    каталога не знает, сколько записывать (MA-INV-24).
    """
    return {
        "id": p.id,
        "name": p.display_name,
        "key": p.canonical_key,
        "category": p.category,
        "kcal_per_100g": p.density.kcal_per_100g,
        "protein_per_100g": p.density.protein_per_100g,
        "fat_per_100g": p.density.fat_per_100g,
        "carb_per_100g": p.density.carb_per_100g,
        "unit_weight_g": p.unit_weight_g,
        "default_portion_g": p.default_portion_g,
        "source": p.source,
        "uses": uses,
        # Своя граммовка, иначе курируемый размер порции, иначе 100 г.
        "usual_grams": round(
            usual_grams or p.default_portion_g or p.unit_weight_g or 100.0, 1
        ),
    }


def week_json(w: WeekBalance, z: Zones | None = None) -> dict[str, Any]:
    """Недельный баланс (§6.23). Зоны (D-106) — одни на неделю: поддержание — про тело, не
    про план; цвет дня — по ним и по цели ТОГО дня (goal_history)."""
    return {
        "start": w.start.isoformat(),
        "end": w.end.isoformat(),
        "today": w.today.isoformat(),
        "goal_kcal": round(w.goal_kcal),
        "week_goal_kcal": round(w.week_goal_kcal),
        "consumed_kcal": round(w.consumed_kcal),
        "balance_kcal": round(w.balance_kcal),
        "logged_days": w.logged_days,
        "counted_days": w.counted_days,
        "past_logged_days": w.past_logged_days,
        "past_days": w.past_days,  # прошедшие с регистрации — то же «из M», что у бота (FR-48)
        "average_kcal": round(w.average_kcal),
        "days": [
            {"date": d.day.isoformat(), "kcal": None if d.kcal is None else round(d.kcal),
             "over": d.over,
             "tone": None if z is None or d.kcal is None else z.tone(d.kcal, d.goal_kcal)}
            for d in w.days
        ],
        "zones": zones_json(z),
        # Цвет недели по среднему вошедшему дню (D-106): «ok» — выше плана, но в зоне своей
        # цели, герой — «сверх цели», не «перебор». zone — какая это зона словами.
        "tone": week_tone(z, w),
        "zone": None if z is None or not w.counted_days else z.zone(w.average_kcal),
        "remaining_days": w.remaining_days,
        "per_day_kcal": w.per_day_kcal,
        "floor_hit": w.floor_hit,
        "verdict": w.verdict,
    }


SCAN_FIELDS = (
    "weight_kg", "skeletal_muscle_kg", "body_fat_kg", "body_fat_pct", "fat_free_kg",
    "visceral_level", "bmr_kcal", "water_l", "protein_kg", "minerals_kg",
    "height_cm", "age", "smi", "inbody_score",
)


def scan_json(s: BodyScan, tz: str, photo: int | None = None) -> dict[str, Any]:
    local = s.measured_at.astimezone(ZoneInfo(tz))
    out: dict[str, Any] = {f: getattr(s, f) for f in SCAN_FIELDS}
    out.update({
        "id": s.id,
        "photo": photo,   # снимок бланка (D-110)
        "measured_at": s.measured_at.isoformat(),
        "date": local.date().isoformat(),
        "time": local.strftime("%H:%M"),
        "sex": s.sex,
        "device": s.device,
        # Сегменты — вложенным объектом: фронт рисует схему тела пятью слотами,
        # а обратно правкой полей они не возвращаются (§6.24).
        "segments": None if s.lean_trunk_kg is None else {
            seg: {"lean": getattr(s, f"lean_{seg}_kg"), "fat": getattr(s, f"fat_{seg}_kg")}
            for seg in SEGMENTS
        },
    })
    return out


def change_json(c: Change | None) -> dict[str, Any] | None:
    if c is None:
        return None
    return {
        "days": c.days, "weight_kg": c.weight_kg, "body_fat_kg": c.body_fat_kg,
        "fat_free_kg": c.fat_free_kg, "skeletal_muscle_kg": c.skeletal_muscle_kg,
        "body_fat_pct": c.body_fat_pct, "visceral_level": c.visceral_level,
        "lean_share": None if c.lean_share is None else round(c.lean_share, 2),
    }


def proposal_json(p: GoalProposal | None) -> dict[str, Any] | None:
    if p is None:
        return None
    return {
        "current": goal_json(p.current),
        "proposed": goal_json(p.proposed),
        "changed": p.changed,
        "bmr_kcal": round(p.bmr_kcal),
        "bmr_source": p.bmr_source,
        "activity": p.activity,
        "activity_factor": ACTIVITY_FACTORS[p.activity],
        "target_factor": TARGET_FACTORS.get(p.current.target, 1.0),
        "burn_kcal": round(p.burn_kcal),
        "base": p.base,
        "tdee_kcal": p.tdee_kcal,
        "fat_free_kg": p.fat_free_kg,
    }


def overview_json(o: Overview, tz: str, photos: dict[int, int] | None = None) -> dict[str, Any]:
    d, sp = o.diary, o.spend
    shots = photos or {}
    return {
        "scans": [scan_json(s, tz, shots.get(s.id or 0)) for s in o.scans],
        "change": change_json(o.last_change),
        "lean_warning": o.lean_warning,
        "stale_days": o.stale_days,
        "inbody_bmr": o.inbody_bmr,
        "formula_bmr": o.formula_bmr,
        "burn_kcal": o.burn_kcal,
        "diary": None if d is None else {
            "verdict": d.verdict, "since": o.diary_since.isoformat() if o.diary_since else None,
            "deficit_kcal": d.deficit_kcal, "expected_kg": d.expected_kg,
            "actual_kg": d.actual_kg, "logged_days": d.logged_days, "days": d.days,
        },
        "energy": None if sp is None else {
            "verdict": sp.verdict, "days": sp.days, "logged_days": sp.logged_days,
            "intake_kcal": sp.intake_kcal, "tdee_kcal": sp.tdee_kcal,
            "error_kcal": sp.error_kcal, "proposable": sp.proposable,
            "need_days": ceil(energy.MIN_LOGGED_SHARE * sp.days),
        },
        "proposal": proposal_json(o.proposal),
        "pace": None if o.pace is None else {
            "days": o.pace.days,
            "fat_kg_per_month": o.pace.fat_kg_per_month,
            "lean_kg_per_month": o.pace.lean_kg_per_month,
            "noise_kg_per_month": o.pace.noise_kg_per_month,
            "meaningful": o.pace.meaningful,
        },
        "forecast": None if o.forecast is None else {
            "verdict": o.forecast.verdict,
            "target_pct": o.forecast.target_pct,
            "months": o.forecast.months,
        },
        # D-113: шкала «Жир» и таблица «между замерами InBody»
        "fat_norm": list(o.fat_norm) if o.fat_norm else None,
        "target_fat_pct": o.target_fat_pct,
        "between": [
            {"from": b.start.isoformat(), "to": b.end.isoformat() if b.end else None,
             "days": b.days, "logged_days": b.logged_days, "intake_kcal": b.intake_kcal,
             "fat_kg": b.fat_kg, "lean_kg": b.lean_kg,
             "spend": None if b.spend is None else {
                 "verdict": b.spend.verdict, "tdee_kcal": b.spend.tdee_kcal,
                 "error_kcal": b.spend.error_kcal}}
            for b in o.between
        ],
    }


# --- D-108: новые «Итоги» -------------------------------------------------------------------

def maintenance_json(m: Maintenance | None) -> dict[str, Any] | None:
    """Поддержание и почему оно такое (D-107): для подсказки и экрана «Почему 2 216»."""
    if m is None:
        return None
    t = m.trend
    th = m.thresholds
    return {
        "kcal": m.kcal, "source": m.source, "error": m.error,
        "diverged": m.diverged, "calibrating": m.calibrating, "mode": m.mode,
        "body": None if m.body is None else {
            "kcal": m.body.kcal, "error": m.body.error, "source": m.body.source},
        "trend": None if t is None else {
            "kcal": t.estimate.kcal if t.estimate else None,
            "error": t.estimate.error if t.estimate else None,
            "weighins": t.weighins, "span_days": t.span_days, "full_days": t.full_days,
            "intake_kcal": t.intake_kcal, "slope_kg_week": t.slope_kg_week,
            "window_days": t.window_days, "need_weighins": MIN_WEIGHINS,
            "daytime": t.daytime, "trust_weighins": TRUST_WEIGHINS,
        },
        "gap_kcal": m.gap_kcal, "sigma": m.gap_sigma,
        "diverge_kcal": th[0] if th else None, "return_kcal": th[1] if th else None,
    }


def _summary_json(s: Summary) -> dict[str, Any]:
    sc = s.scale
    return {
        "from": s.start.isoformat(), "to": s.end.isoformat(), "days": s.days,
        "counts": s.counts, "full_days": s.full_days,
        "kcal_per_day": s.kcal_per_day, "protein_per_day": s.protein_per_day,
        "delta_per_day": s.delta_per_day, "delta_total": s.delta_total,
        "below": {"days": s.below[0], "kcal": s.below[1]},
        "above": {"days": s.above[0], "kcal": s.above[1]},
        "bulk": {"days": s.bulk[0], "kcal": s.bulk[1]},
        "weeks": [{"from": w.isoformat(), "kcal": k, "days": n} for w, k, n in s.weeks],
        "scale": None if sc is None else {
            "from": sc[0].isoformat(), "from_kg": sc[1], "to": sc[2].isoformat(), "to_kg": sc[3],
            "delta_kg": s.scale_kg},
        "diary_kg": s.diary_kg, "agrees": s.agrees,
    }


def check_json(
    c: Check, tz: str, start_h: int = 0, photos: dict[int, list[int]] | None = None
) -> dict[str, Any]:
    at = c.at.astimezone(ZoneInfo(tz)) if c.at else None
    shots = (photos or {}).get(c.meal_id) or []
    return {
        "key": c.key, "kind": c.kind, "meal_id": c.meal_id, "item_id": c.item_id,
        "title": c.title, "detail": c.detail, "delta_kcal": c.delta_kcal,
        "fix_grams": c.fix_grams, "input_type": c.input_type,
        "at": at.isoformat() if at else None,
        # День человека (с началом суток): запись в 01:30 — ещё вчера, туда и «Открыть день».
        "day": local_date(c.at, tz, start_h).isoformat() if c.at else None,
        "photo": shots[0] if shots else None,   # D-109: сверить находку с самим снимком
    }


def contributors(r: PeriodReport) -> list[dict[str, Any]]:
    """Из чего сложился период: пять слагаемых, у каждого слово и доля (Oura)."""
    s = r.now
    full = max(s.full_days, 1)
    own = {"cut": "cut", "maintain": "maintain", "bulk": "bulk"}.get(r.target, "maintain")
    in_zone = s.counts.get(own, 0)
    # Находки этих же суток против их калорий: 30 дней «Проверь записи» на ккал недели
    # роняли «Точность» от старых записей (AC-345).
    checked = sum(abs(c.delta_kcal or 0) for c in r.period_checks)
    acc = 1 - checked / r.total_kcal if r.total_kcal else 1.0
    prot = (s.protein_per_day or 0) / r.goal_protein if r.goal_protein else 1.0
    # D-113: начало зоны нормы на шкале «Белок» — порог слова «Хорошо»
    norm_from = round(THRESHOLDS["protein"][0] * r.goal_protein)
    rows = [
        ("zone", in_zone / full if s.full_days else 0.0,
         {"days": in_zone, "full_days": s.full_days, "zone": own}),
        ("protein", min(prot, 1.0),
         {"grams": s.protein_per_day, "goal": r.goal_protein, "norm_from": norm_from}),
        ("complete", s.full_days / s.days,
         {"full_days": s.full_days, "days": s.days, "partial": s.counts["partial"],
          "empty": s.counts["empty"]}),
        ("accuracy", max(acc, 0.0), {"checks": len(r.period_checks), "kcal": round(checked)}),
        ("sober", r.sober_days / s.days, {"days": r.sober_days, "of": s.days}),
    ]
    return [{"key": k, "share": round(v, 3), "word": word(k, v), **extra} for k, v, extra in rows]


def weight_json(r: PeriodReport) -> dict[str, Any] | None:
    """Герой «Вес» (D-113): тренд на последний день со взвешиванием, разница за период и само
    последнее взвешивание как записано. Линии нет — None."""
    if not r.line:
        return None
    now = r.line[-1]
    last = r.last_weight
    return {
        "kg": round(now.kg, 1), "date": now.day.isoformat(),
        "delta_kg": wl.change(r.line, r.now.start), "weighins": r.weighins,
        "raw_kg": last.weight_kg if last else None,
    }


WEIGHT_RANGES = (30, 90, 180)


def weight_line_json(line: list[wl.Point], logs: list[Any], today: date) -> dict[str, Any]:
    """Линия тренда для графиков и разница за 1 / 3 / 6 месяцев и всё время (D-113, AC-350)."""
    if not line:
        return {"trend": [], "now": None, "ranges": {}}
    ranges: dict[str, float | None] = {
        str(d): wl.change(line, today - timedelta(days=d)) for d in WEIGHT_RANGES}
    ranges["all"] = wl.change(line, line[0].day)
    last = logs[-1] if logs else None
    return {
        "trend": [{"date": p.day.isoformat(), "kg": p.kg,
                   **({"restart": True} if p.restart else {})} for p in line],
        "now": {"kg": round(line[-1].kg, 1), "date": line[-1].day.isoformat(),
                "raw_kg": last.weight_kg if last else None},
        "ranges": ranges,
    }


KCAL_SCALE_MIN = 600


def kcal_scale(r: PeriodReport) -> int:
    """Полуширина шкалы «Калории» (D-113), ккал в день: не меньше 600, и маркер с усом
    помещаются целиком. Шаг — 100."""
    d = abs(r.now.delta_per_day or 0.0)
    err = r.maintenance.error if r.maintenance else 0.0
    return max(KCAL_SCALE_MIN, ceil((d + err + 100) / 100) * 100)


LOOK_MAX = 3
LOOK_PARTS = ("complete", "accuracy", "sober")


def look(r: PeriodReport) -> list[dict[str, Any]]:
    """«Посмотреть» (D-113, AC-351): только исключения, не больше трёх, по порядку важности."""
    out: list[dict[str, Any]] = []
    m, z, s = r.maintenance, r.zones, r.now
    t = m.trend if m else None
    if m is not None and m.diverged and m.body is not None and t is not None and t.estimate:
        out.append({"key": "diverged", "trend_kcal": t.estimate.kcal, "body_kcal": m.body.kcal,
                    "body_source": m.body.source})
    if z.goal_off:
        out.append({"key": "goal_off", "goal_kcal": round(z.goal_kcal or 0),
                    "goal_zone": z.goal_zone, "cut_below": round(z.cut_below),
                    "bulk_above": round(z.bulk_above)})
    if r.checks:
        out.append({"key": "checks", "count": len(r.checks),
                    "kcal": round(sum(abs(c.delta_kcal or 0) for c in r.checks))})
    if s.agrees is False:
        out.append({"key": "diary", "scale_kg": s.scale_kg, "diary_kg": s.diary_kg})
    if t is not None and t.weighins >= 4 and 2 * t.daytime > t.weighins:
        out.append({"key": "daytime", "daytime": t.daytime, "weighins": t.weighins})
    for c in contributors(r):
        if c["key"] in LOOK_PARTS and c["word"] == "attention":
            out.append({"key": "part", "part": c["key"], "share": c["share"]})
    return out[:LOOK_MAX]


def period_json(
    r: PeriodReport, tz: str, start_h: int = 0, photos: dict[int, list[int]] | None = None
) -> dict[str, Any]:
    s = r.now
    return {
        "days": r.days, "goal_kcal": r.goal_kcal, "goal_protein": r.goal_protein,
        "target": r.target, "zones": zones_json(r.zones),
        "maintenance": maintenance_json(r.maintenance),
        "now": _summary_json(s), "before": _summary_json(r.before),
        "daily": [
            {"date": d.day.isoformat(), "kcal": round(d.kcal), "protein": round(d.protein),
             "meals": d.meals, "kind": s.kind[d.day],
             "tone": r.zones.tone(d.kcal, d.goal_kcal) if d.meals else None}
            for d in r.daily
        ],
        "expected": [{"date": d.isoformat(), "kg": kg} for d, kg in s.expected],
        "total_kcal": r.total_kcal,
        "categories": [
            {"key": c.key, "kcal": c.kcal, "days": c.days, "examples": c.examples,
             "share": round(c.kcal / r.total_kcal, 3) if r.total_kcal else 0.0}
            for c in r.categories
        ],
        "contributors": contributors(r),
        "weight": weight_json(r),
        "kcal_scale": kcal_scale(r),
        "look": look(r),
        "checks": {
            "count": len(r.checks),
            "kcal": round(sum(abs(c.delta_kcal or 0) for c in r.checks)),
            "top": [check_json(c, tz, start_h, photos) for c in r.checks[:3]],
        },
    }
