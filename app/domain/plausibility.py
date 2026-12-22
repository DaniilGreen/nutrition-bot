"""Gate правдоподобия (INV-11) — единый предохранитель точности.

Каждая записываемая позиция проходит ОДНУ проверку, независимо от пути (оценка
плотности / FR-22 готовые цифры / порция). Закрывает класс «кривое число в сумме
дня» в одной точке, а не патчами на каждый вход. Чистые функции, без I/O.
"""
from __future__ import annotations

import re

from app.domain.nutrition import reconcile_density, reconcile_kcal
from app.domain.value_objects import Density, Macros

# Физические/санитарные границы.
MAX_KCAL_PER_100G = 900.0  # чистый жир ≈ 900 ккал/100 г — физический потолок плотности
MAX_MACRO_PER_100G = 100.0  # больше 100 г макроса на 100 г продукта невозможно
MIN_PORTION_G = 1.0
MAX_PORTION_G = 2000.0  # 2 кг — потолок одной порции
MAX_ITEM_KCAL = 5000.0  # абсолютный потолок ккал одной позиции
MAX_ITEM_MACRO_G = 600.0

# Консервативный фолбэк для пустой оценки (INV-11.3): «готовое блюдо», Атвотер ≈ 146.
# Лучше грубая оценка, чем молчаливый 0 ккал реальной еды. В каталог НЕ пиннится.
FALLBACK_DENSITY = Density(150.0, 8.0, 6.0, 15.0)

# Алкогольные напитки: ккал от ЭТАНОЛА (7 ккал/г), не Б/Ж/У → мимо Атвотера (INV-14/D-18).
# Только по НАЧАЛУ слова (D-111). Подстрокой список ловил чужое: «вино» ⊂ «сВИНОе», «ром» ⊂
# «сыРОМ», «сахаРОМ», — и свинина с бутербродами шли мимо Атвотера; а «белого ВИНА» подстрокой
# «вино» не ловилось — полбутылки ушли в Атвотер по сахару: 11,6 ккал/100 г.
_ALCOHOL_STEMS = (
    "пиво", "пива", "пиве", "вин", "водк", "виски", "коньяк", "текил", "ликёр", "ликер", "сидр",
    "шампанск", "просекко", "глинтвейн", "вермут", "бренди", "абсент", "наливк", "настойк",
    "мартини", "пунш", "сангри", "соджу", "саке", "сакэ", "ром", "джин", "мохито", "апероль",
    "спритц", "дайкири", "пинаколад", "негрони",
    "beer", "wine", "vodka", "whisk", "tequila", "cider", "liqueur", "cognac", "brandy", "soju",
    "rum", "gin", "prosecco", "champagne", "mojito", "aperol", "spritz", "daiquiri", "negroni",
)
_ALCO_WORD = re.compile(r"[^\W\d_]+")
# Не напиток при любом совпадении выше: то же начало у другой еды («виноград», «ромашка»,
# «салат ромэн», «ginger», «rump steak», «Винамилк») и блюда, где спирт — вкус, а не калории
# (конфета с коньяком, винный соус): им Атвотер нужен, как любой еде.
_NOT_ALCOHOL = ("виноград", "винегрет", "винамилк", "ромашк", "ромштекс", "ромов", "ромэн",
                "ромен", "романо", "уксус", "vinegar", "ginger", "ginseng", "женьшен", "имбир",
                "rump", "конфет", "шоколад", "соус", "маринад",
                "безалкогол", "alkoholfrei", "non-alcoholic", "alcohol-free", "alcohol free",
                "0.0%", "0,0%")


def is_alcoholic(name: str) -> bool:
    """Напиток с алкоголем → ккал от этанола, мимо Атвотер-сверки (INV-14). Узкий список,
    как `_looks_zero_calorie`; ноль курирования плотностей. Безалкогольное — не алкоголь:
    иначе пол D-111 поднял бы безалкогольное пиво до обычного."""
    n = name.strip().lower()
    if any(x in n for x in _NOT_ALCOHOL):
        return False
    return any(w.startswith(s) for w in _ALCO_WORD.findall(n) for s in _ALCOHOL_STEMS)


