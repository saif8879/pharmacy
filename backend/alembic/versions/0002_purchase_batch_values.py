"""Persist draft purchase batch rates and custom values."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002_purchase_batch_values"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("purchase_items", sa.Column("sale_rate", sa.Numeric(12, 2)))
    op.execute("UPDATE purchase_items SET sale_rate = mrp")
    op.alter_column("purchase_items", "sale_rate", nullable=False)
    op.add_column("purchase_items", sa.Column(
        "batch_custom_fields", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb"),
    ))


def downgrade() -> None:
    op.drop_column("purchase_items", "batch_custom_fields")
    op.drop_column("purchase_items", "sale_rate")
