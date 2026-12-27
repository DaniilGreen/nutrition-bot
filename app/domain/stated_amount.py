"""Объём или вес, названный прямо в имени позиции.

Реальный случай: «Пиво Сайгон 0.3 л» записалось как **500 г** и 210 ккал
вместо ~300 г и ~130. Модель поставила объём в имя, а граммовку взяла свою
оценку «кружка пива». Имя и цифра разошлись, и цифра оказалась вдвое больше.

Это защита второго слоя. Первый — правило в промпте; но модель будет ошибаться
снова, а INV-7 ставит явный вес первым шагом цепочки. Если человек (или сама
модель) назвал объём, он и есть явный вес.

Домен: чистый разбор строки.
"""
from __future__ import annotations

import re
from collections.abc import Sequence

# Множители к граммам. Для напитков объём ≈ масса — этого достаточно (INV-7).
_UNITS = {
    "мл": 1.0, "ml": 1.0,
    "л": 1000.0, "l": 1000.0, "литр": 1000.0, "литра": 1000.0, "литров": 1000.0,
    "г": 1.0, "гр": 1.0, "g": 1.0, "грамм": 1.0, "грамма": 1.0, "граммов": 1.0,
    "кг": 1000.0, "kg": 1000.0,
}

# Число, затем единица. Единица обязательна: «творог 5%» и «молоко 3.2%» —
# это жирность, а не порция, и подставлять их в граммы нельзя.
_RE = re.compile(
    r"(?<![\d.,%])(\d{1,4}(?:[.,]\d{1,3})?)\s*"
    r"(мл|ml|литров|литра|литр|л|l|граммов|грамма|грамм|гр|г|g|кг|kg)\b",
    re.IGNORECASE,
)

# D-118: состав — не порция. «жирность 3.9 г/100 мл», «белки 33 г, клетчатка 33 г на 100 г».
_AMOUNT = r"\d{1,4}(?:[.,]\d{1,3})?\s*(?:мл|ml|гр|г|g)"
_PER_100 = r"(?:/|\bна|\bв|\bper)\s*100\s*(?:мл|ml|гр|г|g)\b"
_RATIO = re.compile(rf"{_AMOUNT}\s*/\s*100\s*(?:мл|ml|гр|г|g)\b", re.IGNORECASE)
_PER = re.compile(_PER_100, re.IGNORECASE)
_NUTRIENT = re.compile(
    r"\b(?:бел(?:ок|к)|жир|углевод|клетчатк|сахар|сол[ьи]|protein|fat|carb|sugar|fib)\w*"
    rf"[\s:—-]*{_AMOUNT}\b", re.IGNORECASE)
_KCAL = re.compile(r"ккал|kcal|калор", re.IGNORECASE)


def _without_composition(name: str) -> str:
    """Имя без состава на 100 г. Скобки — отдельная часть: «сахар 10 г (400 ккал на 100 г)» —
    это 10 г. «На 100 г» без нутриента и ккал рядом — обычный вес («творог на 100 г»)."""
    parts = []
    for part in re.split(r"[()]", name):
        clean = _RATIO.sub(" ", part)
        if _PER.search(clean) and (_NUTRIENT.search(clean) or _KCAL.search(clean)):
            clean = _PER.sub(" ", _NUTRIENT.sub(" ", clean))
        parts.append(clean)
    return " ".join(parts)


# Разумные пределы одной позиции: ниже — приправа, выше — опечатка.
MIN_G, MAX_G = 1.0, 5000.0


def stated_grams(name: str) -> float | None:
    """Вес в граммах, названный в строке. None — если не назван или невероятен."""
    for num, unit in _RE.findall(_without_composition(name or "")):
        grams = float(num.replace(",", ".")) * _UNITS[unit.lower()]
        if MIN_G <= grams <= MAX_G:
            return round(grams, 1)
    return None


# Порция в имени для показа: вместе с «по», множителем упаковки («6x330 мл») и началом диапазона.
# За ней слово нутриента — это состав («20 г белка»), его не трогаем.
_SHOWN = re.compile(
    r"(?:\bпо\s+)?(?:\b\d+\s*[xх×*–-]\s*)?" + _RE.pattern
    + r"(?!\s*(?:of\s+)?(?:бел(?:ок|к)|жир|углевод|клетчатк|сахар|protein|fat|carb|sugar|fib))",
    re.IGNORECASE)


def without_portion(name: str) -> str:
    """Имя продукта без веса и объёма (D-120): «пиво Sapporo 0.5 л» → «пиво Sapporo». В каталоге
    это размер упаковки, а рядом в дне стоят граммы съеденного: 300 г читались как ошибка.
    Состав остаётся: скобки с нутриентом или ккал и имена с «на 100 г» не трогаем."""
    if _PER.search(name) or _KCAL.search(name):
        return name
    parts = [
        part if part.startswith("(") and _NUTRIENT.search(part) else _SHOWN.sub(" ", part)
        for part in re.split(r"(\([^)]*\))", name)
    ]
    clean = re.sub(r"\(\s*\)", " ", "".join(parts))
    clean = re.sub(r"\s+([,;)])", r"\1", re.sub(r"\s+", " ", clean)).strip(" ,;·–-")
    return clean or name


