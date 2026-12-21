"""E2E на сопоставление продуктов: защита от слияния разных продуктов + RAG-матч.

Воспроизводит реальный баг: LLM вернула canonical_key="unknown" для разных
продуктов → все наследовали плотность первого (сок). Плюс RAG: имя совпало с
каталогом → берём выверенную строку, а не выдуманные LLM числа.
"""
from __future__ import annotations

from app.application.dto import Intent, ParsedItem, ParsedMessage, Unit
from app.application.entities import Product
from app.application.results import MealLogged
from app.domain.value_objects import Density
from tests.e2e.test_meal_flow import _build, _new_user
from tests.fakes import StubNlu


def _item(name: str, key: str, kcal: float, protein: float) -> ParsedMessage:
    return ParsedMessage(
        intent=Intent.MEAL,
        confidence=0.9,
        items=[
            ParsedItem(
                name=name,
                canonical_key=key,
                unit=Unit.GRAM,
                grams=100,
                kcal_per_100g=kcal,
                protein_per_100g=protein,
                fat_per_100g=1,
                carb_per_100g=1,
                confidence=0.9,
            )
        ],
    )


async def test_junk_unknown_key_does_not_merge_foods() -> None:
    assistant, users, products = _build(
        StubNlu(
            _item("апельсиновый сок", "unknown", 45, 0.9),
            _item("протеин whey", "unknown", 370, 75),
        )
    )
    user = await _new_user(users)

    await assistant.process(user, "сок 100 г")
    result = await assistant.process(user, "протеин 100 г")

    assert isinstance(result, MealLogged)
    assert result.meal.items[0].macros.protein == 75.0
    assert len(await products.all_keys()) == 2


async def test_clean_key_same_food_still_merges_and_pins() -> None:
    assistant, users, products = _build(
        StubNlu(_item("курица", "chicken", 165, 31), _item("курица", "chicken", 999, 80))
    )
    user = await _new_user(users)

    r1 = await assistant.process(user, "курица 100 г")
    r2 = await assistant.process(user, "курица 100 г")

    assert isinstance(r1, MealLogged)
    assert isinstance(r2, MealLogged)
    assert r1.meal.totals.kcal == r2.meal.totals.kcal == 165.0
    assert await products.all_keys() == ["chicken"]


def test_word_order_does_not_fork_a_duplicate() -> None:
    """D-32: реальные дубли прода. difflib по строке давала 0.714 при пороге 0.72 — промах на
    0.006 плодил `beer_unfiltered_light_3`. Покрытие токенов от порядка слов не зависит."""
    from app.application.meal_service import _names_compatible

    assert _names_compatible("пиво нефильтрованное светлое", "светлое пиво нефильтрованное")
    assert _names_compatible("Яблоко зеленое", "зеленое яблоко")
    assert _names_compatible("отварная куриная грудка", "Куриная грудка отварная")
    assert _names_compatible("яйцо куриное среднее варёное", "яйцо варёное")  # уточнение


def test_different_words_with_shared_letters_stay_apart() -> None:
    """Обратная сторона: difflib роднила «жареные»/«варёные» (0.86). Разные слова — разная еда,
    иначе яичница 200 ккал утекает в варёные яйца 155 (INV-4.2)."""
    from app.application.meal_service import _names_compatible

    assert not _names_compatible("яйца жареные", "варёные яйца")
    assert not _names_compatible("рис бурый варёный", "рис белый варёный")
    assert not _names_compatible("сухари ржаные", "хлеб чёрный")
    assert not _names_compatible("моцарелла твёрдая", "сыр твёрдый")


def test_numeric_qualifier_is_identity() -> None:
    """INV-4.3: жирность различает еду, порционный вес — нет."""
    from app.application.meal_service import _names_compatible

    assert not _names_compatible("творог 5%", "творог 9%")
    assert not _names_compatible("молоко 3.2%", "молоко 2.5%")
    assert _names_compatible("йогурт Dalat Milk, 200 г", "Dalat Milk йогурт")  # 200 г — шум


