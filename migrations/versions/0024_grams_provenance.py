"""add meal_items.grams_source/grams_parsed/pieces и meal_edits — происхождение веса (D-116)

В базе лежал только итог: по записи не видно, назвал ли вес человек, посчитали ли его штуками
или оценила модель, и правил ли его кто-то потом. Без этого правка веса не может учить вес
штуки в каталоге (нужно число штук), а аудит не отличает ошибку бота от правки человека.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-23
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("meal_items", sa.Column("grams_source", sa.String(16), nullable=True))
    op.add_column("meal_items", sa.Column("grams_parsed", sa.Float(), nullable=True))
    op.add_column("meal_items", sa.Column("pieces", sa.Float(), nullable=True))
    op.create_table(
        "meal_edits",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("meal_id", sa.Integer(), nullable=False),
        sa.Column("item_id", sa.Integer(), nullable=True),
        sa.Column("product_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("name_snapshot", sa.String(255), nullable=True),
        sa.Column("old_grams", sa.Float(), nullable=True),
        sa.Column("new_grams", sa.Float(), nullable=True),
        sa.Column("learned_piece_g", sa.Float(), nullable=True),
        sa.Column("old_piece_g", sa.Float(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_meal_edits_user_id", "meal_edits", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_meal_edits_user_id", table_name="meal_edits")
    op.drop_table("meal_edits")
    op.drop_column("meal_items", "pieces")
    op.drop_column("meal_items", "grams_parsed")
    op.drop_column("meal_items", "grams_source")
