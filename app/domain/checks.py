"""«Проверь записи»: записи, которые стоит поправить (D-108, решение владельца «B»).

Правила из аудита 22.12.2026, без модели — детерминированно и бесплатно. Каждое правило ищет
одно расхождение между тем, что человек сказал, и тем, что записано:
  two_days  — в одном сообщении «вчера» и «сегодня», а записано всё на один день;
  repeat    — то же самое записано дважды за 3 минуты (голос ушёл два раза);
  grams     — в тексте «120 г», записано 40 г: правится одним нажатием;
  cooking   — сказано «отварные», а взят продукт «жареные» (или наоборот);
  alcohol   — у напитка калорий меньше, чем даёт один спирт.
Найденное не обвиняет: «стоит проверить», а не «ошибка» (MA-INV-28). «Всё верно» запоминается
и больше не спрашивается.

`delta_kcal` — насколько поправка изменит калории (плюс — записано меньше, чем съедено).
None — оценить нельзя без нового разбора (два дня, способ готовки).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime

from app.domain.categories import classify
from app.domain.inedible import edible_ratio, explain

KINDS = ("two_days", "repeat", "grams", "cooking", "alcohol")
# Сказал сам человек: текст и голос. У фото, этикетки и меню raw_input — описание модели, вес из
# него человек мог поправить на карточке; у «повтора» (quick) — копия чужой записи. Сверять граммы
# и «вчера/сегодня» с ними — ложные находки: «на фото 18 г», а съедено 5.
TYPED = ("text", "voice")
REPEAT_SECONDS = 180
GRAMS_SHARE = 0.25     # расхождение веса, ниже которого молчим
GRAMS_MIN_G = 10.0
# В тексте в 6+ раз больше записанного — это вес упаковки («хлеб ржаной 350 г»), не порция.
# ponytail: порог на глаз по данным владельца; потолок — упаковка в 3–5 порций пройдёт.
GRAMS_PACK_RATIO = 6.0
# Несъедобное: записан съедобный вес, и это верно (FR-34.2) — сверять с текстом нечего.
_BONES = ("целиком", "на кости", "с костью", "с костями", "в панцир", "с панцир", "с голов",
          "с кожур", "с косточк", "неочищ", "ребр", "крылыш", "ножк")

_GRAMS = re.compile(r"(?<![\d.,])(\d{1,4}(?:[.,]\d)?)\s*(?:г|гр|грамм\w*|g|gr)(?![a-zа-яё])",
                    re.IGNORECASE)
_WORD = re.compile(r"[a-zа-яё]+", re.IGNORECASE)
# Части фразы: запятая, точка (не десятичная), «и», «плюс».
_PARTS = re.compile(r"[;\n+]|(?<!\d)[.,]|[.,](?!\d)|\s(?:и|а|плюс|ещё|еще)\s", re.IGNORECASE)
_MACRO = re.compile(r"(?:^|[^a-zа-яё])(?:б|ж|у|белк\w*|жир\w*|углев\w*|protein|fat|carb\w*)"
                    r"[\s:.=-]*$", re.IGNORECASE)
_PER100 = re.compile(r"ккал|kcal|б\s*\d|белк", re.IGNORECASE)
_YESTERDAY = re.compile(r"\b(?:поза)?вчера", re.IGNORECASE)
_TODAY = re.compile(r"\bсегодня", re.IGNORECASE)
_BOILED = ("отварн", "варен", "варён", "boiled")
_FRIED = ("жарен", "жарён", "fried", "фритюр")

# Нижняя граница ккал на 100 г и чем её заменить: калории одного спирта (7 ккал/г этанола).
# Пиво 4,5 % — 32 ккал от спирта, вино 12 % — 67, крепкое 40 % — 224, соджу 17 % — 95.
_ALCO_FLOOR = (
    (("пив", "beer", "лагер", "lager", "стаут", "эль", "ipa", "сидр", "cider"), 28.0, 43.0),
    (("вин", "wine", "шампанск", "просекко", "prosecco"), 60.0, 80.0),
    (("соджу", "soju", "саке", "сакэ"), 80.0, 120.0),
    (("водк", "ром", "виски", "коньяк", "джин", "текил", "бренди", "rum", "vodka", "whisk", "gin",
      "tequila", "cognac", "brandy", "абсент"), 180.0, 230.0),
    (("мохито", "mojito", "коктейл", "cocktail", "апероль", "aperol", "спритц", "spritz",
      "дайкири", "пинаколад", "негрони", "мартини", "вермут", "ликер", "ликёр"), 60.0, 85.0),
)


@dataclass(frozen=True, slots=True)
class Item:
    id: int | None
    name: str
    grams: float
    kcal: float
    product_name: str = ""     # имя продукта в каталоге: по нему видно, что взяли «жареные»


@dataclass(frozen=True, slots=True)
class MealView:
    id: int
    eaten_at: datetime
    input_type: str
    raw_input: str
    items: list[Item] = field(default_factory=list)

    @property
    def kcal(self) -> float:
        return sum(i.kcal for i in self.items)


@dataclass(frozen=True, slots=True)
class Check:
    kind: str
    meal_id: int
    item_id: int | None
    title: str
    detail: str
    delta_kcal: float | None
    fix_grams: float | None = None   # «Поправить» одним нажатием: новый вес позиции
    at: datetime | None = None       # когда записан приём — для строки «9 дек · голос»
    input_type: str = ""

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.meal_id}:{self.item_id or 0}"


def _stem(word: str) -> str:
    return word.lower().replace("ё", "е")[:5]


def _short(name: str, n: int = 32) -> str:
    name = name.split(" · ")[0].strip()
    return name if len(name) <= n else name[: n - 1].rstrip() + "…"


def _fmt(g: float) -> str:
    return f"{g:.0f}" if abs(g - round(g)) < 0.05 else f"{g:.1f}".replace(".", ",")


def _two_days(m: MealView) -> list[Check]:
    if m.input_type not in TYPED:
        return []
    text = m.raw_input
    if not (_YESTERDAY.search(text) and _TODAY.search(text)):
        return []
    return [Check("two_days", m.id, None, "Одно сообщение на два дня",
                  "в тексте «вчера» и «сегодня» — записано всё на один день", None)]


def _names(m: MealView) -> tuple[str, ...]:
    return tuple(sorted(i.name.strip().lower() for i in m.items))


def _repeats(meals: list[MealView]) -> list[Check]:
    out: list[Check] = []
    ordered = sorted(meals, key=lambda m: m.eaten_at)
    for a, b in zip(ordered, ordered[1:], strict=False):
        close = abs((b.eaten_at - a.eaten_at).total_seconds()) <= REPEAT_SECONDS
        same = _names(a) == _names(b) and a.items and abs(a.kcal - b.kcal) <= 0.1 * max(a.kcal, 1)
        # «+» дважды подряд — две порции нарочно; дубль бывает только у отправленного сообщения.
        if close and same and b.input_type != "quick":
            mins = int((b.eaten_at - a.eaten_at).total_seconds() // 60) or 1
            out.append(Check("repeat", b.id, None, "Похоже, записано дважды",
                             f"то же самое за {mins} мин до этого", -round(b.kcal)))
    return out


def _stems(text: str) -> set[str]:
    return {_stem(w) for w in _WORD.findall(text) if len(w) >= 3}


def _grams(m: MealView) -> list[Check]:
    if m.input_type not in TYPED:
        return []
    found: list[tuple[float, set[str]]] = []
    # Число относится к своей части фразы: «рис 150 г и курица 200 г» — две части.
    for part in _PARTS.split(m.raw_input):
        for g in _GRAMS.finditer(part):
            before = part[max(0, g.start() - 10): g.start()].lower()
            if before.rstrip().endswith("на"):   # «на 100 г» — плотность с этикетки, не порция
                continue
            if _MACRO.search(before):            # «Б 11 г», «белка 20 г» — макрос, не вес
                continue
            # «Кекс (100 г) — 97 ккал, Б 11 г» — тоже плотность: сто граммов и КБЖУ рядом.
            if g.group(1) == "100" and _PER100.search(m.raw_input[g.end():g.end() + 40] or part):
                continue
            found.append((float(g.group(1).replace(",", ".")), _stems(part)))
    weighed = [i for i in m.items if i.grams > 0]
    if not found or not weighed:
        return []
    out: list[Check] = []
    pairs: list[tuple[Item, float]] = []
    if len(weighed) == 1 and len({n for n, _ in found}) == 1:
        pairs = [(weighed[0], found[0][0])]
    else:
        for n, near in found:
            hits = [i for i in weighed if _stems(i.name) & near]
            if len(hits) == 1:
                pairs.append((hits[0], n))
    for item, n in pairs:
        if any(abs(i.grams - n) < 1 for i in weighed):
            continue   # это число записано у какой-то позиции — значит, расхождения нет
        # «Креветки в панцире 500 г» → 250 г съедобного: так и задумано (FR-34.2).
        if explain(m.raw_input, item.name, item.grams) or edible_ratio(item.name) is not None:
            continue
        if _says(f"{m.raw_input} {item.name}", _BONES) or n / item.grams >= GRAMS_PACK_RATIO:
            continue
        gap = abs(item.grams - n)
        if n <= 0 or gap < GRAMS_MIN_G or gap / n < GRAMS_SHARE:
            continue
        delta = item.kcal * (n / item.grams - 1)
        out.append(Check("grams", m.id, item.id, f"{_short(item.name)} · {_fmt(item.grams)} г",
                         f"в тексте «{_fmt(n)} г»", round(delta), fix_grams=n))
    return out


def _says(text: str, words: tuple[str, ...]) -> bool:
    low = text.lower()
    return any(w in low for w in words)


def _cooking(m: MealView) -> list[Check]:
    out: list[Check] = []
    said_word = "сказано" if m.input_type in TYPED else "распознано"
    for i in m.items:
        if not i.product_name:
            continue
        # Текст — только у записи из одной позиции: «рис отварной» в общей фразе не про курицу.
        said = f"{m.raw_input} {i.name}" if len(m.items) == 1 else i.name
        if _says(said, _BOILED) and _says(i.product_name, _FRIED) and not _says(said, _FRIED):
            out.append(Check("cooking", m.id, i.id, f"{_short(i.name)} · {round(i.kcal)} ккал",
                             f"{said_word} «отварные», взят продукт жареных", None))
        elif _says(said, _FRIED) and _says(i.product_name, _BOILED) and not _says(said, _BOILED):
            out.append(Check("cooking", m.id, i.id, f"{_short(i.name)} · {round(i.kcal)} ккал",
                             f"{said_word} «жареные», взят продукт отварных", None))
    return out


def _alcohol(m: MealView) -> list[Check]:
    out: list[Check] = []
    for i in m.items:
        if i.grams <= 0 or classify(i.name) != "alcohol":
            continue
        words = [w.lower() for w in _WORD.findall(i.name)]
        per100 = i.kcal / i.grams * 100
        for stems, floor, want in _ALCO_FLOOR:
            if any(w.startswith(s) or w == s for w in words for s in stems):
                if per100 < floor:
                    delta = round((want - per100) * i.grams / 100)
                    out.append(Check("alcohol", m.id, i.id,
                                     f"{_short(i.name)} · {round(i.kcal)} ккал",
                                     "меньше, чем даёт один спирт", delta))
                break
    return out


def find(meals: list[MealView]) -> list[Check]:
    """Все находки за окно, свежие первыми; внутри записи — в порядке правил."""
    out: list[Check] = []
    for m in sorted(meals, key=lambda m: m.eaten_at, reverse=True):
        out += _two_days(m) + _grams(m) + _cooking(m) + _alcohol(m)
    out += _repeats(meals)
    by_id = {m.id: m for m in meals}
    out = [replace(c, at=by_id[c.meal_id].eaten_at, input_type=by_id[c.meal_id].input_type)
           for c in out]
    out.sort(key=lambda c: c.at, reverse=True)  # type: ignore[arg-type,return-value]
    return out


def demo() -> None:
    from datetime import UTC, timedelta

    t = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)

    def meal(i, text, items, *, at=t, kind="voice"):
        return MealView(i, at, kind, text, [Item(i * 10 + k, *x) for k, x in enumerate(items)])

    # Голос «на вчера … на сегодня» — одно сообщение на два дня.
    two = meal(1, "на вчера бургер и пиво, а на сегодня курица 200 г", [("курица", 200, 330)])
    assert [c.kind for c in find([two])] == ["two_days"]
    # Печенье: в тексте 120 г, записано 40 г → поправка 40 → 120, +360 при 450 ккал/100 г.
    cookie = meal(2, "печенье 120 гр", [("Печенье овсяное", 40, 180)])
    g = find([cookie])
    assert len(g) == 1 and g[0].kind == "grams" and g[0].fix_grams == 120, g
    assert g[0].delta_kcal == 360 and g[0].key == "grams:2:20" and g[0].detail == "в тексте «120 г»"
    # Число совпало с записью — молчим; «на 100 г» — плотность, не порция.
    assert find([meal(3, "печенье 40 г", [("Печенье", 40, 180)])]) == []
    assert find([meal(4, "сыр, на 100 г 300 ккал", [("Сыр", 30, 90)])]) == []
    assert find([meal(12, "Кекс (100 г) — 97 ккал, Б 11 г, Ж 0,6 г", [("Кекс", 127, 123)])]) == []
    assert find([meal(13, "креветки в панцире 500 г", [("Креветки очищенные", 250, 250)])]) == []
    assert find([meal(14, "хлеб ржаной 350 г", [("Хлеб ржаной", 28, 70)])]) == [], "упаковка"
    # Несколько позиций — число относим к позиции по слову рядом.
    multi = meal(5, "рис 160 г и курица 200 г",
                 [("Рис отварной", 150, 170), ("Курица гриль", 120, 200)])
    m5 = find([multi])
    assert [(c.item_id, c.fix_grams) for c in m5] == [(51, 200)], m5
    # Способ готовки: сказали «отварные», а продукт — жареные.
    shrimp = MealView(6, t, "photo", "креветки отварные",
                      [Item(61, "Креветки отварные", 250, 450, "Креветки жареные")])
    sh = find([shrimp])
    assert [c.kind for c in sh] == ["cooking"] and sh[0].detail.startswith("распознано"), sh
    # Фото: «сухари 18 г» написала модель, человек поправил на 5 г — сверять не с чем.
    assert find([meal(15, "сухари 18 г", [("сухари", 5, 20)], kind="photo")]) == []
    assert find([meal(16, "сухари 18 г", [("сухари", 5, 20)], kind="quick")]) == []
    # Алкоголь без спирта: полбутылки вина 44 ккал на 375 г → 300 по спирту.
    wine = meal(7, "пол бутылки вина", [("Пол бутылки белого вина", 375, 44)])
    w = find([wine])
    assert [c.kind for c in w] == ["alcohol"] and w[0].delta_kcal == 256, w
    assert find([meal(8, "пиво", [("Пиво светлое", 500, 215)])]) == []
    # Повтор за минуту — вторая запись; через час — нет.
    a = meal(9, "кофе", [("Кофе с молоком", 250, 60)], at=t)
    b = meal(10, "кофе", [("Кофе с молоком", 250, 60)], at=t + timedelta(seconds=50))
    c = meal(11, "кофе", [("Кофе с молоком", 250, 60)], at=t + timedelta(hours=1))
    r = find([a, b, c])
    assert [(x.kind, x.meal_id, x.delta_kcal) for x in r] == [("repeat", 10, -60)], r
    q = meal(17, "кофе", [("Кофе с молоком", 250, 60)], at=t + timedelta(seconds=40), kind="quick")
    assert find([a, q]) == [], "«+» дважды — две порции нарочно"
    print("checks ok")


if __name__ == "__main__":
    demo()