def test_rag_symmetric_blocks_short_generic_name() -> None:
    """INV-5.1: RAG сканирует весь каталог без подтверждения ключом. Асимметрия пустила бы
    «миндаль» (605 ккал) в «миндальное молоко» (30) — короткое имя покрывается длинным целиком."""
    from app.application.meal_service import best_product_match

    catalog = [
        Product(
            canonical_key="almond_milk",
            display_name="миндальное молоко",
            density=Density(30, 1, 2, 3),
            source="llm",
            is_estimate=True,
        )
    ]
    assert best_product_match("миндаль", catalog) is None
    assert best_product_match("молоко миндальное", catalog) is not None  # та же еда, иной порядок


async def test_rag_prefers_catalog_over_llm_estimate() -> None:
    # В каталоге уже есть выверенный «Борщ»; LLM дала другой ключ и абсурдные 999 ккал.
    assistant, users, products = _build(StubNlu(_item("Борщ", "krasniy_borsch_x", 999, 80)))
    user = await _new_user(users)
    await products.create(
        Product(
            canonical_key="borscht",
            display_name="Борщ",
            density=Density(50, 2.5, 2.5, 5),
            source="curated",
            is_estimate=False,
        )
    )

    result = await assistant.process(user, "борщ 100 г")

    assert isinstance(result, MealLogged)
    assert result.meal.totals.kcal == 50.0  # из каталога, не выдуманные 999
    assert await products.all_keys() == ["borscht"]  # новый продукт не создан


# --- Баг #30: каталожное имя затирало конкретное имя пользователя ---


def _gs_product():
    return Product(
        canonical_key="gold_standard_whey",
        display_name="Gold Standard Whey",
        density=Density(395, 79, 3, 10),
        source="curated",
        is_estimate=False,
    )


async def test_specific_user_name_gets_catalog_line() -> None:
    """Назвал бренд и вкус, а узнан общий продукт — строка дня под именем каталога (D-103).

    До 19.12.2026 здесь оставалось имя человека (баг #30); владелец выбрал одинаковые строки
    одного продукта. Цифры, как и прежде, из каталога (INV-2), дубль не заводится.
    """
    assistant, users, products = _build(
        StubNlu(_item("Optimum Nutrition Gold Standard Whey Double Rich Chocolate",
                      "gold_standard_whey", 395, 79))
    )
    await products.create(_gs_product())
    user = await _new_user(users)

    result = await assistant.process(user, "Optimum Nutrition Whey Protein Double Rich Chocolate")

    assert isinstance(result, MealLogged)
    item = result.meal.items[0]
    assert item.name_snapshot == "Gold Standard Whey"
    assert item.macros.kcal == 395.0  # 100 г x 395/100 — плотность всё ещё каталожная
    assert await products.all_keys() == ["gold_standard_whey"]  # дубль не создан


async def test_чужой_бренд_не_берёт_плотность_каталожного() -> None:
    """Модель отдала ключ каталожного продукта, но имя назвала ЧЕСТНО, своё.

    Это вторая половина бага #30 и куда дороже имени: если бы приложение поверило
    ключу, разные протеины поделили бы одну плотность и одну строку каталога —
    исправишь одну запись, поедут все (INV-4: ключ и есть идентичность).
    """
    assistant, users, products = _build(
        StubNlu(_item("Optimum Nutrition Whey Protein Double Rich Chocolate",
                      "gold_standard_whey", 375, 76))
    )
    await products.create(_gs_product())
    user = await _new_user(users)

    result = await assistant.process(user, "Optimum Nutrition Whey Protein 100 г")

    assert isinstance(result, MealLogged)
    item = result.meal.items[0]
    assert item.name_snapshot == "Optimum Nutrition Whey Protein Double Rich Chocolate"
    # Плотность своя (375), а не каталожная (395): чужой ключ идентичность не даёт.
    assert item.macros.kcal == 375.0
    keys = await products.all_keys()
    assert sorted(keys) == ["gold_standard_whey", "gold_standard_whey_2"]


async def test_loose_user_name_replaced_by_clean_catalog_name() -> None:
    """Обратная сторона: если ввод БЕДНЕЕ каталожного имени, показываем каталожное.

    «Gold Standard» — часть названия, вкуса и линейки в нём нет, добавлять пользователю нечего.
    Тут чистое имя каталога и должно победить, иначе история обеднеет.
    """
    assistant, users, products = _build(
        StubNlu(_item("Gold Standard", "gold_standard_whey", 395, 79))
    )
    await products.create(_gs_product())
    user = await _new_user(users)

    result = await assistant.process(user, "Gold Standard 100 г")

    assert isinstance(result, MealLogged)
    assert result.meal.items[0].name_snapshot == "Gold Standard Whey"


