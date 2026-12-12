"""Add subscription plans and tenant subscription status."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006_subscriptions"
down_revision = "0005_platform_control_plane"
branch_labels = None
depends_on = None

STATUS = postgresql.ENUM("trial", "active", "past_due", "expired", name="subscription_status", create_type=False)


def upgrade() -> None:
    STATUS.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "subscription_plans",
        sa.Column("id", postgresql.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("monthly_price", sa.Numeric(12, 2), nullable=False),
        sa.Column("max_branches", sa.Integer(), nullable=False),
        sa.Column("max_users", sa.Integer(), nullable=False),
        sa.Column("default_feature_flags", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.CheckConstraint("monthly_price >= 0", name="ck_subscription_plans_price"),
        sa.CheckConstraint("max_branches BETWEEN 1 AND 10000", name="ck_subscription_plans_branches"),
        sa.CheckConstraint("max_users BETWEEN 1 AND 10000", name="ck_subscription_plans_users"),
    )
    op.add_column("tenants", sa.Column("plan_id", postgresql.UUID(), sa.ForeignKey("subscription_plans.id")))
    op.create_index("ix_tenants_plan_id", "tenants", ["plan_id"])
    op.add_column("tenants", sa.Column("subscription_status", STATUS, nullable=False, server_default=sa.text("'active'")))
    op.add_column("tenants", sa.Column("subscription_ends_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("tenants", "subscription_ends_at")
    op.drop_column("tenants", "subscription_status")
    op.drop_index("ix_tenants_plan_id", table_name="tenants")
    op.drop_column("tenants", "plan_id")
    op.drop_table("subscription_plans")
    STATUS.drop(op.get_bind(), checkfirst=True)
