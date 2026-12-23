"""Доменные сущности, пересекающие границу репозиториев.

Намеренно отделены от ORM-моделей (infrastructure/db/models.py): сервисы и тесты
работают с этими dataclass'ами, не зная про SQLAlchemy. Маппинг ORM<->dataclass
живёт в репозиториях.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from app.domain.value_objects import Density, Macros


@dataclass
class User:
    telegram_id: int
    name: str | None
    locale: str
    timezone: str
    role: str = "user"
    is_active: bool = True
    id: int | None = None
    onboarded_at: datetime | None = None  # None → первый запуск, показать визард (FR-24)
    ui_prefs: dict = field(default_factory=dict)  # оформление, §6.5
    created_at: datetime | None = None  # с какого дня считать «N из 7» (§6.23)
    scan_nudged_at: datetime | None = None  # когда напоминали о замере (§6.24)
    maint_mode: str | None = None  # D-107: blend | trend — гистерезис поддержания
    week_note_at: datetime | None = None  # когда ушёл вывод недели (FR-53)


@dataclass
class Product:
    canonical_key: str
    display_name: str
    density: Density
    category: str | None = None
    unit_weight_g: float | None = None
    default_portion_g: float | None = None
    portion_sizes: dict[str, float] | None = None
    source: str = "llm"
    is_estimate: bool = True
    photo_file_id: str | None = None  # FR-27: Telegram file_id фото этикетки (если скан)
    id: int | None = None


@dataclass
class RecipeItem:
    """FR-39.7: ингредиент рецепта. `density` — снимок плотности на момент сохранения состава;
    пересчёт берёт ТЕКУЩУЮ плотность продукта, а снимок — только если продукт удалён."""

    name: str
    grams: float
    density: Density
    product_id: int | None = None
    is_estimate: bool = True
    # INV-14 решаем по словам человека («пиво Heineken»), а не по имени в каталоге («Heineken»):
    # иначе этанол уходил бы в Атвотер. Решение фиксируем вместе с составом.
    alcohol: bool = False


@dataclass
class Recipe:
    items: list[RecipeItem]
    yield_g: float | None = None  # вес готового; None — сумма граммов состава


@dataclass
class MealItem:
    name_snapshot: str
    grams: float
    macros: Macros  # снапшот на момент логирования — история не «плывёт» при правках каталога
    product_id: int | None = None
    is_estimate: bool = False  # AI-оценка плотности (снапшот) → метка «≈» в карточке (INV-13)
    id: int | None = None
    # D-116.2: откуда взят вес (stated/pieces/size/model/default/label/kbju/copy/edit) и что
    # вернул разбор до цепочки INV-7. None — запись до журнала.
    grams_source: str | None = None
    grams_parsed: float | None = None
    pieces: float | None = None  # число штук, если вес = штуки × вес штуки (D-116.1)
    # Не хранятся, живут один ответ: правка веса выучила штуку каталога и какой та была.
    learned_piece_g: float | None = None
    piece_was_g: float | None = None


@dataclass
class MealEdit:
    """D-116.3: строка журнала правок. `kind`: grams (вес назван числом) / scale (множитель,
    чип, шаг) / check (вес предложил бот) / remove / replace / delete / restore."""

    user_id: int
    meal_id: int
    kind: str
    item_id: int | None = None
    product_id: int | None = None
    name_snapshot: str | None = None
    old_grams: float | None = None
    new_grams: float | None = None
    learned_piece_g: float | None = None
    old_piece_g: float | None = None  # штука каталога до урока — чтобы «Вернуть» его отменил
    created_at: datetime | None = None


@dataclass
class Meal:
    user_id: int
    eaten_at: datetime
    input_type: str
    raw_input: str
    items: list[MealItem]
    source_confidence: float
    totals: Macros
    estimated: bool = False  # транзиентный флаг: хоть одна позиция — AI-оценка (не персистится)
    template_name: str | None = None  # FR-39.2: имя блюда своей сборки, по нему идёт повтор
    id: int | None = None
    created_at: datetime | None = None
    # FR-47: когда состав ЯВНО назван набором (сохранение, слияние, «Обновить набор»). Набор —
    # запись с самой поздней coalesce(template_at, eaten_at): вчерашний состав, сохранённый
    # набором сегодня, побеждает сегодняшний повтор старого. Повтор метку не ставит.
    template_at: datetime | None = None
    # D-115.5: транзиентно — эту запись вернул страж дублей вместо новой (не персистится).
    duplicate: bool = False


@dataclass
class StatedUse:
    """Позиция «своими цифрами» в «Недавних» (§6.25): в каталоге её нет, плотности на 100 г
    тоже. Последний раз — чтобы повторить его снимок (MA-INV-67)."""

    name: str
    last_at: datetime
    uses: int
    meal_id: int
    item_id: int
    grams: float
    macros: Macros


@dataclass
class WeightLog:
    user_id: int
    measured_at: datetime
    weight_kg: float
    id: int | None = None


@dataclass
class MealPhoto:
    """Снимок у приёма (D-109): блюдо, этикетка или меню; бланк InBody — у замера (D-110).
    Файлы — в MEDIA_DIR, тут пути."""

    user_id: int
    kind: str                # plate | label | menu | scan
    sha256: str
    path: str                # ‹user›/‹ГГГГ-ММ›/‹sha›.jpg — от корня MEDIA_DIR
    size: int
    thumb_path: str | None = None
    meal_id: int | None = None
    tg_file_id: str | None = None
    tg_unique_id: str | None = None
    created_at: datetime | None = None
    id: int | None = None
    scan_id: int | None = None
