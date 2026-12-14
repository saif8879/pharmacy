"""Customer history and accounting period indexes."""
from alembic import op

revision = "0009_message_indexes"
down_revision = "0008_central_messaging"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("CREATE INDEX ix_wa_customer_sent ON whatsapp_messages (tenant_id, customer_id, sent_at)")
    op.execute("CREATE INDEX ix_wa_delivery_period ON whatsapp_messages (coalesce(delivered_at, created_at))")


def downgrade():
    op.drop_index("ix_wa_delivery_period", table_name="whatsapp_messages")
    op.drop_index("ix_wa_customer_sent", table_name="whatsapp_messages")
