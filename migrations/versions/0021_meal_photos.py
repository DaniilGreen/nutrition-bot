"""add meal_photos — снимки у приёмов (D-109)

До D-109 бот скачивал каждый снимок, отдавал модели и выбрасывал. Файлы живут в MEDIA_DIR,
тут — пути и связь с приёмом. Приём удалён — `SET NULL`, сироту с файлом убирает чистка.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "meal_photos",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("meal_id", sa.Integer(), sa.ForeignKey("meals.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("path", sa.String(200), nullable=False),
        sa.Column("thumb_path", sa.String(200), nullable=True),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("tg_file_id", sa.String(200), nullable=True),
        sa.Column("tg_unique_id", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
    )
    op.create_index("ix_meal_photos_user_id", "meal_photos", ["user_id"])
    op.create_index("ix_meal_photos_meal_id", "meal_photos", ["meal_id"])


def downgrade() -> None:
    op.drop_index("ix_meal_photos_meal_id", table_name="meal_photos")
    op.drop_index("ix_meal_photos_user_id", table_name="meal_photos")
    op.drop_table("meal_photos")
