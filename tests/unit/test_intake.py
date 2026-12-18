"""Вход помощника на малинке (FR-52): тот же process, только владелец, ответ к своему вопросу."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace as NS
from typing import Any

from app import intake
from app.application.results import (
    ClarificationNeeded,
    MealDeleted,
    Unknown,
    VariantClarificationNeeded,
    WeightLogged,
)

OWNER = NS(id=1, timezone="Asia/Ho_Chi_Minh")


class Fake:
    def __init__(self, *script: Any) -> None:
        self.script, self.calls = list(script), []

    def _next(self) -> Any:
        return self.script.pop(0) if self.script else Unknown(reason="конец")

    async def process(self, user: Any, text: str, *, input_type: str) -> Any:
        self.calls.append(("process", text, input_type))
        return self._next()

    async def answer_portion(self, user: Any, draft: Any, i: int, answer: str, **_: Any) -> Any:
        self.calls.append(("portion", answer))
        return self._next()

    async def resolve_clarification(
        self, user: Any, draft: Any, i: int, name: str, **_: Any
    ) -> Any:
        self.calls.append(("variant", name))
        return self._next()

    async def delete_meal(self, user: Any, meal_id: int) -> MealDeleted:
        self.calls.append(("delete", meal_id))
        return MealDeleted(meal=NS() if meal_id == 5 else None)  # type: ignore[arg-type]


def run(a: Fake, req: dict[str, Any], owner: Any = OWNER) -> dict[str, Any]:
    return asyncio.run(intake.handle(a, owner, req))


def weight() -> WeightLogged:
    return WeightLogged(log=NS(weight_kg=82.5), delta_kg=-0.3)  # type: ignore[arg-type]


def test_фраза_идёт_тем_же_путём_что_чат() -> None:
    a = Fake(weight())
    assert run(a, {"text": "вес 82.5"}) == {"kind": "weight", "weight_kg": 82.5, "delta_kg": -0.3}
    assert a.calls == [("process", "вес 82.5", "text")], "input_type всегда text"


def test_уточнение_порции_и_варианта() -> None:
    portion = ClarificationNeeded(draft=None, item_index=0, item_name="гречка")  # type: ignore[arg-type]
    a = Fake(portion)
    out = run(a, {"text": "гречка"})
    assert out["kind"] == "clarify" and out["ask"] == "portion" and len(a.calls) == 1
    a = Fake(portion, weight())
    assert run(a, {"text": "гречка", "answer": "200 г"})["kind"] == "weight"
    assert a.calls[1] == ("portion", "200 г")
    variant = VariantClarificationNeeded(
        draft=None, item_index=0, item_name="плов", options=["с курицей", "с говядиной"]  # type: ignore[arg-type]
    )
    a = Fake(variant, weight())
    assert run(a, {"text": "плов", "answer": "с курицей"})["kind"] == "weight"
    assert a.calls[1] == ("variant", "с курицей")
    a = Fake(variant)
    wrong = run(a, {"text": "плов", "answer": "с котом"})
    assert wrong["kind"] == "error", "только предложенный вариант"


def test_отмена_и_мусор() -> None:
    a = Fake()
    assert run(a, {"undo": 5}) == {"kind": "deleted", "id": 5}
    assert run(a, {"undo": 6})["kind"] == "not_found"
    assert run(a, {"text": " "})["kind"] == "error"
    no_owner = run(Fake(weight()), {"text": "вес 80"}, owner=None)
    assert no_owner["kind"] == "error", "без владельца не пишем"
    assert run(Fake(), {"text": "привет"})["kind"] == "unknown"
