"""add check_marks — ответы на «Проверь записи» (D-108)

Проверка записей ищет расхождения правилами, без модели, и находит одно и то же каждый раз.
«Всё верно» и «Поправить» запоминаются здесь, иначе находка вернётся завтра. Ключ —
`kind:meal_id:item_id`: правило и позиция, которой оно касается.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "check_marks",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("verdict", sa.String(8), nullable=False),
        sa.Column("marked_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
    )


def downgrade() -> None:
    op.drop_table("check_marks")