# Пол ккал на 100 г и чем его заменить, когда крепость не названа: калории одного спирта
# (7 ккал/г этанола). Пиво 4,5 % — 32 ккал от спирта, вино 12 % — 67, крепкое 40 % — 224,
# соджу 17 % — 95, мохито ~45 мл рома на 200 мл — ~65. Одна таблица на запись и «Проверь записи»
# (D-108, D-111). Порядок важен: первое совпадение по началу слова. Смешанное — до вина и
# крепкого: «ром с колой» и «джин-тоник» — коктейль (~70), а не чистый ром (230).
ALCO_FLOOR: tuple[tuple[tuple[str, ...], float, float], ...] = (
    (("пив", "beer", "лагер", "lager", "стаут", "эль", "ipa", "сидр", "cider"), 28.0, 43.0),
    (("мохито", "mojito", "коктейл", "cocktail", "апероль", "aperol", "спритц", "spritz",
      "дайкири", "daiquiri", "пинаколад", "негрони", "negroni", "мартини", "вермут", "ликер",
      "ликёр", "liqueur", "пунш", "сангри", "глинтвейн",
      "кол", "cola", "coke", "тоник", "tonic", "сок", "juice", "спрайт", "sprite", "содов",
      "soda", "энергет", "лимонад", "пепси", "pepsi", "фант"), 50.0, 70.0),
    (("вин", "wine", "шампанск", "просекко", "prosecco", "champagne"), 60.0, 80.0),
    (("соджу", "soju", "саке", "сакэ"), 80.0, 120.0),
    (("водк", "ром", "виски", "коньяк", "джин", "текил", "бренди", "rum", "vodka", "whisk", "gin",
      "tequila", "cognac", "brandy", "абсент"), 180.0, 230.0),
)
KCAL_PER_ABV = 5.53   # ккал на 100 мл от 1 % крепости: 0,789 г/мл × 7 ккал/г
_ABV_RE = re.compile(r"(\d{1,2}(?:[.,]\d)?)\s*%")


def alco_kind(name: str) -> tuple[float, float] | None:
    """Пол и замена из `ALCO_FLOOR` по виду напитка; не узнали вид — None."""
    words = [w.lower() for w in _ALCO_WORD.findall(name)]
    for stems, floor, want in ALCO_FLOOR:
        if any(w.startswith(s) for w in words for s in stems):
            return floor, want
    return None


def alcohol_density(name: str, d: Density) -> Density:
    """INV-14 с полом (D-111): ккал алкоголя не ниже калорий одного спирта. Модель считала у вина
    только сахар — 11,6 ккал/100 г; доверять ей тут нельзя. Крепость в имени («вино 12%») → пол
    5,53 ккал на 1 % плюс Б/Ж/У; без неё — пол по виду напитка. Б/Ж/У не трогаем: калории сверх
    них и есть спирт. Не алкоголь или ккал уже не ниже пола — как есть."""
    if not is_alcoholic(name):
        return d
    m = _ABV_RE.search(name)
    abv = float(m.group(1).replace(",", ".")) if m else 0.0
    if 0 < abv <= 80:
        macros = 4 * (d.protein_per_100g + d.carb_per_100g) + 9 * d.fat_per_100g
        floor = want = KCAL_PER_ABV * abv + macros
    else:
        kind = alco_kind(name)
        if kind is None:
            return d
        floor, want = kind
    if d.kcal_per_100g >= floor:
        return d
    return Density(round(want, 1), d.protein_per_100g, d.fat_per_100g, d.carb_per_100g)


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def clamp_density(d: Density) -> Density:
    """Плотность в санитарные границы (INV-11.2): 0…900 ккал/100 г, макрос 0…100 г/100 г."""
    return Density(
        _clamp(d.kcal_per_100g, 0.0, MAX_KCAL_PER_100G),
        _clamp(d.protein_per_100g, 0.0, MAX_MACRO_PER_100G),
        _clamp(d.fat_per_100g, 0.0, MAX_MACRO_PER_100G),
        _clamp(d.carb_per_100g, 0.0, MAX_MACRO_PER_100G),
    )


