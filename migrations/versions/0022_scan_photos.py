"""add meal_photos.scan_id — бланк InBody у замера (D-110)

Снимок бланка живёт в той же таблице, что снимок блюда: вид `scan`, связь — с замером, а не с
приёмом. Замер удалён — `SET NULL`, сироту с файлом убирает та же чистка, что в D-109.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "meal_photos",
        sa.Column("scan_id", sa.Integer(),
                  sa.ForeignKey("body_scans.id", ondelete="SET NULL"), nullable=True),
    )
    op.create_index("ix_meal_photos_scan_id", "meal_photos", ["scan_id"])


def downgrade() -> None:
    op.drop_index("ix_meal_photos_scan_id", table_name="meal_photos")
    op.drop_column("meal_photos", "scan_id")
