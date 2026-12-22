"""add users.maint_mode — состояние гистерезиса поддержания (D-107)

Поддержание для зон дня — смесь замера InBody и тренда весов, пока они сходятся; разошлись больше
чем на 2σ — тренд весов. Назад к смеси — только когда разрыв меньше 1,5σ. Между порогами решение
зависит от прошлого, и его надо помнить: blend | trend, NULL — сравнивать ещё не с чем.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("maint_mode", sa.String(8), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "maint_mode")
