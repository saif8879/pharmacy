"""Shared customer care, branch alerts and credit policy."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0007_customer_accounts"
down_revision = "0006_subscriptions"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "customer_care",
        sa.Column("id", UUID, sa.ForeignKey("customers.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("conditions", sa.String(500), nullable=False, server_default=""),
        sa.Column("medical_consent", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("credit_consent", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    )
    op.create_table(
        "credit_policies",
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("credit_limit", sa.Numeric(12, 2), sa.CheckConstraint("credit_limit >= 0")),
        sa.Column("max_days", sa.Integer, sa.CheckConstraint("max_days BETWEEN 1 AND 36500")),
        sa.Column("recipients", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("medical_template", sa.String(100)),
        sa.Column("credit_template", sa.String(100)),
    )
    op.add_column("sales", sa.Column("completed_at", sa.DateTime(timezone=True)))
    op.execute("""UPDATE sales s SET completed_at = l.posted
        FROM (SELECT tenant_id, reference_id, MIN(entry_date) AS posted FROM ledger_entries
              WHERE reference_type = 'sale' AND party_type = 'customer'
              GROUP BY tenant_id, reference_id) l
        WHERE l.tenant_id = s.tenant_id AND l.reference_id = s.id""")
    op.execute("""UPDATE sales SET completed_at = created_at WHERE completed_at IS NULL
        AND status IN ('completed', 'returned', 'partially_returned')""")
    op.create_index("idx_sales_customer", "sales", ["tenant_id", "customer_id", "completed_at"])


def downgrade():
    op.drop_index("idx_sales_customer", table_name="sales")
    op.drop_column("sales", "completed_at")
    op.drop_table("credit_policies")
    op.drop_table("customer_care")
