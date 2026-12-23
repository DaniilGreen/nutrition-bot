"""D-116: правка веса человеком учит вес штуки в каталоге; у позиции записано, откуда её вес.

Случай владельца: «три спринг-ролла свежих с говядиной» считались как 3 × 40 г — по штуке,
которую модель угадала в первый раз. Он дважды правил вес руками, а каталог оставался при
первой догадке. Каталог общий, поэтому правило строгое: половина тестов здесь — о том, что
каталог НЕ учит (AC-373…AC-377).
"""
from __future__ import annotations

import copy
from datetime import UTC, datetime

import pytest

from app.application.dto import Intent, ParsedItem, ParsedMessage, Unit
from app.application.entities import MealItem, Product
from app.application.meal_service import MealService
from app.application.results import ItemAdjusted
from app.application.stats_service import StatsService
from app.bot import handlers
from app.bot.formatters import format_result
from app.bot.ui import screens
from app.domain.goals import Goal
from app.domain.portions import learn_piece
from app.domain.value_objects import Density, Macros
from app.web.schemas import item_json
from tests.fakes import InMemoryMealRepo, InMemoryProductRepo, InMemoryUserRepo

NOW = datetime(2026, 12, 23, 12, 46, tzinfo=UTC)
ROLL = dict(kcal_per_100g=140, protein_per_100g=8, fat_per_100g=3, carb_per_100g=20)
KEY = "fresh_spring_roll_beef"


def _rolls(
    n: float = 3, piece: float | None = 70, name: str = "спринг-роллы свежие",
    grams: float | None = None,
) -> ParsedMessage:
    """Ответ модели на «N спринг-роллов»: своя штука 70 г — как в живой пробе 23.12."""
    return ParsedMessage(intent=Intent.MEAL, items=[ParsedItem(
        name=name, canonical_key=KEY, unit=Unit.PIECE, quantity=n, unit_weight_g=piece,
        grams=n * (piece or 70) if grams is None else grams, **ROLL,
    )])


async def _world(*, piece: float | None = 40, source: str = "llm", estimate: bool = True):
    users, catalog, meals = InMemoryUserRepo(), InMemoryProductRepo(), InMemoryMealRepo()
    product = await catalog.create(Product(
        canonical_key=KEY, display_name="свежие спринг-роллы с говядиной",
        density=Density(140, 8, 3, 20), unit_weight_g=piece, source=source, is_estimate=estimate,
    ))
    service = MealService(catalog, meals, lambda: NOW)
    user = await users.get_or_create(telegram_id=1, name="T", locale="ru", timezone="UTC")
    return service, user, catalog, meals, product


async def _log(service, user, parsed: ParsedMessage, text: str = "три спринг-ролла"):
    meal = await service.log(user, parsed, raw_input=text, input_type="voice")
    return meal, meal.items[0]


async def _piece(catalog, product) -> float | None:
    return (await catalog.get_by_id(product.id)).unit_weight_g


async def _typed(service, user, meal, item, grams: float):
    return await service.adjust_item(user, meal.id, item.id, grams, how="typed")


def _said(grams: float, **kw) -> ParsedMessage:
    """«Поправить словами»: та же еда, вес назван."""
    return ParsedMessage(intent=Intent.MEAL, items=[ParsedItem(**{
        **dict(name="спринг-роллы свежие", canonical_key=KEY, unit=Unit.GRAM, grams=grams),
        **ROLL, **kw,
    })])


# --- AC-373: вес, названный числом, учит штуку ------------------------------------------------


async def test_ac373_случай_владельца_число_учит_и_следующая_запись_верная():
    service, user, catalog, meals, product = await _world()
    meal, item = await _log(service, user, _rolls())
    assert item.grams == 120 and item.pieces == 3  # каталог старше модели: 3 × 40, не 3 × 70

    updated, old = await _typed(service, user, meal, item, 180)
    assert (old, updated.grams, updated.learned_piece_g, updated.piece_was_g) == (120, 180, 60, 40)
    assert await _piece(catalog, product) == 60
    assert [(e.kind, e.learned_piece_g, e.old_piece_g) for e in meals.edits] == [("grams", 60, 40)]

    _, again = await _log(service, user, _rolls())
    assert again.grams == 180  # второй раз править не пришлось


