"""Куда уходят калории: алкоголь, сладкое, еда вне дома (D-108, решение владельца «G»).

Категория позиции — по названию, без модели: детерминированно, бесплатно, проверяемо тестом.
У продукта есть своё поле `category`, но заполнено оно у 11 продуктов из 1025 и в другом словаре
(tvorog, chicken…) — его не читаем. Порядок важен: алкоголь раньше сладкого («ликёр шоколадный»),
вне дома — раньше сладкого («чизкейк в Старбаксе» — это кафе).

Вне дома — запись с фото меню (`input_type` = menu) или блюдо, которое дома не готовят: фо, роллы,
бургер, пицца, шаурма, сети фастфуда. Пицца, сваренная дома, сюда тоже попадёт — подпись на экране
говорит «по названию», а не «по чеку».

ponytail: словари стемов; потолок — новые названия без знакомого слова уходят в «прочее».
Апгрейд — категория от модели при первом появлении продукта (поле уже есть в каталоге).
"""
from __future__ import annotations

import re
from typing import Literal

Category = Literal["alcohol", "sweets", "out", "other"]
NAMES = {"alcohol": "алкоголь", "sweets": "сладкое", "out": "вне дома", "other": "прочее"}
KEYS: tuple[Category, ...] = ("out", "sweets", "alcohol")

_WORD = re.compile(r"[a-zа-яё0-9]+")

# Свой словарь, а не `plausibility.is_alcoholic`: тот ищет подстроку («ром» в «ромштексе») — для
# сверки Атвотера это безопасно, для доли калорий нет. Здесь — начала слов и целые слова.
_ALCO = (
    "пиво", "пива", "пивн", "водк", "виски", "коньяк", "текил", "ликер", "сидр", "шампанск",
    "просекко", "глинтвейн", "вермут", "бренди", "абсент", "наливк", "настойк", "мартини", "пунш",
    "сангри", "соджу", "мохито", "апероль", "негрони", "спритц", "дайкири", "пинаколад", "коктейл",
    "лагер", "стаут", "beer", "wine", "vodka", "whisk", "tequila", "cider", "cognac", "brandy",
    "mojito", "aperol", "spritz", "cocktail", "lager", "prosecco", "soju",
)
_ALCO_WORDS = {"вино", "вина", "вине", "вином", "винцо", "ром", "рома", "джин", "rum", "gin",
               "саке", "сакэ", "эль", "ipa", "шот"}
# Коктейль бывает белковым, «вино» — уксусом.
_NOT_ALCO = ("протеин", "protein", "безалкоголь", "уксус", "0,0", "0.0", "молочн")

# Начала слов: «торт» ловит «торта», «тортик»; «вафл» — «вафли», «вафельный» — нет, поэтому оба.
_SWEET = (
    "шоколад", "конфет", "торт", "пирожн", "печень", "мороже", "пломбир", "вафл", "вафел", "пончик",
    "донат", "мармелад", "зефир", "пастил", "халв", "кекс", "маффин", "чизкейк", "тирамису",
    "брауни",
    "эклер", "круассан", "булочк", "сгущ", "варень", "джем", "нутелл", "сникерс", "твикс",
    "баунти", "киткат", "сладк", "десерт", "пудинг", "щербет", "сорбет", "леденц", "карамел",
    "медовик", "наполеон", "чурос", "сахар", "чокопай", "штрудел", "kinder", "попкорн",
    "chocolate", "cookie", "cake", "candy", "donut", "muffin", "brownie", "icecream",
    "oreo", "snickers", "twix", "kitkat", "nutella", "dessert", "waffle", "croissant",
)
_SWEET_WORDS = {"мёд", "мед", "ice", "pie", "gelato"}
# Не сладкое, хотя слово похоже: протеин «со вкусом шоколада» — это белок, и в аудите он
# считался отдельно; «сахарозаменитель» — ноль калорий.
_NOT_SWEET = ("протеин", "protein", "изолят", "заменител", "без сахар", "без добав", "тортиль")

