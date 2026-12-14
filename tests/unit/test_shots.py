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
from app.bot.ui.widgets import meal_data, today_data, weight_data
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
    w = json.loads(weight_data([(t0 + timedelta(days=1.4 * i), 86.8 - 0.05 * i) for i in range(30)],
                               TZ, "cut") or "{}")
    texts = _texts(shots.weight_svg(w))
    assert "с прошлого" in texts and not any("Тап" in x for x in texts)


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
