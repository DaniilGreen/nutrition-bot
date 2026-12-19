"""E2E FR-27: фото этикетки → КБЖУ/100г → вес порции → лог с ТОЧНОЙ плотностью (source=label)."""
from __future__ import annotations

from datetime import UTC, datetime

from app.application.assistant import Assistant
from app.application.dto import Intent, ParsedItem, ParsedMessage, Unit
from app.application.entities import Product
from app.application.meal_service import MealService
from app.application.results import LabelRead, MealLogged, Unknown
from app.application.stats_service import StatsService
from app.application.weight_service import WeightService
from app.domain.goals import Goal
from app.domain.value_objects import Density
from tests.fakes import (
    InMemoryMealRepo,
    InMemoryProductRepo,
    InMemoryUserRepo,
    InMemoryWeightRepo,
    StubNlu,
    StubVision,
)

FIXED_NOW = datetime(2026, 6, 18, 12, 0, tzinfo=UTC)


def _build(item: ParsedItem | None) -> tuple[Assistant, InMemoryUserRepo, InMemoryProductRepo]:
    users, products = InMemoryUserRepo(), InMemoryProductRepo()
    meals, weights = InMemoryMealRepo(), InMemoryWeightRepo()

    def clock() -> datetime:
        return FIXED_NOW

    ms = MealService(products, meals, clock)
    # StubNlu в label-флоу не вызывается, но конструктору Assistant он нужен
    nlu = StubNlu(ParsedMessage(intent=Intent.MEAL, items=[], confidence=1.0))
    assistant = Assistant(
        nlu, products, ms, WeightService(weights, clock),
        StatsService(meals, users, Goal(2000, 150, 65, 250), clock), vision=StubVision(item),
    )
    return assistant, users, products


def _label() -> ParsedItem:
    # Атвотер-консистентно: 4*3 + 9*2 + 4*12 = 78 ≈ 80
    return ParsedItem(
        name="Йогурт греческий", canonical_key="", unit=Unit.GRAM, grams=None,
        kcal_per_100g=80, protein_per_100g=3, fat_per_100g=2, carb_per_100g=12,
        unit_weight_g=250, serving_g=125, confidence=1.0,
    )


async def _user(users: InMemoryUserRepo):
    return await users.get_or_create(telegram_id=1, name="t", locale="ru", timezone="UTC")


async def test_label_read_then_grams_logs_exact() -> None:
    assistant, users, products = _build(_label())
    user = await _user(users)

    read = await assistant.read_label(user, b"fake-image", photo_file_id="tg_file_123")
    assert isinstance(read, LabelRead)
    item = read.draft.items[read.item_index]
    assert item.from_label is True and item.unit_weight_g == 250 and item.serving_g == 125

    item.grams = 100  # юзер ввёл вес порции
    item.unit = Unit.GRAM
    final = await assistant.continue_meal(user, read.draft, raw_input="этикетка")

    assert isinstance(final, MealLogged)
    mi = final.meal.items[0]
    assert round(mi.macros.kcal) == 80  # 80/100 * 100, точные цифры с этикетки
    assert mi.is_estimate is False  # этикетка = точно, НЕ «≈»
    pinned = [p for p in await products.list_all() if p.source == "label"]
    assert len(pinned) == 1 and pinned[0].display_name == "Йогурт греческий"
    assert pinned[0].photo_file_id == "tg_file_123"  # фото этикетки сохранено у продукта (#5)


async def test_label_rescan_no_duplicate() -> None:
    # FR-27: повторный скан того же продукта НЕ плодит дубль — тот же пин
    assistant, users, products = _build(_label())
    user = await _user(users)
    for _ in range(2):
        read = await assistant.read_label(user, b"img")
        assert isinstance(read, LabelRead)
        read.draft.items[0].grams = 100
        read.draft.items[0].unit = Unit.GRAM
        await assistant.continue_meal(user, read.draft, raw_input="этикетка")
    labels = [p for p in await products.list_all() if p.source == "label"]
    assert len(labels) == 1  # дедуп: один продукт, не два


async def test_rename_product() -> None:
    # FR-27 #6: обобщённое имя с этикетки → юзер переименовывает в конкретное
    assistant, users, products = _build(_label())
    user = await _user(users)
    read = await assistant.read_label(user, b"img")
    assert isinstance(read, LabelRead)
    read.draft.items[0].grams = 100
    read.draft.items[0].unit = Unit.GRAM
    await assistant.continue_meal(user, read.draft, raw_input="этикетка")

    pid = (await products.list_all())[0].id
    renamed = await assistant.rename_product(pid, "  Йогурт Dalat 3.8%  ")
    assert renamed is not None and renamed.display_name == "Йогурт Dalat 3.8%"  # обрезали пробелы
    assert await assistant.rename_product(pid, "   ") is None  # пустое имя — отказ


async def test_label_atwater_warning_on_misread() -> None:
    # Б30 вместо 3.0 (misread): атвотер 4*30+9*2+4*12=186 ≫ 80 ккал → ⚠️ предупреждение
    misread = ParsedItem(
        name="йогурт", canonical_key="", unit=Unit.GRAM, grams=None,
        kcal_per_100g=80, protein_per_100g=30, fat_per_100g=2, carb_per_100g=12, confidence=1.0,
    )
    assistant, users, _ = _build(misread)
    read = await assistant.read_label(await _user(users), b"img")
    assert isinstance(read, LabelRead) and read.atwater_warning is True