async def test_ac373_правка_словами_по_имени_учит_так_же():
    service, user, catalog, _, product = await _world()
    await _log(service, user, _rolls(4), "четыре спринг-ролла")
    updated, _ = await service.adjust_item_by_name(user, "спринг-роллы", 300)
    assert updated.learned_piece_g == 75 and await _piece(catalog, product) == 75


async def test_ac373_поправить_словами_тем_же_продуктом_с_весом_учит():
    service, user, catalog, meals, product = await _world()
    meal, item = await _log(service, user, _rolls())
    fixed = await service.fix_item(user, meal.id, item.id, _said(180), raw_input="это 180 грамм")
    assert [
        (i.grams, i.grams_source, i.pieces, i.learned_piece_g, i.piece_was_g) for i in fixed.items
    ] == [(180, "edit", 3, 60, 40)]
    assert await _piece(catalog, product) == 60
    assert [(e.kind, e.old_grams, e.new_grams, e.learned_piece_g) for e in meals.edits] == [
        ("replace", 120, 180, 60)
    ]
    # «запомнил» живёт один ответ: в базе у позиции его нет (фейк хранит те же объекты)
    assert (await meals.get(user.id, meal.id)).items[0].learned_piece_g is None


async def test_ac373_штуки_в_каталоге_нет_правка_её_заводит():
    """Считали по штуке модели (в каталоге пусто) — число человека становится штукой каталога."""
    service, user, catalog, _, product = await _world(piece=None)
    meal, item = await _log(service, user, _rolls(3, 50))
    assert item.grams == 150
    updated, _ = await _typed(service, user, meal, item, 210)
    assert (updated.learned_piece_g, updated.piece_was_g) == (70, None)
    assert await _piece(catalog, product) == 70


async def test_ac373_штука_округляется_до_грамма():
    """125 г на три штуки — 42 г, а не 41,7: бот и аппка показывают одно число."""
    service, user, catalog, _, product = await _world()
    meal, item = await _log(service, user, _rolls())
    updated, _ = await _typed(service, user, meal, item, 125)
    assert updated.learned_piece_g == 42 and await _piece(catalog, product) == 42
    # орех — до десятых
    assert learn_piece(old_grams=4, new_grams=4.8, pieces=4, piece_g=1) == 1.2


async def test_ac373_строка_запомнил_видна_в_боте_и_аппке():
    item = MealItem("свежие спринг-роллы с говядиной", 180, Macros(252, 14, 5, 36),
                    learned_piece_g=60, piece_was_g=40, id=7)
    assert handlers._learned(item) == " · запомнил: штука — 60 г (было 40)"
    assert (item_json(item)["learned_piece_g"], item_json(item)["piece_was_g"]) == (60, 40)
    fresh = MealItem("роллы", 210, Macros(294, 17, 6, 42), learned_piece_g=70, id=9)
    assert handlers._learned(fresh) == " · запомнил: штука — 70 г"  # штуки в каталоге не было
    quiet = MealItem("рис", 180, Macros(200, 4, 1, 44), id=8)
    assert handlers._learned(quiet) == "" and item_json(quiet)["learned_piece_g"] is None

    users = InMemoryUserRepo()
    user = await users.get_or_create(telegram_id=1, name="T", locale="ru", timezone="UTC")
    stats = await StatsService(
        InMemoryMealRepo(), users, Goal(2000, 150, 65, 250), lambda: NOW
    ).daily(user)
    result = ItemAdjusted(item=item, old_grams=120, remaining=stats.remaining)
    assert "Запомнил: штука — 60 г (было 40)." in format_result(result)
    assert "Запомнил: штука — 60 г (было 40)." in screens.item_adjusted(result)


# --- AC-374: остальное каталог не учит --------------------------------------------------------


@pytest.mark.parametrize("kw", [{"how": "scale"}, {}])
async def test_ac374_пресет_и_множитель_не_учат(kw):
    """«×1,5» — это «съел больше», а не «штука тяжелее». По умолчанию вызов не учит."""
    service, user, catalog, meals, product = await _world()
    meal, item = await _log(service, user, _rolls())
    updated, _ = await service.adjust_item(user, meal.id, item.id, 180, **kw)
    assert (updated.grams, updated.learned_piece_g, updated.pieces) == (180, None, None)
    assert await _piece(catalog, product) == 40
    assert [e.kind for e in meals.edits] == ["scale"]


