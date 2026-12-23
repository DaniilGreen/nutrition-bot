"""Экраны картинкой (FR-51, D-98): SVG валиден на худших данных, PNG рисуется, хендлер шлёт фото
с клавиатурой и правит его на месте, а при сбое уходит прежний rich (AC-306…AC-308)."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.bot import shots
from app.bot.ui.widgets import meal_data, today_data
from app.domain import weight_line as wl
from app.domain.streak import Streak
from tests.unit.test_widgets import GOAL, NOW, TZ, _meal, _stats, _worst_day

UGLY = "Очень <длинное> & «острое» название блюда домашнего приготовления с соусом " * 2


def _texts(svg: str) -> list[str]:
    root = ET.fromstring(svg)  # невалидный XML — исключение
    return ["".join(e.itertext()) for e in root.iter("{http://www.w3.org/2000/svg}text")]


def test_svg_на_худших_данных() -> None:
    """AC-308: 20 записей с именами по 99 символов и `<&>`, перебор, 30 замеров — валидный XML,
    имена обрезаны «…», шагов «−/+», вкладок и стрелок на картинке нет."""
    day = _worst_day()
    day[0].items[0].name_snapshot = UGLY[:99]
    over = [*day, _meal(NOW - timedelta(hours=1), "торт", 4000)]
    st = _stats(over)
    d = json.loads(today_data(st, GOAL, 91.5, Streak(27, True, 27, 30), NOW, 4))
    texts = _texts(shots.today_svg(d))
    assert "Перебор ккал" in texts and any(x.startswith("ещё ") for x in texts)
    assert all(len(x) < 60 for x in texts), "имя не обрезано"
    assert not {"−", "+", "‹", "›", "История", "Частое"} & set(texts)

    m = _meal(NOW, UGLY, 640, est=True, n=3)
    m.id = 5
    card = json.loads(meal_data(m, st.remaining, TZ, session_kcal=900) or "{}")
    texts = _texts(shots.meal_svg(card))
    assert any("…" in x and "<длинное>" in x for x in texts)  # текстом, не разметкой
    assert "+640 ккал" in texts and not {"−", "+", "Отменить всё"} & set(texts)

    t0 = datetime(2026, 9, 28, 1, 30, tzinfo=UTC)
    # D-117: полгода с дырой 26 дней — тренд двумя отрезками, через дыру пунктир
    raw = [((t0 + timedelta(days=2 * i + (26 if i > 14 else 0))).date(), 86.8 - 0.05 * i)
           for i in range(30)]
    line = wl.line(raw)
    svg = shots.weight_svg(line, raw, "сегодня", [("за месяц", -0.7), ("за всё время", 1.2)], "cut")
    texts = _texts(svg)
    assert f"{line[-1].kg:.1f}".replace(".", ",") + " кг" in " ".join(texts)
    assert "весы 85,3 · сегодня" in texts or "весы 85,4 · сегодня" in texts
    assert svg.count("<polyline") == 2 and svg.count("stroke-dasharray") == 1
    assert "за 3 месяца" not in texts and not any("Тап" in x for x in texts)
    ok, bad = f'fill="{shots.OK}"', f'fill="{shots.DG}"'  # зелёный отлив фона — не fill
    assert ok in svg and bad in svg  # к цели — зелёным, от цели — красным
    calm = shots.weight_svg(line, raw, "сегодня", [("за всё время", -0.7)], "maintain")
    assert ok not in calm and bad not in calm  # на поддержании направление не оценка


async def test_вес_без_линии_картинки_нет() -> None:
    """AC-378: линия короче двух дней — картинки нет, хендлер покажет текст."""
    assert await shots.weight(SimpleNamespace(line=[], weighins=[])) is None  # type: ignore[arg-type]


def test_значки_вне_шрифта_выкинуты() -> None:
    """❄/📌 нет в Inter — resvg нарисовал бы квадрат: на картинке их нет."""
    assert shots.clean("27 дн. подряд ❄") == "27 дн. подряд "
    assert "📌" not in shots.meal_svg({"hd": "📌 Пиши «бургер»", "x": 1, "xt": "Вошло", "k": []})


def test_png_рисуется() -> None:
    """resvg рендерит SVG ×3 в PNG (1170 px по ширине)."""
    pytest.importorskip("resvg_py")
    d = json.loads(today_data(_stats([_meal(NOW, "овсянка", 420)]), GOAL, None, None, NOW, 4))
    png = shots.png(shots.today_svg(d))
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert int.from_bytes(png[16:20], "big") == 1170  # ширина из IHDR


async def test_хендлер_фото_или_rich(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-306: с флагом — одно фото с клавиатурой rich; картинка не вышла — прежний rich."""
    from app.bot import handlers

    monkeypatch.setattr(handlers.shots, "enabled", lambda u: True)
    msg = AsyncMock()
    msg.chat = SimpleNamespace(id=1)
    kb = handlers.diary_nav_keyboard()

    async def ok() -> bytes:
        return b"PNG"

    assert await handlers._shot(msg, SimpleNamespace(), ok, kb)
    args, kw = msg.bot.send_photo.call_args
    assert args[0] == 1 and kw["reply_markup"] is kb

    async def boom() -> bytes:
        raise ValueError("resvg")

    assert not await handlers._shot(msg, SimpleNamespace(), boom, kb)
    monkeypatch.setattr(handlers.shots, "enabled", lambda u: False)
    assert not await handlers._shot(msg, SimpleNamespace(), ok, kb)