async def test_label_no_warning_when_consistent() -> None:
    assistant, users, _ = _build(_label())  # 80 ≈ атвотер(3,2,12)=78
    read = await assistant.read_label(await _user(users), b"img")
    assert isinstance(read, LabelRead) and read.atwater_warning is False


async def test_label_not_recognized_returns_unknown() -> None:
    assistant, users, _ = _build(None)  # vision не нашёл таблицу
    user = await _user(users)
    assert isinstance(await assistant.read_label(user, b"x"), Unknown)


# --- Баг #31: из вопроса про вес порции не было выхода ---


def test_label_grams_keyboard_always_offers_cancel() -> None:
    """Вопрос «сколько грамм?» обязан давать кнопку выхода.

    Это был единственный визард без отмены, и при пустых пресетах клавиатура вообще не
    приходила. Вопрос висел, а новое фото не принималось: `_busy_with_flow` отбивает фото и
    голос, пока есть незавершённое состояние. Человек оказывался заперт.
    """
    from app.bot.keyboards import WIZ_CANCEL, label_grams_keyboard

    for package_g, serving_g in ((250.0, 100.0), (None, None), (None, 30.0)):
        kb = label_grams_keyboard(package_g, serving_g)
        assert kb is not None, (package_g, serving_g)  # клавиатуры без кнопок больше нет
        data = [b.callback_data for row in kb.inline_keyboard for b in row]
        assert WIZ_CANCEL in data, (package_g, serving_g)


# --- AC-312: упаковку узнаём по числам и имени, молча (INV-4.5) ---

KIRKLAND = ("Kirkland Signature сывороточный протеин (порошок)", (371.4, 71.4, 5.7, 11.4))


def _pack(name: str, nums: tuple[float, float, float, float]) -> ParsedItem:
    k, b, f, c = nums
    return ParsedItem(
        name=name, canonical_key="", unit=Unit.GRAM, grams=None, kcal_per_100g=k,
        protein_per_100g=b, fat_per_100g=f, carb_per_100g=c, confidence=1.0,
    )


async def _scan_after(
    pinned: tuple[str, tuple[float, float, float, float]], scan: ParsedItem, source: str = "label"
) -> tuple[int, MealLogged]:
    """В каталоге `pinned`, присылают фото `scan` → (сколько стало продуктов, запись)."""
    assistant, users, products = _build(scan)
    await products.create(Product(
        canonical_key="pinned", display_name=pinned[0], density=Density(*pinned[1]), source=source,
        is_estimate=source == "llm",
    ))
    user = await _user(users)
    read = await assistant.read_label(user, b"img")
    assert isinstance(read, LabelRead)
    read.draft.items[0].grams = 35
    done = await assistant.continue_meal(user, read.draft, raw_input="этикетка")
    assert isinstance(done, MealLogged)
    return len(await products.list_all()), done


async def test_знакомая_упаковка_под_другим_именем_не_плодит_продукт() -> None:
    n, done = await _scan_after(
        KIRKLAND, _pack("сывороточный протеин Kirkland, какао", (371.0, 71.4, 5.7, 11.5)))
    assert n == 1
    assert done.meal.items[0].name_snapshot == KIRKLAND[0]  # строка дня — имя каталога (D-103)
    assert done.meal.items[0].is_estimate is False
    # Модель вписала в имя «100%», а жирность съела как порцию «3.9 г» (молоко, прод 17.12).
    milk = ("молоко коровье свежее пастеризованное 3.9% (Vinamilk)", (65.1, 3.1, 3.9, 4.4))
    scan = _pack("молоко свежее коровье 100% (жирность 3.9 г/100 мл)", milk[1])
    assert (await _scan_after(milk, scan))[0] == 1


async def test_чужая_упаковка_остаётся_новой() -> None:
    # Числа разошлись — записываем то, что на упаковке.
    n, done = await _scan_after(
        KIRKLAND, _pack("Kirkland Signature сывороточный протеин", (394, 78, 6.9, 4.4)))
    assert n == 2 and round(done.meal.items[0].macros.kcal) == round(394 * 0.35)
    # Числа совпали случайно, общих слов нет (фасоль и нут, прод).
    beans = ("фасоль в томатном соусе", (65, 4.1, 0.5, 11.2))
    assert (await _scan_after(beans, _pack("нут консервированный", beans[1])))[0] == 2
    # Общее слово одно («сыр»), а числа лишь близки (Natura и Маасдам, прод).
    natura = ("сыр рассольный Natura 45%", (334, 25, 26, 0))
    maasdam = _pack("сыр полутвердый Маасдам 45%", (336.5, 25.4, 26.1, 0))
    assert (await _scan_after(natura, maasdam))[0] == 2
    # Оценку модели упаковка не переиспользует: её числа точнее.
    assert (await _scan_after(KIRKLAND, _pack("протеин Kirkland", KIRKLAND[1]), "llm"))[0] == 2
