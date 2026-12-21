"""Данные HTML-виджетов (FR-49): `chat_data` и подписи из тех же сервисов `Assistant`, что у
rich-экранов (MA-INV-1). Полный `gather()` виджету не нужен: он считает неделю и месяц, а виджет
дня пересобирается после каждого апдейта человека.

Шаблон виджета статичен (`app/bot/widgets/<имя>.html`), всё конкретное — здесь, JSON ≤ 1024
байт (W-INV-3). Числа посчитаны Python'ом (W-INV-1): JS их только рисует.

Формат `today` (v1), ключи короткие — бюджет 1024 байта UTF-8, а кириллица по два байта:
  d   ISO-дата дня (ключ запроса `t:<d>`)        dl  «вт, 10 ноя»       at  «14:20» — свежесть
  sh  час начала суток человека
  g   цель [ккал, Б, Ж, У]                        e   съедено [ккал, Б, Ж, У]
  l   осталось [ккал, Б] (`Remaining`, со знаком)  pk  белок на кг веса (нет веса — нет ключа)
  f   третья ячейка подвала [подпись, значение]: «Вес» / «Приёмов» (`foot_third`, D-78)
  w   плашка недели (`week_strip`, D-80); нет ключа — плашки нет
  s   пилюля серии словами: «🔥 76 дн. подряд ❄» / «28 из 30 дн.» (D-44, D-57, D-77)
  h   [[индекс часа, ккал, записей]] — все часы с записями (никогда не режутся)
  it  [[индекс часа, «мм», имя, ккал, ≈ 0/1, граммы (0 — без веса), Б, Ж, У, id записи, id позиции
      (запись из одной позиции с весом — её вес правится прямо в виджете, D-74; иначе 0)]] — свежие
      первыми (режутся с хвоста);
      записей часа в `h` больше, чем в `it`, — виджет пишет «ещё N — в приложении»
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from html import escape, unescape
from typing import Any
from zoneinfo import ZoneInfo

from app.application.entities import Meal
from app.application.results import DailyStats, MealSession
from app.bot.formatters import scan_notes, scan_rows
from app.bot.keyboards import (
    PHOTO_PREFIX,
    PROD_FIX_PREFIX,
    PROD_RENAME_PREFIX,
    WIZ_CANCEL,
    weighable,
)
from app.bot.quick import Frequent, parse_op
from app.bot.ui.context import DayContext
from app.bot.ui.kit import MON, WD, macros_rows, pct
from app.bot.ui.screens import WeekView, week_hits
from app.domain.goals import Goal, Remaining
from app.domain.inedible import edible_grams, edible_ratio
from app.domain.nutrition import macros_for_grams
from app.domain.streak import Streak
from app.domain.timeframe import local_date
from app.domain.value_objects import Macros
from app.domain.week import WeekBalance
from app.domain.zones import Zones, week_tone

LIMIT = 1024  # байт UTF-8 на chat_data / ответ запроса (Bot API 10.4)
# Имя целиком, пока влезает в бюджет: по ширине строку режет CSS (`text-overflow`); ступени
# короче — только чтобы не выкидывать записи из ленты.
NAME_STEPS = (60, 22, 16, 12)


def _name(meal: Meal, limit: int) -> str:
    """Имя записи — то, что записано (MA-INV-64): позиции через запятую, больше двух — «+N»."""
    names = [i.name_snapshot.strip() for i in meal.items] or [meal.raw_input.strip()]
    text = ", ".join(names[:2]) + (f" +{len(names) - 2}" if len(names) > 2 else "")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _dump(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def size(text: str) -> int:
    return len(text.encode())


def card_data(
    title: str, rows: Sequence[Sequence[Any]], *, mark: str = "", notes: Sequence[str] = (),
    kb: Sequence[Sequence[str]] = (), keep_notes: bool = False,
    chips: Sequence[Sequence[str]] = (), dense: bool = False,
) -> str | None:
    """`chat_data` общей карточки `card` (D-88). None — не влезла в бюджет: вызывающий шлёт текст.

    Формат v1:
      hd  заголовок            mk  пометка рядом (мелко)
      r   [[название, значение, подстрока, зачёркнута 0/1, чипы [[текст, callback_data]]]] —
          либо вместо чипов id строки: тогда чипы общие, из `ch`, и код = префикс + id
      ch  общие чипы строк [[текст, префикс callback_data]] (список однотипных строк)
      dn  1 — плотные строки
      n   строки под списком   kb  кнопки экрана [[текст, callback_data, стиль go|no|""]]
    Всё текстовое — HTML-безопасным (шаблон кладёт в innerHTML). Не влезает — режутся названия,
    потом уходят подстроки и подсказки; позиции и кнопки остаются до конца. `keep_notes` —
    строки под списком несут предупреждения (бланк InBody): их не режем, не влезло — None."""
    base: dict[str, Any] = {"v": 1, "hd": escape(title), "mk": mark,
                            "n": [escape(n) for n in notes], "kb": [list(b) for b in kb]}
    if chips:
        base["ch"] = [list(c) for c in chips]
    if dense:
        base["dn"] = 1  # плотные строки: длинный список показателей (бланк) — в потолок 600 px
    for limit, subs, keep in ((60, True, 9), (32, True, 9), (22, True, 9), (22, False, 1),
                              (16, False, 1), (12, False, 0)):
        if keep_notes and keep < len(notes):
            return None
        base["n"] = [escape(n) for n in notes][:keep]  # подсказки уходят раньше позиций
        out = []
        for name, value, sub, off, own in rows:
            name = name if len(name) <= limit else name[: limit - 1].rstrip() + "…"
            own = own if isinstance(own, int | str) else [list(c) for c in own]
            out.append([escape(name), escape(str(value)), escape(sub) if subs else "",
                        int(bool(off)), own])
        text = _dump({**base, "r": out})
        if size(text) <= LIMIT:
            return text
    return None


def photo_card_data(
    plate: Any, raw_names: Sequence[str], grams: Sequence[float], *, weighed: bool,
    off: Sequence[int], guessed: Sequence[bool], peeled: Sequence[int],
) -> str | None:
    """Карточка блюда по фото виджетом (FR-34, D-88) — те же строки, что `format_photo_card`, и те
    же действия, что `photo_keyboard`: убрать/вернуть позицию, вычет несъедобного, «Записать»."""
    comps = plate.components
    kept = [guessed[i] for i in range(len(comps)) if i not in off]
    mark = ("вес на глаз" if kept and all(kept)
            else "вес частично на глаз" if any(kept) else "взвешено")
    rows = []
    for i, (c, g) in enumerate(zip(comps, grams, strict=True)):
        edible = edible_grams(c.name, g)
        eats = edible is not None and edible < g and i not in off
        sub = f"съедобно ≈{edible:g} г" if eats else ""
        note = getattr(c, "note", "")
        chips = [["вернуть" if i in off else "убрать", f"{PHOTO_PREFIX}:off:{i}"]]
        if i not in off and edible_ratio(raw_names[i]) is not None:
            chips.append(["вычитать несъедобное" if i in peeled else "без вычета — уже чищено",
                          f"{PHOTO_PREFIX}:peel:{i}"])
        name = c.name + (f" · {note}" if note else "")
        rows.append([name, f"{g:g}\u00a0г", sub, i in off, chips])
    total = sum(g for i, g in enumerate(grams) if i not in off)
    notes = [f"Всего {total:g} г"]
    if not weighed:
        notes.append("Взвешивал? Пришли вес тарелки числом — пересчитаю.")
    notes.append("Поправь словами — «курица 150», «без риса» — или тапни позицию.")
    return card_data(plate.dish or "Блюдо", rows, mark=mark, notes=notes,
                     kb=[["Записать", f"{PHOTO_PREFIX}:ok", "go"], ["Отмена", WIZ_CANCEL, "no"]])


def scan_card_data(check: Any, tz: str, kb: Sequence[Sequence[str]]) -> str | None:
    """Бланк InBody карточкой-виджетом (FR-36, D-88): те же показатели и предупреждения, что у
    текста (`scan_rows`, `scan_notes`). Предупреждения не режутся: не влезло — None, уходит
    текст."""
    s = check.scan
    local = s.measured_at.astimezone(ZoneInfo(tz))
    who = " · ".join(x for x in (f"{s.height_cm:g} см" if s.height_cm else "",
                                 f"{s.age} лет" if s.age else "") if x)
    title = f"{s.device or 'InBody'} · {local:%d.%m.%Y %H:%M}"
    # общий совет «сравнивай в одинаковых условиях» — только в текстовой карточке: виджету
    # важнее влезть в 600 px высоты, предупреждения при этом остаются все
    return card_data(title, scan_rows(check), mark=who, notes=scan_notes(check), kb=kb,
                     keep_notes=True, dense=True)


def products_card_data(products: Sequence[Any], query: str | None) -> str | None:
    """`/products` карточкой-виджетом (FR-15.1, D-88): продукты с моей оценкой КБЖУ; тап по строке —
    «исправить КБЖУ» / «переименовать» (те же `prod_fix:` / `prod_rename:`; числа и имя бот
    спрашивает сообщением)."""
    rows = []
    for p in products:
        if p.id is None:
            continue
        d = p.density
        rows.append([p.display_name, f"{d.kcal_per_100g:g}\u00a0ккал",
                     f"Б{d.protein_per_100g:g} Ж{d.fat_per_100g:g} У{d.carb_per_100g:g}", 0, p.id])
    title = f"Поиск: {query}" if query else "Продукты"
    notes = ["На 100 г. Тапни продукт — исправить КБЖУ или переименовать.",
             "Старый продукт найдёт поиск: /products тофу"]
    return card_data(
        title, rows, mark="" if query else "моя оценка (≈)", notes=notes,
        chips=[["исправить КБЖУ", f"{PROD_FIX_PREFIX}:"],
               ["переименовать", f"{PROD_RENAME_PREFIX}:"]],
    )


def streak_pill(streak: Streak) -> str:
    """Пилюля серии словами (D-77): «🔥 76 дн. подряд», серии нет — покрытие «28 из 30 дн.»."""
    if streak.days:
        return f"🔥 {streak.days} дн. подряд" + (" ❄" if streak.frozen else "")
    return f"{streak.covered} из {streak.of} дн."


def week_strip(
    w: WeekBalance | None, today: date, zones: Zones | None = None,
) -> list[Any] | None:
    """Плашка недели «Сегодня» (D-80) — правила `weekShown`/`weekRight`/`weekLine` аппки (§6.23):
    [заголовок, число, перебор 0/1, правая колонка строками, строка для «Только калорий"]."""
    if w is None or not w.goal_kcal or w.verdict == "empty" or w.days[0].day == today:
        return None
    if not any(d.kcal is not None and d.day < today for d in w.days):
        return None
    if w.verdict == "few_logs":
        return [f"Неделя · записано {w.logged_days} дн.", "", 0, "мало записей", ""]
    over = w.balance_kcal > 0
    calm = over and week_tone(zones, w) == "ok"  # средний день в зоне своей цели (D-106)
    t = next((d for d in w.days if d.day == today), None)
    today_in = t is not None and not t.over  # сегодня ещё не в балансе — оно «оставшееся»
    per = None if w.per_day_kcal is None else round(w.per_day_kcal)
    if w.floor_hit:
        right = "неделю уже не догнать —\nешь по обычной цели"
    elif per is None:
        right = ("сверх цели" if calm else "перебор") if w.verdict == "over" else "в плане"
    elif w.remaining_days == 1:
        right = f"{'на сегодня' if today_in else 'на завтра'}\n{per}"
    else:
        start = "с сегодня по " if today_in and not (t and t.kcal) else "по "
        right = f"до воскресенья\n{start}{per}\nв день"
    word = "сверх цели" if calm else "перебор" if over else "запас"
    line = f"Неделя: {word} {round(abs(w.balance_kcal))}" + (
        f" · до вс по {per}" if per is not None else "")
    return ["Сверх цели за неделю" if calm else "Перебор за неделю" if over else "Запас на неделе",
            f"{round(abs(w.balance_kcal))}\u00a0ккал", int(over and not calm), right, line]


def today_data(
    stats: DailyStats, goal: Goal, weight_kg: float | None, streak: Streak | None,
    now: datetime, start_h: int, foot: str = "weight", week: WeekBalance | None = None,
    zones: Zones | None = None,
) -> str:
    """`chat_data` виджета «Сегодня» (FR-49.1). Всегда ≤ LIMIT байт.

    `foot` — `ui_prefs.foot_third` (D-78): третья ячейка подвала, как в аппке.

    Данные — те же сервисы, что у rich-экрана (`assistant.today`, цель, вес, темп): одна правда
    (MA-INV-1). Полный `gather()` здесь не нужен — он считает неделю и месяц, а виджет
    пересобирается после каждого апдейта человека (D-46)."""
    tz = ZoneInfo(stats.timezone)
    local = now.astimezone(tz)
    day = local_date(now, stats.timezone, start_h)
    c, g = stats.remaining.consumed, goal

    def idx(dt: datetime) -> int:
        return (dt.astimezone(tz).hour - start_h) % 24

    meals = sorted(stats.meals, key=lambda m: m.eaten_at, reverse=True)
    hours: dict[int, list[float]] = {}  # час → [ккал, записей]
    for m in meals:
        hk = hours.setdefault(idx(m.eaten_at), [0.0, 0])
        hk[0] += m.totals.kcal
        hk[1] += 1
    base: dict[str, Any] = {
        "v": 1,
        "d": day.isoformat(),
        "dl": f"{WD[day.weekday()].lower()}, {day.day} {MON[day.month - 1]}",
        "at": local.strftime("%H:%M"),
        "sh": start_h,
        "g": [round(g.daily_kcal), round(g.protein_g), round(g.fat_g), round(g.carb_g)],
        "e": [round(c.kcal), round(c.protein), round(c.fat), round(c.carb)],
        # Остатки — тем же `Remaining`, что у rich-экрана и подписи: JS их не вычитает (W-INV-1).
        "l": [round(stats.remaining.kcal_left), round(stats.remaining.protein_left)],
        **zone_field(zones, c.kcal, g.daily_kcal),
        # Третья ячейка — как в аппке: вес, а без замеров — приёмов (группы FR-47, MA-INV-79).
        "f": (["Вес", f"{weight_kg:.1f}".replace(".", ",")] if foot != "meals" and weight_kg
              else ["Приёмов", len(MealSession.group(stats.meals))]),
        "h": [[h, round(k), int(n)] for h, (k, n) in sorted(hours.items())],
    }
    if (strip := week_strip(week, day, zones)) is not None:
        base["w"] = strip
    if weight_kg:
        base["pk"] = f"{c.protein / weight_kg:.1f}".replace(".", ",")  # готовой строкой (D-85)
    if streak is not None and streak.of > 0:
        base["s"] = streak_pill(streak).replace("🔥 ", "")  # в «Сегодня» — текстом (D-87)

    text = ""
    for limit in NAME_STEPS:
        rows = [
            # имя — HTML-безопасным: шаблон кладёт его в innerHTML без своего экранирования (D-81)
            [idx(m.eaten_at), m.eaten_at.astimezone(tz).strftime("%M"), escape(_name(m, limit)),
             round(m.totals.kcal), int(any(i.is_estimate for i in m.items)),
             round(sum(i.grams or 0 for i in m.items)), round(m.totals.protein),
             round(m.totals.fat), round(m.totals.carb), m.id or 0,
             (m.items[0].id or 0) if len(m.items) == 1 and m.items[0].grams else 0]
            for m in meals
        ]
        while True:
            text = _dump({**base, "it": rows})
            if size(text) <= LIMIT or not rows:
                break
            rows = rows[:-1]  # выпадает самая старая запись; её час с суммой остаётся в `h`
        if len(rows) == len(meals):
            break
    if size(text) > LIMIT:  # ponytail: лента целиком выпала — часы с суммами остались
        text = _dump({**base, "it": []})
    return text


def frequent_data(freq: Frequent) -> str:
    """`chat_data` виджета «⚡ Частое» (FR-49.2): ровно плитки клавиатуры FR-40 — тот же топ,
    те же подписи и граммы (`frequent_tiles`, одна выборка `quick.frequent`), плюс ккал порции.

    Формат v1: {"v":1,"t":[[подпись, хвост, операция, ккал, ≈ 0/1], …]}; операция — `p:<id>:<г>`
    или `s:<ключ набора>`, она же уходит в запрос `w:<операция>:<ключ>`. Ккал продукта —
    граммы × запиннутая плотность (INV-2), набора — его записанный итог (INV-3)."""
    tiles = []
    for t in freq.tiles:
        op = parse_op(t.op)
        kcal, est = 0, 0
        if isinstance(op, tuple) and (prod := freq.products.get(op[0])) is not None:
            kcal = round(macros_for_grams(prod.density, op[1]).kcal)
            est = int(prod.is_estimate)
        elif isinstance(op, str) and (m := freq.sets.get(op)) is not None:
            kcal = round(m.totals.kcal)
            est = int(any(i.is_estimate for i in m.items))
        tiles.append([t.label, t.tail, t.op, kcal, est])
    text = _dump({"v": 1, "t": tiles})
    while size(text) > LIMIT and tiles:  # ponytail: 8 плиток × короткие подписи влезают с запасом
        tiles.pop()
        text = _dump({"v": 1, "t": tiles})
    return text


def weight_data(points: list[tuple[datetime, float]], tz: str, target: str) -> str | None:
    """`chat_data` виджета «⚖️ Вес» (FR-49.3): записанные замеры как есть (D-40).

    Формат v1: "p" — [[дни от первого замера, кг, номер дня замера от "a0"], …]: первое — место на
    оси по настоящему времени, третье — местная дата замера, посчитанная здесь, как у списка
    «📋 Замеры» rich-экрана (JS только прибавляет целые дни к "a0" для подписи тапа);
    "a0" — ISO-дата первого замера; "a"/"z" — подписи краёв оси; "l" — последний;
    "dp" — Δ за период; "dm" — Δ за 4 недели или null; "st" — статус Δ (ok/bad/mute, MA-INV-20);
    "dd" — Δ с прошлого замера (последний − предпоследний: то, что писал текст «Вес записан»).
    Все разности — `weight_change`, как в тексте экрана: числа не разъедутся. None — замеров
    меньше двух (график не нужен, FR-8)."""
    from app.domain.weight_change import weight_change

    zone = ZoneInfo(tz)
    pts = list(points)
    while len(pts) >= 2:
        ch = weight_change(pts)
        assert ch is not None
        t0 = pts[0][0]
        d0 = t0.astimezone(zone).date()
        first, last = d0, pts[-1][0].astimezone(zone).date()
        status = (
            "mute" if target == "maintain" or abs(ch.period_kg) < 0.05
            else "ok" if (ch.period_kg < 0) == (target != "bulk") else "bad"
        )
        data = {
            "v": 1,
            "a0": d0.isoformat(),
            "a": f"{first.day} {MON[first.month - 1]}",
            "z": f"{last.day} {MON[last.month - 1]}",
            "p": [[round((t - t0).total_seconds() / 86400, 1), round(w, 1),
                   (t.astimezone(zone).date() - d0).days] for t, w in pts],
            "l": round(ch.last_kg, 1),
            "dp": ch.period_kg,
            "dm": ch.month_kg,
            "dd": round(pts[-1][1] - pts[-2][1], 1),
            "st": status,
        }
        text = _dump(data)
        if size(text) <= LIMIT:
            return text
        pts = pts[1:]  # старейший замер уходит; Δ «за период» — по показанным, как и было
    return None


MEAL_NAME_STEPS = (28, 18, 12)


def meal_data(
    meal: Meal, left: Remaining, tz: str, *, session_kcal: float | None = None,
    undo: int = 0, deleted: bool = False, head: str | None = None, rows: bool = False,
    kb: list[list[str]] | None = None, zones: Zones | None = None,
) -> str | None:
    """`chat_data` карточки приёма (FR-49.4). None — не влезла в бюджет: вызывающий шлёт rich.

    Формат v1 (ключи короткие — бюджет 1024 байта, ответ на запрос — те же данные + "ok"):
      m   id записи                     at  «13:05» — время записи      dl  «вт, 10 ноя»
      i   [[id позиции, имя, граммы, ккал, ≈ 0/1, вес правится 0/1]] — порядок записи
      k   записью [ккал, Б, Ж, У]
      dy  день записи [[съедено, цель, %] × Ккал, Б, Ж, У] — те же `macros_rows`/`pct`, что у
          rich-карточки (MA-INV-1), от `Remaining` дня записи (вчерашняя — вчерашний день)
      ss  ккал приёма пищи (FR-47), если записей в нём больше одной
      z   что можно вернуть этим виджетом: 0 — ничего, 1 — позицию, 2 — запись
      kc  цвет % ккал дня по зоне (D-106, `zone_field`): «» / --wa / --dg; нет — «выше цели»
      x   1 — запись удалена (карточка показывает «удалена» и «⏪ Вернуть»)
      rv  ревизия (мс): `chatDataChanged` старше показанного виджет пропускает
      hd  шапка вместо «Записал» («📌 Пиши «бургер»» у набора, FR-47); нет ключа — «Записал»
      nb  (только у `merged_data`) имя набора, в который вошла запись
      l   1 — блок дня столбиком (`ui_prefs.card_macros`, D-76); нет ключа — сеткой 2×2
      kb  кнопки карточки [[текст, callback_data]] — жмутся через `k:` (D-82)
      xt, xs  заголовок и строка следа «удалена» / «вошло в набор» (x=1), готовые (D-85)
    Имена — HTML-безопасными: шаблон кладёт их в innerHTML без своего экранирования (D-85).
    Граммы и ккал позиции — снапшот (INV-3); JS лишь предпросматривает пропорцию (W-INV-1)."""
    zone = ZoneInfo(tz)
    at = meal.eaten_at.astimezone(zone)
    can = {i.id for i in weighable(meal)}
    t = meal.totals
    base: dict[str, Any] = {
        "v": 1, "m": meal.id, "at": at.strftime("%H:%M"),
        "dl": f"{WD[at.weekday()].lower()}, {at.day} {MON[at.month - 1]}",
        "k": [round(t.kcal), round(t.protein), round(t.fat), round(t.carb)],
        "dy": [[round(c), round(g), pct(c, g)]
               for _, c, g in macros_rows(left.consumed, left.goal)],
        "z": undo, "x": int(deleted),
        "rv": time.time_ns() // 1_000_000 % 10**10,  # ревизия: старшая правка не ляжет поверх
        **zone_field(zones, left.consumed.kcal, left.goal.daily_kcal, strip=False),
    }
    if session_kcal is not None:
        base["ss"] = round(session_kcal)
    if head:
        base["hd"] = head
    if rows:
        base["l"] = 1
    if kb:
        base["kb"] = kb
    if deleted:
        names = ", ".join(i.name_snapshot.strip() for i in meal.items)
        base["xt"] = "Запись удалена"
        base["xs"] = f"{escape(names[:120])} · {round(t.kcal)}\u00a0ккал"
    for limit in MEAL_NAME_STEPS:
        items = []
        for i in meal.items:
            name = i.name_snapshot.strip()
            name = name if len(name) <= limit else name[: limit - 1].rstrip() + "…"
            grams = round(i.grams, 1) if i.grams else 0
            items.append([i.id, escape(name), grams, round(i.macros.kcal), int(i.is_estimate),
                          int(i.id in can)])
        text = _dump({**base, "i": items})
        if size(text) <= LIMIT - 8:  # запас под "ok":1 в ответе на запрос
            return text
    return None


def merged_data(name: str) -> str:
    """Карточка, где нажали «📌 Приём пищи — в набор», после слияния (FR-47, FR-49.4): её записей
    больше нет — только след «вошло в набор», без позиций и действий."""
    return _dump({
        "v": 1, "m": 0, "x": 1, "z": 0, "hd": "Набор", "i": [],
        "xt": f"Вошло в набор «{escape(name[:64])}»", "xs": "",
        "k": [0, 0, 0, 0], "rv": time.time_ns() // 1_000_000 % 10**10,
    })


def meal_caption(meal: Meal) -> str:
    """«✅ Записал: …» именами — текст, когда карточка-виджет после подтверждения не ушла (FR-49.7).
    У самого виджета подписи нет (D-75)."""
    names = ", ".join(i.name_snapshot.strip() for i in meal.items)
    if len(names) > 120:
        names = names[:119].rstrip() + "…"
    return f"✅ Записал: {names}"


_CELL = {"none": 0, "ok": 1, "low": 2, "over": 3, "warn": 4}


def week_data(v: WeekView, macros: dict[date, Macros], today: date, weeks_ago: int = 0) -> str:
    """`chat_data` виджета «📈 Неделя» (FR-49.5): те же числа, что у rich-экрана (`week_view`).

    Формат v1:
      t   «3–9 ноя»          h  герой словами          hs  строка под ним     ov  1 — перебор
      c   [[«пн 3», клетка 0…4 (нет/в цели/меньше половины/набор/поддержание при похудении — D-106),
           ккал, Б, Ж, У, цель ккал, сегодня 0/1, будущее 0/1]] — семь дней
      zn  зоны [ниже — жиросжигание, выше — набор, поддержание, цель, источник поддержания
          energy|scan|goal] (D-106); нет — без полос. Цвет дня — в клетке, не здесь
      a   средние [ккал, Б, Ж, У] вошедших дней      g  цели [ккал, Б, Ж, У]
      al  «В среднем за 5 дн.»   k  [в цели, судимых дней]   tl  подвал
      wa  недель назад (0 — текущая; листание ‹ › — запрос `k:<wa>`)
    Клетка — правило баланса (§6.23): сегодня не судим, пока не перебор (D-29)."""
    hit, logged = week_hits(v)
    days = []
    for day, goal, cell in zip(v.days, v.goals, v.cells, strict=True):
        m = macros.get(day, Macros(0, 0, 0, 0))
        days.append([
            f"{WD[day.weekday()].lower()} {day.day}", _CELL[cell], round(m.kcal),
            round(m.protein), round(m.fat), round(m.carb), round(goal),
            int(day == today), int(day > today),
        ])
    a, g = v.avg, v.goal
    return _dump({
        # Минимализм (владелец 11.11): под героем ничего — «в плане» и «записано N из M» видно
        # по столбикам; `hs` пустым остаётся для уже отправленных сообщений со старым шаблоном.
        "v": 1, "t": v.title, "h": v.hero, "hs": "", "ov": int(v.over), "c": days,
        "a": [round(a.kcal), round(a.protein), round(a.fat), round(a.carb)],
        "g": [round(g.daily_kcal), round(g.protein_g), round(g.fat_g), round(g.carb_g)],
        "al": v.avg_label, "k": [hit, logged],
        # «Неделя закрыта — с понедельника новая» — очевидно, в виджете не пишем (владелец 11.11)
        "tl": "" if v.tail.startswith("Неделя закрыта") else v.tail, "wa": weeks_ago,
        **({"zn": [v.zones.cut_below, v.zones.bulk_above, v.zones.maintain_kcal, v.zones.target,
                   v.zones.source]} if v.zones else {}),
    })


def _plain(html: str) -> str:
    """Строка rich-блока текстом для виджета: те же слова, что в rich-итоге, без разметки."""
    text = re.sub(r"<br\s*/?>", " ", html)
    return unescape(re.sub(r"<[^>]+>", "", text)).strip()


def zone_field(
    z: Zones | None, kcal: float, goal_kcal: float, *, strip: bool = True
) -> dict[str, Any]:
    """`zn` [ниже — жиросжигание, выше — набор, поддержание, цель cut|maintain|bulk, цвет дня
    ok|warn|over] и `kc` — цвет числа ккал (`--wa`/`--dg`, «» — обычный) — зоны дня (D-106).
    `strip=False` — только `kc`.
    Нет зон — полей нет, картинка и шаблон красят по-старому («выше цели»)."""
    if z is None:
        return {}
    tone = z.tone(kcal, goal_kcal)
    # `kc` — готовый цвет числа ккал шаблонам виджетов («» — обычный): у них 4 КБ (W-INV-3)
    out: dict[str, Any] = {"kc": {"ok": "", "warn": "--wa", "over": "--dg"}[tone]}
    if strip:  # шкале зон картинки нужны и границы; карточке дня и записи — только цвет
        out["zn"] = [z.cut_below, z.bulk_above, z.maintain_kcal, z.target, tone]
    return out


def evening_data(
    d: DayContext, day: date, streak: Streak | None, *, closed: bool = False
) -> str:
    """`chat_data` вечернего итога (FR-49.6): цифры дня и те же слова, что у rich-итога
    (`screens.evening`: перебор, добор белка, неделя, якорь 7 дней) — текстом.

    Формат v1:
      d   ISO-дата дня (запрос `e:c:<d>`)   dl  «вт, 10 ноя»   c  1 — день закрыт «всё записал»
      e   съедено [ккал, Б, Ж, У]            g   цель [ккал, Б, Ж, У]
      nt  строки итога (режутся с хвоста под бюджет)    s  серия, как у «Сегодня» (D-57)
      lo  1 — записано меньше 40 % цели (похоже, не всё попало в бота)"""
    from app.bot.ui import blocks

    c, g = d.today.remaining.consumed, d.goal
    low = c.kcal < g.daily_kcal * 0.4
    notes = [] if low else [blocks.over_note(d), blocks.advice(d)]
    notes += [blocks.week_balance(d), blocks.anchor(d)]
    base: dict[str, Any] = {
        "v": 1, "d": day.isoformat(),
        "dl": f"{WD[day.weekday()].lower()}, {day.day} {MON[day.month - 1]}",
        "c": int(closed), "lo": int(low),
        "e": [round(c.kcal), round(c.protein), round(c.fat), round(c.carb)],
        "g": [round(g.daily_kcal), round(g.protein_g), round(g.fat_g), round(g.carb_g)],
        **zone_field(d.zones, c.kcal, g.daily_kcal),
    }
    if streak is not None and streak.of > 0:
        base["s"] = streak_pill(streak)
    lines = [p for p in (_plain(x) for x in notes) if p]
    text = _dump({**base, "nt": lines})
    while size(text) > LIMIT and lines:
        lines.pop()
        text = _dump({**base, "nt": lines})
    return text


def _diary_words(d: Any, since: date | None) -> tuple[str, str, int]:
    """Сверка «ждали — показали» (`energy.diary_check`) — те же слова, что в «Итогах» аппки."""
    from app.domain.weight_change import kg

    s = f"{since.day:02d}.{since.month:02d}" if since else ""
    if d.verdict == "waiting" and d.days < 7:
        return "Сверка с дневником", f"Появится через неделю записей после замера {s}.", 0
    if d.verdict == "waiting":
        text = (
            f"С {s} по дневнику дефицит ≈ {round(d.deficit_kcal)} ккал — около "
            f"{kg(abs(d.expected_kg))} кг, в основном жир. Следующий замер покажет, сколько ушло."
            if d.deficit_kcal >= 0 else
            f"С {s} записано больше расхода на {round(-d.deficit_kcal)} ккал — около "
            f"{kg(d.expected_kg, sign=True)} кг. Следующий замер покажет, так ли это."
        )
        return "Сверка с дневником", text, 0
    if d.verdict == "few_logs":
        return ("Сверка с дневником",
                f"Записано {d.logged_days} дн. из {d.days} — сверять не по чему.", 0)
    exp, got = kg(d.expected_kg, sign=True), kg(d.actual_kg or 0, sign=True)
    if d.verdict == "agree":
        return "Сходится", f"Ждали {exp} кг, весы показали {got}. Дневнику можно верить.", 0
    if d.verdict == "less_lost":
        return ("Ушло меньше, чем ждали", f"{got} кг вместо {exp}. Обычно так, если не всё "
                "записано или расход ниже расчётного.", 1)
    return ("Ушло больше, чем ждали", f"{got} кг вместо {exp}. Расход, похоже, выше расчётного — "
            "или часть потери вода.", 1)


def burn_data(ov: Any, today: date) -> str:
    """`chat_data` виджета «🔥 Реальный расход» (FR-50): та же сводка `BodyScanService.overview`,
    что у «Итогов» аппки (MA-INV-1) — числа и слова Python, JS рисует.

    Формат v1:
      st  none — замеров нет · wait — нет пары замеров 28–120 дней · few — мало полных дней · ok
      t   расход по замерам, ккал/день   er  погрешность ±   in  съедено в среднем (полный день)
      fb  расход по формуле (обмен × активность)   pp  цель по расходу (можно ставить)
      ld/dd/nd  полных дней / дней в окне / нужно   nt  строка состояния
      dt/dx/da  сверка дневника: заголовок, текст, 1 — тревога"""
    from app.domain import energy

    data: dict[str, Any] = {"v": 1}
    if not ov.scans:
        data.update(st="none", nt="Пришли фото бланка InBody — расход посчитаю по составу тела "
                                  "между двумя замерами с зазором от 4 недель.")
        return _dump(data)
    if ov.burn_kcal:
        data["fb"] = round(ov.burn_kcal)
    sp = ov.spend
    if sp is None or sp.verdict == "short_window":
        base = min((s.measured_at for s in ov.scans
                    if (today - s.measured_at.date()).days <= energy.WINDOW_MAX_DAYS),
                   default=ov.scans[-1].measured_at)
        due = base.date() + timedelta(days=energy.WINDOW_MIN_DAYS)
        data.update(st="wait", nt=(
            f"Нужен замер не раньше {due.day} {MON[due.month - 1]} — тогда расход посчитается "
            "по двум замерам." if due > today else
            "Следующий замер InBody даст расход: зазор с прошлым уже больше 4 недель."))
    elif sp.verdict == "few_logs":
        need = -(-sp.days * 8 // 10)  # ceil(0.8 × дней), как `need_days` в «Итогах»
        data.update(st="few", ld=sp.logged_days, dd=sp.days, nd=need,
                    nt=f"Записано {sp.logged_days} полных дн. из {sp.days}, нужно от {need}.")
    else:
        data.update(st="ok", t=round(sp.tdee_kcal), er=round(sp.error_kcal),
                    **{"in": round(sp.intake_kcal)}, ld=sp.logged_days, dd=sp.days)
        p = ov.proposal
        if sp.proposable and p is not None and p.base == "energy" and p.changed:
            data["pp"] = round(p.proposed.daily_kcal)
        elif not sp.proposable:
            data["nt"] = "Разброс пока широкий — ещё один замер через месяц, и можно будет " \
                         "предложить цель по расходу."
    if ov.diary is not None:
        data["dt"], data["dx"], data["da"] = _diary_words(ov.diary, ov.diary_since)
    return _dump(data)


def confirm_data(items: list[Any]) -> str | None:
    """`chat_data` подтверждения разбора (FR-49.7). None — не влезло: вызывающий задаёт вопросы
    прежней цепочкой.

    Формат v1: {"v":1,"i":[[имя, граммы, к, б, ≈ 0/1, [S,M,L] граммы или 0, режим], …]}
      режим 0 — граммы правятся, к/б — ккал и белок на грамм (та плотность, что запишется)
            1 — вес назван в имени: граммы не правятся, к/б на грамм
            2 — свои КБЖУ (FR-22): к/б — на всю позицию
      граммы 0 — размер не выбран (есть [S,M,L]): «Записать» не пишет, пока не выбран (FR-21)."""
    rows = []
    for p in items:
        mode = 2 if not p.per_gram else 1 if p.fixed else 0
        sizes = [p.sizes["small"], p.sizes["medium"], p.sizes["large"]] if p.sizes else 0
        k, b = (round(p.kcal, 4), round(p.protein, 4)) if p.per_gram else (round(p.kcal),
                                                                           round(p.protein))
        rows.append([p.name if len(p.name) <= 30 else p.name[:29].rstrip() + "…", p.grams, k, b,
                     int(p.estimate), sizes, mode])
    text = _dump({"v": 1, "i": rows})
    return text if size(text) <= LIMIT else None


DAY_NAME_STEPS = (60, 26, 18, 12)  # полное имя, пока влезает: ширину режет CSS


def day_data(dv: Any, rem: Remaining, *, undo: int = 0, zones: Zones | None = None) -> str:
    """`chat_data` «🗒 Истории» (FR-49.8): тот же `day_card`, что у rich-экрана дня (MA-INV-1),
    приёмы пищи — группами `MealSession` (FR-47). Всегда ≤ LIMIT: имена режутся, хвост дня
    уходит в «ещё N — в приложении».

    Формат v1:
      da  дней назад (0 — сегодня)     t  «Сегодня, 10 ноя»     z  1 — есть что «⏪ Вернуть»
      dy  день [[съедено, цель, %] × Ккал, Б, Ж, У] (`macros_rows`/`pct`, как карточка приёма)
      g   приёмы пищи из нескольких записей: [[«18:48–18:56», ккал, ≈ 0/1]]
      e   позиции: [[id записи, id позиции, «чч:мм», имя, граммы, ккал, Б, Ж, У, ≈ 0/1,
           индекс в g или −1, у записи больше одной позиции 0/1]]
      mo  позиций не влезло
      kc  цвет % ккал по зоне дня (D-106, `zone_field`): «» / --wa / --dg; нет — «выше цели»"""
    from app.application.results import MealSession
    from app.bot.ui.screens import _day_title

    zone = ZoneInfo(dv.timezone)
    hm = lambda t: t.astimezone(zone).strftime("%H:%M")  # noqa: E731
    groups: list[list[Any]] = []
    raw: list[tuple[Any, Any, int]] = []
    for s in dv.sessions or MealSession.group(dv.meals):
        gi = -1
        if len(s.meals) > 1:
            gi = len(groups)
            groups.append([f"{hm(s.start)}–{hm(s.end)}",
                           round(sum(m.totals.kcal for m in s.meals)),
                           int(any(i.is_estimate for m in s.meals for i in m.items))])
        raw += [(m, it, gi) for m in s.meals for it in m.items]
    base: dict[str, Any] = {
        "v": 1, "da": dv.days_ago, "t": _day_title(dv), "z": undo, "g": groups,
        "dy": [[round(c), round(g), pct(c, g)] for _, c, g in macros_rows(rem.consumed, rem.goal)],
        **zone_field(zones, rem.consumed.kcal, rem.goal.daily_kcal, strip=False),
    }
    text = ""
    for limit in DAY_NAME_STEPS:
        rows = []
        for m, it, gi in raw:
            name = it.name_snapshot.strip()
            name = name if len(name) <= limit else name[: limit - 1].rstrip() + "…"
            k = it.macros
            # имя — HTML-безопасным: шаблон кладёт его в innerHTML как есть (D-85)
            rows.append([m.id or 0, it.id or 0, hm(m.eaten_at), escape(name), round(it.grams or 0),
                         round(k.kcal), round(k.protein), round(k.fat), round(k.carb),
                         int(it.is_estimate), gi, int(len(m.items) > 1)])
        keep = rows
        while True:
            text = _dump({**base, "e": keep, "mo": len(rows) - len(keep)})
            if size(text) <= LIMIT or not keep:
                break
            keep = keep[:-1]
        if len(keep) == len(rows):
            break
    return text


def goal_data(goal: Goal, weight_kg: float | None, head: str = "") -> str:
    """`chat_data` «🎯 Цели» (FR-49.9): те же числа и г/кг, что у rich-экрана (`goal_screen`).

    Формат v1: hd шапка · tg цель (cut/maintain/bulk) · k ккал · m [[г, «1.9 г/кг» или "", доля ккал
    %] × Б, Ж, У] · wk 1 — вес есть (без веса цель кнопкой не сменить: раскладка — от веса)."""
    p, f, c = goal.protein_g, goal.fat_g, goal.carb_g
    kc = [p * 4, f * 9, c * 4]
    tot = sum(kc) or 1
    per = [f" ({round(p / weight_kg, 1)}\u00a0г/кг)" if weight_kg else "",
           f" ({round(f / weight_kg, 2)}\u00a0г/кг)" if weight_kg else "", ""]
    return _dump({
        "v": 1, "hd": head, "tg": goal.target, "k": round(goal.daily_kcal),
        "wk": int(bool(weight_kg)),
        "m": [[round(g), per[i], round(100 * kc[i] / tot)] for i, g in enumerate((p, f, c))],
    })
