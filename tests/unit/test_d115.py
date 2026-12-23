"""D-115: пять правок точности по аудиту дневника всех участников (AC-365…AC-371).

Каждая закрывает класс ошибки с живых записей: количество × объём в имени, вес штуки общего
каталога, доля съедобного у стейка, однозначная ошибка чтения этикетки, дубль записи. Модель
здесь — заглушка с ответом, каким он мог прийти в аудите.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.types import CallbackQuery, Chat, Message
from aiogram.types import User as TgUser

from app.application.assistant import Assistant
from app.application.dto import Intent, ParsedItem, ParsedMessage, Unit
from app.application.entities import Product
from app.application.meal_service import DUP_TAP_S, DUP_WINDOW_S, MealService
from app.application.results import LabelRead, MealLogged
from app.application.stats_service import StatsService
from app.application.weight_service import WeightService
from app.bot import handlers
from app.bot.formatters import format_result
from app.bot.ui import screens
from app.domain.goals import Goal
from app.domain.inedible import edible_grams
from app.domain.label_fix import fix_label
from app.domain.portions import size_overrides_catalog
from app.domain.value_objects import Density
from app.web.schemas import logged_json
from tests.fakes import (
    InMemoryMealRepo,
    InMemoryProductRepo,
    InMemoryUserRepo,
    InMemoryWeightRepo,
    StubNlu,
    StubVision,
)

START = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


class Clock:
    """Часы, которые двигает тест: дубль отличает от второй порции только время."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def tick(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def _item(name: str, key: str, grams: float | None = None, kcal: float = 150.0, *,
          p: float = 10.0, f: float = 5.0, c: float = 15.0, unit: Unit = Unit.GRAM,
          **kw) -> ParsedItem:
    return ParsedItem(
        name=name, canonical_key=key, unit=unit, grams=grams, kcal_per_100g=kcal,
        protein_per_100g=p, fat_per_100g=f, carb_per_100g=c, **kw,
    )


def _meal(*items: ParsedItem, day: int = 0) -> ParsedMessage:
    return ParsedMessage(intent=Intent.MEAL, items=list(items), day_offset=day)


async def _world(*answers: ParsedMessage, products: list[Product] | None = None,
                 label: ParsedItem | None = None):
    users, catalog, meals = InMemoryUserRepo(), InMemoryProductRepo(), InMemoryMealRepo()
    clock = Clock()
    for prod in products or []:
        await catalog.create(prod)
    assistant = Assistant(
        StubNlu(*(answers or (_meal(),))), catalog, MealService(catalog, meals, clock),
        WeightService(InMemoryWeightRepo(), clock),
        StatsService(meals, users, Goal(2000, 150, 65, 250), clock),
        vision=StubVision(label),
    )
    user = await users.get_or_create(telegram_id=1, name="T", locale="ru", timezone="UTC")
    return assistant, user, meals, clock


def _product(key: str, name: str, *, unit_weight_g: float | None = None) -> Product:
    return Product(
        canonical_key=key, display_name=name, density=Density(250, 12, 13, 23),
        unit_weight_g=unit_weight_g, source="llm", is_estimate=True,
    )


async def _grams(answer: ParsedMessage, text: str, **world) -> list[float]:
    assistant, user, _, _ = await _world(answer, **world)
    result = await assistant.process(user, text)
    assert isinstance(result, MealLogged), result
    return [i.grams for i in result.meal.items]


BEER = dict(kcal=42, p=0.4, f=0, c=3.6)


# --- AC-365, AC-366: количество × названный объём ------------------------------------------


async def test_ac365_два_пива_модель_умножила_сама():
    """Тот самый случай: граммы модели 660 резались до 330 по числу в имени."""
    answer = _meal(_item("Пиво Сайгон 0.33 л", "beer_saigon", 660, unit=Unit.PIECE,
                         quantity=2, unit_weight_g=330, **BEER))
    assert await _grams(answer, "Два пива Сайгон 0.33") == [660]


async def test_ac365_два_пива_модель_дала_одну_бутылку_и_количество():
    answer = _meal(_item("Пиво Сайгон 0.33 л", "beer_saigon", 330, unit=Unit.PIECE,
                         quantity=2, unit_weight_g=330, **BEER))
    assert await _grams(answer, "Два пива Сайгон 0.33") == [660]


