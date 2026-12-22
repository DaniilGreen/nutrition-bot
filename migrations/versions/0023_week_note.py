"""add users.week_note_at — когда ушёл вывод недели (FR-53, D-114)

Раз в неделю бот пишет, менять ли цель. В памяти процесса отметке не место: деплой перезапускает
бота по нескольку раз в день, и воскресное сообщение задублировалось бы (как MA-INV-63).

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("week_note_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "week_note_at")
