"""Починка чисел, прочитанных с этикетки (FR-27, D-115.4).

Расхождение ккал с Атвотером раньше только показывало ⚠️ — и неверная плотность пиннилась
навсегда (INV-2). Аудит 12.2026 нашёл в каталоге три вида такой ошибки:

- пудинг 320 ккал при Б10 Ж1,5 У6 — в ккал попали кДж (320 / 4,184 = 76, Атвотер 77,5);
- батончики 0 ккал при Б30 Ж7,3 У40 — строка энергии не прочиталась;
- сухарики 369 ккал при Б25 Ж55 У4 — жир и углеводы стоят наоборот (с Ж4 У55 Атвотер 356).

Чиним только однозначное. **кДж по одной арифметике не чинятся:** «ккал ÷ 4,184 сходится
с Атвотером» верно и тогда, когда ккал прочитаны правильно, а Б/Ж/У — нет: у хлеба без
строки углеводов (250 ккал, Б9 Ж3) или у Б/Ж/У из колонки «на порцию 25 г» отношение то же,
около четырёх. Поэтому нужна улика: чтение само вернуло кДж, и в ккал стоит то же число,
либо ккал выше физического потолка. Нет улики — остаётся прежнее предупреждение.
Алкоголь — мимо: его калории от спирта, Атвотер к нему неприменим (INV-14).

Домен: чистая функция.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.domain.nutrition import atwater_kcal, atwater_suspect
from app.domain.plausibility import MAX_KCAL_PER_100G, is_alcoholic
from app.domain.value_objects import Density

KJ_PER_KCAL = 4.184
# «0 ккал» бывает правдой: вода, кола без сахара, эритрит (У100 и 0 ккал — полиолы без
# калорий). Пропуском считаем только ноль при заметных белке и жире: их калории не обнулить.
_MIN_PROTEIN_FAT_KCAL = 20.0


@dataclass(frozen=True, slots=True)
class LabelFix:
    density: Density
    note: str | None  # что исправлено — строкой для человека; None — числа не трогали


def _fits(kcal: float, expected: float, share: float) -> bool:
    return abs(kcal - expected) <= share * expected + 5


def _n(x: float) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".").replace(".", ",")


def _from_kj(kcal: float, expected: float, kj: float | None) -> float | None:
    """Ккал из кДж, если в ккал попали кДж, — иначе None."""
    if kj and kj > 0 and (kcal <= 0 or abs(kcal - kj) <= 0.02 * kj):
        return round(kj / KJ_PER_KCAL, 1)  # чтение само назвало кДж, а в ккал то же число
    if kcal > MAX_KCAL_PER_100G and _fits(kcal / KJ_PER_KCAL, expected, 0.15):
        return round(kcal / KJ_PER_KCAL, 1)  # больше чистого жира еды не бывает
    return None


def fix_label(name: str, d: Density, *, kj: float | None = None) -> LabelFix:
    """Прочитанная плотность → исправленная и пояснение, либо та же и None.
    `kj` — энергия в кДж на 100 г, если чтение её вернуло."""
    kcal, p, f, c = d.kcal_per_100g, d.protein_per_100g, d.fat_per_100g, d.carb_per_100g
    expected = atwater_kcal(p, f, c)
    if is_alcoholic(name):
        return LabelFix(d, None)

    as_kcal = _from_kj(kcal, expected, kj)
    if as_kcal is not None:
        return LabelFix(
            Density(as_kcal, p, f, c),
            f"Энергия на этикетке в кДж — пересчитал: {_n(kj or kcal)} кДж = {_n(as_kcal)} ккал.",
        )

    if kcal <= 0:
        if atwater_kcal(p, f, 0) < _MIN_PROTEIN_FAT_KCAL:
            return LabelFix(d, None)
        fixed = round(expected, 1)
        return LabelFix(
            Density(fixed, p, f, c),
            f"Калории с этикетки не прочитались — посчитал из Б/Ж/У: {_n(fixed)} ккал.",
        )

    # Перестановка — только когда есть и жир, и углеводы: «Ж0 У26» у ликёра без слова
    # «ликёр» в имени иначе стало бы «Ж26 У0».
    if (
        f > 0 and c > 0
        and atwater_suspect(kcal, p, f, c)
        and _fits(atwater_kcal(p, c, f), kcal, 0.08)
    ):
        return LabelFix(
            Density(kcal, p, c, f),
            f"Жиры и углеводы прочитались наоборот — поменял местами: Ж{_n(c)} У{_n(f)}.",
        )

    return LabelFix(d, None)


def demo() -> None:
    """Runnable-чек: строки каталога из аудита и то, что трогать нельзя."""
    # Чтение вернуло кДж, а в ккал положило то же число — или не положило ничего.
    pudding = Density(320, 10, 1.5, 6)
    fixed = fix_label("пудинг Ehrmann High Protein", pudding, kj=320)
    assert fixed.density.kcal_per_100g == 76.5 and "кДж" in (fixed.note or "")
    assert fix_label("пудинг", Density(0, 10, 1.5, 6), kj=320).density.kcal_per_100g == 76.5
    # Ккал и кДж прочитаны оба и верно — трогать нечего.
    assert fix_label("пудинг", Density(76, 10, 1.5, 6), kj=320).note is None
    # Без улики кДж не чиним: те же числа даёт верная этикетка с непрочитанными Б/Ж/У.
    assert fix_label("пудинг", pudding).note is None
    assert fix_label("хлеб", Density(250, 9, 3, 0)).note is None            # углеводы не прочлись
    assert fix_label("крекер", Density(400, 2, 3, 15)).note is None         # Б/Ж/У «на порцию»
    # Выше физического потолка — кДж и без улики.
    assert fix_label("печенье", Density(1890, 6, 20, 62)).density.kcal_per_100g == 451.7

    bar = fix_label("батончик протеиновый шоколадный", Density(0, 30, 7.3, 40))
    assert bar.density.kcal_per_100g == 345.7 and bar.note

    rusks = fix_label("протеиновые сухарики Bombbar", Density(369, 25, 55, 4))
    assert (rusks.density.fat_per_100g, rusks.density.carb_per_100g) == (4, 55)
    assert rusks.density.kcal_per_100g == 369 and "Ж4 У55" in (rusks.note or "")
    # Ликёр без слова «ликёр» в имени: углеводы есть, жира нет — не переставляем.
    assert fix_label("лимончелло", Density(223, 0, 0, 26)).note is None

    # Не сходится, но причина не читается — не трогаем, остаётся ⚠️ (Milka из аудита).
    milka = Density(482, 33, 7.2, 5.8)
    assert fix_label("протеиновый батончик Milka", milka) == LabelFix(milka, None)
    # Верная этикетка, клетчатка и полиолы в допуске.
    assert fix_label("сыр Bel", Density(158, 12, 11, 2)).note is None
    assert fix_label("инулин", Density(210, 0, 0, 12)).note is None
    # Ноль — правда: вода и кола без сахара; следы углеводов — тоже.
    assert fix_label("кола zero", Density(0, 0, 0, 0)).note is None
    assert fix_label("чай холодный без сахара", Density(0, 0, 0, 2)).note is None
    assert fix_label("эритрит", Density(0, 0, 0, 100)).note is None
    # Алкоголь — мимо Атвотера: пиво 43 ккал при У3 верно.
    beer = Density(43, 0.3, 0, 3)
    assert fix_label("пиво Сайгон", beer, kj=180) == LabelFix(beer, None)
    print("числа этикетки: ок")


if __name__ == "__main__":
    demo()