async def test_ac374_банан_на_полтора_не_делает_банан_тяжелее():
    """Сценарий ревью: «банан» 120 г → «×1,5» → следующая запись «2 банана» была бы 360 г."""
    service, user, catalog, _, product = await _world(piece=120)
    meal, item = await _log(service, user, _rolls(1, 120), "банан")
    await service.adjust_item(user, meal.id, item.id, 180)
    assert await _piece(catalog, product) == 120


async def test_ac374_целое_число_штук_не_учит_и_стирает_штуки():
    """120 → 160 при штуке 40 — «съел четыре, а не три». Сколько штук теперь, мы не знаем,
    и следующая правка этой позиции тоже не учит (иначе учились бы от догадки)."""
    service, user, catalog, _, product = await _world()
    meal, item = await _log(service, user, _rolls())
    updated, _ = await _typed(service, user, meal, item, 160)
    assert (updated.pieces, updated.learned_piece_g) == (None, None)
    updated, _ = await _typed(service, user, meal, item, 210)
    assert (updated.grams, updated.learned_piece_g) == (210, None)
    assert await _piece(catalog, product) == 40


async def test_ac374_меньший_вес_не_учит():
    """«Не доел» от «штука мельче» не отличить: «2 пива» 660 → 450 не делает банку 225 мл."""
    service, user, catalog, _, product = await _world(piece=330)
    meal, item = await _log(service, user, _rolls(2, 330), "два пива")
    updated, _ = await _typed(service, user, meal, item, 450)
    assert (updated.grams, updated.learned_piece_g) == (450, None)
    assert await _piece(catalog, product) == 330


def test_ac374_чистое_правило():
    def ask(old, new, pieces, piece, **kw):
        return learn_piece(old_grams=old, new_grams=new, pieces=pieces, piece_g=piece, **kw)

    assert ask(120, 180, 3, 40) == 60
    # «4 яйца» человек введёт как 227 или 230 — это количество, а не яйцо по 76 г
    assert ask(170.1, 227, 3, 56.7) is None and ask(170.1, 230, 3, 56.7) is None
    # дробное число штук: «полпиццы», «полтора банана»
    assert ask(200, 300, 0.5, 400) is None and ask(180, 240, 1.5, 120) is None
    # съел часть: половина яблока, полтора банана из двух, один сырник не доел
    assert ask(180, 90, 1, 180) is None and ask(240, 180, 2, 120) is None
    assert ask(240, 200, 3, 80) is None
    # одна штука стала тяжелее — про штуку («банан крупный»); но 180 — это «съел полтора»
    assert ask(120, 150, 1, 120) == 150 and ask(120, 180, 1, 120) is None
    # у трёх штук 180 — про штуку: четыре с половиной ролла не едят (случай владельца)
    assert ask(120, 180, 3, 40) == 60 and ask(160, 300, 4, 40) == 75
    # опечатки: лишний ноль
    assert ask(120, 1800, 3, 40) is None and ask(120, 1810, 3, 40) is None
    # вес позиции не «штуки × штука каталога»: каталог с тех пор выучил другое
    assert ask(120, 180, 3, 60) is None
    assert ask(120, 180, None, 40) is None and ask(120, 180, 3, None) is None
    # штука втрое тяжелее оценки модели — цепочка приняла бы её за упаковку
    assert ask(120, 190, 3, 40, model_piece_g=20) is None
    assert ask(120, 180, 3, 40, model_piece_g=70) == 60


async def test_ac374_штука_втрое_тяжелее_оценки_модели_не_учит():
    service, user, catalog, _, product = await _world()
    meal, item = await _log(service, user, _rolls(3, 20))  # модель: 20 г, каталог: 40 г
    assert (item.grams, item.grams_parsed) == (120, 60)
    updated, _ = await _typed(service, user, meal, item, 190)
    assert updated.learned_piece_g is None and await _piece(catalog, product) == 40


@pytest.mark.parametrize(("source", "estimate"),
                         [("label", False), ("recipe", True), ("manual", False)])