# --- AC-313: модель дала ключ, имя его не подтвердило — рассудят числа (INV-4.5, INV-4.6) ---


async def _say(
    name: str, nums: tuple[float, float, float, float], pinned: Product, unit_g: float | None = None
) -> tuple[int, str]:
    """Модель отдала ключ `pinned` для еды `name` → (сколько стало продуктов, имя в дневнике)."""
    k, b, f, c = nums
    item = ParsedItem(
        name=name, canonical_key=pinned.canonical_key, unit=Unit.GRAM, grams=100, kcal_per_100g=k,
        protein_per_100g=b, fat_per_100g=f, carb_per_100g=c, unit_weight_g=unit_g, confidence=0.9,
    )
    assistant, users, products = _build(
        StubNlu(ParsedMessage(intent=Intent.MEAL, confidence=0.9, items=[item])))
    await products.create(pinned)
    done = await assistant.process(await _new_user(users), name)
    assert isinstance(done, MealLogged)
    return len(await products.list_all()), done.meal.items[0].name_snapshot


def _pin(name: str, nums: tuple[float, float, float, float], **kw: object) -> Product:
    return Product(canonical_key="pinned_key", display_name=name, density=Density(*nums), **kw)


async def test_бренд_кириллицей_узнан() -> None:
    kirkland = _pin("Kirkland Signature сывороточный протеин (порошок)", (371.4, 71.4, 5.7, 11.4),
                    source="label")
    assert await _say("киркланд протеин", (380, 77, 5, 9), kirkland) == (1, kirkland.display_name)


async def test_ключ_и_близкие_числа_тот_же_продукт() -> None:
    whey = _pin("Протеин (сывороточный)", (370, 75, 6, 8), source="curated")
    # Узнан по ключу и числам — строка дня под именем каталога, бренд из неё уходит (D-103).
    assert await _say("MyWay Impact Whey", (370, 75, 5, 8), whey) == (1, "Протеин (сывороточный)")


async def test_ключ_без_близких_чисел_чужой_продукт() -> None:
    pho = _pin("фо бо большой", (80, 5, 2.5, 9))
    assert (await _say("суп без лапши", (45, 6, 2, 1), pho))[0] == 2
    saigon = _pin("Пиво Сайгон", (42, 0.4, 0, 3.6), unit_weight_g=330)
    assert (await _say("Sapporo", (43, 0.4, 0, 3.5), saigon, unit_g=500))[0] == 2  # вес штуки
    milk = _pin("молоко 3.2%", (60, 3, 3.2, 4.7))
    assert (await _say("молочко 2.5%", (57, 3, 2.5, 4.7), milk))[0] == 2  # INV-4.3


async def test_одинарный_бургер_не_берёт_двойной() -> None:
    """AC-317 (D-104): 6 общих слов из 8 — выше порога, но «Double» — число, а не слово.
    21.12.2026 одинарный записался весом двойного: 165 г, 412 ккал вместо 115 г модели."""
    double = _pin("Double layer beef burger with cheese McDonald’s", (250, 14, 12.5, 20.5),
                  unit_weight_g=165)
    item = ParsedItem(
        name="beef burger with cheese McDonald’s", canonical_key="cheeseburger_beef",
        unit=Unit.PIECE, quantity=1, grams=115, unit_weight_g=115, kcal_per_100g=250,
        protein_per_100g=13, fat_per_100g=10, carb_per_100g=27, confidence=0.9,
    )
    assistant, users, products = _build(
        StubNlu(ParsedMessage(intent=Intent.MEAL, confidence=0.9, items=[item])))
    await products.create(double)
    done = await assistant.process(await _new_user(users), item.name)
    assert isinstance(done, MealLogged)
    assert done.meal.items[0].grams == 115
    assert len(await products.list_all()) == 2


def test_множитель_различает_еду() -> None:
    from app.application.meal_service import best_product_match

    double = _pin("Double cheeseburger", (270, 16, 13, 21))
    assert best_product_match("cheeseburger double", [double]) is double
    assert best_product_match("cheeseburger", [double]) is None
    two = _pin("двойной бургер с сыром", (270, 16, 13, 21))
    assert best_product_match("бургер с сыром двойной", [two]) is two
    assert best_product_match("бургер с сыром", [two]) is None
