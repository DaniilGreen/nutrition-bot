"""Разрешение веса порции в граммы.

Самый большой рычаг калорийности и самый неопределённый вход. Приоритет:
явный вес → счёт штук → курируемый размер порции → порция × множитель размера
(база — типичная порция от LLM) → явные граммы → дефолт. `assumed` = вес угадан.

При unit=portion размер (S/M/L) масштабирует базу: «овсянка» без количества →
вопрос размера → типичная_порция × множитель (FR-21/D-7).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

DEFAULT_PIECE_WEIGHT_G = 100.0
DEFAULT_PORTION_G = 300.0
# Множители к дефолтной порции, когда у продукта нет своих пресетов S/M/L.
PORTION_FALLBACK_FACTOR = {"small": 0.7, "medium": 1.0, "large": 1.4}
# Вес штуки каталога больше оценки модели во столько раз — это упаковка, а не штука (D-111):
# этикетка пишет в unit_weight_g массу нетто, и «одна мерка» протеина становилась 2450 г.
PACKAGE_RATIO = 3.0


# Слова размера (D-115.2): с ними вес штуки из общего каталога — не тот. «Бургер» 150 г завёл
# один человек по своему бургеру, и «2 больших бургера» другого записались как 2 × 150 г.
# По началу слова; «средний» сюда не входит — это и есть обычная штука.
_SIZE_STEMS = (
    "больш", "крупн", "огромн", "гигант", "двойн", "тройн",
    "маленьк", "небольш", "мелк", "мини", "крошечн",
)
_WORD = re.compile(r"[^\W\d_]+")


def _sizes(name: str) -> set[str]:
    low = (name or "").lower().replace("ё", "е")
    return {s for w in _WORD.findall(low) for s in _SIZE_STEMS if w.startswith(s)}


def size_overrides_catalog(item_name: str, product_name: str) -> bool:
    """В имени позиции названо слово размера, которого нет в имени продукта каталога (D-115.2).

    Тогда вес штуки каталога описывает другую штуку, и главнее вес штуки от модели. Продукт
    с тем же словом в имени («большой бургер» 300 г) остаётся главным."""
    return bool(_sizes(item_name) - _sizes(product_name))


@dataclass(frozen=True, slots=True)
class GramsResolution:
    grams: float
    assumed: bool
    source: str = "model"        # D-116.2: откуда взят вес — уходит в `meal_items.grams_source`
    pieces: float | None = None  # число штук, если вес = штуки × вес штуки (D-116.1)


# «Целое число штук»: меняя количество, человек вводит вес почти ровно («4 яйца» — 227 или 230
# при штуке 56,7). Доля от числа штук, но не больше 0,12 штуки: иначе при большом числе целым
# выглядит что угодно.
PIECE_WHOLE = 0.025
PIECE_WHOLE_CAP = 0.12
PIECE_SAME = 0.03    # вес позиции всё ещё «штуки × штука каталога»
PIECE_RATIO = 3.0    # новая штука дальше втрое — опечатка или другая еда, не поправка


def _whole(k: float) -> bool:
    return round(k) >= 1 and abs(k - round(k)) <= min(PIECE_WHOLE * k, PIECE_WHOLE_CAP)


def learn_piece(
    *,
    old_grams: float,
    new_grams: float,
    pieces: float | None,
    piece_g: float | None,
    relearn: bool = False,
    model_piece_g: float | None = None,
) -> float | None:
    """Новый вес штуки для каталога по правке веса позиции; None — учиться нечему (D-116.1).

    Чистая функция: какой продукт можно учить и названо ли число самим человеком, решает
    вызывающий. Сомнение — в пользу «не учиться»: промах стоит человеку повторной правки, а
    ложное обучение молча портит общий каталог. Поэтому учит только рост веса у целого числа
    штук: «съел меньше» от «штука мельче» не отличить, а «съел больше» — это целое число штук.
    `relearn` — прошлая правка этой же позиции уже учила: человек уточняет своё же число
    (опечатка, передумал), и новое значение принимается в любую сторону."""
    if not pieces or pieces < 1 or pieces != round(pieces):
        return None  # «полпиццы», «полтора банана» — число штук не то, от чего считать штуку
    if not piece_g or piece_g <= 0 or new_grams <= 0 or old_grams <= 0:
        return None
    if abs(old_grams - pieces * piece_g) > PIECE_SAME * old_grams:
        return None  # вес уже не «штуки × штука каталога»: каталог с тех пор выучил другое
    piece = new_grams / pieces
    if not piece_g / PIECE_RATIO <= piece <= piece_g * PIECE_RATIO:
        return None
    k = new_grams / piece_g
    if not relearn and (new_grams <= old_grams or _whole(k) or (pieces == 1 and _whole(2 * k))):
        return None  # «съел меньше», «съел четыре, а не три», «съел полтора» вместо одного
    if model_piece_g and piece > PACKAGE_RATIO * model_piece_g:
        return None  # такую штуку цепочка приняла бы за упаковку и обошла (шаг 2)
    return round(piece, 1) if piece < 10 else float(round(piece))


def resolve_grams(
    *,
    unit: str,
    quantity: float | None,
    grams_estimate: float | None,
    portion_hint: str | None,
    parsed_unit_weight_g: float | None,
    product_unit_weight_g: float | None,
    product_default_portion_g: float | None,
    product_portion_sizes: dict[str, float] | None,
    parsed_portion_sizes: dict[str, float] | None = None,
) -> GramsResolution:
    # 1. Явный вес/объём ("250 грамм", "200 мл" ~ 200 г для MVP).
    if unit in ("g", "ml") and grams_estimate is not None:
        return GramsResolution(grams=grams_estimate, assumed=False, source="stated")

    # 2. Счёт штук ("два банана").
    if unit == "piece" and quantity is not None:
        piece, pieces = product_unit_weight_g or parsed_unit_weight_g, quantity
        if (
            product_unit_weight_g
            and parsed_unit_weight_g
            and product_unit_weight_g > PACKAGE_RATIO * parsed_unit_weight_g
        ):
            # в каталоге упаковка: «вся пачка» придёт её весом. Штука тут не каталожная —
            # число штук не запоминаем, правка такой позиции каталог не учит (D-116.1).
            piece, pieces = parsed_unit_weight_g, None
        if piece is not None:
            return GramsResolution(
                grams=quantity * piece, assumed=False, source="pieces", pieces=pieces
            )
        if grams_estimate is not None:
            # нет веса штуки, но LLM оценил суммарные граммы — доверяем оценке, не дефолту 100
            return GramsResolution(grams=grams_estimate, assumed=True)
        return GramsResolution(
            grams=quantity * DEFAULT_PIECE_WEIGHT_G, assumed=True, source="default"
        )

    # 3. Порция с курируемым размером (для блюд — самый точный путь).
    if (
        unit == "portion"
        and portion_hint is not None
        and product_portion_sizes
        and portion_hint in product_portion_sizes
    ):
        return GramsResolution(
            grams=product_portion_sizes[portion_hint], assumed=False, source="size"
        )

    # 3.5 Порция с LLM-размерами под конкретное блюдо (реальные граммы S/M/L, не множитель).
    #     Нейронка предлагает размеры пер-блюдо (круассан 80/120/160 ≠ суп) — точнее множителя.
    if (
        unit == "portion"
        and portion_hint is not None
        and parsed_portion_sizes
        and portion_hint in parsed_portion_sizes
    ):
        return GramsResolution(
            grams=parsed_portion_sizes[portion_hint], assumed=True, source="size"
        )

    # 4. Порция с размером, без пресетов (курируемых и LLM): масштабируем базу множителем.
    #    Запасной путь — база (дефолт продукта/grams) × фактор. ponytail: грубо, если LLM не дал размеры.
    if unit == "portion" and portion_hint is not None:
        base = product_default_portion_g or grams_estimate or DEFAULT_PORTION_G
        factor = PORTION_FALLBACK_FACTOR.get(portion_hint, 1.0)
        own = not product_default_portion_g and grams_estimate  # база — оценка модели
        return GramsResolution(
            grams=base * factor, assumed=True, source="model" if own else "default"
        )

    # 5. Явные граммы (не порция) — страховка для unit=unknown с числом.
    if grams_estimate is not None:
        return GramsResolution(grams=grams_estimate, assumed=False)

    # 6. Последний дефолт.
    base = product_default_portion_g or DEFAULT_PORTION_G
    return GramsResolution(grams=base, assumed=True, source="default")