# Количество штук одной позиции: больше — это уже не «три бутылки», а число из другой оперы.
MAX_COUNT = 12.0
# Насколько граммы модели могут отличаться от «число × количество», чтобы считаться им же.
_NEAR = 0.03


def _near(value: float | None, target: float) -> bool:
    return value is not None and target > 0 and abs(value - target) <= _NEAR * target


def stated_total(
    name: str,
    *,
    quantity: float | None = None,
    model_grams: float | None = None,
    piece_g: Sequence[float | None] = (),
    counted: bool = True,
) -> float | None:
    """Вес позиции по числу в имени с учётом количества (D-115.1).

    Реальный случай: «Два пива Сайгон 0.33» → имя «Пиво Сайгон 0.33 л» → записано 330 г
    вместо 660. Число в имени — это вес ОДНОЙ штуки, а страж выше принимал его за итог.

    Число в имени бывает и итогом («три яйца 167 г»), поэтому умножаем только с
    подтверждением: граммы модели ≈ число × количество (умножила сама) или известный вес
    штуки — от модели либо из каталога (`piece_g`) — ≈ число (в имени вес одной).
    Подтверждения нет — число и есть итог. `counted` — позиция считается штуками: у
    граммов и миллилитров количество штукой не является («0,5» — это литры), и вес штуки
    там ничего не подтверждает.
    """
    said = stated_grams(name)
    if said is None or not quantity or quantity == 1 or not 0 < quantity <= MAX_COUNT:
        return said
    total = round(said * quantity, 1)
    if not MIN_G <= total <= MAX_G:
        return said
    if _near(model_grams, total) or (counted and any(_near(p, said) for p in piece_g)):
        return total
    return said


def demo() -> None:
    """Runnable-чек: реальный случай и ловушки, на которых легко ошибиться."""
    # Тот самый баг.
    assert stated_grams("Пиво Сайгон 0.3 л") == 300
    assert stated_grams("Пиво Сайгон 0,5 л") == 500
    assert stated_grams("кола 500 мл") == 500
    assert stated_grams("рис отварной 220 г") == 220
    assert stated_grams("мясо 1.2 кг") == 1200

    # Жирность и проценты — НЕ порция. Здесь ошибка стоила бы вдвое.
    assert stated_grams("молоко 3.2%") is None
    assert stated_grams("Творог 5%") is None
    assert stated_grams("пиво 4,5% алк") is None

    # Единица обязательна: «03» без единицы разбирать нельзя, это догадка.
    assert stated_grams("Пиво Сайгон 03") is None
    assert stated_grams("яйца 2") is None

    # D-118: состав на 100 г — не порция, но вес рядом с ним — порция.
    assert stated_grams("молоко свежее коровье 100% (жирность 3.9 г/100 мл)") is None
    assert stated_grams("протеиновый батончик (белки 33 г, клетчатка 33 г на 100 г)") is None
    assert stated_grams("йогурт (46 ккал на 100 г)") is None
    assert stated_grams("пиво (225 г, 46 ккал на 100 г)") == 225
    assert stated_grams("Пиво 225 г. На 100 г: калорий 46, углеводы 5") == 225
    assert stated_grams("сахар 10 г (400 ккал на 100 г)") == 10
    assert stated_grams("сахар 10 г") == 10
    assert stated_grams("творог на 100 г") == 100
    assert stated_grams("яичный белок 90 г") == 90

    # Невероятное отбрасываем, а не записываем.
    assert stated_grams("сахар 0.2 г") is None      # ниже порога
    assert stated_grams("вода 10 л") is None        # выше порога
    assert stated_grams("") is None

    # Первое вхождение с единицей, а не последнее число в строке.
    assert stated_grams("молоко 3.2% 200 мл") == 200

    # D-115: «Два пива Сайгон 0.33» — модель умножила сама или дала вес одной бутылки.
    beer = "Пиво Сайгон 0.33 л"
    assert stated_total(beer, quantity=2, model_grams=660) == 660
    assert stated_total(beer, quantity=2, model_grams=330, piece_g=(330,)) == 660
    assert stated_total(beer, quantity=2, model_grams=330, piece_g=(None, 330)) == 660  # каталог
    assert stated_total(beer, quantity=0.5, model_grams=165) == 165
    # «0,5» в количестве у миллилитров — литры, а не полбутылки: вес штуки тут не довод.
    assert stated_total("пиво 0.5 л", quantity=0.5, model_grams=500, piece_g=(500,),
                        counted=False) == 500
    # Подтверждения нет — число в имени остаётся итогом, как раньше.
    assert stated_total(beer, quantity=None, model_grams=500) == 330
    assert stated_total(beer, quantity=2, model_grams=500) == 330
    assert stated_total("яйца 167 г", quantity=3, model_grams=167, piece_g=(56, 55)) == 167
    assert stated_total("кола 2 л", quantity=2, model_grams=2000) == 2000
    assert stated_total("кола 2 л", quantity=3, model_grams=6000) == 2000  # за пределом позиции
    assert stated_total("творог 5%", quantity=2, model_grams=360) is None
    print("объём, названный в имени: ок")


if __name__ == "__main__":
    demo()
