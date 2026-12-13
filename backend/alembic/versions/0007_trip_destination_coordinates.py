"""0007 行程目的地 WGS84 坐标。

Revision ID: 0007_trip_destination_coords
Revises: 0006_budget_people
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0007_trip_destination_coords"
down_revision = "0006_budget_people"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("trips", sa.Column("destination_lng", sa.Float(), nullable=True))
    op.add_column("trips", sa.Column("destination_lat", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("trips") as batch_op:
        batch_op.drop_column("destination_lat")
        batch_op.drop_column("destination_lng")
