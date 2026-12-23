"""DTO результата разбора сообщения. Контракт между NLU и сервисами.

Числовые поля *_per_100g — первичная оценка плотности от LLM. Используются
ТОЛЬКО когда продукт впервые встречается и создаётся в каталоге. Для уже
известного продукта плотность берётся из БД (детерминизм).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Intent(str, Enum):
    MEAL = "meal"
    WEIGHT = "weight"
    QUERY = "query"
    CORRECTION = "correction"
    BATCH = "batch"  # FR-39: наготовил впрок → посчитать блюдо, приём НЕ писать
    UNKNOWN = "unknown"


class Unit(str, Enum):
    GRAM = "g"
    ML = "ml"
    PIECE = "piece"
    PORTION = "portion"
    UNKNOWN = "unknown"


@dataclass
class ParsedItem:
    name: str
    canonical_key: str
    unit: Unit
    quantity: float | None = None
    grams: float | None = None
    portion_hint: str | None = None
    portion_options: dict[str, float] | None = None  # реальные граммы S/M/L пер-блюдо от LLM (FR-21)
    unit_weight_g: float | None = None
    clarify_options: list[str] | None = None  # D-19: варианты-кнопки от LLM (неточный запрос)
    kcal_per_100g: float = 0.0
    # Честный ноль vs «не смог оценить» — по самому нулю их не различить, а решения разные:
    # первый пишем как 0, второму подставляем фолбэк ~150 ккал/100 г (INV-11.3).
    zero_calorie: bool = False
    protein_per_100g: float = 0.0
    fat_per_100g: float = 0.0
    carb_per_100g: float = 0.0
    total_kcal: float | None = None  # явно названный юзером итог порции (меню/этикетка), FR-22
    total_protein: float | None = None
    total_fat: float | None = None
    total_carb: float | None = None
    confidence: float = 1.0
    estimate_confidence: str | None = None  # high|med|low из разброса сэмплов (D-15)
    from_label: bool = False  # FR-27: КБЖУ прочитаны с фото этикетки → точные, пин source="label"
    serving_g: float | None = None  # FR-27: вес одной порции с этикетки (кнопка «1 порция»)
    label_photo_id: str | None = None  # FR-27: Telegram file_id фото этикетки (храним у продукта)
    energy_kj: float | None = None  # D-115.4: кДж на 100 г с этикетки — улика «в ккал попали кДж»
    # FR-34.3: вес ЭТОЙ позиции фото на глаз — человек не назвал ни тарелку, ни её саму.
    weight_guessed: bool = False
    # D-111: день ЭТОЙ позиции, когда сообщение про разные дни; None — как у сообщения.
    day_offset: int | None = None


@dataclass
class ParsedMessage:
    intent: Intent
    items: list[ParsedItem] = field(default_factory=list)
    weight_kg: float | None = None
    correction_op: str | None = None  # delete|replace|adjust|other для intent=correction
    confidence: float = 1.0
    day_offset: int = 0  # «вчера»=-1, «завтра»=+1; 0=сегодня. Сдвигает день приёма (FR-33)
    # FR-34: разбор собран из фото блюда. Живут в черновике, а не в аргументах, —
    # переживают уточнение варианта между снимком и записью.
    photo: bool = False
    weight_guessed: bool = False  # веса не называли: каждая позиция — оценка «на глаз»
    # FR-39, вход «фраза для котла»: items — СЫРЬЁ, а не съеденное.
    batch_name: str | None = None       # как назвать блюдо в каталоге
    batch_yield_g: float | None = None  # вес готового; None → сумма весов сырья
    batch_portions: int | None = None   # на сколько порций разложено → unit_weight_g


@dataclass
class PlateReading:
    """FR-34: что vision увидел на снимке. Граммы тут — оценка модели; вес от
    человека накладывает `app/domain/plate.py`."""

    kind: str                              # label | dish | body_scan | menu | none
    dish: str = ""
    components: list = field(default_factory=list)  # list[domain.plate.Component]
    caption_total_g: float | None = None   # вес всей тарелки из подписи (как прочла модель)
    # D-MA-20: масло при готовке и невидимую заправку модель оценивает сама, без вопроса.
    cooking_fat: str = "none"              # none | little | spoon | lots (domain.plate.FAT_GRAMS)
    fat_kind: str = ""
    dressing: str = "none"                 # none | sour_cream | mayo | oil (domain.plate.DRESSINGS)
    liquid: bool = False
    menu: list = field(default_factory=list)  # list[domain.menu.MenuLine], FR-38


@dataclass
class ScanReading:
    """FR-36: что vision прочёл с бланка состава тела — как напечатано, без выводов."""

    brand: str = ""
    device: str | None = None
    date_text: str = ""
    language: str = ""
    # Прочие даты той же распечатки (история замеров внизу бланка): по ним
    # определяется порядок дня и месяца, когда сама дата неоднозначна (MA-INV-55).
    other_dates: tuple[str, ...] = ()
    height_cm: float | None = None
    age: int | None = None
    sex: str | None = None
    weight_kg: float | None = None
    skeletal_muscle_kg: float | None = None
    body_fat_kg: float | None = None
    body_fat_pct: float | None = None
    fat_free_kg: float | None = None
    water_l: float | None = None
    protein_kg: float | None = None
    minerals_kg: float | None = None
    visceral_level: float | None = None
    bmr_kcal: float | None = None
    # D-MA-15. Имена совпадают с полями BodyScan — перенос идёт одним словарём.
    smi: float | None = None
    inbody_score: float | None = None
    lean_arm_l_kg: float | None = None
    lean_arm_r_kg: float | None = None
    lean_trunk_kg: float | None = None
    lean_leg_l_kg: float | None = None
    lean_leg_r_kg: float | None = None
    fat_arm_l_kg: float | None = None
    fat_arm_r_kg: float | None = None
    fat_trunk_kg: float | None = None
    fat_leg_l_kg: float | None = None
    fat_leg_r_kg: float | None = None


@dataclass
class SetPick:
    """FR-39.6: одна позиция набора при записи с правкой. Ровно одно из `src`/`product_id`:
    `src` — индекс позиции в сохранённом составе, `product_id` — добавленное из каталога."""

    grams: float
    src: int | None = None
    product_id: int | None = None
    name: str | None = None  # при `src`: имя позиции, как её видел клиент — сверка рассинхрона
