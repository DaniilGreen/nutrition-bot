"""Новые «Итоги» (D-108, AC-326…AC-329): итог периода, «Проверь записи», категории."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.application.entities import Meal, MealItem, WeightLog
from app.domain.goals import Goal
from app.domain.value_objects import Macros
from tests.initdata_fixtures import valid


@pytest.fixture
def client(fake_container):
    from app.main_api import app
    from app.web.drafts import DraftStore
    from app.web.limits import IdempotencyStore, RateLimiter

    app.state.container = fake_container
    app.state.drafts = DraftStore()
    app.state.idempotency = IdempotencyStore()
    app.state.limiter = RateLimiter()
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _hdr():
    return {"X-Telegram-Init-Data": valid(), "Idempotency-Key": uuid4().hex}


def _noon(days_ago: int, minute: int = 0) -> datetime:
    tz = ZoneInfo("Europe/Moscow")
    d = (datetime.now(tz) - timedelta(days=days_ago)).replace(
        hour=12, minute=minute, second=0, microsecond=0)
    return d.astimezone(UTC)


def _meal(uid, days_ago, items, text="еда", kind="text", minute=0) -> Meal:
    its = [MealItem(name_snapshot=n, grams=g, macros=Macros(k, k * 0.1, k * 0.03, k * 0.1))
           for n, g, k in items]
    tot = Macros(sum(i.macros.kcal for i in its), sum(i.macros.protein for i in its),
                 sum(i.macros.fat for i in its), sum(i.macros.carb for i in its))
    return Meal(user_id=uid, eaten_at=_noon(days_ago, minute), input_type=kind, raw_input=text,
                items=its, source_confidence=0.9, totals=tot)


async def _login(c) -> int:
    return int((await c.get("/api/me", headers=_hdr())).json()["user"]["id"])


async def _setup(c, fc) -> int:
    uid = await _login(c)
    await fc.users.set_goal(uid, Goal(2000, 160, 70, 200, "cut"))
    return uid


async def test_итог_периода_против_поддержания(client, fake_container):
    """AC-326: 30 полных дней кончая вчера; сегодня не считается; зоны от поддержания;
    весы против дневника одним числом; прошлый период рядом."""
    async with client as c:
        uid = await _setup(c, fake_container)
        # Цель 2000 на похудении → поддержание из цели 2353 (2000 / 0,85).
        for d in range(1, 31):
            kcal = 2600 if d % 5 == 0 else 2100
            await fake_container.meals.add(_meal(uid, d, [("курица", 300, kcal)]))
        for d in range(31, 61):
            await fake_container.meals.add(_meal(uid, d, [("курица", 300, 2300)]))
        await fake_container.meals.add(_meal(uid, 0, [("торт", 100, 4000)]))  # сегодня
        await fake_container.meals.add(_meal(uid, 3, [("огурец", 50, 10)], minute=30))
        for d, kg in ((30, 90.0), (15, 89.7), (1, 89.5)):
            await fake_container.weights.add(
                WeightLog(user_id=uid, measured_at=_noon(d), weight_kg=kg))
        r = (await c.get("/api/stats/period?days=30", headers=_hdr())).json()
    z = r["zones"]
    assert (z["maintain_kcal"], z["source"]) == (2353, "goal")
    now = r["now"]
    assert now["days"] == 30 and now["full_days"] == 30
    assert now["counts"]["cut"] == 24 and now["counts"]["bulk"] == 6, now["counts"]
    assert len(r["daily"]) == 30 and r["daily"][-1]["date"] == now["to"]
    # (24 × −253 + 6 × +247 + 10) / 30 ≈ −153 в день; торт сегодняшний — не в периоде.
    assert -160 <= now["delta_per_day"] <= -150, now
    assert now["diary_kg"] == round(now["delta_per_day"] * 30 / 7700, 1)
    assert now["scale"]["delta_kg"] == -0.5 and now["agrees"] is True
    assert r["expected"][0]["kg"] == 90.0
    assert r["before"]["kcal_per_day"] == 2300 and r["before"]["full_days"] == 30
    keys = [x["key"] for x in r["contributors"]]
    assert keys == ["zone", "protein", "complete", "accuracy", "sober"]
    assert r["contributors"][0]["word"] == "good"   # 24 из 30 = 80 %


async def test_категории_и_дни_без_алкоголя(client, fake_container):
    """AC-327: вне дома, сладкое, алкоголь — по названию; фото меню — вне дома."""
    async with client as c:
        uid = await _setup(c, fake_container)
        await fake_container.meals.add(_meal(uid, 2, [("Фо бо большой", 600, 600)]))
        await fake_container.meals.add(_meal(uid, 3, [("Пиво светлое", 500, 215)]))
        await fake_container.meals.add(_meal(uid, 4, [("Мороженое пломбир", 100, 230)]))
        await fake_container.meals.add(_meal(uid, 5, [("Стейк", 300, 700)], kind="menu"))
        await fake_container.meals.add(_meal(uid, 6, [("Гречка", 200, 220)]))
        r = (await c.get("/api/stats/period?days=7", headers=_hdr())).json()
    cats = {x["key"]: x for x in r["categories"]}
    assert cats["out"]["kcal"] == 1300 and cats["sweets"]["kcal"] == 230
    assert cats["alcohol"]["kcal"] == 215 and cats["alcohol"]["days"] == 1
    assert r["total_kcal"] == 1965 and cats["out"]["share"] == round(1300 / 1965, 3)
    sober = next(x for x in r["contributors"] if x["key"] == "sober")
    assert sober["days"] == 6 and sober["of"] == 7


async def test_проверь_записи_поправить_и_всё_верно(client, fake_container):
    """AC-328: находка по весу правится одним нажатием и уходит из списка; «Всё верно» —
    запоминается; находку без поправки одним нажатием поправить нельзя."""
    async with client as c:
        uid = await _setup(c, fake_container)
        m1 = await fake_container.meals.add(
            _meal(uid, 1, [("Печенье овсяное", 40, 180)], text="печенье 120 гр"))
        await fake_container.meals.add(
            _meal(uid, 2, [("Пол бутылки белого вина", 375, 44)], text="пол бутылки вина"))
        await fake_container.meals.add(_meal(uid, 2, [("Гречка", 200, 220)], text="гречка 200 г"))
        lst = (await c.get("/api/checks", headers=_hdr())).json()
        kinds = sorted(x["kind"] for x in lst["items"])
        assert kinds == ["alcohol", "grams"], lst
        grams = next(x for x in lst["items"] if x["kind"] == "grams")
        wine = next(x for x in lst["items"] if x["kind"] == "alcohol")
        assert grams["fix_grams"] == 120 and grams["delta_kcal"] == 360
        assert lst["kcal"] == 360 + wine["delta_kcal"]
        over = (await c.get("/api/stats/period?days=7", headers=_hdr())).json()["checks"]
        assert over["count"] == 2 and over["kcal"] == lst["kcal"]

        bad = await c.post(f"/api/checks/{wine['key']}/fix", headers=_hdr())
        assert bad.status_code == 404
        fixed = await c.post(f"/api/checks/{grams['key']}/fix", headers=_hdr())
        assert fixed.status_code == 200, fixed.text
        assert fixed.json()["meal"]["items"][0]["grams"] == 120
        assert (await c.post(f"/api/checks/{wine['key']}/ok", headers=_hdr())).status_code == 200
        after = (await c.get("/api/checks", headers=_hdr())).json()
        assert after["items"] == [] and after["kcal"] == 0
        assert (await c.post("/api/checks/rm -rf/ok", headers=_hdr())).status_code in (400, 404)
    assert m1.id is not None and grams["meal_id"] == m1.id


async def test_без_цели_и_кривой_период(client, fake_container):
    async with client as c:
        await _login(c)
        bad = await c.get("/api/stats/period?days=3", headers=_hdr())
        assert bad.status_code == 400
        r = await c.get("/api/stats/period?days=30", headers=_hdr())
    # Цель по умолчанию есть всегда (настройки), поэтому ответ — пустой период, а не 404.
    assert r.status_code == 200 and r.json()["now"]["full_days"] == 0


async def test_поддержание_в_ответе(client, fake_container):
    """AC-329: блок поддержания несёт оба источника и пороги для экрана «Почему»."""
    async with client as c:
        uid = await _setup(c, fake_container)
        for d in range(1, 43):
            await fake_container.meals.add(_meal(uid, d, [("курица", 300, 2100)]))
        for d in (2, 8, 14, 20, 26, 32, 38):
            await fake_container.weights.add(
                WeightLog(user_id=uid, measured_at=_noon(d), weight_kg=88.0))
        r = (await c.get("/api/stats/period?days=30", headers=_hdr())).json()
    m = r["maintenance"]
    assert m["source"] == "trend" and m["body"] is None and not m["diverged"]
    # D-112: взвешиваний меньше 12 — окно растёт до 84 дней.
    assert m["trend"]["weighins"] == 7 and m["trend"]["window_days"] == 84
    assert 2080 <= m["kcal"] <= 2120 and r["zones"]["source"] == "trend"


async def test_точность_по_находкам_периода(client, fake_container):
    """AC-345: «Точность» делит находки тех же суток на ккал периода; карточка «Проверь
    записи» — по-прежнему 30 дней."""
    async with client as c:
        uid = await _setup(c, fake_container)
        for d in range(1, 8):
            await fake_container.meals.add(_meal(uid, d, [("Гречка", 200, 1500)]))
        await fake_container.meals.add(
            _meal(uid, 20, [("Печенье овсяное", 40, 180)], text="печенье 120 гр"))
        r = (await c.get("/api/stats/period?days=7", headers=_hdr())).json()
        acc = next(x for x in r["contributors"] if x["key"] == "accuracy")
        assert r["checks"]["count"] == 1
        assert (acc["share"], acc["checks"], acc["kcal"]) == (1.0, 0, 0), acc

        await fake_container.meals.add(
            _meal(uid, 1, [("Печенье овсяное", 40, 180)], text="печенье 120 гр", minute=30))
        r = (await c.get("/api/stats/period?days=7", headers=_hdr())).json()
    acc = next(x for x in r["contributors"] if x["key"] == "accuracy")
    assert r["checks"]["count"] == 2
    assert (acc["checks"], acc["kcal"]) == (1, 360)
    assert acc["share"] == round(1 - 360 / r["total_kcal"], 3), (acc, r["total_kcal"])


async def test_вид_дня_для_полноты(client, fake_container):
    """AC-346: полный день — от ½ цели дня; экран «Полнота» красит по `daily[].kind`."""
    async with client as c:
        uid = await _setup(c, fake_container)
        await fake_container.meals.add(_meal(uid, 1, [("курица", 300, 1100)]))
        await fake_container.meals.add(_meal(uid, 2, [("курица", 300, 950)]))
        r = (await c.get("/api/stats/period?days=7", headers=_hdr())).json()
    kinds = [x["kind"] for x in r["daily"]]
    assert kinds[-1] not in ("partial", "empty") and kinds[-2] == "partial", kinds
    assert kinds[:-2] == ["empty"] * 5
    complete = next(x for x in r["contributors"] if x["key"] == "complete")
    assert (complete["full_days"], complete["partial"], complete["empty"]) == (1, 1, 5)
