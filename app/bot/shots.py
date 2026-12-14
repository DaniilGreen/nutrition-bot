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
from datetime import datetime
from html import escape, unescape
from typing import TYPE_CHECKING, Any

from app.config import get_settings

if TYPE_CHECKING:
    from app.application.assistant import Assistant
    from app.application.entities import Meal, User
    from app.application.results import Remaining
    from app.bot.ui.context import DayContext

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
    h = round(h)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{h}" viewBox="0 0 {W} {h}"'
        f' font-family="{FONT}">'
        '<defs><linearGradient id="bg" x1="0" y1="0" x2="0.35" y2="1">'
        '<stop offset="0" stop-color="#22262c"/><stop offset="1" stop-color="#131518"/>'
        '</linearGradient><radialGradient id="sh" cx="1" cy="0" r="0.9">'
        '<stop offset="0" stop-color="#34c759" stop-opacity="0.2"/>'
        '<stop offset="0.62" stop-color="#34c759" stop-opacity="0"/></radialGradient></defs>'
        f'<rect width="{W}" height="{h}" fill="url(#bg)"/>'
        f'<rect width="{W}" height="{h}" fill="url(#sh)"/>' + "".join(body) + "</svg>"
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
    return spans(P, 36, [(clean(title).strip(), 22, T, True), ("  " + sub, 13, M, False)])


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
    body += [
        t(x1, y0 + 26, "Перебор ккал" if over_k else "Осталось ккал", 13, M),
        t(x1, y0 + 76, num(abs(left[0])), 48, DG if over_k else T, bold=True),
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
    dy = d.get("dy") or []
    if dy:
        body.append(card(y1, 2 * 74 + 16))
        colw = (W - 2 * P - 28 - 22) / 2
        for i, (c, goal, pct) in enumerate(dy[:4]):
            label, color = _DAY[i]
            x = P + 14 + (i % 2) * (colw + 22)
            y = y1 + 14 + (i // 2) * 74
            done = (c - k[i]) / goal if goal else 0
            this = k[i] / goal if goal else 0
            body += [t(x, y + 14, label, 13, M),
                     t(x + colw, y + 14, f"{pct}%", 13, T, bold=True, anchor="end"),
                     spans(x, y + 40, [(num(c), 19, T, True), (f" / {num(goal)}", 19, M, False)]),
                     bar(x, y + 52, colw, [(done, color, 1), (this, color, 0.55)])]
        y1 += 2 * 74 + 16
    return doc(body, y1 + 14)


_CELLS = {1: OK, 2: WA, 3: DG}


def week_svg(d: dict[str, Any]) -> str:
    """«📈 Неделя»: столбики калорий к цели, день, средние — без вкладок и стрелок."""
    body = [header("Неделя", d["t"]),
            t(P, 84, fit(str(d["h"]), 32, W - 2 * P, True), 32, T, bold=True)]
    days = d["c"]
    y0 = 104
    hit, judged = d.get("k") or [0, 0]
    body += [card(y0, 250), t(P + 16, y0 + 28, "Калории", 14, M, bold=True),
             t(W - P - 16, y0 + 28, f"в цели {hit} из {judged}", 14, M, anchor="end")]
    top = max([c[2] for c in days] + [c[6] for c in days] + [1]) * 1.08
    cx0, cw, ch, base = P + 16, (W - 2 * P - 32) / 7, 110.0, y0 + 160
    gy = base - d["g"][0] / top * ch
    for i, c in enumerate(days):
        x = cx0 + i * cw + (cw - 28) / 2
        if c[2] > 0:
            h = max(4.0, c[2] / top * ch)
            body.append(f'<rect x="{x:.1f}" y="{base - h:.1f}" width="28" height="{h:.1f}" rx="6"'
                        f' fill="{_CELLS.get(c[1], KC)}"/>')
        body.append(t(cx0 + i * cw + cw / 2, base + 22, c[0], 13, T if c[7] else M,
                      bold=bool(c[7]), anchor="middle"))
    body.append(f'<line x1="{cx0}" y1="{gy:.1f}" x2="{W - P - 16}" y2="{gy:.1f}" stroke="#fff"'
                ' stroke-opacity="0.45" stroke-dasharray="5 4" stroke-width="1"/>')
    shown = [c for c in days if not c[8] and c[2] > 0]
    if shown:
        c = next((x for x in shown if x[7]), shown[-1])
        body.append(spans(P + 16, base + 50, [
            (c[0], 15, T, True), (f"  ·  {num(c[2])} из {num(c[6])} ккал", 15, T, False)]))
        tail = [(f"Б {c[3]}  ·  Ж {c[4]}  ·  У {c[5]}", 14, M, False)]
        if c[1] == 3:
            tail.append(("  ·  перебор", 14, DG, False))
        body.append(spans(P + 16, base + 70, tail))
    y1 = y0 + 250 + 10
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


def weight_svg(d: dict[str, Any]) -> str:
    """«⚖️ Вес»: последний замер, линия замеров, разности — без подсказки «тап по точке»."""
    body = [header("Вес", ""),
            spans(P, 100, [(kg(d["l"]), 58, T, True), (" кг", 20, M, False)]),
            t(P, 128, f"последний замер, {d['z']}", 14, M)]
    pts = d["p"]
    y0, ch = 146, 200
    body.append(card(y0, ch))
    x0, x1, top, bot = P + 18, W - P - 18, y0 + 44, y0 + 150
    span = max(pts[-1][0] - pts[0][0], 1e-6)
    lo, hi = min(p[1] for p in pts), max(p[1] for p in pts)
    pad = max(0.3, (hi - lo) * 0.12)
    lo, hi = lo - pad, hi + pad

    def xy(p: list[float]) -> tuple[float, float]:
        return (x0 + (p[0] - pts[0][0]) / span * (x1 - x0),
                bot - (p[1] - lo) / (hi - lo) * (bot - top))

    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in map(xy, pts))
    fx, _ = xy(pts[0])
    lx, ly = xy(pts[-1])
    body += [
        '<defs><linearGradient id="ar" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#fff" stop-opacity="0.16"/>'
        '<stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient></defs>',
        f'<polygon points="{fx:.1f},{bot + 10:.1f} {line} {lx:.1f},{bot + 10:.1f}"'
        ' fill="url(#ar)"/>',
        f'<polyline points="{line}" fill="none" stroke="#fff" stroke-width="2.5"'
        ' stroke-linejoin="round" stroke-linecap="round"/>',
    ]
    if len(pts) <= 45:
        body += [f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.4" fill="#fff"/>'
                 for x, y in map(xy, pts[:-1])]
    body += [f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="7" fill="#fff"/>',
             f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="3" fill="#131518"/>',
             t(x0, y0 + 26, f"макс {kg(max(p[1] for p in pts))}", 13, M),
             t(x0, y0 + ch - 16, str(d["a"]), 13, M),
             t(x1, y0 + ch - 16, str(d["z"]), 13, M, anchor="end")]
    good = {"ok": OK, "bad": DG}.get(str(d.get("st")), T)
    y1 = y0 + ch + 30
    colw = (W - 2 * P) / 3
    for i, (label, val, color) in enumerate((
        ("с прошлого", d.get("dd"), T), ("за период", d.get("dp"), good),
        ("за 4 недели", d.get("dm"), T),
    )):
        x = P + i * colw
        body += [t(x, y1, label, 13, M),
                 t(x, y1 + 26, "—" if val is None else f"{kg(val, True)} кг", 20, color,
                   bold=True)]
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
    return await asyncio.to_thread(png, svg)  # ~0,1 с CPU — не держим цикл событий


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
    data = meal_data(item, left, user.timezone, session_kcal=ss, head=head)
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


async def weight(points: list[tuple[datetime, float]], tz: str, target: str) -> bytes | None:
    from app.bot.ui.widgets import weight_data

    data = weight_data(points, tz, target)
    return await _draw(weight_svg(json.loads(data)) if data else None)
