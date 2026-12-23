"""Реализация портов на SQLAlchemy. Маппинг ORM <-> доменные dataclass'ы."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.entities import (
    Meal,
    MealEdit,
    MealItem,
    MealPhoto,
    Product,
    Recipe,
    RecipeItem,
    StatedUse,
    User,
    WeightLog,
)
from app.domain.body_scan import SEGMENT_FIELDS, BodyScan
from app.domain.goals import Goal
from app.domain.value_objects import Density, Macros
from app.infrastructure.db.models import (
    AppSettingORM,
    BodyScanORM,
    BugReportORM,
    CheckMarkORM,
    ClosedDayORM,
    GoalHistoryORM,
    LlmSpendORM,
    MealEditORM,
    MealItemORM,
    MealORM,
    MealPhotoORM,
    ProductORM,
    RecipeItemORM,
    UserGoalORM,
    UserORM,
    WeightLogORM,
)


def _user_to_domain(o: UserORM) -> User:
    return User(
        id=o.id,
        telegram_id=o.telegram_id,
        name=o.name,
        locale=o.locale,
        timezone=o.timezone,
        role=o.role,
        is_active=o.is_active,
        onboarded_at=o.onboarded_at,
        ui_prefs=dict(o.ui_prefs or {}),
        created_at=o.created_at,
        scan_nudged_at=o.scan_nudged_at,
        maint_mode=o.maint_mode,
        week_note_at=o.week_note_at,
    )


def _product_to_domain(o: ProductORM) -> Product:
    return Product(
        id=o.id,
        canonical_key=o.canonical_key,
        display_name=o.display_name,
        density=Density(o.kcal_per_100g, o.protein_per_100g, o.fat_per_100g, o.carb_per_100g),
        category=o.category,
        unit_weight_g=o.unit_weight_g,
        default_portion_g=o.default_portion_g,
        portion_sizes=o.portion_sizes,
        source=o.source,
        is_estimate=o.is_estimate,
        photo_file_id=o.photo_file_id,
    )


def _meal_to_domain(o: MealORM) -> Meal:
    return Meal(
        id=o.id,
        user_id=o.user_id,
        eaten_at=o.eaten_at,
        input_type=o.input_type,
        raw_input=o.raw_input,
        source_confidence=o.source_confidence,
        template_name=o.template_name,
        template_at=o.template_at,
        totals=Macros(o.total_kcal, o.total_protein, o.total_fat, o.total_carb),
        items=[
            MealItem(
                id=i.id,
                product_id=i.product_id,
                name_snapshot=i.name_snapshot,
                grams=i.grams,
                macros=Macros(i.kcal, i.protein, i.fat, i.carb),
                is_estimate=i.is_estimate,
                grams_source=i.grams_source,
                grams_parsed=i.grams_parsed,
                pieces=i.pieces,
            )
            for i in o.items
        ],
        created_at=o.created_at,
    )


class SqlUserRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get_or_create(
        self, *, telegram_id: int, name: str | None, locale: str, timezone: str
    ) -> User:
        res = await self._s.execute(select(UserORM).where(UserORM.telegram_id == telegram_id))
        orm = res.scalar_one_or_none()
        if orm is None:
            orm = UserORM(telegram_id=telegram_id, name=name, locale=locale, timezone=timezone)
            self._s.add(orm)
            await self._s.flush()
        return _user_to_domain(orm)

    async def get_goal(self, user_id: int) -> Goal | None:
        res = await self._s.execute(select(UserGoalORM).where(UserGoalORM.user_id == user_id))
        g = res.scalar_one_or_none()
        if g is None:
            return None
        return Goal(g.daily_kcal, g.protein_g, g.fat_g, g.carb_g, g.target)

    async def set_goal(self, user_id: int, goal: Goal, source: str = "manual") -> None:
        # История — ради недели (§6.23): новая цель не переписывает прошлые дни.
        self._s.add(GoalHistoryORM(
            user_id=user_id, valid_from=datetime.now(UTC), daily_kcal=goal.daily_kcal,
            protein_g=goal.protein_g, source=source[:16],
        ))
        res = await self._s.execute(select(UserGoalORM).where(UserGoalORM.user_id == user_id))
        g = res.scalar_one_or_none()
        if g is None:
            self._s.add(
                UserGoalORM(
                    user_id=user_id,
                    daily_kcal=goal.daily_kcal,
                    protein_g=goal.protein_g,
                    fat_g=goal.fat_g,
                    carb_g=goal.carb_g,
                    target=goal.target,
                )
            )
        else:
            g.daily_kcal = goal.daily_kcal
            g.protein_g = goal.protein_g
            g.fat_g = goal.fat_g
            g.carb_g = goal.carb_g
            g.target = goal.target
        await self._s.flush()

    async def goal_history(self, user_id: int) -> list[tuple[datetime, float]]:
        res = await self._s.execute(
            select(GoalHistoryORM.valid_from, GoalHistoryORM.daily_kcal)
            .where(GoalHistoryORM.user_id == user_id)
            .order_by(GoalHistoryORM.valid_from)
        )
        return [(t, float(k)) for t, k in res.all()]

    async def set_timezone(self, user_id: int, tzname: str) -> None:
        orm = await self._s.get(UserORM, user_id)
        if orm is not None:
            orm.timezone = tzname
            await self._s.flush()

    async def set_onboarded(self, user_id: int) -> None:
        orm = await self._s.get(UserORM, user_id)
        if orm is not None and orm.onboarded_at is None:
            orm.onboarded_at = datetime.now(UTC)  # реальный datetime, не SQL-выражение
            await self._s.flush()

    async def set_prefs(self, user_id: int, prefs: dict) -> None:
        orm = await self._s.get(UserORM, user_id)
        if orm is None:
            return
        orm.ui_prefs = prefs
        await self._s.flush()

    async def mark_scan_nudged(self, user_id: int, at: datetime) -> None:
        orm = await self._s.get(UserORM, user_id)
        if orm is None:
            return
        orm.scan_nudged_at = at
        await self._s.flush()

    async def mark_week_note(self, user_id: int, at: datetime) -> None:
        orm = await self._s.get(UserORM, user_id)
        if orm is None:
            return
        orm.week_note_at = at
        await self._s.flush()

    async def set_maint_mode(self, user_id: int, mode: str) -> None:
        orm = await self._s.get(UserORM, user_id)
        if orm is None:
            return
        orm.maint_mode = mode
        await self._s.flush()


    async def closed_days(self, user_id: int) -> list[date]:
        res = await self._s.execute(
            select(ClosedDayORM.day).where(ClosedDayORM.user_id == user_id)
        )
        return list(res.scalars().all())

    async def close_day(self, user_id: int, day: date) -> bool:
        res = await self._s.execute(
            pg_insert(ClosedDayORM).values(user_id=user_id, day=day)
            .on_conflict_do_nothing().returning(ClosedDayORM.day)
        )
        return res.scalar_one_or_none() is not None

    async def check_marks(self, user_id: int) -> dict[str, str]:
        res = await self._s.execute(
            select(CheckMarkORM.key, CheckMarkORM.verdict).where(CheckMarkORM.user_id == user_id)
        )
        return {k: v for k, v in res.all()}

    async def mark_check(self, user_id: int, key: str, verdict: str) -> None:
        stmt = pg_insert(CheckMarkORM).values(user_id=user_id, key=key, verdict=verdict)
        await self._s.execute(stmt.on_conflict_do_update(
            index_elements=[CheckMarkORM.user_id, CheckMarkORM.key],
            set_={"verdict": verdict, "marked_at": func.now()},
        ))

    async def list_active(self) -> list[User]:
        res = await self._s.execute(select(UserORM).where(UserORM.is_active.is_(True)))
        return [_user_to_domain(o) for o in res.scalars().all()]


class SqlProductRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get_by_key(self, canonical_key: str) -> Product | None:
        res = await self._s.execute(
            select(ProductORM).where(ProductORM.canonical_key == canonical_key)
        )
        orm = res.scalar_one_or_none()
        return _product_to_domain(orm) if orm is not None else None

    async def get_by_id(self, product_id: int) -> Product | None:
        orm = await self._s.get(ProductORM, product_id)
        return _product_to_domain(orm) if orm is not None else None

    async def names(self, ids: list[int]) -> dict[int, str]:
        if not ids:
            return {}
        res = await self._s.execute(
            select(ProductORM.id, ProductORM.display_name).where(ProductORM.id.in_(ids))
        )
        return {i: n for i, n in res.all()}

    async def create(self, product: Product) -> Product:
        orm = ProductORM(
            canonical_key=product.canonical_key,
            display_name=product.display_name,
            category=product.category,
            kcal_per_100g=product.density.kcal_per_100g,
            protein_per_100g=product.density.protein_per_100g,
            fat_per_100g=product.density.fat_per_100g,
            carb_per_100g=product.density.carb_per_100g,
            unit_weight_g=product.unit_weight_g,
            default_portion_g=product.default_portion_g,
            portion_sizes=product.portion_sizes,
            source=product.source,
            is_estimate=product.is_estimate,
            photo_file_id=product.photo_file_id,
        )
        self._s.add(orm)
        await self._s.flush()
        return _product_to_domain(orm)

    async def all_keys(self) -> list[str]:
        # По id, то есть в порядке добавления: так список в промпте только дописывается в
        # конец, и кэш промпта не сбивается от каждого нового продукта.
        res = await self._s.execute(select(ProductORM.canonical_key).order_by(ProductORM.id))
        return list(res.scalars().all())

    async def list_all(self) -> list[Product]:
        # ponytail: полный скан каталога; добавить pg_trgm/фильтр, если вырастет за тысячи
        res = await self._s.execute(select(ProductORM))
        return [_product_to_domain(o) for o in res.scalars().all()]

    async def list_by_category(self, category: str) -> list[Product]:
        res = await self._s.execute(
            select(ProductORM).where(ProductORM.category == category)
        )
        return [_product_to_domain(o) for o in res.scalars().all()]

    async def list_estimated(self, limit: int) -> list[Product]:
        res = await self._s.execute(
            select(ProductORM)
            .where(ProductORM.is_estimate.is_(True))
            .order_by(ProductORM.created_at.desc())
            .limit(limit)
        )
        return [_product_to_domain(o) for o in res.scalars().all()]

    async def search(self, query: str, limit: int) -> list[Product]:
        # Ищем среди ВСЕХ продуктов, не только is_estimate: выверенный тоже правится, если в него
        # внесли опечатку. Экранируем %/_ — иначе ввод «100%» стал бы маской «что угодно».
        esc = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{esc}%"
        res = await self._s.execute(
            select(ProductORM)
            .where(
                ProductORM.display_name.ilike(pattern, escape="\\")
                | ProductORM.canonical_key.ilike(pattern, escape="\\")
            )
            .order_by(ProductORM.is_estimate.desc(), ProductORM.created_at.desc())
            .limit(limit)
        )
        return [_product_to_domain(o) for o in res.scalars().all()]

    async def update_density(
        self, product_id: int, density: Density, *,
        is_estimate: bool = False, unit_weight_g: float | None = None, source: str = "manual",
    ) -> Product | None:
        orm = await self._s.get(ProductORM, product_id)
        if orm is None:
            return None
        orm.kcal_per_100g = density.kcal_per_100g
        orm.protein_per_100g = density.protein_per_100g
        orm.fat_per_100g = density.fat_per_100g
        orm.carb_per_100g = density.carb_per_100g
        orm.is_estimate = is_estimate  # правка руками снимает «≈», заготовка наследует от сырья
        orm.source = source  # рецепт остаётся рецептом при повторной готовке (FR-39.5)
        if unit_weight_g is not None:
            orm.unit_weight_g = unit_weight_g  # FR-39: перегатовил на другое число порций
        await self._s.flush()
        return _product_to_domain(orm)

    async def set_unit_weight(self, product_id: int, unit_weight_g: float | None) -> None:
        orm = await self._s.get(ProductORM, product_id)
        if orm is not None:
            orm.unit_weight_g = unit_weight_g
            await self._s.flush()

    async def get_recipe(self, product_id: int) -> Recipe | None:
        rows = (
            await self._s.execute(
                select(RecipeItemORM)
                .where(RecipeItemORM.recipe_id == product_id)
                .order_by(RecipeItemORM.position)
            )
        ).scalars().all()
        if not rows:
            return None
        orm = await self._s.get(ProductORM, product_id)
        return Recipe(
            items=[
                RecipeItem(
                    name=r.name_snapshot, grams=r.grams,
                    density=Density(
                        r.kcal_per_100g, r.protein_per_100g, r.fat_per_100g, r.carb_per_100g
                    ),
                    product_id=r.product_id, is_estimate=r.is_estimate, alcohol=r.alcohol,
                )
                for r in rows
            ],
            yield_g=orm.recipe_yield_g if orm is not None else None,
        )

    async def set_recipe(self, product_id: int, recipe: Recipe) -> None:
        await self._s.execute(delete(RecipeItemORM).where(RecipeItemORM.recipe_id == product_id))
        for pos, it in enumerate(recipe.items):
            self._s.add(RecipeItemORM(
                recipe_id=product_id, product_id=it.product_id, position=pos,
                name_snapshot=it.name[:255], grams=it.grams,
                kcal_per_100g=it.density.kcal_per_100g,
                protein_per_100g=it.density.protein_per_100g,
                fat_per_100g=it.density.fat_per_100g,
                carb_per_100g=it.density.carb_per_100g,
                is_estimate=it.is_estimate,
                alcohol=it.alcohol,
            ))
        orm = await self._s.get(ProductORM, product_id)
        if orm is not None:
            orm.recipe_yield_g = recipe.yield_g
        await self._s.flush()

    async def rename(self, product_id: int, name: str) -> Product | None:
        orm = await self._s.get(ProductORM, product_id)
        if orm is None:
            return None
        orm.display_name = name
        await self._s.flush()
        return _product_to_domain(orm)

    @staticmethod
    def _like(query: str) -> str:
        """Экранируем %/_ — иначе ввод «100%» стал бы маской «что угодно»."""
        esc = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"%{esc}%"

    async def list_page(
        self, *, offset: int, limit: int, query: str | None = None, source: str | None = None
    ) -> tuple[list[Product], int]:
        stmt = select(ProductORM)
        count_stmt = select(func.count()).select_from(ProductORM)
        if source:  # FR-39.5: «Моё» — только рецепты
            stmt = stmt.where(ProductORM.source == source)
            count_stmt = count_stmt.where(ProductORM.source == source)
        # FR-39.8: по словам в любом порядке — «филе кур» находит «куриное филе».
        for word in (query or "").split():
            pattern = self._like(word)
            cond = ProductORM.display_name.ilike(pattern, escape="\\") | (
                ProductORM.canonical_key.ilike(pattern, escape="\\")
            )
            stmt = stmt.where(cond)
            count_stmt = count_stmt.where(cond)
        # Сортировка по имени, а не по id: каталог листают глазами, а не по времени пиннинга.
        stmt = stmt.order_by(ProductORM.display_name).offset(offset).limit(limit)
        rows = (await self._s.execute(stmt)).scalars().all()
        total = (await self._s.execute(count_stmt)).scalar_one()
        return [_product_to_domain(o) for o in rows], int(total)

    async def usage_counts(
        self, product_ids: list[int], *, user_id: int | None = None
    ) -> dict[int, int]:
        if not product_ids:
            return {}
        stmt = select(MealItemORM.product_id, func.count()).where(
            MealItemORM.product_id.in_(product_ids)
        )
        if user_id is not None:
            # Без джойна счётчик смешал бы обоих пользователей: «ел 9 раз»
            # рассказало бы, сколько раз это ел другой человек.
            stmt = stmt.join(MealORM, MealORM.id == MealItemORM.meal_id).where(
                MealORM.user_id == user_id
            )
        res = await self._s.execute(stmt.group_by(MealItemORM.product_id))
        return {int(pid): int(cnt) for pid, cnt in res.all() if pid is not None}

    async def merge(self, winner_id: int, loser_ids: list[int]) -> int:
        """Перепривязать историю на выжившего и удалить проигравших.

        В UPDATE входит ТОЛЬКО product_id. Снапшот (kcal/protein/fat/carb/grams/
        is_estimate) не трогается ни одной строкой — иначе поехала бы вся история
        (INV-3), а слияние каталога не имеет права двигать съеденное вчера.
        """
        losers = [i for i in loser_ids if i != winner_id]
        if not losers:
            return 0
        res = await self._s.execute(
            update(MealItemORM)
            .where(MealItemORM.product_id.in_(losers))
            .values(product_id=winner_id)
        )
        # FR-39.7: состав рецептов ссылается на выжившего, а не на удалённого — иначе пересчёт
        # молча брал бы устаревший снимок плотности.
        await self._s.execute(
            update(RecipeItemORM)
            # Кроме состава самого выжившего: иначе рецепт стал бы ингредиентом себя, и каждое
            # сохранение раздувало бы плотность. Его строки обнулит ON DELETE SET NULL —
            # останется снимок плотности.
            .where(RecipeItemORM.product_id.in_(losers), RecipeItemORM.recipe_id != winner_id)
            .values(product_id=winner_id)
        )
        await self._s.execute(delete(ProductORM).where(ProductORM.id.in_(losers)))
        await self._s.flush()
        return int(res.rowcount or 0)


class SqlMealRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def contributions(
        self, user_id: int, *, days: int, limit: int, by: str = "kcal"
    ) -> list[tuple[int | None, str, float, int]]:
        since = datetime.now(UTC) - timedelta(days=days)
        # Один запрос на две панели: «куда уходят калории» и «откуда приходит
        # белок» — это одна и та же выборка, отличается только колонка.
        col = MealItemORM.protein if by == "protein" else MealItemORM.kcal
        # Позиция без продукта (свои цифры, разовое блюдо) — своя строка по имени. Раньше все
        # такие склеивались в одну под max(имени): разные блюда — одной строкой с чужим именем (AC-333).
        loose = case(
            (MealItemORM.product_id.is_(None), func.lower(func.trim(MealItemORM.name_snapshot)))
        )
        res = await self._s.execute(
            select(
                MealItemORM.product_id,
                func.max(MealItemORM.name_snapshot).label("name"),
                func.sum(col).label("amount"),
                func.count().label("times"),
            )
            .join(MealORM, MealORM.id == MealItemORM.meal_id)
            .where(MealORM.user_id == user_id, MealORM.eaten_at >= since)
            .group_by(MealItemORM.product_id, loose)
            .order_by(func.sum(col).desc())
            .limit(limit)
        )
        return [
            (pid, name, float(kcal or 0), int(times)) for pid, name, kcal, times in res.all()
        ]

    async def product_usage(
        self, user_id: int, *, by: str, query: str | None, offset: int, limit: int
    ) -> tuple[list[tuple[int, int]], int]:
        last = func.max(MealORM.eaten_at)
        uses = func.count()
        stmt = (
            select(MealItemORM.product_id, uses)
            .join(MealORM, MealORM.id == MealItemORM.meal_id)
            .where(MealORM.user_id == user_id, MealItemORM.product_id.is_not(None))
        )
        if query:
            stmt = stmt.join(ProductORM, ProductORM.id == MealItemORM.product_id).where(
                ProductORM.display_name.ilike(SqlProductRepo._like(query), escape="\\")
            )
        stmt = stmt.group_by(MealItemORM.product_id)
        total = (
            await self._s.execute(select(func.count()).select_from(stmt.subquery()))
        ).scalar_one()
        order = (last.desc(),) if by == "recent" else (uses.desc(), last.desc())
        res = await self._s.execute(stmt.order_by(*order).offset(offset).limit(limit))
        return [(int(pid), int(n)) for pid, n in res.all()], int(total)

    async def stated_usage(self, user_id: int, *, query: str | None) -> list[StatedUse]:
        # ponytail: все «свои цифры» человека и группировка по имени в Python. Потолок — тысячи
        # таких записей; тогда GROUP BY lower(name_snapshot) с оконной функцией в SQL.
        stmt = (
            select(MealItemORM, MealORM.eaten_at)
            .join(MealORM, MealORM.id == MealItemORM.meal_id)
            .where(MealORM.user_id == user_id, MealItemORM.product_id.is_(None))
            .order_by(MealORM.eaten_at.desc())
        )
        if query:
            stmt = stmt.where(
                MealItemORM.name_snapshot.ilike(SqlProductRepo._like(query), escape="\\")
            )
        seen: dict[str, StatedUse] = {}
        for it, at in (await self._s.execute(stmt)).all():
            key = it.name_snapshot.strip().lower()
            if key in seen:
                seen[key].uses += 1
                continue
            seen[key] = StatedUse(
                name=it.name_snapshot, last_at=at, uses=1, meal_id=it.meal_id, item_id=it.id,
                grams=float(it.grams or 0),
                macros=Macros(float(it.kcal), float(it.protein), float(it.fat), float(it.carb)),
            )
        return list(seen.values())

    async def last_use(
        self, user_id: int, product_ids: list[int]
    ) -> dict[int, tuple[datetime, float]]:
        if not product_ids:
            return {}
        # ponytail: все появления страницы продуктов и первый по времени в Python. Потолок —
        # продукт, съеденный тысячи раз; тогда DISTINCT ON (product_id).
        res = await self._s.execute(
            select(MealItemORM.product_id, MealORM.eaten_at, MealItemORM.grams)
            .join(MealORM, MealORM.id == MealItemORM.meal_id)
            .where(MealORM.user_id == user_id, MealItemORM.product_id.in_(product_ids))
            .order_by(MealORM.eaten_at.desc())
        )
        out: dict[int, tuple[datetime, float]] = {}
        for pid, at, g in res.all():
            out.setdefault(int(pid), (at, float(g or 0)))
        return out

    async def items_of_product(
        self, user_id: int, product_id: int, *, limit: int
    ) -> list[tuple[datetime, float, float]]:
        res = await self._s.execute(
            select(MealORM.eaten_at, MealItemORM.grams, MealItemORM.kcal)
            .join(MealORM, MealORM.id == MealItemORM.meal_id)
            .where(MealORM.user_id == user_id, MealItemORM.product_id == product_id)
            .order_by(MealORM.eaten_at.desc())
            .limit(limit)
        )
        return [(at, float(g or 0), float(k or 0)) for at, g, k in res.all()]

    async def estimate_share(self, user_id: int, *, days: int) -> tuple[float, float]:
        since = datetime.now(UTC) - timedelta(days=days)
        res = await self._s.execute(
            select(
                func.coalesce(
                    func.sum(
                        case((MealItemORM.is_estimate.is_(True), MealItemORM.kcal), else_=0.0)
                    ),
                    0.0,
                ),
                func.coalesce(func.sum(MealItemORM.kcal), 0.0),
            )
            .join(MealORM, MealORM.id == MealItemORM.meal_id)
            .where(MealORM.user_id == user_id, MealORM.eaten_at >= since)
        )
        estimated, total = res.one()
        return float(estimated), float(total)

    async def frequent_items(
        self, user_id: int, *, days: int, limit: int
    ) -> list[tuple[int | None, str, float, int]]:
        since = datetime.now(UTC) - timedelta(days=days)
        res = await self._s.execute(
            select(
                MealItemORM.product_id,
                # Имя — самое свежее из группы: каталог могли переименовать,
                # и подсказка должна называться так, как называется сейчас.
                func.max(MealItemORM.name_snapshot).label("name"),
                # percentile_cont даёт медиану одним запросом: тащить граммовки
                # в питон ради сортировки — лишний трафик на ровном месте.
                func.percentile_cont(0.5)
                .within_group(MealItemORM.grams)
                .label("median_grams"),
                func.count().label("times"),
            )
            .join(MealORM, MealORM.id == MealItemORM.meal_id)
            .where(MealORM.user_id == user_id, MealORM.eaten_at >= since)
            # Записи без продукта (LLM не запиннил) группируются по имени без
            # регистра — другого ключа у них нет. Раньше тут был coalesce по
            # product_id: все NULL склеивались в ОДНУ строку с чужой медианой.
            .group_by(
                MealItemORM.product_id,
                case(
                    (MealItemORM.product_id.is_(None), func.lower(MealItemORM.name_snapshot))
                ),
            )
            # Ничья по частоте — свежее съеденное выше, дальше по имени: порядок
            # обязан быть детерминированным, иначе бот и аппка (FR-40) при равных
            # счётчиках показывали бы разный топ.
            .order_by(
                func.count().desc(),
                func.max(MealORM.eaten_at).desc(),
                func.max(MealItemORM.name_snapshot),
            )
            .limit(limit)
        )
        return [
            (pid, name, float(grams or 0), int(times)) for pid, name, grams, times in res.all()
        ]

    async def hourly_kcal(
        self, user_id: int, *, days: int, tz: str, day_start: int = 0
    ) -> list[tuple[str, int, float]]:
        """§6.20: калории по местным дням и часам — сырьё для нормы темпа дня.

        При `day_start` сутки и часы сдвинуты: час 0 — это начало суток человека."""
        since = datetime.now(UTC) - timedelta(days=days)
        local = func.timezone(tz, MealORM.eaten_at) - timedelta(hours=day_start)
        day = func.to_char(local, "YYYY-MM-DD").label("day")
        hour = func.extract("hour", local).label("hour")
        res = await self._s.execute(
            select(day, hour, func.sum(MealORM.total_kcal).label("kcal"))
            .where(MealORM.user_id == user_id, MealORM.eaten_at >= since)
            .group_by(day, hour)
            .order_by(day, hour)
        )
        return [(str(d), int(h), float(k or 0)) for d, h, k in res.all()]

    async def evening_items(
        self, user_id: int, *, days: int, limit: int, tz: str, since_hour: int
    ) -> list[tuple[int | None, str, float, int]]:
        """§6.20: типичная еда после указанного часа — чипы карточки добора."""
        since = datetime.now(UTC) - timedelta(days=days)
        local_hour = func.extract("hour", func.timezone(tz, MealORM.eaten_at))
        res = await self._s.execute(
            select(
                MealItemORM.product_id,
                func.max(MealItemORM.name_snapshot).label("name"),
                func.percentile_cont(0.5)
                .within_group(MealItemORM.grams)
                .label("median_grams"),
                func.count().label("times"),
            )
            .join(MealORM, MealORM.id == MealItemORM.meal_id)
            .where(
                MealORM.user_id == user_id,
                MealORM.eaten_at >= since,
                local_hour >= since_hour,
                # Без продукта чип пишется через текст и модель — в быстрой
                # подсказке это уже не «одно касание», поэтому не предлагаем.
                MealItemORM.product_id.is_not(None),
                MealItemORM.grams > 0,
            )
            .group_by(MealItemORM.product_id)
            .order_by(func.count().desc())
            .limit(limit)
        )
        return [
            (pid, name, float(grams or 0), int(times)) for pid, name, grams, times in res.all()
        ]

    async def add(self, meal: Meal) -> Meal:
        orm = MealORM(
            user_id=meal.user_id,
            eaten_at=meal.eaten_at,
            input_type=meal.input_type,
            raw_input=meal.raw_input,
            source_confidence=meal.source_confidence,
            template_name=meal.template_name,
            template_at=meal.template_at,
            total_kcal=meal.totals.kcal,
            total_protein=meal.totals.protein,
            total_fat=meal.totals.fat,
            total_carb=meal.totals.carb,
        )
        orm.items = [
            MealItemORM(
                product_id=i.product_id,
                name_snapshot=i.name_snapshot,
                grams=i.grams,
                kcal=i.macros.kcal,
                protein=i.macros.protein,
                fat=i.macros.fat,
                carb=i.macros.carb,
                is_estimate=i.is_estimate,
                grams_source=i.grams_source,
                grams_parsed=i.grams_parsed,
                pieces=i.pieces,
            )
            for i in meal.items
        ]
        self._s.add(orm)
        await self._s.flush()
        return _meal_to_domain(orm)

    async def list_between(self, user_id: int, start: datetime, end: datetime) -> list[Meal]:
        res = await self._s.execute(
            select(MealORM)
            .where(
                MealORM.user_id == user_id,
                MealORM.eaten_at >= start,
                MealORM.eaten_at < end,
            )
            .order_by(MealORM.eaten_at)
        )
        return [_meal_to_domain(o) for o in res.scalars().all()]

    async def eaten_times(self, user_id: int) -> list[datetime]:
        res = await self._s.execute(select(MealORM.eaten_at).where(MealORM.user_id == user_id))
        return list(res.scalars().all())

    async def list_recent(self, user_id: int, limit: int) -> list[Meal]:
        res = await self._s.execute(
            select(MealORM)
            .where(MealORM.user_id == user_id)
            .order_by(MealORM.eaten_at.desc())
            .limit(limit)
        )
        return [_meal_to_domain(o) for o in res.scalars().all()]

    async def delete_last(self, user_id: int) -> Meal | None:
        # Последний по времени ЗАПИСИ, а не по времени еды. С появлением бэкдейта (FR-33) это
        # разные приёмы: записал «вчера курица» → «отменить» обязано убрать её, а не сегодняшний
        # обед с более поздним eaten_at. id в тай-брейке — на случай одинаковых created_at.
        res = await self._s.execute(
            select(MealORM)
            .where(MealORM.user_id == user_id)
            .order_by(MealORM.created_at.desc(), MealORM.id.desc())
            .limit(1)
        )
        return await self._delete_orm(res.scalar_one_or_none())

    async def set_template(
        self, user_id: int, meal_id: int, name: str, *, at: datetime | None = None
    ) -> Meal | None:
        """FR-39.2: дать приёму имя блюда. Сам приём не трогаем — только ярлык (INV-3) и метку
        `template_at` (FR-47): явно названный состав становится набором."""
        orm = await self._s.get(MealORM, meal_id)
        if orm is None or orm.user_id != user_id:
            return None
        orm.template_name = name
        orm.template_at = at or datetime.now(UTC)
        await self._s.flush()
        return _meal_to_domain(orm)

    def _locked(self, user_id: int, meal_ids: list[int]):
        """Свои записи под `FOR UPDATE`, по возрастанию id — один порядок у всех пишущих путей,
        иначе две транзакции, берущие записи в разном порядке, ждали бы друг друга вечно.
        `populate_existing` — в сессии могли лежать объекты, прочитанные до блокировки."""
        return (
            select(MealORM)
            .where(MealORM.id.in_(meal_ids), MealORM.user_id == user_id)
            .order_by(MealORM.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    async def lock(self, user_id: int, meal_ids: list[int]) -> list[Meal]:
        res = await self._s.execute(self._locked(user_id, meal_ids))
        return [_meal_to_domain(o) for o in res.scalars().all()]

    async def merge(
        self, user_id: int, meal_ids: list[int], *, eaten_at: datetime,
        created_at: datetime | None, input_type: str, raw_input: str, source_confidence: float,
        template_name: str, template_at: datetime, totals: Macros,
    ) -> Meal | None:
        """FR-47: записи `meal_ids` → одна НОВАЯ запись. Позиции перепривязываются (UPDATE
        meal_id), а не копируются: id и снапшоты те же (INV-3). Все прежние записи удаляются —
        старые кнопки с их id отказывают, а не действуют на весь набор. Итоги — переданные
        (точная сумма итогов записей), позиции заново не складываются."""
        res = await self._s.execute(self._locked(user_id, meal_ids))
        found = {o.id: o for o in res.scalars().all()}
        if len(set(meal_ids)) != len(meal_ids) or set(found) != set(meal_ids):
            return None
        new = MealORM(
            user_id=user_id, eaten_at=eaten_at, input_type=input_type, raw_input=raw_input,
            source_confidence=source_confidence, template_name=template_name,
            template_at=template_at, total_kcal=totals.kcal, total_protein=totals.protein,
            total_fat=totals.fat, total_carb=totals.carb,
        )
        if created_at is not None:
            new.created_at = created_at
        new.items = []
        self._s.add(new)
        for mid in meal_ids:
            src = found[mid]
            # Явно из коллекции в коллекцию, а не `item.meal = new`: обратная связь не убрала бы
            # позицию из незагруженной стороны, и каскад удаления источника снёс бы её. Позиция
            # с новым родителем — не сирота, delete-orphan её не трогает.
            moved = list(src.items)
            src.items.clear()
            new.items.extend(moved)
            await self._s.delete(src)
        await self._s.flush()
        return _meal_to_domain(new)

    async def latest_by_template(self, user_id: int, name: str) -> Meal | None:
        """Самый свежий приём с этим именем: поменял состав и сохранил заново — идёт новый."""
        res = await self._s.execute(
            select(MealORM)
            .where(MealORM.user_id == user_id, func.lower(MealORM.template_name) == name.lower())
            # FR-47: явно сохранённый состав (метка) побеждает и вчерашним днём; без метки —
            # как раньше, по времени еды (повтор, записи до 0017).
            .order_by(func.coalesce(MealORM.template_at, MealORM.eaten_at).desc(),
                      MealORM.id.desc())
            .limit(1)
        )
        orm = res.scalars().first()
        return _meal_to_domain(orm) if orm is not None else None

    async def template_names(self, user_id: int) -> list[str]:
        res = await self._s.execute(
            select(MealORM.template_name)
            .where(MealORM.user_id == user_id, MealORM.template_name.is_not(None))
            .distinct()
        )
        return [n for n in res.scalars().all() if n]

    async def get(self, user_id: int, meal_id: int) -> Meal | None:
        res = await self._s.execute(
            select(MealORM).where(MealORM.id == meal_id, MealORM.user_id == user_id)
        )
        orm = res.scalar_one_or_none()
        return _meal_to_domain(orm) if orm is not None else None

    async def delete(self, user_id: int, meal_id: int) -> Meal | None:
        res = await self._s.execute(
            select(MealORM).where(MealORM.id == meal_id, MealORM.user_id == user_id)
        )
        return await self._delete_orm(res.scalar_one_or_none())

    async def remove_item(self, user_id: int, meal_id: int, item_id: int) -> Meal | None:
        # FR-47: та же блокировка записи, что у слияния, — итоги считаются по свежим позициям.
        res = await self._s.execute(self._locked(user_id, [meal_id]))
        orm = res.scalar_one_or_none()
        if orm is None:
            return None
        item = next((i for i in orm.items if i.id == item_id), None)
        if item is None:
            return _meal_to_domain(orm)

        orm.items.remove(item)  # delete-orphan удалит строку при flush
        if not orm.items:
            await self._s.delete(orm)
            await self._s.flush()
            return None

        orm.total_kcal = round(sum(i.kcal for i in orm.items), 1)
        orm.total_protein = round(sum(i.protein for i in orm.items), 1)
        orm.total_fat = round(sum(i.fat for i in orm.items), 1)
        orm.total_carb = round(sum(i.carb for i in orm.items), 1)
        await self._s.flush()
        return _meal_to_domain(orm)

    async def replace_item(
        self, user_id: int, meal_id: int, item_id: int, items: list[MealItem]
    ) -> Meal | None:
        # FR-47: та же блокировка записи, что у слияния, — итоги считаются по свежим позициям.
        res = await self._s.execute(self._locked(user_id, [meal_id]))
        orm = res.scalar_one_or_none()
        old = next((i for i in orm.items if i.id == item_id), None) if orm else None
        if orm is None or old is None or not items:
            return None
        orm.items.remove(old)
        for it in items:
            orm.items.append(MealItemORM(
                product_id=it.product_id, name_snapshot=it.name_snapshot, grams=it.grams,
                kcal=it.macros.kcal, protein=it.macros.protein, fat=it.macros.fat,
                carb=it.macros.carb, is_estimate=it.is_estimate,
                grams_source=it.grams_source, grams_parsed=it.grams_parsed, pieces=it.pieces,
            ))
        orm.total_kcal = round(sum(i.kcal for i in orm.items), 1)
        orm.total_protein = round(sum(i.protein for i in orm.items), 1)
        orm.total_fat = round(sum(i.fat for i in orm.items), 1)
        orm.total_carb = round(sum(i.carb for i in orm.items), 1)
        await self._s.flush()
        return _meal_to_domain(orm)

    async def update_item(
        self, user_id: int, meal_id: int, item_id: int, *, grams: float, macros: Macros,
        pieces: float | None = None, source: str = "edit",
    ) -> Meal | None:
        # FR-47: та же блокировка записи, что у слияния, — итоги считаются по свежим позициям.
        res = await self._s.execute(self._locked(user_id, [meal_id]))
        orm = res.scalar_one_or_none()
        if orm is None:
            return None
        item = next((i for i in orm.items if i.id == item_id), None)
        if item is None:
            return _meal_to_domain(orm)
        item.grams = grams
        item.grams_source, item.pieces = source, pieces  # D-116: кто назвал вес
        item.kcal, item.protein, item.fat, item.carb = (
            macros.kcal, macros.protein, macros.fat, macros.carb,
        )
        orm.total_kcal = round(sum(i.kcal for i in orm.items), 1)
        orm.total_protein = round(sum(i.protein for i in orm.items), 1)
        orm.total_fat = round(sum(i.fat for i in orm.items), 1)
        orm.total_carb = round(sum(i.carb for i in orm.items), 1)
        await self._s.flush()
        return _meal_to_domain(orm)

    async def add_edit(self, edit: MealEdit) -> None:
        self._s.add(MealEditORM(
            user_id=edit.user_id, meal_id=edit.meal_id, item_id=edit.item_id,
            product_id=edit.product_id, kind=edit.kind,
            name_snapshot=(edit.name_snapshot or "")[:255] or None,
            old_grams=edit.old_grams, new_grams=edit.new_grams,
            learned_piece_g=edit.learned_piece_g, old_piece_g=edit.old_piece_g,
        ))
        await self._s.flush()

    async def last_learned(self, user_id: int, meal_id: int, item_id: int) -> MealEdit | None:
        o = (await self._s.execute(
            select(MealEditORM)
            .where(
                MealEditORM.user_id == user_id, MealEditORM.meal_id == meal_id,
                MealEditORM.item_id == item_id, MealEditORM.kind == "replace",
                MealEditORM.learned_piece_g.is_not(None),
            )
            .order_by(MealEditORM.id.desc())
            .limit(1)
        )).scalar_one_or_none()
        if o is None:
            return None
        return MealEdit(
            user_id=o.user_id, meal_id=o.meal_id, kind=o.kind, item_id=o.item_id,
            product_id=o.product_id, name_snapshot=o.name_snapshot, old_grams=o.old_grams,
            new_grams=o.new_grams, learned_piece_g=o.learned_piece_g, old_piece_g=o.old_piece_g,
            created_at=o.created_at,
        )

    async def _delete_orm(self, orm: MealORM | None) -> Meal | None:
        if orm is None:
            return None
        meal = _meal_to_domain(orm)
        await self._s.delete(orm)
        await self._s.flush()
        return meal


@dataclass(frozen=True)
class BugFound:
    id: int
    telegram_id: int
    note: str
    resolved_at: datetime | None


class SqlBugRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def add(
        self, *, user_id: int, note: str, context: list[dict[str, object]] | None
    ) -> None:
        self._s.add(BugReportORM(user_id=user_id, note=note, context=context))
        await self._s.flush()

    async def get(self, bug_id: int, *, lock: bool = False) -> BugFound | None:
        """Репорт и чат его автора (FR-26.2). `lock` держит строку до конца транзакции: два
        ответа на один репорт не уйдут."""
        stmt = (
            select(BugReportORM, UserORM.telegram_id)
            .join(UserORM, UserORM.id == BugReportORM.user_id)
            .where(BugReportORM.id == bug_id)
        )
        if lock:
            stmt = stmt.with_for_update(of=BugReportORM)
        row = (await self._s.execute(stmt)).one_or_none()
        if row is None:
            return None
        orm, telegram_id = row
        return BugFound(orm.id, telegram_id, orm.note, orm.resolved_at)

    async def resolve(self, bug_id: int, at: datetime) -> None:
        await self._s.execute(
            update(BugReportORM).where(BugReportORM.id == bug_id).values(resolved_at=at)
        )


_SCAN_COLUMNS = (
    "measured_at", "weight_kg", "body_fat_kg", "fat_free_kg", "body_fat_pct",
    "skeletal_muscle_kg", "water_l", "protein_kg", "minerals_kg", "visceral_level",
    "bmr_kcal", "height_cm", "age", "sex", "device", "smi", "inbody_score",
)


def _scan_to_domain(o: BodyScanORM) -> BodyScan:
    """Сегменты лежат одним JSONB, а в домене они плоские (§6.24 «Данные»).

    Фильтр по известным именам: база может оказаться старше или новее кода.
    """
    segments = {k: v for k, v in (o.segments or {}).items() if k in SEGMENT_FIELDS}
    return BodyScan(
        id=o.id, user_id=o.user_id,
        **{c: getattr(o, c) for c in _SCAN_COLUMNS}, **segments,
    )


def _photo(o: MealPhotoORM) -> MealPhoto:
    return MealPhoto(
        user_id=o.user_id, kind=o.kind, sha256=o.sha256, path=o.path, size=o.size,
        thumb_path=o.thumb_path, meal_id=o.meal_id, tg_file_id=o.tg_file_id,
        tg_unique_id=o.tg_unique_id, created_at=o.created_at, id=o.id, scan_id=o.scan_id,
    )


class SqlPhotoRepo:
    """Снимки у приёмов (D-109) и бланки у замеров (D-110)."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def add(self, photo: MealPhoto) -> MealPhoto:
        orm = MealPhotoORM(
            user_id=photo.user_id, meal_id=photo.meal_id, scan_id=photo.scan_id,
            kind=photo.kind, sha256=photo.sha256,
            path=photo.path, thumb_path=photo.thumb_path, size=photo.size,
            tg_file_id=photo.tg_file_id, tg_unique_id=photo.tg_unique_id,
        )
        self._s.add(orm)
        await self._s.flush()
        await self._s.refresh(orm)
        return _photo(orm)

    async def get(self, photo_id: int) -> MealPhoto | None:
        orm = await self._s.get(MealPhotoORM, photo_id)
        return _photo(orm) if orm is not None else None

    async def link(self, photo_id: int, meal_id: int) -> None:
        await self._s.execute(
            update(MealPhotoORM).where(MealPhotoORM.id == photo_id).values(meal_id=meal_id)
        )

    async def link_scan(self, photo_id: int, scan_id: int) -> None:
        await self._s.execute(
            update(MealPhotoORM).where(MealPhotoORM.id == photo_id).values(scan_id=scan_id)
        )

    async def by_scans(self, user_id: int, scan_ids: Sequence[int]) -> list[MealPhoto]:
        if not scan_ids:
            return []
        res = await self._s.execute(
            select(MealPhotoORM)
            .where(MealPhotoORM.user_id == user_id, MealPhotoORM.scan_id.in_(list(scan_ids)))
            .order_by(MealPhotoORM.id)
        )
        return [_photo(o) for o in res.scalars().all()]

    async def by_meals(self, user_id: int, meal_ids: Sequence[int]) -> list[MealPhoto]:
        if not meal_ids:
            return []
        res = await self._s.execute(
            select(MealPhotoORM)
            .where(MealPhotoORM.user_id == user_id, MealPhotoORM.meal_id.in_(list(meal_ids)))
            .order_by(MealPhotoORM.id)
        )
        return [_photo(o) for o in res.scalars().all()]

    async def orphans(self, before: datetime, limit: int) -> list[MealPhoto]:
        res = await self._s.execute(
            select(MealPhotoORM)
            .where(MealPhotoORM.meal_id.is_(None), MealPhotoORM.scan_id.is_(None),
                   MealPhotoORM.created_at < before)
            .order_by(MealPhotoORM.id).limit(limit)
        )
        return [_photo(o) for o in res.scalars().all()]

    async def path_used(self, path: str, but: int) -> bool:
        res = await self._s.execute(
            select(func.count()).select_from(MealPhotoORM).where(
                (MealPhotoORM.path == path) | (MealPhotoORM.thumb_path == path),
                MealPhotoORM.id != but,
            )
        )
        return bool(res.scalar_one())

    async def delete(self, photo_id: int) -> None:
        await self._s.execute(delete(MealPhotoORM).where(MealPhotoORM.id == photo_id))


class SqlBodyScanRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get_at(self, user_id: int, measured_at: datetime) -> BodyScan | None:
        res = await self._s.execute(
            select(BodyScanORM).where(
                BodyScanORM.user_id == user_id, BodyScanORM.measured_at == measured_at
            )
        )
        orm = res.scalar_one_or_none()
        return _scan_to_domain(orm) if orm is not None else None

    async def upsert(
        self, scan: BodyScan, corrected: list[str] | None = None
    ) -> tuple[BodyScan, bool]:
        assert scan.user_id is not None
        existed = await self.get_at(scan.user_id, scan.measured_at) is not None
        # ON CONFLICT, а не «прочитал — решил»: двойной тап по «Сохранить» в боте
        # иначе давал две вставки и IntegrityError вместо обновления (MA-INV-51).
        values = {c: getattr(scan, c) for c in _SCAN_COLUMNS}
        # Блок сегментов заменяется целиком: повторный бланк не сливает ключи.
        segments = {f: getattr(scan, f) for f in SEGMENT_FIELDS if getattr(scan, f) is not None}
        values.update(user_id=scan.user_id, corrected_fields=sorted(corrected or []),
                      segments=segments or None)
        stmt = pg_insert(BodyScanORM).values(**values)
        stmt = stmt.on_conflict_do_update(
            constraint="uq_body_scans_user_time",
            set_={k: stmt.excluded[k] for k in values if k not in ("user_id", "measured_at")},
        ).returning(BodyScanORM.id)
        scan_id = (await self._s.execute(stmt)).scalar_one()
        orm = await self._s.get(BodyScanORM, scan_id, populate_existing=True)
        assert orm is not None
        return _scan_to_domain(orm), existed

    async def delete(self, user_id: int, scan_id: int) -> bool:
        res = await self._s.execute(
            delete(BodyScanORM).where(
                BodyScanORM.id == scan_id, BodyScanORM.user_id == user_id
            )
        )
        await self._s.flush()
        return bool(res.rowcount)

    async def list_for(self, user_id: int) -> list[BodyScan]:
        res = await self._s.execute(
            select(BodyScanORM)
            .where(BodyScanORM.user_id == user_id)
            .order_by(BodyScanORM.measured_at)
        )
        return [_scan_to_domain(o) for o in res.scalars().all()]


class SqlWeightRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def add(self, log: WeightLog) -> WeightLog:
        orm = WeightLogORM(
            user_id=log.user_id, measured_at=log.measured_at, weight_kg=log.weight_kg
        )
        self._s.add(orm)
        await self._s.flush()
        return WeightLog(
            id=orm.id, user_id=orm.user_id, measured_at=orm.measured_at, weight_kg=orm.weight_kg
        )

    async def delete(self, user_id: int, log_id: int) -> WeightLog | None:
        res = await self._s.execute(
            select(WeightLogORM).where(
                WeightLogORM.id == log_id, WeightLogORM.user_id == user_id
            )
        )
        orm = res.scalar_one_or_none()
        if orm is None:
            return None
        gone = WeightLog(
            id=orm.id, user_id=orm.user_id, measured_at=orm.measured_at, weight_kg=orm.weight_kg
        )
        await self._s.delete(orm)
        await self._s.flush()
        return gone

    async def history(self, user_id: int, limit: int) -> list[WeightLog]:
        res = await self._s.execute(
            select(WeightLogORM)
            .where(WeightLogORM.user_id == user_id)
            .order_by(WeightLogORM.measured_at.desc())
            .limit(limit)
        )
        return [
            WeightLog(id=o.id, user_id=o.user_id, measured_at=o.measured_at, weight_kg=o.weight_kg)
            for o in res.scalars().all()
        ]

    async def latest(self, user_id: int, before: datetime | None = None) -> WeightLog | None:
        stmt = select(WeightLogORM).where(WeightLogORM.user_id == user_id)
        if before is not None:
            stmt = stmt.where(WeightLogORM.measured_at < before)
        stmt = stmt.order_by(WeightLogORM.measured_at.desc()).limit(1)
        res = await self._s.execute(stmt)
        orm = res.scalar_one_or_none()
        if orm is None:
            return None
        return WeightLog(
            id=orm.id, user_id=orm.user_id, measured_at=orm.measured_at, weight_kg=orm.weight_kg
        )