async def test_ac374_этикетку_рецепт_и_ручную_правку_не_трогаем(source, estimate):
    service, user, catalog, _, product = await _world(source=source, estimate=estimate)
    meal, item = await _log(service, user, _rolls())
    updated, _ = await _typed(service, user, meal, item, 180)
    assert (updated.grams, updated.learned_piece_g) == (180, None)
    assert await _piece(catalog, product) == 40


@pytest.mark.parametrize("catalog_piece", [40, None])
async def test_ac374_слово_размера_каталог_не_учит(catalog_piece):
    """«3 больших ролла» посчитаны по штуке модели (D-115.2): каталог описывает обычную штуку —
    и неважно, есть ли она в нём."""
    service, user, catalog, _, product = await _world(piece=catalog_piece)
    meal, item = await _log(service, user, _rolls(3, 90, "большие спринг-роллы свежие"))
    assert (item.grams, item.pieces) == (270, None)
    updated, _ = await _typed(service, user, meal, item, 300)
    assert updated.learned_piece_g is None and await _piece(catalog, product) == catalog_piece


async def test_ac374_упаковка_в_каталоге_не_учится():
    """В каталоге вес пачки (больше трёх штук модели): считали по штуке модели, штук не храним."""
    service, user, catalog, _, product = await _world(piece=500)
    meal, item = await _log(service, user, _rolls(3, 40))
    assert (item.grams, item.pieces) == (120, None)
    await _typed(service, user, meal, item, 180)
    assert await _piece(catalog, product) == 500


async def test_ac374_вес_от_бота_не_учит_и_помечен():
    """Кнопка «Поправить» из проверок: вес предложил бот, это не правда от человека."""
    service, user, catalog, meals, product = await _world()
    meal, item = await _log(service, user, _rolls())
    updated, _ = await service.adjust_item(user, meal.id, item.id, 180, how="check")
    assert (updated.grams, updated.pieces, updated.grams_source) == (180, None, "check")
    assert await _piece(catalog, product) == 40
    assert [(e.kind, e.learned_piece_g) for e in meals.edits] == [("check", None)]


async def test_ac374_поправить_словами_с_другим_числом_штук_не_учит():
    """«2 ролла по 90» про запись из трёх: это уже не про штуку прежних трёх."""
    service, user, catalog, _, product = await _world()
    meal, item = await _log(service, user, _rolls())
    two = _said(180, name="спринг-роллы свежие 90 г", unit=Unit.PIECE, quantity=2,
                unit_weight_g=90)
    fixed = await service.fix_item(user, meal.id, item.id, two, raw_input="2 ролла по 90")
    assert fixed.items[0].grams == 180 and fixed.items[0].learned_piece_g is None
    assert await _piece(catalog, product) == 40


async def test_ac374_запись_старше_урока_не_учит():
    """Каталог с тех пор выучил другое: вес старой записи уже не «штуки × штука каталога»."""
    service, user, catalog, _, product = await _world()
    old_meal, old_item = await _log(service, user, _rolls())
    meal, item = await _log(service, user, _rolls(), "ещё три ролла")
    await _typed(service, user, meal, item, 180)  # каталог: 60
    updated, _ = await _typed(service, user, old_meal, old_item, 150)
    assert updated.learned_piece_g is None and await _piece(catalog, product) == 60


# --- AC-377: уточнение своей правки и «Вернуть» ------------------------------------------------


async def test_ac377_уточнение_своей_правки_принимается_в_любую_сторону():
    service, user, catalog, meals, product = await _world()
    meal, item = await _log(service, user, _rolls())
    await _typed(service, user, meal, item, 150)
    assert await _piece(catalog, product) == 50
    await _typed(service, user, meal, item, 180)  # «нет, 180»
    assert await _piece(catalog, product) == 60
    updated, _ = await _typed(service, user, meal, item, 120)  # передумал — вернул как было
    assert (updated.learned_piece_g, updated.piece_was_g) == (40, 60)
    assert await _piece(catalog, product) == 40
    assert [(e.learned_piece_g, e.old_piece_g) for e in meals.edits] == [
        (50, 40), (60, 50), (40, 60)]


async def test_ac377_множитель_после_урока_штуку_не_двигает():
    service, user, catalog, _, product = await _world()
    meal, item = await _log(service, user, _rolls())
    await _typed(service, user, meal, item, 180)
    updated, _ = await service.adjust_item(user, meal.id, item.id, 90)  # «½»
    assert (updated.pieces, await _piece(catalog, product)) == (None, 60)
    await _typed(service, user, meal, item, 200)  # штук уже не знаем — не учим
    assert await _piece(catalog, product) == 60