async def test_ac365_количества_нет_число_в_имени_остаётся_итогом():
    """Прежний страж жив: «Пиво Сайгон 0.3 л» с оценкой «кружка 500» — это 300 г."""
    answer = _meal(_item("Пиво Сайгон 0.3 л", "beer_saigon", 500, unit=Unit.ML, **BEER))
    assert await _grams(answer, "Пиво Сайгон 0.3") == [300]


async def test_ac366_три_яйца_общим_весом_не_умножаются():
    answer = _meal(_item("яйца 167 г", "egg", 167, 143, unit=Unit.PIECE, quantity=3,
                         unit_weight_g=56))
    assert await _grams(answer, "три яйца 167 г") == [167]


async def test_ac366_два_литра_колы_это_два_литра():
    answer = _meal(_item("кола 2 л", "cola", 2000, 42, p=0, f=0, c=10.6, unit=Unit.ML,
                         quantity=2))
    assert await _grams(answer, "2 л колы") == [2000]


async def test_ac366_полбутылки_пива():
    answer = _meal(_item("пиво 0.5 л", "beer", 250, unit=Unit.PIECE, quantity=0.5,
                         unit_weight_g=500, **BEER))
    assert await _grams(answer, "полбутылки пива 0.5") == [250]


async def test_ac366_названное_старше_веса_штуки_каталога():
    """Раньше при совпадении числа с граммами модели цепочка шла дальше и брала штуку
    каталога: одна бутылка 0.33 при каталожной 500 г записалась бы как 500."""
    answer = _meal(_item("Пиво Сайгон 0.33 л", "beer_saigon", 330, unit=Unit.PIECE,
                         quantity=1, unit_weight_g=330, **BEER))
    products = [_product("beer_saigon", "пиво Сайгон", unit_weight_g=500)]
    assert await _grams(answer, "пиво Сайгон 0.33", products=products) == [330]


async def test_ac365_вес_штуки_каталога_тоже_подтверждает():
    """Ревью: модель дала одну бутылку и количество, свой вес штуки — мимо; в каталоге 330."""
    answer = _meal(_item("Пиво Сайгон 0.33 л", "beer_saigon", 330, unit=Unit.PIECE,
                         quantity=2, unit_weight_g=345, **BEER))
    products = [_product("beer_saigon", "пиво Сайгон", unit_weight_g=330)]
    assert await _grams(answer, "Два пива Сайгон 0.33", products=products) == [660]


async def test_ac366_литры_в_количестве_не_штуки():
    """Ревью: «пиво 0.5 л», unit=ml, модель записала литры в количество — это 500 г."""
    answer = _meal(_item("пиво 0.5 л", "beer", 500, unit=Unit.ML, quantity=0.5,
                         unit_weight_g=500, **BEER))
    assert await _grams(answer, "пиво 0.5 л") == [500]


async def test_ac366_с_этикетки_вес_вводит_человек_имя_его_не_перебивает():
    """Имя с этикетки — название товара («батончик Milka, 60 г»); съел половину — это 30 г."""
    label = ParsedItem(
        name="протеиновый батончик Milka, 60 г", canonical_key="", unit=Unit.GRAM, grams=None,
        kcal_per_100g=380, protein_per_100g=33, fat_per_100g=17, carb_per_100g=24,
        unit_weight_g=60, confidence=1.0,
    )
    assistant, user, _, _ = await _world(label=label)
    read = await assistant.read_label(user, b"img")
    assert isinstance(read, LabelRead)
    item = read.draft.items[read.item_index]
    item.grams, item.unit = 30, Unit.GRAM
    logged = await assistant.continue_meal(user, read.draft, raw_input="этикетка",
                                           input_type="label")
    assert isinstance(logged, MealLogged)
    assert logged.meal.items[0].grams == 30


async def test_ac380_состав_в_имени_не_вес_порции():
    """D-118: «белки 33 г, клетчатка 33 г на 100 г» — состав; порция — штука каталога 60 г."""
    name = "протеиновый батончик (белки 33 г, клетчатка 33 г на 100 г)"
    answer = _meal(_item(name, "protein_bar", 55, unit=Unit.PIECE, quantity=1, unit_weight_g=55,
                         kcal=314, p=33, f=11, c=3.7))
    bar = _product("protein_bar", name, unit_weight_g=60)
    assert await _grams(answer, "протеиновый батончик", products=[bar]) == [60]


async def test_ac380_вес_рядом_с_составом_остаётся_весом():
    answer = _meal(_item("пиво (225 г, 46 ккал на 100 г)", "beer", 330, **BEER))
    assert await _grams(answer, "пиво 225 г, 46 ккал на 100 г") == [225]