async def test_правка_карточки_картинкой(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-307: фото-карточка правится `editMessageMedia` с клавиатурой; состояние без картинки —
    фото удалено и rich следом (фото в текст Telegram не правит); текстовая — `edit_text`."""
    from app.bot import handlers

    sent: list[str] = []

    async def fake_rich(message: object, html: str, markup: object = None) -> None:
        sent.append(html)

    monkeypatch.setattr(handlers, "_rich", fake_rich)
    photo = AsyncMock()
    photo.photo = [SimpleNamespace(file_id="x")]
    await handlers._rich_edit(photo, "RICH", None, png=b"PNG")
    media = photo.edit_media.call_args.args[0]
    assert media.media.data == b"PNG" and not sent and not photo.edit_text.called

    await handlers._rich_edit(photo, "<h3>🗑 Запись отменена</h3>", None)
    assert photo.delete.called and sent == ["<h3>🗑 Запись отменена</h3>"]

    text = AsyncMock()
    text.photo = None
    await handlers._rich_edit(text, "RICH", None)
    assert text.edit_text.called and not text.edit_media.called


def test_вторая_волна_svg() -> None:
    """AC-309: вечер, день истории и бланк InBody — валидный XML; строки итога и предупреждения
    бланка переносятся целиком, а не режутся."""
    from datetime import date

    from app.bot.ui.widgets import evening_data
    from tests.unit.test_bot_week_scan import _check
    from tests.unit.test_ui_widths import CTXS

    ev = json.loads(evening_data(CTXS["крупный перебор"], date(2026, 11, 10),
                                 Streak(12, False, 28, 30)))
    texts = _texts(shots.evening_svg(ev))
    assert "Итог дня" in " ".join(texts) and all(shots.tw(x, 15) < W_MAX for x in texts)
    words = " ".join(texts)
    assert all(w in words for n in ev["nt"] for w in shots.clean(n).split()[:3])

    day = {"t": "Вчера, 9 ноя", "dy": [[2400, 2200, 109], [120, 183, 66], [80, 80, 100],
                                        [250, 200, 125]],
           "g": [["18:48–18:56", 900, 1]],
           "e": [[1, 2, "18:48", UGLY[:60], 300, 600, 30, 20, 70, 1, 0, 1],
                 [3, 4, "21:00", "чай &amp; мёд", 0, 60, 0, 0, 15, 0, -1, 0]], "mo": 4}
    texts = _texts(shots.day_svg(day))
    assert "чай & мёд" in texts and "ещё 4 — в приложении" in texts
    assert "Приём пищи · 18:48–18:56" in texts

    chk = _check(bad={"weight_kg"}, date_ambiguous=True, foreign=True)
    from app.bot.formatters import scan_notes, scan_rows

    card = {"hd": "InBody270 · 03.05.2026 08:44", "mk": "180 см", "r": scan_rows(chk),
            "n": scan_notes(chk)}
    words = " ".join(_texts(shots.card_svg(card)))
    assert all(n.split()[-1] in words for n in scan_notes(chk))  # хвост каждой — не обрезан


W_MAX = 390 - 2 * 14 + 4  # ширина текста с допуском оценки


async def test_день_листается_той_же_картинкой(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-309: ← → под днём-картинкой — `editMessageMedia` того же сообщения с клавиатурой дня."""
    from app.bot import handlers

    async def png(*a: object) -> bytes:
        return b"PNG"

    async def day_card(user: object, days_ago: int) -> tuple[object, object]:
        return SimpleNamespace(goal=None), SimpleNamespace(days_ago=days_ago, meals=[],
                                                           timezone="UTC", day=None)

    monkeypatch.setattr(handlers.shots, "enabled", lambda u: True)
    monkeypatch.setattr(handlers.shots, "day", png)
    monkeypatch.setattr(handlers, "day_nav_keyboard", lambda *a, **k: "KB")
    monkeypatch.setattr(handlers, "_day_restore", lambda *a: None)
    monkeypatch.setattr(handlers.screens, "day", lambda *a, **k: "RICH")
    msg = AsyncMock()
    msg.photo = [SimpleNamespace(file_id="x")]
    async def zones(user: object, goal: object = None) -> None:
        return None

    await handlers._redraw_day(msg, SimpleNamespace(), SimpleNamespace(day_card=day_card,
                                                                       zones=zones), 1, False)
    call = msg.edit_media.call_args
    assert call.args[0].media.data == b"PNG" and call.kwargs["reply_markup"] == "KB"
    assert not msg.edit_text.called


async def test_telegram_session() -> None:
    """Соединение с Telegram живёт 10 мин, а не 15 с: новое из Вьетнама — ~1 с сверху к фото.
    Падает — aiogram сменил внутренности `AiohttpSession`, переделать `telegram_session`."""
    from aiohttp import TCPConnector

    from app.main_bot import telegram_session

    session = telegram_session()
    conn = TCPConnector(**session._connector_init)
    try:
        assert conn._keepalive_timeout == 600
    finally:
        await conn.close()


async def test_повтор_при_быстром_сбое_сети(monkeypatch) -> None:
    """AC-311: обрыв и 502 — один повтор; таймаут (мог уйти), 400 и getUpdates — без повтора."""
    from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramServerError
    from aiogram.methods import GetMe, GetUpdates

    from app import main_bot

    monkeypatch.setattr(main_bot.asyncio, "sleep", AsyncMock())
    assert main_bot.retry_once in list(main_bot.telegram_session().middleware)

    async def calls(method, exc, cause=None) -> int:
        exc.__cause__ = cause
        req = AsyncMock(side_effect=[exc, "ok"])
        try:
            assert await main_bot.retry_once(req, None, method) == "ok"
        except type(exc):
            pass
        return req.await_count

    me = GetMe()
    assert await calls(me, TelegramNetworkError(me, "ServerDisconnectedError")) == 2
    assert await calls(me, TelegramServerError(me, "Bad Gateway")) == 2
    assert await calls(me, TelegramNetworkError(me, "timeout"), TimeoutError()) == 1
    assert await calls(me, TelegramBadRequest(me, "no text")) == 1
    up = GetUpdates()
    assert await calls(up, TelegramNetworkError(up, "ServerDisconnectedError")) == 1


async def test_ответ_на_тап_уходит_фоном(caplog) -> None:
    """AC-315: хендлер не ждёт `answerCallbackQuery`, его сбой — в лог; остальные — как были."""
    import asyncio

    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import AnswerCallbackQuery, GetMe

    from app import main_bot

    assert list(main_bot.telegram_session().middleware)[0] is main_bot.ack_in_background
    gate, sent = asyncio.Event(), []

    async def req(bot, method):
        await gate.wait()
        sent.append(method)
        raise TelegramBadRequest(method, "query is too old")

    ack = AnswerCallbackQuery(callback_query_id="1")
    assert await asyncio.wait_for(main_bot.ack_in_background(req, None, ack), 1) is True
    assert sent == []  # сеть ещё не ответила, а хендлер уже пошёл дальше
    gate.set()
    await asyncio.gather(*main_bot._BG)
    assert sent == [ack] and "query is too old" in caplog.text
    with pytest.raises(TelegramBadRequest):
        await main_bot.ack_in_background(req, None, GetMe())


async def test_соединения_с_telegram_держатся_открытыми(monkeypatch) -> None:
    """D-102: пустые запросы идут одновременно — иначе все прошли бы по одному соединению;
    обрыв сети цикл не останавливает."""
    import asyncio

    from app import main_bot

    busy, peak, rounds = 0, 0, 0

    async def get_me(**_):
        nonlocal busy, peak
        busy += 1
        peak = max(peak, busy)
        await real_sleep(0)
        busy -= 1
        raise OSError("сети нет")

    async def pause(_):
        nonlocal rounds
        rounds += 1
        if rounds == 2:
            raise asyncio.CancelledError

    real_sleep = asyncio.sleep
    monkeypatch.setattr(main_bot.asyncio, "sleep", pause)
    with pytest.raises(asyncio.CancelledError):
        await main_bot.keep_connections(SimpleNamespace(get_me=get_me))
    assert peak == main_bot.WARM_CONNECTIONS and rounds == 2
