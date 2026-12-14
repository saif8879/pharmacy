"""Family access, business expenses, follow-ups and service sales."""

from alembic import op

revision = "0010_family_business"
down_revision = "0009_message_indexes"
branch_labels = None
depends_on = None

DDL = """
ALTER TYPE user_role ADD VALUE IF NOT EXISTS 'family_member';
ALTER TABLE branches ADD CONSTRAINT uq_branch_tenant_id UNIQUE (tenant_id,id);
ALTER TABLE users ADD CONSTRAINT uq_user_tenant_id UNIQUE (tenant_id,id);
ALTER TABLE sale_items ALTER COLUMN batch_id DROP NOT NULL, ALTER COLUMN item_id DROP NOT NULL,
    ADD COLUMN service_name varchar(255), ADD COLUMN unit_cost numeric(12,2) CHECK (unit_cost >= 0),
    ADD CONSTRAINT ck_sale_line_kind CHECK ((service_name IS NULL AND item_id IS NOT NULL AND batch_id IS NOT NULL) OR (service_name IS NOT NULL AND item_id IS NULL AND batch_id IS NULL AND unit_cost IS NOT NULL));
UPDATE sale_items AS l SET unit_cost=b.purchase_rate FROM item_batches AS b
    WHERE b.tenant_id=l.tenant_id AND b.id=l.batch_id;
CREATE TABLE family_grants (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    branch_id uuid NOT NULL,
    user_id uuid NOT NULL,
    role varchar(16) NOT NULL CHECK (role IN ('manager','accountant','viewer')),
    financial boolean NOT NULL DEFAULT false,
    UNIQUE (tenant_id,user_id,branch_id),
    FOREIGN KEY (tenant_id,branch_id) REFERENCES branches(tenant_id,id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id,user_id) REFERENCES users(tenant_id,id) ON DELETE CASCADE
);
CREATE TABLE business_contacts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    branch_id uuid NOT NULL,
    customer_id uuid NOT NULL,
    notes text NOT NULL DEFAULT '',
    follow_up date,
    UNIQUE (tenant_id,branch_id,customer_id),
    FOREIGN KEY (tenant_id,branch_id) REFERENCES branches(tenant_id,id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id,customer_id) REFERENCES customers(tenant_id,id) ON DELETE CASCADE
);
CREATE INDEX ix_contact_follow_up ON business_contacts (tenant_id,branch_id,follow_up);
CREATE TABLE business_expenses (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    branch_id uuid NOT NULL,
    created_by uuid NOT NULL,
    incurred_on date NOT NULL,
    category varchar(32) NOT NULL,
    description varchar(255) NOT NULL,
    amount numeric(12,2) NOT NULL CHECK (amount > 0),
    receipt bytea,
    media_type varchar(32),
    created_at timestamptz NOT NULL DEFAULT now(),
    voided_at timestamptz,
    void_reason text,
    FOREIGN KEY (tenant_id,branch_id) REFERENCES branches(tenant_id,id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id,created_by) REFERENCES users(tenant_id,id)
);
CREATE INDEX ix_expense_date ON business_expenses (tenant_id,branch_id,incurred_on);
"""


def upgrade():
    for sql in DDL.strip().rstrip(";").split(";"):
        op.execute(sql.strip())


def downgrade():
    # Never discard family history or service invoices on rollback.
    if (
        op.get_bind()
        .exec_driver_sql("""
        SELECT EXISTS(SELECT FROM business_expenses) OR EXISTS(SELECT FROM family_grants)
            OR EXISTS(SELECT FROM business_contacts) OR EXISTS(SELECT FROM sale_items WHERE service_name IS NOT NULL)
            OR EXISTS(SELECT FROM users WHERE role::text='family_member')
    """)
        .scalar()
    ):
        raise RuntimeError("Preserve family business records before downgrading")
    for table in ("business_expenses", "business_contacts", "family_grants"):
        op.drop_table(table)
    op.execute(
        "ALTER TABLE sale_items DROP CONSTRAINT ck_sale_line_kind, DROP COLUMN service_name, "
        "DROP COLUMN unit_cost, ALTER COLUMN item_id SET NOT NULL, ALTER COLUMN batch_id SET NOT NULL"
    )
    op.drop_constraint("uq_user_tenant_id", "users")
    op.drop_constraint("uq_branch_tenant_id", "branches")
    # PostgreSQL keeps the unused enum label for a safe forward migration.