# --- AC-367: слово размера старше веса штуки из каталога -----------------------------------


def _burgers(name: str, n: int, piece: float) -> ParsedMessage:
    return _meal(_item(name, "burger", n * piece, 250, unit=Unit.PIECE, quantity=n,
                       unit_weight_g=piece))


async def test_ac367_два_больших_бургера_не_по_чужой_штуке():
    """«Бургер» 150 г завёл один человек; «2 больших бургера» другого — не 2 × 150."""
    products = [_product("burger", "бургер", unit_weight_g=150)]
    got = await _grams(_burgers("большой бургер", 2, 250), "2 больших бургера", products=products)
    assert got == [500]


async def test_ac367_продукт_с_тем_же_словом_остаётся_главным():
    products = [_product("burger", "большой бургер", unit_weight_g=300)]
    got = await _grams(_burgers("большой бургер", 2, 250), "2 больших бургера", products=products)
    assert got == [600]


async def test_ac367_без_слова_размера_каталог_как_раньше():
    products = [_product("burger", "бургер", unit_weight_g=150)]
    assert await _grams(_burgers("бургер", 2, 250), "2 бургера", products=products) == [300]


def test_ac367_слова_размера():
    assert size_overrides_catalog("большой бургер", "бургер")
    assert size_overrides_catalog("двойной чизбургер", "чизбургер")
    assert size_overrides_catalog("Маленькое яблоко", "яблоко")
    assert not size_overrides_catalog("бургер", "бургер")
    assert not size_overrides_catalog("средний банан", "банан")  # средний — обычная штука
    assert not size_overrides_catalog("большой бургер", "Большой бургер")


# --- AC-368: стейк на кости -----------------------------------------------------------------


def test_ac368_доля_съедобного_у_стейка():
    assert edible_grams("лосось сырой стейк с костью", 442) == 398   # было 309
    assert edible_grams("стейк рибай на кости", 500) == 400
    assert edible_grams("куриный окорок с костью", 400) == 280        # окорок — как раньше


# --- AC-369: числа этикетки ------------------------------------------------------------------


def _label(name: str, kcal: float, p: float, f: float, c: float, *,
           kj: float | None = None) -> ParsedItem:
    return ParsedItem(
        name=name, canonical_key="", unit=Unit.GRAM, grams=None, kcal_per_100g=kcal,
        protein_per_100g=p, fat_per_100g=f, carb_per_100g=c, unit_weight_g=200, confidence=1.0,
        energy_kj=kj,
    )


async def _read(label: ParsedItem) -> LabelRead:
    assistant, user, _, _ = await _world(label=label)
    result = await assistant.read_label(user, b"img")
    assert isinstance(result, LabelRead)
    return result


async def test_ac369_кдж_вместо_ккал_пересчитаны_и_это_видно():
    """Чтение вернуло кДж, а в ккал положило то же число — это улика, а не догадка."""
    read = await _read(_label("пудинг Ehrmann High Protein", 320, 10, 1.5, 6, kj=320))
    item = read.draft.items[0]
    assert item.kcal_per_100g == 76.5
    assert not read.atwater_warning          # после правки числа сходятся — ⚠️ не нужен
    assert "кДж" in (read.note or "")
    assert "🔧" in format_result(read) and "76,5" in (read.note or "")
    assert "🔧" in screens.label(read)


async def test_ac369_пропавшие_ккал_из_бжу():
    read = await _read(_label("батончик протеиновый шоколадный", 0, 30, 7.3, 40))
    assert read.draft.items[0].kcal_per_100g == 345.7
    assert read.note


async def test_ac369_жир_и_углеводы_наоборот():
    read = await _read(_label("протеиновые сухарики Bombbar", 369, 25, 55, 4))
    item = read.draft.items[0]
    assert (item.kcal_per_100g, item.fat_per_100g, item.carb_per_100g) == (369, 4, 55)
    assert "Ж4 У55" in (read.note or "")


async def test_ac369_кдж_без_улики_не_чинятся_остаётся_предупреждение():
    """Ревью: «ккал ÷ 4,184 сходится с Атвотером» верно и для хлеба без строки углеводов."""
    for label in (
        _label("пудинг Ehrmann", 320, 10, 1.5, 6),      # те же числа, но кДж чтение не назвало
        _label("хлеб пшеничный", 250, 9, 3, 0),         # углеводы не прочитались, ккал верные
        _label("крекер", 400, 2, 3, 15),                # Б/Ж/У из колонки «на порцию 25 г»
    ):
        read = await _read(label)
        assert read.draft.items[0].kcal_per_100g == label.kcal_per_100g, label.name
        assert read.note is None and read.atwater_warning, label.name


