"""D-120 (AC-384): объём упаковки из каталожного имени не попадает в строку дня."""
from __future__ import annotations

import pytest

from app.application.dto import Unit
from app.application.results import MealLogged
from app.domain.stated_amount import without_portion
from tests.unit.test_d115 import BEER, _item, _meal, _product, _world


async def test_ac384_пиво_03_не_называется_05():
    answer = _meal(_item("пиво Sapporo 0.3 л", "beer_sapporo", 300, unit=Unit.ML, **BEER))
    assistant, user, _, _ = await _world(
        answer, products=[_product("beer_sapporo", "пиво Sapporo 0.5 л")])
    result = await assistant.process(user, "Пиво Саппоро 03.")
    assert isinstance(result, MealLogged), result
    assert [(i.name_snapshot, i.grams) for i in result.meal.items] == [("пиво Sapporo", 300)]


async def test_ac384_выбор_из_каталога():
    assistant, user, _, _ = await _world(
        products=[_product("beer_sapporo", "пиво Sapporo 0.5 л")])
    service = assistant._meals
    product = await service._products.get_by_key("beer_sapporo")
    meal = await service.log_known(user, product, 300, raw_input="пиво")
    assert meal.items[0].name_snapshot == "пиво Sapporo"
    assert product.display_name == "пиво Sapporo 0.5 л"  # каталог не трогаем


@pytest.mark.parametrize(("name", "want"), [
    ("пиво Sapporo 0.5 л", "пиво Sapporo"),
    ("Пиво Сайгон 0,33л светлое", "Пиво Сайгон светлое"),
    ("батончик Milka, 60 г", "батончик Milka"),
    ("йогурт (200 г)", "йогурт"),
    ("кола 6x330 мл", "кола"),
    ("батончики по 60 г", "батончики"),
    ("молоко 3.2% 200 мл", "молоко 3.2%"),
    ("сахар 10 г", "сахар"),
    # Состав, проценты и числа без единицы — часть имени.
    ("молоко (жирность 3.9 г/100 мл)", "молоко (жирность 3.9 г/100 мл)"),
    ("батончик (белки 33 г, клетчатка 33 г на 100 г)",
     "батончик (белки 33 г, клетчатка 33 г на 100 г)"),
    ("батончик 20 г белка", "батончик 20 г белка"),
    ("Protein bar 20g protein", "Protein bar 20g protein"),
    ("батончик (белок 20 г)", "батончик (белок 20 г)"),
    ("творог 5%", "творог 5%"),
    ("burger 2 lớp", "burger 2 lớp"),
    ("витамин C 500 мг", "витамин C 500 мг"),
    ("500 мл", "500 мл"),
    ("", ""),
])
def test_ac384_имя_без_порции(name, want):
    assert without_portion(name) == want
