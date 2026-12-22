"""D-111: шесть правок разбора по аудиту дневника (AC-336…AC-341).

Каждая закрывает класс ошибки, найденный на реальных записях: несколько дней в одном сообщении,
алкоголь ниже спирта, вес с карточки фото, способ приготовления, «яйца» → «яичница», вес упаковки
вместо штуки. Модель здесь — заглушка с ответом, каким он пришёл в аудите.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.application.assistant import Assistant
from app.application.dto import Intent, ParsedItem, ParsedMessage, Unit
from app.application.entities import Product
from app.application.meal_service import MealService
from app.application.results import MealLogged
from app.application.stats_service import StatsService
from app.application.weight_service import WeightService
from app.bot.formatters import format_result
from app.domain.checks import alco_kind as checks_kind
from app.domain.goals import Goal
from app.domain.plausibility import alco_kind, alcohol_density, gate_density, is_alcoholic
from app.domain.portions import resolve_grams
from app.domain.value_objects import Density
from app.web.schemas import logged_json
from tests.fakes import (
    InMemoryMealRepo,
    InMemoryProductRepo,
    InMemoryUserRepo,
    InMemoryWeightRepo,
    StubNlu,
)


def _item(name: str, key: str, grams: float | None = None, kcal: float = 150.0, *,
          p: float = 10.0, f: float = 5.0, c: float = 15.0, unit: Unit = Unit.GRAM,
          day: int | None = None, **kw) -> ParsedItem:
    return ParsedItem(
        name=name, canonical_key=key, unit=unit, grams=grams, kcal_per_100g=kcal,
        protein_per_100g=p, fat_per_100g=f, carb_per_100g=c, day_offset=day, **kw,
    )


async def _world(*answers: ParsedMessage, products: list[Product] | None = None):
    users, catalog, meals = InMemoryUserRepo(), InMemoryProductRepo(), InMemoryMealRepo()
    for prod in products or []:
        await catalog.create(prod)
    assistant = Assistant(
        StubNlu(*answers), catalog, MealService(catalog, meals),
        WeightService(InMemoryWeightRepo()),
        StatsService(meals, users, Goal(2000, 150, 65, 250)),
    )
    user = await users.get_or_create(telegram_id=1, name="T", locale="ru", timezone="UTC")
    return assistant, user, meals, catalog


def _meal(*items: ParsedItem, day: int = 0) -> ParsedMessage:
    return ParsedMessage(intent=Intent.MEAL, items=list(items), day_offset=day)


# --- AC-336: несколько дней в одном сообщении ---------------------------------------------


async def test_ac336_вчера_и_сегодня_одним_сообщением_два_приёма():
    answer = _meal(
        _item("ром", "rum", 100, 231, p=0, f=0, c=0, day=-1),
        _item("пицца", "pizza", 300, 260, day=-1),
        _item("бургер", "burger", 250, 250, day=0),
        _item("коктейль", "cocktail", 300, 120, p=0, f=0, c=12, day=0),
        day=-1,
    )
    assistant, user, meals, _ = await _world(answer)
    text = "на вчера ром, пицца, на сегодня бургер и коктейль"
    result = await assistant.process(user, text)

    assert isinstance(result, MealLogged)
    assert [i.name_snapshot for i in result.meal.items] == ["бургер", "коктейль"]
    assert len(result.also) == 1
    offset, yesterday = result.also[0]
    assert offset == -1
    assert [i.name_snapshot for i in yesterday.items] == ["ром", "пицца"]
    today = datetime.now(UTC).date()
    assert result.meal.eaten_at.date() == today
    assert yesterday.eaten_at.date() == today - timedelta(days=1)
    stored = sorted(len(m.items) for m in meals._meals)
    assert stored == [2, 2]  # ни одна позиция не потерялась
    # Ответ называет оба приёма: бот и аппка.
    assert "📅 Ещё записал на вчера: ром, пицца" in format_result(result)
    assert logged_json(result, "UTC")["also"][0]["day_offset"] == -1


async def test_ac336_день_позиции_не_назван_день_сообщения():
    """Обычный случай не меняется: позиции без своего дня идут днём сообщения, один приём."""
    answer = _meal(_item("гречка", "buckwheat", 200, 110), _item("курица", "chicken", 150, 165),
                   day=-1)
    assistant, user, _, _ = await _world(answer)
    result = await assistant.process(user, "вчера гречка и курица")
    assert isinstance(result, MealLogged)
    assert result.also == []
    assert len(result.meal.items) == 2
    assert result.meal.eaten_at.date() == datetime.now(UTC).date() - timedelta(days=1)


async def test_ac336_экран_прошлого_дня_держится_без_слова_в_тексте():
    answer = _meal(_item("гречка", "buckwheat", 200, 110))
    assistant, user, _, _ = await _world(answer)
    result = await assistant.process(user, "гречка 200", day_offset=-2)
    assert isinstance(result, MealLogged)
    assert result.meal.eaten_at.date() == datetime.now(UTC).date() - timedelta(days=2)


# --- AC-337: алкоголь не ниже спирта ------------------------------------------------------


def test_ac337_вино_с_одним_сахаром_поднимается_до_пола():
    d = alcohol_density("Пол бутылки белого вина", Density(11.6, 0.1, 0, 2.9))
    assert d.kcal_per_100g == 80
    assert d.carb_per_100g == 2.9  # Б/Ж/У не трогаем: сверх них — спирт


def test_ac337_крепость_в_имени_задаёт_пол():
    d = alcohol_density("вино 12%", Density(40, 0, 0, 0))
    assert d.kcal_per_100g >= 5.53 * 12


def test_ac337_честные_цифры_и_не_алкоголь_не_трогаем():
    rum = Density(231, 0, 0, 0)
    assert alcohol_density("ром", rum) == rum
    beer0 = Density(20, 0.3, 0, 4.5)
    assert alcohol_density("пиво безалкогольное", beer0) == beer0
    grapes = Density(69, 0.7, 0.2, 18)
    assert alcohol_density("виноград", grapes) == grapes


def test_ac337_одна_таблица_на_запись_и_проверку():
    assert checks_kind is alco_kind


def test_ac337_алкоголь_по_началу_слова():
    """Имена из живого каталога: подстрокой «вино» ⊂ «свиное», «ром» ⊂ «сыром» еда шла мимо
    Атвотера; с полом «салат ромэн» стал бы крепким."""
    for food in ("свиной карбонад", "свиное ребрышко", "бутерброд с сыром", "молоко с сахаром",
                 "салат ромэн свежий", "конфета с коньяком", "пицца маргарита", "виноград",
                 "йогурт Винамилк", "ромовая баба", "винный уксус", "ginger ale",
                 "пиво безалкогольное светлое", "молочный коктейль", "rump steak"):
        assert not is_alcoholic(food), food
    for drink in ("Пол бутылки белого вина", "мохито", "ром", "пиво Corona", "Соджу 0.5 л",
                  "джин-тоник", "Aperol Spritz", "glass of wine", "коктейль мохито"):
        assert is_alcoholic(drink), drink


def test_ac337_смешанное_по_полу_коктейля_а_не_рома():
    assert alco_kind("ром с колой") == (50.0, 70.0)
    assert alco_kind("джин-тоник") == (50.0, 70.0)
    assert alco_kind("ром") == (180.0, 230.0)


def test_ac337_рецепт_с_вином_тоже_по_полу():
    d = gate_density(Density(11.6, 0.1, 0, 2.9), alcohol=True, name="вино белое")
    assert d.kcal_per_100g == 80


async def test_ac337_запись_из_старого_продукта_по_полу():
    """Продукт, запиннутый до D-111 с ккал одних углеводов, больше не занижает запись."""
    mojito = Product("mojito_cocktail", "мохито", Density(40, 0, 0, 10), source="llm")
    answer = _meal(_item("мохито", "mojito_cocktail", 300, 40, p=0, f=0, c=10))
    assistant, user, _, _ = await _world(answer, products=[mojito])
    result = await assistant.process(user, "мохито 300")
    assert isinstance(result, MealLogged)
    assert result.meal.items[0].macros.kcal == 210  # 70 × 3, не 40 × 3


async def test_ac337_марка_без_слова_вино_не_стирает_пол():
    """Человек назвал марку, в каталоге — «белое вино»: Атвотер не должен вернуть сахар."""
    wine = Product("white_wine", "белое вино", Density(11.6, 0.1, 0, 2.9), source="llm")
    answer = _meal(_item("Sauvignon Blanc", "white_wine", 150, 11.6, p=0.1, f=0, c=2.9))
    assistant, user, _, _ = await _world(answer, products=[wine])
    result = await assistant.process(user, "Sauvignon Blanc 150")
    assert isinstance(result, MealLogged)
    assert result.meal.items[0].macros.kcal == 120  # 80 × 1,5


async def test_ac337_новое_вино_пинится_с_полом():
    answer = _meal(_item("белое полусладкое вино", "white_wine_semisweet", 375, 11.6,
                         p=0.1, f=0, c=2.9))
    assistant, user, _, catalog = await _world(answer)
    result = await assistant.process(user, "пол бутылки белого полусладкого вина")
    assert isinstance(result, MealLogged)
    assert result.meal.items[0].macros.kcal == 300  # 80 × 3,75
    pinned = await catalog.get_by_key("white_wine_semisweet")
    assert pinned is not None and pinned.density.kcal_per_100g == 80


# --- AC-338: вес с карточки фото старше оценки модели -------------------------------------


async def test_ac338_вес_фото_берётся_из_фразы():
    answer = _meal(
        _item("пиво светлое Corona Extra", "corona_extra", 250, 42, p=0.5, f=0, c=3),
        _item("рис", "rice_boiled", 250, 130, p=2.7, f=0.3, c=28),
    )
    assistant, user, _, _ = await _world(answer)
    result = await assistant.log_photo(
        user, "пиво светлое Corona Extra 4.5% 355 г, рис 300 г", weighed=True
    )
    assert isinstance(result, MealLogged)
    grams = {i.name_snapshot: i.grams for i in result.meal.items}
    assert grams == {"пиво светлое Corona Extra": 355, "рис": 300}


async def test_ac338_часть_разбитая_надвое_вес_не_раздаёт():
    answer = _meal(
        _item("курица", "chicken", 180, 165),
        _item("овощи", "vegetables", 120, 40, p=1.5, f=0.2, c=7),
    )
    assistant, user, _, _ = await _world(answer)
    result = await assistant.log_photo(user, "курица с овощами 300 г", weighed=True)
    assert isinstance(result, MealLogged)
    assert sorted(i.grams for i in result.meal.items) == [120, 180]


# --- AC-339: способ приготовления — часть идентичности ------------------------------------


async def test_ac339_вареные_креветки_не_берут_ключ_жареных():
    fried = Product("shrimp_head_shell", "креветки жареные с головой и панцирем",
                    Density(180, 20, 10, 2), source="llm")
    answer = _meal(_item("креветки вареные с головой и панцирем", "shrimp_head_shell", 200, 99,
                         p=20, f=1.5, c=0.5))
    assistant, user, _, _ = await _world(answer, products=[fried])
    result = await assistant.process(user, "креветки вареные с головой и панцирем 200")
    assert isinstance(result, MealLogged)
    it = result.meal.items[0]
    assert it.name_snapshot == "креветки вареные с головой и панцирем"
    assert it.product_id != fried.id
    assert it.macros.kcal < 250  # не 360 по жареным


async def test_ac339_грудка_без_способа_к_отварной_подходит():
    boiled = Product("chicken_breast_boiled", "куриная грудка отварная",
                     Density(137, 29, 2.5, 0), source="curated", is_estimate=False)
    answer = _meal(_item("куриная грудка", "chicken_breast_boiled", 150, 120, p=23, f=2, c=0))
    assistant, user, _, _ = await _world(answer, products=[boiled])
    result = await assistant.process(user, "куриная грудка 150")
    assert isinstance(result, MealLogged)
    assert result.meal.items[0].product_id == boiled.id


# --- AC-340: «яйца» — не яичница ----------------------------------------------------------


def _egg_catalog() -> list[Product]:
    return [
        Product("fried_eggs", "Яичница", Density(190, 13, 15, 1), source="curated",
                is_estimate=False),
        Product("egg", "Яйцо куриное", Density(143, 12.6, 9.5, 0.7), source="curated",
                is_estimate=False),
    ]


async def test_ac340_яйца_не_становятся_яичницей():
    answer = _meal(_item("яичница", "fried_eggs", 168, 190, p=13, f=15, c=1))
    assistant, user, _, _ = await _world(answer, products=_egg_catalog())
    result = await assistant.process(user, "Яйца 168 грамм")
    assert isinstance(result, MealLogged)
    it = result.meal.items[0]
    assert it.name_snapshot == "Яйцо куриное"
    assert round(it.macros.kcal) == 240  # 143 × 1,68, не 319 по яичнице


async def test_ac340_названная_яичница_остаётся_яичницей():
    for text in ("яичница 168", "жарил яйца 168 г"):
        answer = _meal(_item("яичница", "fried_eggs", 168, 190, p=13, f=15, c=1))
        assistant, user, _, _ = await _world(answer, products=_egg_catalog())
        result = await assistant.process(user, text)
        assert isinstance(result, MealLogged)
        assert result.meal.items[0].name_snapshot == "Яичница", text


# --- AC-341: вес штуки каталога — не вес упаковки -----------------------------------------


def _scoop(product_piece: float | None, parsed_piece: float | None) -> float:
    return resolve_grams(
        unit="piece", quantity=1, grams_estimate=None, portion_hint=None,
        parsed_unit_weight_g=parsed_piece, product_unit_weight_g=product_piece,
        product_default_portion_g=None, product_portion_sizes=None,
    ).grams


def test_ac341_мерка_не_становится_пачкой():
    assert _scoop(2450, 30) == 30


def test_ac341_вся_пачка_по_прежнему_её_вес():
    assert _scoop(2450, None) == 2450
    assert _scoop(2450, 2270) == 2450  # модель знает пачку: близко — верим каталогу


def test_ac341_обычная_штука_каталога_держится():
    assert _scoop(120, 100) == 120  # банан каталога старше оценки модели, как раньше