_OUT = (
    "фо", "фобо", "pho", "бунча", "буньо", "бунбо", "бань", "banh", "ролл", "суши", "сашими",
    "бургер", "burger", "чизбургер", "пицц", "pizza", "шаурм", "шаверм", "донер", "кебаб",
    "наггетс", "nugget", "фри", "kfc", "макдоналдс", "mcdonald", "lotteria", "лоттери",
    "starbucks", "старбакс", "jollibee", "popeyes", "subway", "сабвей", "domino", "highlands",
    "кафе", "ресторан", "доставк", "фастфуд", "хотдог", "хот", "тако", "буррито", "рамен",
    "удон", "том", "пад", "dimsum", "димсам", "вок", "хинкал", "кимпаб", "kimbap", "kimpap", "bowl",
)
_OUT_WORDS = {"фо", "pho", "фри", "хот", "том", "пад", "вок", "бань", "сет", "сета", "сетов"}
# Ингредиент для такого блюда — ещё не блюдо вне дома: «сыр для пиццы», «булочка для бургера»,
# «соус бургерный», «фри замороженный»; «домашняя пицца» — дома.
_NOT_OUT = ("для ", "домашн", "заморож", "соус", "дома ")


def _tokens(name: str) -> list[str]:
    return _WORD.findall(name.lower().replace("ё", "е").replace("-", " "))


def _has(tokens: list[str], stems: tuple[str, ...], whole: set[str]) -> bool:
    for t in tokens:
        if t in whole:
            return True
        if any(len(s) > 3 and t.startswith(s) for s in stems):
            return True
    return False


def classify(name: str, input_type: str = "") -> Category:
    """Категория позиции по названию и способу записи."""
    low = name.lower()
    tokens = _tokens(name)
    if not any(n in low for n in _NOT_ALCO) and _has(tokens, _ALCO, _ALCO_WORDS):
        return "alcohol"
    if input_type == "menu" or (
            not any(n in low for n in _NOT_OUT) and _has(tokens, _OUT, _OUT_WORDS)):
        return "out"
    if not any(n in low for n in _NOT_SWEET) and _has(tokens, _SWEET, _SWEET_WORDS):
        return "sweets"
    return "other"


def demo() -> None:
    assert classify("Пиво Saigon 330 мл") == "alcohol"
    assert classify("Мохито") == "alcohol" and classify("вино красное сухое") == "alcohol"
    assert classify("виноград") == "other", "«вино» внутри «винограда» — не алкоголь"
    assert classify("ромштекс") == "other" and classify("Ром с колой") == "alcohol"
    assert classify("протеиновый коктейль") == "other"
    assert classify("пиво безалкогольное") == "other"
    assert classify("Фо бо большой") == "out" and classify("Чизбургер") == "out"
    assert classify("картофель фри") == "out" and classify("пицца маргарита") == "out"
    assert classify("Роллы Филадельфия") == "out" and classify("2 сета Филадельфия") == "out"
    assert classify("Домашняя пицца") == "other" and classify("сыр тёртый для пиццы") == "other"
    assert classify("соус бургерный") == "other" and classify("Коктейль молочный") == "other"
    assert classify("бенто-торт") == "sweets" and classify("Хот-дог") == "out"
    assert classify("что угодно", "menu") == "out", "фото меню — значит, не дома"
    assert classify("Мороженое пломбир") == "sweets" and classify("печенье овсяное") == "sweets"
    assert classify("мёд") == "sweets" and classify("Шоколад тёмный 70%") == "sweets"
    assert classify("Kirkland протеин, шоколад") == "other", "протеин со вкусом — не сладкое"
    assert classify("Тортилья пшеничная") == "other", "«торт» внутри «тортильи»"
    assert classify("томат") == "other" and classify("Том ям") == "out"
    assert classify("Куриная грудка") == "other" and classify("Помидор") == "other"
    assert classify("рис отварной") == "other" and classify("творог 5%") == "other"
    print("categories ok")


if __name__ == "__main__":
    demo()
