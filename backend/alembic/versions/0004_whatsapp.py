"""Add tenant WhatsApp configuration and sale origin."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_whatsapp"
down_revision = "0003_notifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tenant_whatsapp_configs",
        sa.Column("tenant_id", postgresql.UUID(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("phone_number_id", sa.String(32), nullable=False, unique=True),
        sa.Column("waba_id", sa.String(32), nullable=False),
        sa.Column("encrypted_access_token", sa.Text(), nullable=False),
        sa.Column("verify_token", sa.String(64), nullable=False, unique=True),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("auto_send_invoice", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("refill_reminder_days", sa.Integer(), nullable=False, server_default=sa.text("30")),
        sa.Column("template_language", sa.String(16), nullable=False, server_default=sa.text("'en_US'")),
        sa.Column("invoice_template", sa.String(100)),
        sa.Column("refill_template", sa.String(100)),
        sa.Column("payment_due_template", sa.String(100)),
        sa.CheckConstraint("refill_reminder_days BETWEEN 1 AND 365", name="ck_whatsapp_refill_days"),
    )
    op.add_column("sales", sa.Column("source", sa.String(20), nullable=False, server_default=sa.text("'pos'")))
    op.create_index("idx_audit_whatsapp_receipt", "audit_logs", ["tenant_id", "entity_id"], unique=True,
                    postgresql_where=sa.text("action = 'whatsapp.inbound'"))


def downgrade() -> None:
    op.drop_index("idx_audit_whatsapp_receipt", table_name="audit_logs")
    op.drop_column("sales", "source")
    op.drop_table("tenant_whatsapp_configs")