LIMIT_KEY = "ai_month_limit_usd"


class SqlSpendRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def add(
        self,
        *,
        user_id: int | None,
        model: str,
        purpose: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
    ) -> None:
        self._s.add(
            LlmSpendORM(
                user_id=user_id,
                model=model,
                purpose=purpose,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_usd=cost_usd,
            )
        )
        await self._s.flush()

    async def month_limit(self, default: float) -> float:
        row = await self._s.get(AppSettingORM, LIMIT_KEY)
        try:
            return float(row.value) if row is not None else default
        except (TypeError, ValueError):
            return default          # мусор в строке — не повод отключать лимит

    async def set_month_limit(self, usd: float) -> None:
        stmt = pg_insert(AppSettingORM).values(key=LIMIT_KEY, value=usd)
        await self._s.execute(stmt.on_conflict_do_update(
            index_elements=[AppSettingORM.key],
            set_={"value": stmt.excluded.value, "updated_at": func.now()},
        ))
        await self._s.flush()

    async def spent_this_month(self, *, purpose: str | None = None) -> float:
        now = datetime.now(UTC)
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        stmt = select(func.coalesce(func.sum(LlmSpendORM.cost_usd), 0.0)).where(
            LlmSpendORM.created_at >= start
        )
        if purpose:
            stmt = stmt.where(LlmSpendORM.purpose == purpose)
        return float((await self._s.execute(stmt)).scalar_one())
