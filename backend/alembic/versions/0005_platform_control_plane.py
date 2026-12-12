"""Persist platform operators, tenant controls, and platform audit attribution."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005_platform_control_plane"
down_revision = "0004_whatsapp"
branch_labels = None
depends_on = None

DEFAULT_FLAGS = (
    '{"whatsapp_enabled": false, "bulk_import_enabled": true, "tally_export_enabled": true, '
    '"custom_fields_enabled": true, "max_branches": 5, "max_users": 20}'
)


def upgrade() -> None:
    op.create_table(
        "platform_admins",
        sa.Column("id", postgresql.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("email", sa.String(255), nullable=False, unique=True),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.add_column("tenants", sa.Column("feature_flags", postgresql.JSONB(), nullable=False,
                                       server_default=sa.text(f"'{DEFAULT_FLAGS}'::jsonb")))
    op.add_column("tenants", sa.Column("suspended_reason", sa.Text()))
    op.add_column("tenants", sa.Column("session_version", sa.Integer(), nullable=False, server_default=sa.text("0")))
    op.execute("""
        UPDATE tenants AS t
        SET feature_flags = jsonb_set(t.feature_flags, '{whatsapp_enabled}', 'true'::jsonb)
        FROM tenant_whatsapp_configs AS w
        WHERE t.id = w.tenant_id AND w.is_enabled
    """)
    op.alter_column("audit_logs", "tenant_id", nullable=True)
    op.add_column("audit_logs", sa.Column("platform_admin_id", postgresql.UUID(), sa.ForeignKey("platform_admins.id")))


def downgrade() -> None:
    # Global audit events have no tenant to restore under the older schema.
    op.execute("DELETE FROM audit_logs WHERE tenant_id IS NULL")
    op.drop_column("audit_logs", "platform_admin_id")
    op.alter_column("audit_logs", "tenant_id", nullable=False)
    op.drop_column("tenants", "session_version")
    op.drop_column("tenants", "suspended_reason")
    op.drop_column("tenants", "feature_flags")
    op.drop_table("platform_admins")