async def test_ac369_исправленная_плотность_пиннится_в_каталог():
    assistant, user, _, _ = await _world(label=_label("пудинг Ehrmann", 320, 10, 1.5, 6, kj=320))
    read = await assistant.read_label(user, b"img")
    assert isinstance(read, LabelRead)
    item = read.draft.items[read.item_index]
    item.grams, item.unit = 200, Unit.GRAM        # человек ввёл вес порции
    logged = await assistant.continue_meal(user, read.draft, raw_input="этикетка")
    assert isinstance(logged, MealLogged)
    assert logged.meal.totals.kcal == 153.0   # 200 г × 76,5, а не 640


async def test_ac369_причина_не_читается_числа_не_трогаем():
    read = await _read(_label("протеиновый батончик Milka", 482, 33, 7.2, 5.8))
    assert read.draft.items[0].kcal_per_100g == 482
    assert read.atwater_warning and read.note is None


def test_ac369_ноль_и_алкоголь_не_трогаем():
    for name, d in (
        ("пиво Сайгон", Density(43, 0.3, 0, 3)),
        ("кола zero", Density(0, 0, 0, 0)),
        ("эритрит", Density(0, 0, 0, 100)),      # полиолы: углеводы есть, калорий нет
        ("сыр Bel", Density(158, 12, 11, 2)),
        ("лимончелло", Density(223, 0, 0, 26)),  # жира нет — переставлять нечего
    ):
        fix = fix_label(name, d)
        assert fix.density == d and fix.note is None, name


# --- AC-370: тот же ввод дважды --------------------------------------------------------------


RICE = _meal(_item("рис отварной", "rice_boiled", 150, 130))


async def test_ac370_тот_же_текст_через_16_секунд_не_пишется_второй_раз():
    assistant, user, meals, clock = await _world(RICE)
    first = await assistant.process(user, "рис 150")
    clock.tick(16)
    second = await assistant.process(user, "рис 150")

    assert isinstance(first, MealLogged) and isinstance(second, MealLogged)
    assert not first.duplicate and second.duplicate
    assert second.meal.id == first.meal.id
    assert len(meals._meals) == 1
    assert not meals._meals[0].duplicate           # пометка живёт один ответ, в записи её нет
    assert "уже записано" in format_result(second)
    assert logged_json(second, "UTC")["duplicate"] is True
    assert logged_json(first, "UTC")["duplicate"] is False


async def test_ac370_позже_окна_это_вторая_порция():
    assistant, user, meals, clock = await _world(RICE)
    await assistant.process(user, "рис 150")
    clock.tick(DUP_WINDOW_S + 10)
    again = await assistant.process(user, "рис 150")
    assert isinstance(again, MealLogged) and not again.duplicate
    assert len(meals._meals) == 2


async def test_ac370_другой_день_другой_вес_другой_способ_пишутся():
    assistant, user, meals, clock = await _world(
        RICE, RICE, _meal(_item("рис отварной", "rice_boiled", 200, 130)), RICE,
    )
    await assistant.process(user, "рис 150")
    clock.tick(5)
    await assistant.process(user, "рис 150", day_offset=-1)      # тот же текст на вчера
    clock.tick(5)
    await assistant.process(user, "рис 150")                     # модель дала другой вес
    clock.tick(5)
    await assistant.process(user, "рис 150", input_type="voice")  # голосом, а не текстом
    assert len(meals._meals) == 4


async def test_ac370_вчера_дважды_тоже_дубль():
    answer = _meal(_item("рис отварной", "rice_boiled", 150, 130), day=-1)
    assistant, user, meals, clock = await _world(answer)
    await assistant.process(user, "вчера рис 150")
    clock.tick(11)
    again = await assistant.process(user, "вчера рис 150")
    assert isinstance(again, MealLogged) and again.duplicate
    assert len(meals._meals) == 1


