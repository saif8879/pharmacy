"""Group existing billing profiles without rewriting transactions or dependents."""

from alembic import op

revision = "0011_customer_families"
down_revision = "0010_family_business"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE customers
            ADD COLUMN family_name varchar(255),
            ADD COLUMN family_primary_id uuid,
            ADD COLUMN family_version integer NOT NULL DEFAULT 0,
            ADD CONSTRAINT fk_customer_primary FOREIGN KEY (tenant_id, family_primary_id)
                REFERENCES customers (tenant_id, id),
            ADD CONSTRAINT ck_customer_not_self CHECK (family_primary_id <> id)
    """)
    op.create_index("ix_customer_family_primary", "customers", ["tenant_id", "family_primary_id"])


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM customers WHERE family_name IS NOT NULL OR family_version <> 0
                       OR family_primary_id IS NOT NULL) THEN
                RAISE EXCEPTION 'Refusing to discard customer family data';
            END IF;
        END $$
    """)
    op.drop_index("ix_customer_family_primary", table_name="customers")
    op.drop_constraint("fk_customer_primary", "customers")
    op.drop_constraint("ck_customer_not_self", "customers")
    for column in ("family_name", "family_primary_id", "family_version"):
        op.drop_column("customers", column)
