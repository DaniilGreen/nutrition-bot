"""Экраны картинкой (FR-51, D-98): SVG-шаблон кодом → PNG через resvg, кнопки — под картинкой.

Данные — те же `chat_data`, что у виджетов (`app/bot/ui/widgets.py`): одна правда с виджетом и
rich-экраном (MA-INV-1). На картинке ничего не выглядит нажимаемым: нет шагов «−/+», вкладок,
стрелок и выделенного выбора — нажимается только клавиатура Telegram под ней.

Макет — тёмная тема виджета (`app/bot/widgets/today.html`): свой фон с зелёным отливом, крупные
цифры, бары. Тему клиента бот не знает, поэтому фон всегда свой. Ширина 390 pt, рендер ×3.
"""
from __future__ import annotations

import asyncio
import json
import logging
import unicodedata
from datetime import date
from html import escape, unescape
from itertools import pairwise
from math import ceil, floor
from typing import TYPE_CHECKING, Any

from app.config import get_settings

if TYPE_CHECKING:
    from app.application.assistant import Assistant
    from app.application.entities import Meal, User
    from app.application.results import DayView, Remaining
    from app.bot.ui.context import DayContext
    from app.domain.streak import Streak
    from app.domain.weight_line import Point
    from app.domain.zones import Zones

logger = logging.getLogger(__name__)

W, P = 390, 14  # ширина и поля, pt
T, M = "#ffffff", "#a7abb2"  # текст, приглушённый
TRACK, KC, PR, FA, CA = "#32363d", "#7c8899", "#3ac8e0", "#ff9f45", "#9a87f4"
WA, DG, OK = "#ffd426", "#ff453a", "#34c759"
FONT = "Inter"


def enabled(user: User) -> bool:
    """Флаг раскатки `SHOTS_USERS` — та же грамматика, что у `WIDGETS_USERS` (D-51)."""
    from app.bot.widgets.live import enabled as flag

    return flag(user, get_settings().shots_users)


# --- примитивы ---------------------------------------------------------------------------------

_NARROW = set("iljI.,:;!|'1()[] ")
_WIDE = set("mwMWЖШЩЮМФЫжшщюмфы%@")


def tw(text: str, size: float, bold: bool = False) -> float:
    """Ширина строки, pt. ponytail: оценка по классам символов Inter (±8 %), не замер шрифта;
    промахнётся — обрезка «…» раньше или позже на символ. Точнее — fontTools по advance width."""
    w = 0.0
    for ch in text:
        w += 0.30 if ch in _NARROW else 0.84 if ch in _WIDE else 0.66 if ch.isupper() else 0.56
    return w * size * (1.05 if bold else 1.0)


def fit(text: str, size: float, max_w: float, bold: bool = False) -> str:
    """Обрезать «…» под ширину; на входе и выходе — обычный текст (экранирует `t()`)."""
    text = " ".join(text.split())
    if tw(text, size, bold) <= max_w:
        return text
    while text and tw(text + "…", size, bold) > max_w:
        text = text[:-1]
    return text.rstrip(" ,·") + "…"


def clean(text: str) -> str:
    """Значки (❄, 🔥, 📌) — долой: в Inter их нет, resvg рисует квадрат, цветного шрифта нет."""
    return "".join(ch for ch in text if unicodedata.category(ch) != "So")


def plain(s: object) -> str:
    """Имена в `chat_data` уже HTML-экранированы (D-81, D-85): назад в текст — обрезать по символам,
    экранировать заново (иначе «…» разрежет `&amp;`)."""
    return unescape(str(s))


def t(x: float, y: float, text: str, size: float = 15, fill: str = T, *, bold: bool = False,
      anchor: str = "start") -> str:
    weight = ' font-weight="700"' if bold else ""
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}"{weight}'
            f' text-anchor="{anchor}">{escape(clean(text).strip())}</text>')


def spans(x: float, y: float, parts: list[tuple[str, float, str, bool]], anchor: str = "start"
          ) -> str:
    """Строка из кусков разного размера и цвета: [(текст, размер, цвет, жирный)]."""
    bold = ' font-weight="700"'
    body = "".join(
        f'<tspan font-size="{s}" fill="{c}"{bold if b else ""}>{escape(clean(txt))}</tspan>'
        for txt, s, c, b in parts
    )
    return (f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" xml:space="preserve">'
            f"{body}</text>")


def card(y: float, h: float) -> str:
    return (f'<rect x="{P}" y="{y:.1f}" width="{W - 2 * P}" height="{h:.1f}" rx="18" fill="#fff"'
            ' fill-opacity="0.055"/>')