def clamp_grams(grams: float) -> float:
    """Граммовку порции в границы (INV-11.2): 1…2000 г."""
    return _clamp(grams, MIN_PORTION_G, MAX_PORTION_G)


MAX_BATCH_G = 20000.0  # рецепт — партия, а не порция: 2.5 кг курицы законны
MAX_YIELD_G = 50000.0  # вес готового: одна граница на бота, API и поле в аппке


def clamp_batch_grams(grams: float) -> float:
    """Граммовка ингредиента рецепта (FR-39.7): 1…20 000 г. Граница порции (2000 г) тут не
    годится — «рецепт: 2.5 кг курицы» молча считался как 2 кг (баг 15.10.2026)."""
    return _clamp(grams, MIN_PORTION_G, MAX_BATCH_G)


def gate_density(d: Density, *, alcohol: bool, name: str = "") -> Density:
    """Gate ингредиента рецепта на уровне ПЛОТНОСТИ (INV-11): Атвотер-сверка (кроме алкоголя,
    INV-14 — у него пол спирта по имени, D-111) и границы на 100 г. Не на итогах позиции: потолки
    порции (5000 ккал, 600 г макроса) резали 3 кг курицы до 112 ккал/100 г вместо 165 — партия не
    порция (ревью 15.10.2026). Идемпотентна: уже сверенная плотность проходит без изменений."""
    if alcohol:
        return clamp_density(alcohol_density(name, d))
    return clamp_density(reconcile_density(d))


def density_in_bounds(d: Density, *, slack: float = 1.0) -> bool:
    """Физически возможная плотность. Для рецепта выход за границы значит, что вес готового
    не сходится с составом (опечатка «вышло 100 г» вместо 1000) — такое отказываем, а не жмём:
    зажать до 900 ккал/100 г = молча записать невозможное."""
    if not 0 <= d.kcal_per_100g <= MAX_KCAL_PER_100G * slack:
        return False
    return all(
        0 <= v <= MAX_MACRO_PER_100G * slack
        for v in (d.protein_per_100g, d.fat_per_100g, d.carb_per_100g)
    )


def clamp_macros(m: Macros) -> Macros:
    """Только санитарные границы (INV-11.2), БЕЗ Атвотер-сверки. Для названных пользователем
    тоталов (FR-22): явные цифры юзера/меню доверяем, лишь отсекаем абсурд."""
    return Macros(
        _clamp(m.kcal, 0.0, MAX_ITEM_KCAL),
        _clamp(m.protein, 0.0, MAX_ITEM_MACRO_G),
        _clamp(m.fat, 0.0, MAX_ITEM_MACRO_G),
        _clamp(m.carb, 0.0, MAX_ITEM_MACRO_G),
    )


def vet_macros(m: Macros) -> Macros:
    """Финальный gate ОЦЕНКИ (INV-11.1): согласованность ккал↔БЖУ (Атвотер) + границы.

    Для LLM-оценок (плотность×граммы): и ккал, и макросы от модели — должны биться. Названные
    юзером тоталы сюда НЕ идут (для них clamp_macros — доверяем). Идемпотентен.
    """
    p = _clamp(m.protein, 0.0, MAX_ITEM_MACRO_G)
    f = _clamp(m.fat, 0.0, MAX_ITEM_MACRO_G)
    c = _clamp(m.carb, 0.0, MAX_ITEM_MACRO_G)
    kcal = _clamp(reconcile_kcal(m.kcal, p, f, c), 0.0, MAX_ITEM_KCAL)
    return Macros(kcal, p, f, c)