async def _fix_then_undo(*, taught_meanwhile: bool):
    service, user, catalog, meals, product = await _world()
    meal, item = await _log(service, user, _rolls())
    snapshot = copy.deepcopy(meal)
    await service.fix_item(user, meal.id, item.id, _said(180), raw_input="это 180 грамм")
    assert await _piece(catalog, product) == 60
    if taught_meanwhile:
        await catalog.set_unit_weight(product.id, 75)
    await service.delete(user, meal.id)  # так делает `Assistant.restore_meal`
    back = await service.restore(snapshot)
    return back, await _piece(catalog, product), meals


async def test_ac377_вернуть_отменяет_и_урок():
    back, piece, meals = await _fix_then_undo(taught_meanwhile=False)
    assert (back.items[0].grams, back.items[0].pieces, piece) == (120, 3, 40)
    assert [e.kind for e in meals.edits] == ["replace", "delete", "restore"]
    assert meals.edits[-1].meal_id == back.id


async def test_ac377_вернуть_не_трогает_каталог_который_выучил_другое():
    _, piece, _ = await _fix_then_undo(taught_meanwhile=True)
    assert piece == 75


# --- AC-375: происхождение веса --------------------------------------------------------------


def _one(name: str, key: str, **kw) -> ParsedMessage:
    base = dict(kcal_per_100g=150, protein_per_100g=10, fat_per_100g=5, carb_per_100g=15)
    return ParsedMessage(intent=Intent.MEAL, items=[ParsedItem(name=name, canonical_key=key,
                                                              **{**base, **kw})])


async def _source(
    parsed: ParsedMessage, text: str
) -> tuple[str | None, float | None, float | None]:
    service, user, *_ = await _world()
    _, item = await _log(service, user, parsed, text)
    return item.grams_source, item.pieces, item.grams_parsed


async def test_ac375_источник_веса_по_шагам_цепочки():
    assert await _source(_one("курица", "chicken", unit=Unit.GRAM, grams=250), "курица 250 г") == (
        "stated", None, 250)
    assert await _source(
        _one("яйца", "egg", unit=Unit.PIECE, quantity=2, unit_weight_g=55, grams=110), "2 яйца"
    ) == ("pieces", 2, 110)
    assert await _source(
        _one("суп", "soup", unit=Unit.PORTION, portion_hint="M", grams=300,
             portion_options={"S": 250, "M": 350, "L": 450}), "суп",
    ) == ("size", None, 300)
    assert await _source(
        _one("плов", "pilaf", unit=Unit.PORTION, portion_hint="L", grams=300), "плов",
    ) == ("model", None, 300)  # размера нет в пресетах: база — оценка модели
    assert await _source(
        _one("борщ", "borscht", unit=Unit.PORTION, portion_hint="L", grams=None), "борщ",
    ) == ("default", None, None)  # и оценки нет: дефолт приложения
    assert await _source(_one("овсянка", "oatmeal", unit=Unit.PORTION, grams=250), "овсянка") == (
        "model", None, 250)
    assert await _source(_one("пиво 0.5 л", "beer", unit=Unit.PORTION, grams=400), "пиво 0.5") == (
        "stated", None, 400)  # число в имени старше оценки модели: 500 г, а разбор дал 400
    assert await _source(
        _one("батончик", "bar_x", unit=Unit.GRAM, grams=30, from_label=True), "батончик"
    ) == ("label", None, 30)
    assert await _source(
        _one("ланч", "lunch", unit=Unit.PORTION, grams=None, total_kcal=650, total_protein=40,
             total_fat=20, total_carb=70), "ланч 650 ккал",
    ) == ("kbju", None, None)


async def test_ac375_вес_на_глаз_по_фото_это_оценка_модели():
    service, user, *_ = await _world()
    parsed = _one("курица", "chicken", unit=Unit.GRAM, grams=150)
    parsed.weight_guessed = True
    _, item = await _log(service, user, parsed, "")
    assert item.grams_source == "model" and item.pieces is None