def bar(x: float, y: float, w: float, parts: list[tuple[float, str, float]]) -> str:
    """Полоса 6 pt: дорожка + сегменты [(доля 0…1, цвет, непрозрачность)] подряд слева."""
    out = [f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="6" rx="3" fill="{TRACK}"/>']
    at = 0.0
    for frac, color, op in parts:
        frac = max(0.0, min(1.0 - at, frac))
        if frac > 0:
            out.append(f'<rect x="{x + at * w:.1f}" y="{y:.1f}" width="{frac * w:.1f}" height="6"'
                       f' rx="3" fill="{color}" fill-opacity="{op}"/>')
        at += frac
    return "".join(out)


def pill(right: float, y: float, text: str) -> tuple[str, float]:
    """Плашка-бейдж справа налево (не кнопка: без рамки и тени). → (svg, правый край следующей).
    """
    text = clean(text).strip()
    w = tw(text, 12, True) + 18
    x = right - w
    return (f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="22" rx="11" fill="#fff"'
            f' fill-opacity="0.07"/>' + t(x + w / 2, y + 15.5, text, 12, T, bold=True,
                                         anchor="middle")), x - 6


def doc(body: list[str], h: float) -> str:
    """Плоский фон + зелёный отлив только в правом верхнем углу 260×260. Градиенты во весь кадр
    стоили 0,4 с из 0,57 на малинке (замер 14.12.2026): заливка градиентом считается на каждый
    пиксель, а 1170 × 1300 — 1,5 млн пикселей. Отлив дальше угла всё равно прозрачный."""
    h = round(h)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{h}" viewBox="0 0 {W} {h}"'
        f' font-family="{FONT}">'
        '<defs><radialGradient id="sh" cx="1" cy="0" r="1">'
        '<stop offset="0" stop-color="#34c759" stop-opacity="0.2"/>'
        '<stop offset="1" stop-color="#34c759" stop-opacity="0"/></radialGradient></defs>'
        f'<rect width="{W}" height="{h}" fill="#1b1e22"/>'
        f'<rect x="{W - 260}" width="260" height="{min(260, h)}" fill="url(#sh)"/>'
        + "".join(body) + "</svg>"
    )


def num(x: float) -> str:
    """Тысячи — узким пробелом, как у недели виджета: «2 556»."""
    return f"{round(x):,}".replace(",", " ").replace("-", "−")


def kg(x: float, sign: bool = False) -> str:
    s = f"{abs(x):.1f}".replace(".", ",")
    if sign:
        s = ("−" if x < 0 else "+" if x > 0 else "") + s
    return s


def header(title: str, sub: str) -> str:
    title = fit(clean(title).strip(), 22, W - 2 * P, True)
    room = W - 2 * P - tw(title, 22, True) - 8
    sub = fit(sub, 13, room) if sub and room > 40 else ""
    return spans(P, 36, [(title, 22, T, True), ("  " + sub, 13, M, False)])


# --- экраны ------------------------------------------------------------------------------------

def today_svg(d: dict[str, Any]) -> str:
    """«📊 Сегодня»: остатки ккал и белка, жир/углеводы, лента записей (без чипов часов)."""
    g, e, left = d["g"], d["e"], d["l"]
    body = [header("Сегодня", d["dl"])]
    right = W - P
    for text in (d.get("s"), d.get("at")):
        if text:
            svg, right = pill(right, 20, str(text))
            body.append(svg)
    y0, colw = 52, 156
    x1, x2 = P + 14, P + 14 + 156 + 22
    body.append(card(y0, 196))
    over_k, over_p = left[0] < 0, left[1] < 0
    tone = _tone(d, over_k)
    # D-106: выше цели, но в зоне своей цели — не «перебор»: число белое, слово спокойное
    label = ("Сверх цели" if tone == "ok" else "Перебор ккал") if over_k else "Осталось ккал"
    body += [
        t(x1, y0 + 26, label, 13, M),
        t(x1, y0 + 76, num(abs(left[0])), 48, _TONE[tone], bold=True),
        bar(x1, y0 + 92, colw, [(e[0] / g[0] if g[0] else 0, KC, 1)]),
        t(x1, y0 + 116, f"{e[0]} из {g[0]}", 13, M),
        t(x2, y0 + 26, "Перебор белка" if over_p else "Осталось белка", 13, M),
        spans(x2, y0 + 76, [(num(abs(left[1])), 48, OK if over_p else WA, True),
                            (" г", 18, M, False)]),
        bar(x2, y0 + 92, colw, [(e[1] / g[1] if g[1] else 0, PR, 1)]),
        t(x2, y0 + 116, f"{e[1]} из {g[1]}" + (f" · {d['pk']} г/кг" if d.get("pk") else ""),
          13, M),
        f'<rect x="{x1}" y="{y0 + 134}" width="{W - 2 * P - 28}" height="1" fill="#fff"'
        ' fill-opacity="0.08"/>',
    ]
    for x, name, color, i in ((x1, "Жир", FA, 2), (x2, "Углев.", CA, 3)):
        body += [f'<circle cx="{x + 4}" cy="{y0 + 154}" r="4" fill="{color}"/>',
                 t(x + 13, y0 + 158.5, name, 13, M),
                 spans(x, y0 + 182, [(str(e[i]), 18, T, True), (f"/{g[i]}", 15, M, False)])]
    foot = d.get("f") or []
    if len(foot) == 2:
        body += [t(W - P - 14, y0 + 158.5, str(foot[0]), 13, M, anchor="end"),
                 t(W - P - 14, y0 + 182, str(foot[1]), 18, T, bold=True, anchor="end")]

    sh = int(d.get("sh", 0))
    rows = sorted(d.get("it") or [], key=lambda r: (r[0], str(r[1])))
    y = y0 + 196 + 32
    if not rows:
        body.append(t(P, y + 4, "Записей пока нет — напиши, что съел", 15, M))
        return doc(body, y + 26)
    hidden, rows = max(0, len(rows) - 6), rows[-6:]
    if hidden:
        body.append(t(P, y, f"ещё {hidden} раньше", 13, M))
        y += 24
    for r in rows:
        hh = f"{(sh + int(r[0])) % 24:02d}:{r[1]}"
        kcal = ("≈" if r[4] else "") + num(r[3])
        name = fit(plain(r[2]), 16, W - 2 * P - 50 - tw(kcal, 16, True) - 12)
        grams = f"{r[5]} г · " if r[5] else ""
        body += [t(P, y, hh, 15, M), t(P + 50, y, name, 16, T),
                 t(W - P, y, kcal, 16, T, bold=True, anchor="end"),
                 t(P + 50, y + 21, f"{grams}Б{r[6]} Ж{r[7]} У{r[8]}", 13, M)]
        y += 52
    return doc(body, y - 14)


