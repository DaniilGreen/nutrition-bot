"""D-116.1 в аппке: вес штуки учит только число, набранное в поле (`typed`), а не чип.

Старый клиент без флага не учит ничего — безопасное умолчание на стороне сервера.
"""
from __future__ import annotations

from uuid import uuid4

import httpx
import pytest

from app.application.dto import Intent, ParsedItem, ParsedMessage, Unit
from app.application.entities import Product
from app.domain.value_objects import Density
from tests.fakes import StubNlu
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


async def _three_rolls(c, fake_container) -> tuple[Product, dict]:
    product = await fake_container.products.create(Product(
        canonical_key="fresh_spring_roll_beef", display_name="свежие спринг-роллы с говядиной",
        density=Density(140, 8, 3, 20), unit_weight_g=40, source="llm", is_estimate=True,
    ))
    fake_container.nlu = StubNlu(ParsedMessage(intent=Intent.MEAL, confidence=0.9, items=[
        ParsedItem(
            name="спринг-роллы свежие", canonical_key="fresh_spring_roll_beef", unit=Unit.PIECE,
            quantity=3, unit_weight_g=70, grams=210, kcal_per_100g=140, protein_per_100g=8,
            fat_per_100g=3, carb_per_100g=20, confidence=0.9,
        )
    ]))
    r = await c.post("/api/meals", json={"text": "три спринг-ролла"}, headers=_hdr())
    assert r.status_code == 200, r.text
    meal = r.json()["meal"]
    assert meal["items"][0]["grams"] == 120  # каталог старше модели: 3 × 40
    return product, meal


async def _piece(fake_container, product: Product) -> float | None:
    return (await fake_container.products.get_by_id(product.id)).unit_weight_g


async def test_набранное_число_учит_штуку_и_ответ_говорит_об_этом(client, fake_container):
    async with client as c:
        product, meal = await _three_rolls(c, fake_container)
        r = await c.patch(
            f"/api/meals/{meal['id']}/items/{meal['items'][0]['id']}",
            json={"grams": 180, "typed": True}, headers=_hdr(),
        )
    assert r.status_code == 200, r.text
    item = r.json()["item"]
    assert (item["grams"], item["learned_piece_g"], item["piece_was_g"]) == (180, 60, 40)
    assert await _piece(fake_container, product) == 60


@pytest.mark.parametrize("body", [{"grams": 180}, {"grams": 180, "typed": False},
                                  {"grams": 180, "typed": "yes"}])
async def test_чип_и_старый_клиент_не_учат(client, fake_container, body):
    async with client as c:
        product, meal = await _three_rolls(c, fake_container)
        r = await c.patch(
            f"/api/meals/{meal['id']}/items/{meal['items'][0]['id']}", json=body, headers=_hdr(),
        )
    assert r.status_code == 200, r.text
    assert r.json()["item"]["grams"] == 180 and r.json()["item"]["learned_piece_g"] is None
    assert await _piece(fake_container, product) == 40