async def test_ac375_повтор_быстрая_запись_и_правка():
    service, user, catalog, meals, product = await _world()
    meal, item = await _log(service, user, _rolls())
    same = (await service.repeat(user, meal.id)).items[0]
    assert (same.grams_source, same.pieces, same.grams_parsed) == ("copy", 3, None)
    double = (await service.repeat(user, meal.id, times=2)).items[0]
    assert (double.grams, double.pieces) == (240, 6)
    one = (await service.repeat_item(user, meal.id, item.id, grams=60)).items[0]
    assert (one.grams_source, one.pieces) == ("copy", None)  # другой вес — штук уже не знаем
    whole = (await service.repeat_item(user, meal.id, item.id)).items[0]
    assert (whole.grams_source, whole.pieces) == ("copy", 3)
    quick = (await service.log_known(user, product, 150, raw_input="роллы")).items[0]
    assert quick.grams_source == "copy"

    # правка копии учит так же: её штуки едут с ней
    copy_meal = await service.repeat(user, meal.id)
    await _typed(service, user, copy_meal, copy_meal.items[0], 180)
    stored = (await meals.get(user.id, copy_meal.id)).items[0]
    assert (stored.grams_source, stored.pieces, await _piece(catalog, product)) == ("edit", 3, 60)
    # у исходной записи граммы разбора на месте и после правки
    await service.adjust_item(user, meal.id, item.id, 100)
    assert (await meals.get(user.id, meal.id)).items[0].grams_parsed == 210


async def test_ac375_поправить_словами_без_веса_сохраняет_происхождение():
    """«это были с креветкой» — еда другая, вес прежний: источник веса остаётся прежним."""
    service, user, _, _, _ = await _world()
    meal, item = await _log(service, user, _rolls())
    other = _one("спринг-роллы с креветкой", "fresh_spring_roll_shrimp", unit=Unit.PORTION,
                 grams=None)
    fixed = await service.fix_item(user, meal.id, item.id, other, raw_input="это были с креветкой")
    new = fixed.items[0]
    assert (new.grams, new.grams_source, new.pieces) == (120, "pieces", None)


# --- AC-376: журнал правок -------------------------------------------------------------------


async def test_ac376_журнал_пишет_правку_удаление_позиции_и_приёма():
    service, user, _, meals, product = await _world()
    two = ParsedMessage(intent=Intent.MEAL, items=[
        *_rolls().items,
        *_one("рис", "rice", unit=Unit.GRAM, grams=200).items,
    ])
    meal = await service.log(user, two, raw_input="роллы и рис", input_type="text")
    rolls, rice = meal.items
    await _typed(service, user, meal, rice, 150)
    same, old = await _typed(service, user, meal, rice, 150)  # тот же вес — не событие
    assert (same.grams, old, same.grams_source) == (150, 150, "edit")
    await service.adjust_item(user, meal.id, rice.id, 75)  # «½»
    await service.remove_item(user, meal.id, rice.id)
    await service.delete(user, meal.id)

    assert [(e.kind, e.name_snapshot, e.old_grams, e.new_grams) for e in meals.edits] == [
        ("grams", "рис", 200, 150),
        ("scale", "рис", 150, 75),
        ("remove", "рис", 75, None),
        ("delete", "свежие спринг-роллы с говядиной", 120, None),
    ]
    assert {e.user_id for e in meals.edits} == {user.id}
    assert meals.edits[-1].meal_id == meal.id and meals.edits[0].product_id == rice.product_id


async def test_ac376_замена_словами_пишет_было_и_стало():
    service, user, _, meals, _ = await _world()
    meal, item = await _log(service, user, _rolls())
    other = _one("булгур", "bulgur", unit=Unit.GRAM, grams=150)
    await service.fix_item(user, meal.id, item.id, other, raw_input="это был булгур 150")
    assert [(e.kind, e.name_snapshot, e.old_grams, e.new_grams) for e in meals.edits] == [
        ("replace", "свежие спринг-роллы с говядиной → булгур", 120, 150)
    ]


async def test_ac376_то_же_значение_не_меняет_источник_веса():
    service, user, _, meals, _ = await _world()
    meal, item = await _log(service, user, _rolls())
    same, _ = await _typed(service, user, meal, item, 120)
    stored = (await meals.get(user.id, meal.id)).items[0]
    assert (same.grams_source, stored.grams_source, stored.pieces) == ("pieces", "pieces", 3)
    assert meals.edits == []