_DAY = (("Ккал", KC), ("Белок", PR), ("Жир", FA), ("Углеводы", CA))


def meal_svg(d: dict[str, Any]) -> str:
    """Карточка записи «Записал»: позиции с граммами (без шагов и корзин) и день записи."""
    title = d.get("hd") or "Записал"
    body = [header(str(title), " · ".join(str(x) for x in (d.get("at"), d.get("dl")) if x))]
    if d.get("x"):  # удалена / вошла в набор: только след
        body.append(t(P, 84, fit(plain(d.get("xt", "")), 24, W - 2 * P, True), 24, T, bold=True))
        y = 112
        if d.get("xs"):
            body.append(t(P, y, fit(plain(d["xs"]), 14, W - 2 * P), 14, M))
            y += 24
        return doc(body, y)
    k = d["k"]
    body.append(spans(P, 100, [(f"+{num(k[0])}", 54, T, True), (" ккал", 18, M, False)]))
    line = [("Б ", 14, M, False), (str(k[1]), 14, T, True), ("  ·  Ж ", 14, M, False),
            (str(k[2]), 14, T, True), ("  ·  У ", 14, M, False), (str(k[3]), 14, T, True)]
    if d.get("ss") is not None:
        line += [("  ·  приём пищи ", 14, M, False), (num(d["ss"]), 14, T, True)]
    body.append(spans(P, 130, line))

    items = d.get("i") or []
    y0, rh = 148, 46
    body.append(card(y0, rh * len(items) + 10))
    for n, it in enumerate(items):
        y = y0 + 5 + n * rh + 29
        kcal = num(it[3])
        grams = f"{kg(it[2]).removesuffix(',0')} г" if it[2] else ""
        kw = tw(kcal, 17, True)
        right_w = kw + (tw(grams, 14) + 14 if grams else 0)
        name = fit(plain(it[1]), 16, W - 2 * P - 28 - right_w - (18 if it[4] else 0) - 10, True)
        parts = [(name, 16, T, True)] + ([(" ≈", 16, M, False)] if it[4] else [])
        body += [spans(P + 14, y, parts), t(W - P - 14, y, kcal, 17, T, bold=True, anchor="end")]
        if grams:
            body.append(t(W - P - 14 - kw - 14, y, grams, 14, M, anchor="end"))
        if n:
            body.append(f'<rect x="{P + 14}" y="{y - 29:.1f}" width="{W - 2 * P - 28}" height="1"'
                        ' fill="#fff" fill-opacity="0.07"/>')
    y1 = y0 + rh * len(items) + 10 + 10
    if d.get("dy"):
        y1 = grid(body, y1, d["dy"], k, tone=_tone(d, d["dy"][0][0] > d["dy"][0][1]))
    return doc(body, y1 + 14)


