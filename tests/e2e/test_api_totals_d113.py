"""Новые «Итоги» (D-113, AC-349…AC-352): линия тренда веса, «Посмотреть», между замерами."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.application.entities import Meal, MealItem, WeightLog
from app.domain.body_scan import BodyScan
from app.domain.goals import Goal
from app.domain.value_objects import Macros
from tests.initdata_fixtures import valid

TZ = ZoneInfo("Europe/Moscow")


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


def _at(days_ago: int, hour: int = 8) -> datetime:
    d = (datetime.now(TZ) - timedelta(days=days_ago)).replace(
        hour=hour, minute=0, second=0, microsecond=0)
    return d.astimezone(UTC)


def _meal(uid, days_ago, kcal, text="еда") -> Meal:
    it = MealItem(name_snapshot="курица", grams=300,
                  macros=Macros(kcal, kcal * 0.1, kcal * 0.03, kcal * 0.1))
    return Meal(user_id=uid, eaten_at=_at(days_ago, 13), input_type="text", raw_input=text,
                items=[it], source_confidence=0.9, totals=it.macros)


async def _setup(c, fc) -> int:
    uid = int((await c.get("/api/me", headers=_hdr())).json()["user"]["id"])
    await fc.users.set_goal(uid, Goal(2000, 160, 70, 200, "cut"))
    return uid


async def _weigh(fc, uid, days_ago, kg, hour=8):
    await fc.weights.add(WeightLog(user_id=uid, measured_at=_at(days_ago, hour), weight_kg=kg))


async def test_линия_тренда_в_весе_и_периоде(client, fake_container):
    """AC-349, AC-350: тренд по дням, утро важнее вечера, разница за период и диапазоны."""
    async with client as c:
        uid = await _setup(c, fake_container)
        await _weigh(fake_container, uid, 70, 90.0)       # дыра 30 дней дальше — начать заново
        await _weigh(fake_container, uid, 40, 88.0)
        await _weigh(fake_container, uid, 30, 87.0)
        await _weigh(fake_container, uid, 18, 86.0)
        await _weigh(fake_container, uid, 6, 86.4)
        await _weigh(fake_container, uid, 2, 86.2)
        await _weigh(fake_container, uid, 2, 87.4, hour=19)  # вечер того же дня не в счёт
        w = (await c.get("/api/stats/weight?limit=365", headers=_hdr())).json()
        p = (await c.get("/api/stats/period?days=30", headers=_hdr())).json()
    tr = w["trend"]
    assert tr[0]["kg"] == 90.0 and "restart" not in tr[0]
    restart = [x for x in tr if x.get("restart")]
    assert len(restart) == 1 and restart[0]["kg"] == 88.0      # 30 дней без весов
    days = [x["date"] for x in tr]
    assert days == sorted(days) and len(days) == len(set(days))
    assert w["now"]["date"] == tr[-1]["date"] and w["now"]["raw_kg"] == 87.4
    assert 86.0 < w["now"]["kg"] < 87.0, w["now"]              # утро 86,2, а не вечер 87,4
    assert w["ranges"]["30"] is not None and w["ranges"]["30"] < 0
    assert w["ranges"]["all"] == round(tr[-1]["kg"] - 90.0, 1)
    pw = p["weight"]
    assert pw["kg"] == w["now"]["kg"] and pw["delta_kg"] < 0 and pw["weighins"] == 4


async def test_без_взвешиваний_героя_нет(client, fake_container):
    async with client as c:
        uid = await _setup(c, fake_container)
        await fake_container.meals.add(_meal(uid, 1, 1900))
        w = (await c.get("/api/stats/weight?limit=365", headers=_hdr())).json()
        p = (await c.get("/api/stats/period?days=7", headers=_hdr())).json()
    assert w["trend"] == [] and w["now"] is None and w["ranges"] == {}
    assert p["weight"] is None
    assert p["kcal_scale"] == 600
    # 1 полный день из 7 — «Полнота» со словом attention, больше исключений нет
    assert [(x["key"], x.get("part")) for x in p["look"]] == [("part", "complete")]


async def test_посмотреть_только_исключения(client, fake_container):
    """AC-351: находки — строкой; дневные взвешивания — когда их больше половины."""
    async with client as c:
        uid = await _setup(c, fake_container)
        for d in range(1, 31):
            await fake_container.meals.add(_meal(uid, d, 1900))
        await fake_container.meals.add(
            Meal(user_id=uid, eaten_at=_at(3, 9), input_type="text", raw_input="печенье 120 гр",
                 items=[MealItem(name_snapshot="Печенье овсяное", grams=40,
                                 macros=Macros(180, 4, 7, 26))],
                 source_confidence=0.9, totals=Macros(180, 4, 7, 26)))
        for d in (2, 6, 10, 14, 18, 22):
            await _weigh(fake_container, uid, d, 88.0, hour=8 if d % 4 else 15)
        p = (await c.get("/api/stats/period?days=30", headers=_hdr())).json()
    keys = [x["key"] for x in p["look"]]
    # Ровные 88,0 при 1900 в день — поддержание по весам около 1900, цель 2000 уже в нём.
    assert keys == ["goal_off", "checks"], p["look"]
    assert p["look"][1]["count"] == 1 and p["look"][1]["kcal"] == 360
    assert "daytime" not in keys                               # 3 из 6 — не больше половины
    prot = next(x for x in p["contributors"] if x["key"] == "protein")
    assert prot["norm_from"] == round(0.9 * 160)


def _scan(uid, days_ago, fat, lean):
    return BodyScan(measured_at=_at(days_ago, 14), weight_kg=fat + lean, body_fat_kg=fat,
                    fat_free_kg=lean, body_fat_pct=round(fat / (fat + lean) * 100, 1),
                    sex="male", user_id=uid)


async def test_между_замерами_inbody(client, fake_container):
    """AC-352: два отрезка между замерами и открытый с последнего; норма жира по полу."""
    async with client as c:
        uid = await _setup(c, fake_container)
        for d in range(1, 91):
            await fake_container.meals.add(_meal(uid, d, 2100))
        await fake_container.scans.upsert(_scan(uid, 90, 20.0, 70.0))
        await fake_container.scans.upsert(_scan(uid, 56, 17.0, 70.0))
        await fake_container.scans.upsert(_scan(uid, 14, 15.2, 69.8))
        r = (await c.get("/api/body-scans", headers=_hdr())).json()
    b = r["between"]
    assert [x["to"] is None for x in b] == [False, False, True], b
    assert b[0]["days"] == 34 and b[0]["fat_kg"] == -3.0 and b[0]["intake_kcal"] == 2100
    assert b[0]["spend"]["verdict"] == "ok"
    # 2100 + 3 × 9400 / 34 ≈ 2929
    assert abs(b[0]["spend"]["tdee_kcal"] - 2930) <= 10, b[0]
    assert b[2]["fat_kg"] is None and b[2]["spend"] is None and b[2]["days"] == 14
    assert r["fat_norm"] == [10.0, 20.0]


async def test_дневные_взвешивания_в_посмотреть(client, fake_container):
    """AC-351: больше половины дней со взвешиванием — только днём → строка «daytime»."""
    async with client as c:
        uid = await _setup(c, fake_container)
        for d in range(1, 31):
            await fake_container.meals.add(_meal(uid, d, 2300))
        for i, d in enumerate((2, 6, 10, 14, 18, 22)):
            await _weigh(fake_container, uid, d, 88.0, hour=8 if i < 2 else 16)
        p = (await c.get("/api/stats/period?days=30", headers=_hdr())).json()
    day = next(x for x in p["look"] if x["key"] == "daytime")
    assert (day["daytime"], day["weighins"]) == (4, 6)