async def test_ac376_чужой_приём_в_журнал_не_попадает():
    service, user, _, meals, _ = await _world()
    meal, item = await _log(service, user, _rolls())
    users = InMemoryUserRepo()
    await users.get_or_create(telegram_id=1, name="T", locale="ru", timezone="UTC")
    stranger = await users.get_or_create(telegram_id=2, name="Чужой", locale="ru", timezone="UTC")
    assert stranger.id != user.id
    assert await service.adjust_item(stranger, meal.id, item.id, 500, how="typed") is None
    assert await service.remove_item(stranger, meal.id, item.id) is None
    assert await service.delete(stranger, meal.id) is None
    said = _said(180)
    assert await service.fix_item(stranger, meal.id, item.id, said, raw_input="180") is None
    assert meals.edits == [] and (await meals.get(user.id, meal.id)).items[0].grams == 120


async def test_ac376_позицию_убрали_пока_шла_правка_каталог_не_тронут():
    """Каталог пишется после записи приёма: запись не удалась — нет ни урока, ни строки."""

    class Raced(InMemoryMealRepo):
        async def update_item(self, *a, **kw):
            return None

        async def replace_item(self, *a, **kw):
            return None

    users, catalog, meals = InMemoryUserRepo(), InMemoryProductRepo(), Raced()
    product = await catalog.create(Product(
        canonical_key=KEY, display_name="свежие спринг-роллы с говядиной",
        density=Density(140, 8, 3, 20), unit_weight_g=40, source="llm", is_estimate=True,
    ))
    service = MealService(catalog, meals, lambda: NOW)
    user = await users.get_or_create(telegram_id=1, name="T", locale="ru", timezone="UTC")
    meal, item = await _log(service, user, _rolls())
    assert await _typed(service, user, meal, item, 180) is None
    assert await service.fix_item(user, meal.id, item.id, _said(180), raw_input="180") is None
    assert await _piece(catalog, product) == 40 and meals.edits == []


# --- строка «запомнил» доезжает через ассистента до текста бота ---------------------------------


async def _assistant_world():
    from app.application.assistant import Assistant
    from app.application.weight_service import WeightService
    from tests.fakes import InMemoryWeightRepo, StubNlu, StubVision

    service, user, catalog, meals, product = await _world()
    users = InMemoryUserRepo()
    user = await users.get_or_create(telegram_id=1, name="T", locale="ru", timezone="UTC")
    clock = lambda: NOW  # noqa: E731
    assistant = Assistant(
        StubNlu(_rolls()), catalog, service, WeightService(InMemoryWeightRepo(), clock),
        StatsService(meals, users, Goal(2000, 150, 65, 250), clock), vision=StubVision(None),
    )
    meal, item = await _log(service, user, _rolls())
    return assistant, user, catalog, product, meal, item


async def test_ac373_поле_своё_в_боте_учит_и_говорит_об_этом():
    assistant, user, catalog, product, meal, item = await _assistant_world()
    logged, trace = await handlers._adjust_weight(
        user, assistant, meal.id, item.id, 180, how="typed"
    )
    assert trace.endswith("было 120 г, стало 180 г · запомнил: штука — 60 г (было 40)")
    assert logged.meal.items[0].grams == 180 and await _piece(catalog, product) == 60


async def test_ac374_пресет_в_боте_не_учит_и_молчит():
    assistant, user, catalog, product, meal, item = await _assistant_world()
    _, trace = await handlers._adjust_weight(user, assistant, meal.id, item.id, 180)
    assert "запомнил" not in trace and await _piece(catalog, product) == 40


async def test_ac373_ответ_на_карточку_числом_учит_а_множителем_нет():
    assistant, user, catalog, product, meal, item = await _assistant_world()
    scaled = await assistant.adjust_meal_item(user, meal.id, item.id, 180)  # «x1,5»
    assert "запомнил" not in handlers._fix_trace(scaled)
    assert await _piece(catalog, product) == 40

    assistant, user, catalog, product, meal, item = await _assistant_world()
    typed = await assistant.adjust_meal_item(user, meal.id, item.id, 180, how="typed")
    assert "запомнил: штука — 60 г (было 40)" in handlers._fix_trace(typed)
    assert await _piece(catalog, product) == 60