def grid(body: list[str], y1: float, dy: list[list[float]], part: list[float] | None = None,
         tone: str | None = None) -> float:
    """Карточка дня 2×2: Ккал/Белок/Жир/Углеводы «съедено / цель» с баром. `part` — доля этой
    записи: её кусок бара бледнее. `tone` — цвет % ккал по зоне дня (D-106, `_tone`); нет —
    прежнее «выше цели — красный». → низ карточки."""
    body.append(card(y1, 2 * 74 + 16))
    colw = (W - 2 * P - 28 - 22) / 2
    for i, (c, goal, pct) in enumerate(dy[:4]):
        label, color = _DAY[i]
        x = P + 14 + (i % 2) * (colw + 22)
        y = y1 + 14 + (i // 2) * 74
        this = part[i] / goal if goal and part else 0
        done = c / goal - this if goal else 0
        over = goal and c > goal
        body += [t(x, y + 14, label, 13, M),
                 t(x + colw, y + 14, f"{pct}%", 13,
                   (_TONE.get(tone, T) if tone else DG if over else T) if i == 0 else T,
                   bold=True, anchor="end"),
                 spans(x, y + 40, [(num(c), 19, T, True), (f" / {num(goal)}", 19, M, False)]),
                 bar(x, y + 52, colw, [(done, color, 1), (this, color, 0.55)])]
    return y1 + 2 * 74 + 16


def wrap(text: str, size: float, max_w: float, bold: bool = False) -> list[str]:
    """Перенос по словам под ширину (оценка `tw`). Строки текста-итога и предупреждений бланка
    не режутся — переносятся целиком."""
    lines: list[str] = []
    for word in clean(text).split():
        if lines and tw(lines[-1] + " " + word, size, bold) * 1.05 <= max_w:  # запас оценки
            lines[-1] += " " + word
        else:
            lines.append(word)
    return lines


def para(body: list[str], y: float, text: str, size: float = 15, fill: str = T,
         max_w: float = W - 2 * P, x: float = P, lh: float = 1.4) -> float:
    """Абзац с переносами. → y под ним."""
    for line in wrap(text, size, max_w):
        body.append(t(x, y, line, size, fill))
        y += size * lh
    return y


def _macros(e: list[float]) -> list[tuple[str, float, str, bool]]:
    return [("Б ", 14, M, False), (num(e[1]), 14, T, True), ("  ·  Ж ", 14, M, False),
            (num(e[2]), 14, T, True), ("  ·  У ", 14, M, False), (num(e[3]), 14, T, True)]


_TONE = {"ok": T, "warn": WA, "over": DG}
_NAME = {"cut": "жиросжигание", "maintain": "поддержание", "bulk": "набор"}  # = zones.NAMES
_OF = {"cut": "жиросжигания", "maintain": "поддержания", "bulk": "набора"}


def _tone(d: dict[str, Any], over: bool) -> str:
    """Цвет дня из `zn` или `kc` (D-106, `widgets.zone_field`); нет зон — прежнее «выше цели»."""
    zn = d.get("zn")
    if zn and len(zn) > 4:
        return str(zn[4])
    if "kc" in d:
        return {"--wa": "warn", "--dg": "over"}.get(str(d["kc"]), "ok")
    return "over" if over else "ok"


def _zone(kcal: float, zn: list[Any]) -> str:
    return "cut" if kcal < zn[0] else "bulk" if kcal > zn[1] else "maintain"


def _band_colors(target: object) -> dict[str, str]:
    """Цвет зоны фоном: своя зона цели — зелёная; поддержание при похудении — жёлтое; набор,
    когда цель не набор, — красный; остальное нейтральное."""
    own = target if target in _NAME else "maintain"
    return {"cut": OK if own == "cut" else KC,
            "maintain": OK if own == "maintain" else WA if own == "cut" else KC,
            "bulk": OK if own == "bulk" else DG}


def zone_strip(body: list[str], y: float, kcal: float, goal: float, zn: list[Any]) -> float:
    """Шкала зон дня (D-106): жиросжигание / поддержание / набор, риска цели и точка «съедено».
    Цвета зон приглушены, яркая только точка. `zn` = [ниже, выше, поддержание, цель, цвет].
    → y под подписью."""
    lo_k, hi_k, maint, target, tone = zn[:5]
    x0, w = P, W - 2 * P
    a = max(0.0, min(maint * 0.6, kcal * 0.95, goal * 0.9))
    b = max(maint * 1.3, kcal * 1.05, goal * 1.1)

    def X(v: float) -> float:
        return x0 + (min(max(v, a), b) - a) / (b - a) * w

    colors = _band_colors(target)
    xs = [x0, X(lo_k), X(hi_k), x0 + w]
    for i, key in enumerate(("cut", "maintain", "bulk")):
        if xs[i + 1] - xs[i] > 0.5:
            body.append(f'<rect x="{xs[i]:.1f}" y="{y:.1f}" width="{xs[i + 1] - xs[i]:.1f}"'
                        f' height="8" fill="{colors[key]}" fill-opacity="0.45"/>')
    for v in (lo_k, hi_k):  # стыки зон — тёмным зазором
        body.append(f'<rect x="{X(v) - 1:.1f}" y="{y:.1f}" width="2" height="8" fill="#000"'
                    ' fill-opacity="0.5"/>')
    body.append(f'<rect x="{X(goal) - 1:.1f}" y="{y - 5:.1f}" width="2" height="18" rx="1"'
                ' fill="#fff" fill-opacity="0.7"/>')
    body.append(f'<circle cx="{X(kcal):.1f}" cy="{y + 4:.1f}" r="7" fill="{_TONE.get(tone, T)}"'
                ' stroke="#1b1e22" stroke-width="2.5"/>')
    ly = y + 30
    zone = _zone(kcal, zn)
    body.append(spans(x0, ly, [("зона " + _OF[zone], 14, OK if tone == "ok" else _TONE[tone],
                                True),
                               (f"  ·  поддержание {num(lo_k)}–{num(hi_k)}", 13, M, False)]))
    return ly


def evening_svg(d: dict[str, Any]) -> str:
    """«🌙 Итог дня»: съедено к цели, КБЖУ дня, строки итога (перебор, белок, неделя, якорь)."""
    e, g = d["e"], d["g"]
    body = [header("Итог дня", d["dl"])]
    if d.get("s"):
        body.append(pill(W - P, 20, str(d["s"]))[0])
    zn = d.get("zn")
    tone = _tone(d, e[0] > g[0])
    body.append(spans(P, 104, [(num(e[0]), 58, _TONE.get(tone, T), True),
                               (f" из {num(g[0])} ккал", 18, M, False)]))
    y = 126
    if zn:
        y = zone_strip(body, y + 4, e[0], g[0], zn) + 14
    dy = [[e[i], g[i], round(e[i] / g[i] * 100) if g[i] else 0] for i in range(4)]
    y = grid(body, y, dy, tone=tone) + 30
    notes = list(d.get("nt") or [])
    if d.get("lo"):
        notes.insert(0, "Записано меньше 40 % цели — похоже, не всё попало в бота.")
    for n in notes:
        y = para(body, y, plain(n), 15, T) + 10
    return doc(body, y - 4)


def day_svg(d: dict[str, Any]) -> str:
    """«🗒 История»: день к цели и записи по времени, приёмы пищи — группой (без 🗑 и стрелок:
    они — клавиатурой под картинкой)."""
    body = [header(plain(d["t"]), "")]
    y = grid(body, 52, d["dy"], tone=_tone(d, d["dy"][0][0] > d["dy"][0][1])) + 34
    rows, groups = d.get("e") or [], d.get("g") or []
    if not rows:
        body.append(t(P, y, "В этот день записей нет", 15, M))
        return doc(body, y + 26)
    shown = -2
    for r in rows:
        gi = r[10]
        if gi >= 0 and gi != shown:
            when, kcal, est = groups[gi]
            body += [t(P, y, f"Приём пищи · {when}", 13, M, bold=True),
                     t(W - P, y, ("≈" if est else "") + num(kcal), 13, M, bold=True,
                       anchor="end")]
            y += 26
        shown = gi
        kcal = ("≈" if r[9] else "") + num(r[5])
        x = P + (14 if gi >= 0 else 0)
        name = fit(plain(r[3]), 16, W - P - (x + 50) - tw(kcal, 16, True) - 12)
        grams = f"{r[4]} г · " if r[4] else ""
        body += [t(x, y, r[2], 15, M), t(x + 50, y, name, 16, T),
                 t(W - P, y, kcal, 16, T, bold=True, anchor="end"),
                 t(x + 50, y + 21, f"{grams}Б{r[6]} Ж{r[7]} У{r[8]}", 13, M)]
        y += 52
    if d.get("mo"):
        body.append(t(P, y, f"ещё {d['mo']} — в приложении", 13, M))
        y += 24
    return doc(body, y - 14)


def card_svg(d: dict[str, Any]) -> str:
    """Общая карточка `card_data` (бланк InBody): строки «название — значение», подстрока —
    переносом, ⚠ — жёлтым; предупреждения под списком — все, переносом (MA-INV-50)."""
    body = [header(plain(d["hd"]), plain(d.get("mk", "")))]
    rows = d.get("r") or []
    y0, y = 52, 52 + 8
    inner = []
    for i, (name, value, sub, _off, _) in enumerate(rows):
        name, value, sub = plain(name), plain(value), plain(sub)
        warn = name.startswith("⚠")
        name = name.lstrip("⚠ ").strip()
        vw = tw(value, 16, True)
        line = y + 28
        if i:
            inner.append(f'<rect x="{P + 14}" y="{y:.1f}" width="{W - 2 * P - 28}" height="1"'
                         ' fill="#fff" fill-opacity="0.07"/>')
        inner += [t(P + 14, line, fit(name, 15, W - 2 * P - 28 - vw - 12), 15, WA if warn else T),
                  t(W - P - 14, line, value, 16, WA if warn else T, bold=True, anchor="end")]
        y = line + 14
        if sub:
            y = para(inner, y + 6, sub, 13, M, W - 2 * P - 28, P + 14) - 6
    body.append(card(y0, y - y0 + 6))
    body += inner
    y += 6 + 28
    for n in d.get("n") or []:
        y = para(body, y, plain(n), 14, WA) + 8
    return doc(body, y - 6)


# Клетка недели (widgets._CELL) → цвет столбика: в зоне своей цели — зелёный, меньше половины
# цели (похоже, записано не всё) — нейтральный, поддержание при похудении — жёлтый, набор — красный.
_CELLS = {1: OK, 2: KC, 3: DG, 4: WA}
_SOURCE = {"energy": "реальный расход", "scan": "по замеру InBody", "goal": "из цели",
           "trend": "по весам", "blend": "замер и весы"}  # D-107


def week_svg(d: dict[str, Any]) -> str:
    """«📈 Неделя»: столбики калорий на фоне зон (D-106), пунктир цели, день, средние — без
    вкладок и стрелок. Зоны — полосы: жиросжигание / поддержание / набор; столбик — цветом
    зоны, где закончился день, а не «выше цели на 1 ккал — красный»."""
    body = [header("Неделя", d["t"]),
            t(P, 84, fit(str(d["h"]), 32, W - 2 * P, True), 32, T, bold=True)]
    days = d["c"]
    zn = d.get("zn")
    y0 = 104
    hit, judged = d.get("k") or [0, 0]
    ch_h = 250 + (44 if zn else 0)
    body += [card(y0, ch_h), t(P + 16, y0 + 28, "Калории", 14, M, bold=True),
             t(W - P - 16, y0 + 28, f"в цели {hit} из {judged}", 14, M, anchor="end")]
    top = max([c[2] for c in days] + [c[6] for c in days] + [1]) * 1.08
    if zn:
        top = max(top, zn[1] * 1.12)  # зона набора видна полосой, даже если до неё далеко
    cx0, cw, ch, base = P + 16, (W - 2 * P - 32) / 7, 110.0, y0 + 160
    x_end = W - P - 16

    def Y(v: float) -> float:
        return base - min(max(v, 0.0), top) / top * ch

    if zn:
        colors = _band_colors(zn[3])
        edges = [0.0, zn[0], zn[1], top]
        for i, key in enumerate(("cut", "maintain", "bulk")):
            y_hi, y_lo = Y(edges[i + 1]), Y(edges[i])
            if y_lo - y_hi > 0.5:
                body.append(f'<rect x="{cx0 - 6}" y="{y_hi:.1f}" width="{x_end - cx0 + 12}"'
                            f' height="{y_lo - y_hi:.1f}" fill="{colors[key]}"'
                            f' fill-opacity="{0.10 if key == "cut" else 0.20}"/>')
    gy = Y(d["g"][0])
    for i, c in enumerate(days):
        x = cx0 + i * cw + (cw - 28) / 2
        if c[2] > 0:
            h = max(4.0, c[2] / top * ch)
            body.append(f'<rect x="{x:.1f}" y="{base - h:.1f}" width="28" height="{h:.1f}" rx="6"'
                        f' fill="{_CELLS.get(c[1], KC)}"/>')
        body.append(t(cx0 + i * cw + cw / 2, base + 22, c[0], 13, T if c[7] else M,
                      bold=bool(c[7]), anchor="middle"))
    body.append(f'<line x1="{cx0}" y1="{gy:.1f}" x2="{x_end}" y2="{gy:.1f}" stroke="#fff"'
                ' stroke-opacity="0.45" stroke-dasharray="5 4" stroke-width="1"/>')
    shown = [c for c in days if not c[8] and c[2] > 0]
    if shown:
        c = next((x for x in shown if x[7]), shown[-1])
        body.append(spans(P + 16, base + 50, [
            (c[0], 15, T, True), (f"  ·  {num(c[2])} из {num(c[6])} ккал", 15, T, False)]))
        tail = [(f"Б {c[3]}  ·  Ж {c[4]}  ·  У {c[5]}", 14, M, False)]
        if zn:  # зона дня словами, цветом его столбика
            word = _NAME[_zone(c[2], zn)]
            tail.append((f"  ·  {word}", 14, {3: DG, 4: WA}.get(c[1], OK), True))
        elif c[1] == 3:
            tail.append(("  ·  перебор", 14, DG, False))
        body.append(spans(P + 16, base + 70, tail))
    if zn:
        ly = base + 98
        x = P + 16
        for color, word in ((colors[k], _NAME[k]) for k in ("cut", "maintain", "bulk")):
            body += [f'<rect x="{x}" y="{ly - 9}" width="10" height="10" rx="2" fill="{color}"'
                     ' fill-opacity="0.75"/>', t(x + 15, ly, word, 13, M)]
            x += 15 + tw(word, 13) + 16
        src = _SOURCE.get(str(zn[4]) if len(zn) > 4 else "", "")
        line = f"поддержание {num(zn[0])}–{num(zn[1])}" + (f" · {src}" if src else "")
        body.append(t(P + 16, ly + 20, fit(line, 13, W - 2 * P - 32), 13, M))
    y1 = y0 + ch_h + 10
    a, g = d["a"], d["g"]
    body += [card(y1, 106), t(P + 16, y1 + 26, str(d.get("al", "")), 14, M)]
    colw = (W - 2 * P - 32) / 4
    cols = (("Ккал", ""), ("Белок", PR), ("Жир", FA), ("Углев.", CA))
    for i, (label, color) in enumerate(cols):
        x = P + 16 + i * colw
        if color:
            body.append(f'<circle cx="{x + 4}" cy="{y1 + 46}" r="4" fill="{color}"/>')
        body += [t(x + (12 if color else 0), y1 + 50.5, label, 13, M),
                 t(x, y1 + 76, num(a[i]), 20, T, bold=True),
                 t(x, y1 + 94, f"из {num(g[i])}", 13, M)]
    y = y1 + 106 + 26
    if d.get("tl"):
        body.append(t(P, y, fit(str(d["tl"]), 14, W - 2 * P), 14, M))
        y += 18
    return doc(body, y)


def weight_svg(line: list[Point], raw: list[tuple[date, float]], when: str,
               deltas: list[tuple[str, float]], target: str) -> str:
    """«⚖️ Вес» (D-117): тренд линией, взвешивания бледными точками, дыры пунктиром."""
    from app.bot.ui.kit import MON
    from app.domain.weight_line import segments

    first, last = line[0].day, line[-1].day
    body = [header("Вес · тренд", ""),
            spans(P, 100, [(kg(line[-1].kg), 58, T, True), (" кг", 20, M, False)]),
            t(P, 128, f"весы {kg(raw[-1][1])} · {when}", 14, M)]
    y0, ch = 146, 232
    body.append(card(y0, ch))
    x0, x1, top, bot = P + 18, W - P - 40, y0 + 46, y0 + ch - 48
    kgs = [p.kg for p in line] + [w for _, w in raw]
    lo, hi = min(kgs), max(kgs)
    if hi - lo < 3:  # шум в 0,3 кг не должен выглядеть обрывом (как ось Y в аппке)
        mid = (lo + hi) / 2
        lo, hi = mid - 1.5, mid + 1.5
    lo, hi = lo - 0.5, hi + 0.5
    span = max((last - first).days, 1)

    def at(day: date, w: float) -> tuple[float, float]:
        return (x0 + (day - first).days / span * (x1 - x0),
                bot - (w - lo) / (hi - lo) * (bot - top))

    step = 1 if hi - lo <= 5 else 2 if hi - lo <= 12 else 5
    for k in range(ceil(lo / step) * step, floor(hi) + 1, step):
        y = at(first, k)[1]
        body += [f'<line x1="{x0}" x2="{x1 + 4}" y1="{y:.1f}" y2="{y:.1f}" stroke="#fff"'
                 ' stroke-opacity="0.07"/>',
                 t(W - P - 14, y + 4, str(k), 12, M, anchor="end")]
    body.append('<defs><linearGradient id="ar" x1="0" y1="0" x2="0" y2="1">'
                '<stop offset="0" stop-color="#fff" stop-opacity="0.14"/>'
                '<stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient></defs>')
    segs = [[at(p.day, p.kg) for p in s] for s in segments(line)]
    # Заливка одна на всю линию: по отрезкам она ложилась серыми ступеньками.
    area = " ".join(f"{x:.1f},{y:.1f}" for s in segs for x, y in s)
    body.append(f'<polygon points="{x0:.1f},{bot:.1f} {area} {segs[-1][-1][0]:.1f},{bot:.1f}"'
                ' fill="url(#ar)"/>')
    for (ax, ay), (bx, by) in ((a[-1], b[0]) for a, b in pairwise(segs)):
        body.append(f'<line x1="{ax:.1f}" y1="{ay:.1f}" x2="{bx:.1f}" y2="{by:.1f}" stroke="#fff"'
                    ' stroke-opacity="0.35" stroke-width="1.5" stroke-dasharray="3 5"/>')
    body += [f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.8" fill="{M}" fill-opacity="0.75"/>'
             for x, y in (at(d, w) for d, w in raw)]
    for s in segs:
        if len(s) < 2:
            continue
        pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in s)
        body.append(f'<polyline points="{pts}" fill="none" stroke="#fff" stroke-width="2.8"'
                    ' stroke-linejoin="round" stroke-linecap="round"/>')
    lx, ly = segs[-1][-1]
    day = lambda d: f"{d.day} {MON[d.month - 1]}"  # noqa: E731
    body += [f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="6" fill="#fff"/>',
             t(x0, y0 + 26, "линия — тренд, точки — взвешивания", 13, M),
             t(x0, y0 + ch - 18, day(first), 13, M),
             t(x1, y0 + ch - 18, day(last), 13, M, anchor="end")]
    y1 = y0 + ch + 30
    colw = (W - 2 * P) / 3
    for i, (label, v) in enumerate(deltas):
        good = T if target == "maintain" or abs(v) < 0.05 else (
            OK if (v < 0) == (target != "bulk") else DG)
        body += [t(P + i * colw, y1, label, 13, M),
                 t(P + i * colw, y1 + 26, f"{kg(v, True)} кг", 20, good, bold=True)]
    return doc(body, y1 + 44)