async def test_ac370_имя_набора_текстом_дважды():
    """Повтор набора по имени идёт мимо модели — и мимо `log`: страж свой."""
    assistant, user, meals, clock = await _world(RICE)
    base = await assistant.process(user, "рис 150")
    assert isinstance(base, MealLogged) and base.meal.id is not None
    await assistant.remember_dish(user, base.meal.id, "мой рис")
    clock.tick(600)
    first = await assistant.process(user, "мой рис")
    clock.tick(16)
    second = await assistant.process(user, "мой рис")
    assert isinstance(first, MealLogged) and isinstance(second, MealLogged)
    assert not first.duplicate and second.duplicate
    assert len(meals._meals) == 2
    clock.tick(DUP_WINDOW_S + 10)
    third = await assistant.process(user, "мой рис")
    assert isinstance(third, MealLogged) and not third.duplicate
    assert len(meals._meals) == 3


# --- AC-371: повтор и быстрая запись ---------------------------------------------------------


async def test_ac371_два_одинаковых_приёма_повторённые_подряд_две_записи():
    """Ревью: вчера два одинаковых кофе; «↻» по обоим за две секунды — это две записи.
    По составу их от двойного тапа не отличить, поэтому сервис повтор кнопкой не режет."""
    coffee = _meal(_item("кофе с молоком", "coffee_milk", 200, 40))
    assistant, user, meals, clock = await _world(coffee)
    a = await assistant.process(user, "кофе с молоком 200", day_offset=-1)
    clock.tick(3600)
    b = await assistant.process(user, "кофе с молоком 200", day_offset=-1)
    assert isinstance(a, MealLogged) and isinstance(b, MealLogged)
    assert a.meal.id is not None and b.meal.id is not None and a.meal.id != b.meal.id
    clock.tick(86400)
    first = await assistant.repeat_meal(user, a.meal.id)
    clock.tick(2)
    second = await assistant.repeat_meal(user, b.meal.id)
    clock.tick(2)
    third = await assistant.repeat_item(user, b.meal.id, b.meal.items[0].id)
    assert all(r is not None and not r.duplicate for r in (first, second, third))
    assert len(meals._meals) == 5


async def test_ac371_кнопка_повторить_дважды_за_две_секунды_одна_копия(monkeypatch):
    """Двойной тап ловит тот, кто знает кнопку: страж тапа в боте, как у «⚡ Частое»."""
    sent = AsyncMock()
    monkeypatch.setattr(handlers, "_send_meal_card", sent)
    now = [100.0]
    monkeypatch.setattr(handlers, "time", SimpleNamespace(monotonic=lambda: now[0]))
    assistant, user, meals, _ = await _world(RICE)
    base = await assistant.process(user, "рис 150")
    assert isinstance(base, MealLogged)

    def tap() -> CallbackQuery:
        bot = AsyncMock()
        msg = Message.model_construct(
            message_id=5, date=None, chat=Chat.model_construct(id=1, type="private")
        ).as_(bot)
        return CallbackQuery.model_construct(
            id="1", from_user=TgUser.model_construct(id=1, is_bot=False, first_name="T"),
            chat_instance="ci", data=f"meal_repeat:{base.meal.id}", message=msg,
        ).as_(bot)

    def said(cb: CallbackQuery) -> list[str]:
        return [getattr(c.args[0], "text", None) or "" for c in cb.bot.await_args_list]

    await handlers.on_meal_repeat(tap(), user, assistant, AsyncMock())
    now[0] += 2
    double = tap()
    await handlers.on_meal_repeat(double, user, assistant, AsyncMock())
    assert len(meals._meals) == 2 and sent.await_count == 1
    assert any("Уже записал" in t for t in said(double))
    now[0] += handlers.TAP_WINDOW_S + 1          # позже окна — вторая порция законна
    await handlers.on_meal_repeat(tap(), user, assistant, AsyncMock())
    assert len(meals._meals) == 3 and sent.await_count == 2


async def test_ac371_быстрая_запись_двойным_тапом():
    """Тот самый +300 ккал: тот же продукт и вес через 2 с."""
    products = [_product("burger", "бургер", unit_weight_g=150)]
    assistant, user, meals, clock = await _world(products=products)
    first = await assistant.log_quick(user, 1, 120)
    clock.tick(2.2)
    double = await assistant.log_quick(user, 1, 120)
    assert isinstance(first, MealLogged) and isinstance(double, MealLogged)
    assert double.duplicate and len(meals._meals) == 1
    clock.tick(1)
    other = await assistant.log_quick(user, 1, 200)    # другой вес — другая запись
    assert isinstance(other, MealLogged) and not other.duplicate
    clock.tick(DUP_TAP_S + 5)
    later = await assistant.log_quick(user, 1, 120)
    assert isinstance(later, MealLogged) and not later.duplicate
    assert len(meals._meals) == 3