# --- рендер ------------------------------------------------------------------------------------

def png(svg: str) -> bytes:
    """SVG → PNG ×3 (1170 px по ширине). Шрифт — системный Inter (`fonts-inter` в Dockerfile)."""
    import resvg_py

    return bytes(resvg_py.svg_to_bytes(svg_string=svg, zoom=3, font_family=FONT,
                                       sans_serif_family=FONT))


async def _draw(svg: str | None) -> bytes | None:
    if svg is None:
        return None
    return await asyncio.to_thread(png, svg)  # ~0,3 с CPU на малинке — не держим цикл событий


async def today(assistant: Assistant, user: User) -> bytes | None:
    from app.bot.widgets.live import build

    return await _draw(today_svg(json.loads((await build(assistant, user)).data)))


async def meal(assistant: Assistant, user: User, item: Meal, *, left: Remaining | None = None,
               head: str | None = None) -> bytes | None:
    """Карточка записи; остаток — дня самой записи (как у виджета), приём пищи — если в нём > 1.
    `head` — шапка вместо «Записал» (набор «📌 Пиши «…»», FR-47)."""
    from app.bot.ui.widgets import meal_data

    left = left or await assistant.day_left(user, item.eaten_at)
    sess = await assistant.session_of(user, item.id) if item.id is not None else None
    many = sess is not None and len(sess.meals) > 1
    ss = sum(m.totals.kcal for m in sess.meals) if many and sess else None
    data = meal_data(item, left, user.timezone, session_kcal=ss, head=head,
                     zones=await assistant.zones(user, left.goal))
    return await _draw(meal_svg(json.loads(data)) if data else None)


async def merged(name: str) -> bytes | None:
    """След карточки, вошедшей в набор (FR-47): «Вошло в набор «…»», без позиций."""
    from app.bot.ui.widgets import merged_data

    return await _draw(meal_svg(json.loads(merged_data(name))))


async def week(ctx: DayContext) -> bytes | None:
    from app.bot.ui.screens import week_view
    from app.bot.ui.widgets import week_data

    v = week_view(ctx)
    if isinstance(v, str):  # «записей нет» — экран текстом
        return None
    return await _draw(week_svg(json.loads(week_data(v, dict(ctx.macros7), ctx.days[-1][0]))))


async def evening(ctx: DayContext, day: date, streak: Streak | None) -> bytes | None:
    from app.bot.ui.widgets import evening_data

    return await _draw(evening_svg(json.loads(evening_data(ctx, day, streak))))


async def day(dv: DayView, rem: Remaining, zones: Zones | None = None) -> bytes | None:
    from app.bot.ui.widgets import day_data

    return await _draw(day_svg(json.loads(day_data(dv, rem, zones=zones))))


async def scan(check: Any, tz: str) -> bytes | None:
    """Бланк InBody: те же строки и ВСЕ предупреждения, что у текста (`scan_rows`/`scan_notes`).
    Без `card_data`: его бюджет 1 КБ — для виджета, картинке он не нужен."""
    from zoneinfo import ZoneInfo

    from app.bot.formatters import scan_notes, scan_rows

    s = check.scan
    who = " · ".join(x for x in (f"{s.height_cm:g} см" if s.height_cm else "",
                                 f"{s.age} лет" if s.age else "") if x)
    when = f"{s.measured_at.astimezone(ZoneInfo(tz)):%d.%m.%Y %H:%M}"
    mark = " · ".join(x for x in (when, who) if x)
    return await _draw(card_svg({"hd": s.device or "InBody", "mk": mark, "r": scan_rows(check),
                                 "n": scan_notes(check)}))


async def weight(ctx: DayContext) -> bytes | None:
    """«⚖️ Вес» (D-117): те же линия и разницы, что у аппки. Линии короче двух дней — нет."""
    from zoneinfo import ZoneInfo

    from app.bot.ui.blocks import weight_when

    if len(ctx.line) < 2 or not ctx.weighins:
        return None
    tz = ZoneInfo(ctx.weight.timezone)
    raw = [(x.measured_at.astimezone(tz).date(), x.weight_kg) for x in ctx.weighins]
    return await _draw(weight_svg(ctx.line, raw, weight_when(ctx), ctx.weight_deltas,
                                  ctx.goal.target))
