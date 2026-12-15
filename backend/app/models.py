from sqlalchemy import (
    Boolean, CheckConstraint, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, LargeBinary,
    Numeric, SmallInteger, String, Text, UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import ENUM, INET, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, mapped_column


class Base(DeclarativeBase):
    pass


class SubscriptionPlan(Base):
    __tablename__ = "subscription_plans"
    __table_args__ = (
        CheckConstraint("monthly_price >= 0", name="ck_subscription_plans_price"),
        CheckConstraint("max_branches BETWEEN 1 AND 10000", name="ck_subscription_plans_branches"),
        CheckConstraint("max_users BETWEEN 1 AND 10000", name="ck_subscription_plans_users"),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    name = mapped_column(String(100), unique=True, nullable=False)
    monthly_price = mapped_column(Numeric(12, 2), nullable=False)
    max_branches = mapped_column(Integer, nullable=False)
    max_users = mapped_column(Integer, nullable=False)
    default_feature_flags = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    is_active = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))


subscription_status = ENUM("trial", "active", "past_due", "expired", name="subscription_status")


class Tenant(Base):
    __tablename__ = "tenants"

    feature_flags = mapped_column(
        JSONB, nullable=False, server_default=text(
            """'{"whatsapp_enabled": false, "bulk_import_enabled": true, "tally_export_enabled": true, "custom_fields_enabled": true, "max_branches": 5, "max_users": 20}'::jsonb""",
        ),
    )
    suspended_reason = mapped_column(Text)
    session_version = mapped_column(Integer, nullable=False, server_default=text("0"))
    plan_id = mapped_column(UUID, ForeignKey("subscription_plans.id"), index=True)
    subscription_status = mapped_column(subscription_status, nullable=False, server_default=text("'active'"))
    subscription_ends_at = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("pharmcode"),)

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    pharmcode = mapped_column(String(64), nullable=False)
    name = mapped_column(String(255), nullable=False)
    gst_number = mapped_column(String(50))
    owner_contact = mapped_column(String(50))
    address = mapped_column(Text)
    settings = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    is_active = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    created_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )
    updated_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class PlatformAdmin(Base):
    __tablename__ = "platform_admins"

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    email = mapped_column(String(255), unique=True, nullable=False)
    password_hash = mapped_column(Text, nullable=False)
    is_active = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    created_at = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("NOW()"))


class TenantWhatsAppConfig(Base):
    __tablename__ = "tenant_whatsapp_configs"
    __table_args__ = (
        CheckConstraint("refill_reminder_days BETWEEN 1 AND 365", name="ck_whatsapp_refill_days"),
    )

    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    phone_number_id = mapped_column(String(32), nullable=False, unique=True)
    waba_id = mapped_column(String(32), nullable=False)
    encrypted_access_token = mapped_column(Text, nullable=False)
    verify_token = mapped_column(String(64), nullable=False, unique=True)
    is_enabled = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    auto_send_invoice = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    refill_reminder_days = mapped_column(Integer, nullable=False, server_default=text("30"))
    template_language = mapped_column(String(16), nullable=False, server_default=text("'en_US'"))
    invoice_template = mapped_column(String(100))
    refill_template = mapped_column(String(100))
    payment_due_template = mapped_column(String(100))


class Branch(Base):
    __tablename__ = "branches"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code"),
        UniqueConstraint("tenant_id", "id", name="uq_branch_tenant_id"),
        Index("idx_branches_tenant", "tenant_id"),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    name = mapped_column(String(255), nullable=False)
    code = mapped_column(String(50))
    address = mapped_column(Text)
    phone = mapped_column(String(50))
    printer_config = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    is_active = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    created_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


user_role = ENUM(
    'owner_admin',
    'pharmacist',
    'purchase_manager',
    'cashier',
    'accountant',
    'family_member',
    name="user_role",
    metadata=Base.metadata,
)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("tenant_id", "email"),
        UniqueConstraint("tenant_id", "id", name="uq_user_tenant_id"),
        Index("idx_users_tenant_role", "tenant_id", "role"),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    branch_id = mapped_column(UUID, ForeignKey("branches.id", ondelete="SET NULL"))
    full_name = mapped_column(String(255), nullable=False)
    email = mapped_column(String(255), nullable=False)
    phone = mapped_column(String(50))
    password_hash = mapped_column(Text, nullable=False)
    role = mapped_column(user_role, nullable=False)
    is_active = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    last_login_at = mapped_column(DateTime(timezone=True))
    created_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


custom_field_type = ENUM(
    'text',
    'number',
    'boolean',
    'date',
    'select',
    'multi_select',
    name="custom_field_type",
    metadata=Base.metadata,
)


class CustomFieldDefinition(Base):
    __tablename__ = "custom_field_definitions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "entity_type", "field_key"),
        Index(
            "idx_cfd_tenant_entity",
            "tenant_id",
            "entity_type",
            postgresql_where=text("is_active = TRUE"),
        ),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    entity_type = mapped_column(String(50), nullable=False)
    field_key = mapped_column(String(100), nullable=False)
    field_label = mapped_column(String(150), nullable=False)
    field_type = mapped_column(custom_field_type, nullable=False)
    options = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    default_value = mapped_column(JSONB)
    is_required = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    is_searchable = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    show_in_list = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    display_order = mapped_column(Integer, nullable=False, server_default=text("0"))
    is_active = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    created_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class Supplier(Base):
    __tablename__ = "suppliers"
    __table_args__ = (
        Index("idx_suppliers_tenant_name", "tenant_id", "name"),
        Index(
            "idx_suppliers_custom_fields",
            "custom_fields",
            postgresql_using="gin",
            postgresql_ops={"custom_fields": "jsonb_path_ops"},
        ),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    name = mapped_column(String(255), nullable=False)
    contact_name = mapped_column(String(255))
    phone = mapped_column(String(50))
    email = mapped_column(String(255))
    gst_number = mapped_column(String(50))
    payment_terms = mapped_column(String(100))
    address = mapped_column(Text)
    custom_fields = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    is_active = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    created_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class CustomerCare(Base):
    __tablename__ = "customer_care"

    id = mapped_column(UUID, ForeignKey("customers.id", ondelete="CASCADE"), primary_key=True)
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    conditions = mapped_column(String(500), nullable=False, server_default=text("''"))
    medical_consent = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    credit_consent = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    version = mapped_column(Integer, nullable=False, server_default=text("1"))


class CreditPolicy(Base):
    __tablename__ = "credit_policies"

    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    credit_limit = mapped_column(Numeric(12, 2), CheckConstraint("credit_limit >= 0"))
    max_days = mapped_column(Integer, CheckConstraint("max_days BETWEEN 1 AND 36500"))
    recipients = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    medical_template = mapped_column(String(100))
    credit_template = mapped_column(String(100))


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "phone"),
        UniqueConstraint("tenant_id", "id", name="uq_customer_network_ref"),
        ForeignKeyConstraint(["tenant_id", "family_primary_id"], ["customers.tenant_id", "customers.id"],
                             name="fk_customer_primary"),
        CheckConstraint("family_primary_id <> id", name="ck_customer_not_self"),
        Index("ix_customer_family_primary", "tenant_id", "family_primary_id"),
        Index("ix_customer_phone_digits", "tenant_id", text("regexp_replace(phone, '[^0-9]', '', 'g')")),
        Index("idx_customers_tenant_name", "tenant_id", "name"),
        Index(
            "idx_customers_custom_fields",
            "custom_fields",
            postgresql_using="gin",
            postgresql_ops={"custom_fields": "jsonb_path_ops"},
        ),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    name = mapped_column(String(255), nullable=False)
    phone = mapped_column(String(50), nullable=False)
    whatsapp_opt_in = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    family_primary_id = mapped_column(UUID)
    family_name = mapped_column(String(255))
    family_version = mapped_column(Integer, nullable=False, server_default=text("0"))
    age = mapped_column(SmallInteger)
    gender = mapped_column(String(20))
    address = mapped_column(Text)
    custom_fields = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class CustomerFamilyMember(Base):
    __tablename__ = "customer_family_members"
    __table_args__ = (
        Index("idx_family_customer", "tenant_id", "customer_id"),
        Index(
            "idx_family_custom_fields",
            "custom_fields",
            postgresql_using="gin",
            postgresql_ops={"custom_fields": "jsonb_path_ops"},
        ),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    customer_id = mapped_column(
        UUID,
        ForeignKey("customers.id", ondelete="CASCADE"),
        nullable=False,
    )
    name = mapped_column(String(255), nullable=False)
    relation = mapped_column(String(50))
    phone = mapped_column(String(50))
    age = mapped_column(SmallInteger)
    gender = mapped_column(String(20))
    custom_fields = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class Doctor(Base):
    __tablename__ = "doctors"
    __table_args__ = (
        Index("idx_doctors_tenant_name", "tenant_id", "name"),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    name = mapped_column(String(255), nullable=False)
    registration_no = mapped_column(String(100))
    phone = mapped_column(String(50))
    clinic_name = mapped_column(String(255))
    custom_fields = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class Item(Base):
    __tablename__ = "items"
    __table_args__ = (
        UniqueConstraint("tenant_id", "item_code"),
        Index("idx_items_tenant_barcode", "tenant_id", "barcode"),
        Index("idx_items_tenant_brand", "tenant_id", "brand_name"),
        Index(
            "idx_items_custom_fields",
            "custom_fields",
            postgresql_using="gin",
            postgresql_ops={"custom_fields": "jsonb_path_ops"},
        ),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    item_code = mapped_column(String(100))
    barcode = mapped_column(String(100))
    brand_name = mapped_column(String(255), nullable=False)
    generic_name = mapped_column(String(255))
    company_name = mapped_column(String(255))
    category = mapped_column(String(100))
    schedule = mapped_column(String(50))
    hsn_code = mapped_column(String(30))
    gst_rate = mapped_column(Numeric(5, 2), nullable=False, server_default=text("0.00"))
    reorder_level = mapped_column(Integer, nullable=False, server_default=text("10"))
    rack_location = mapped_column(String(100))
    custom_fields = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    is_active = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    created_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )
    updated_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class ItemBatch(Base):
    __tablename__ = "item_batches"
    __table_args__ = (
        UniqueConstraint("tenant_id", "branch_id", "item_id", "batch_no"),
        Index("idx_batches_expiry", "tenant_id", "branch_id", "expiry_date"),
        Index("idx_batches_item_stock", "tenant_id", "branch_id", "item_id", "qty_on_hand"),
        Index(
            "idx_batches_custom_fields",
            "custom_fields",
            postgresql_using="gin",
            postgresql_ops={"custom_fields": "jsonb_path_ops"},
        ),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    branch_id = mapped_column(UUID, ForeignKey("branches.id", ondelete="CASCADE"), nullable=False)
    item_id = mapped_column(UUID, ForeignKey("items.id", ondelete="CASCADE"), nullable=False)
    batch_no = mapped_column(String(100), nullable=False)
    expiry_date = mapped_column(Date, nullable=False)
    mrp = mapped_column(Numeric(12, 2), nullable=False)
    purchase_rate = mapped_column(Numeric(12, 2), nullable=False)
    sale_rate = mapped_column(Numeric(12, 2), nullable=False)
    qty_on_hand = mapped_column(
        Integer,
        CheckConstraint("qty_on_hand >= 0"),
        nullable=False,
        server_default=text("0"),
    )
    custom_fields = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    updated_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


stock_movement_type = ENUM(
    'purchase_inward',
    'purchase_return',
    'sale_outward',
    'sale_return',
    'adjustment_add',
    'adjustment_deduct',
    'damage_writeoff',
    name="stock_movement_type",
    metadata=Base.metadata,
)


class StockLedger(Base):
    __tablename__ = "stock_ledger"
    __table_args__ = (
        Index(
            "idx_stock_ledger_item",
            "tenant_id",
            "branch_id",
            "item_id",
            text("created_at DESC"),
        ),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    branch_id = mapped_column(UUID, ForeignKey("branches.id", ondelete="CASCADE"), nullable=False)
    item_id = mapped_column(UUID, ForeignKey("items.id"), nullable=False)
    batch_id = mapped_column(UUID, ForeignKey("item_batches.id"), nullable=False)
    movement_type = mapped_column(stock_movement_type, nullable=False)
    qty_change = mapped_column(Integer, nullable=False)
    qty_after = mapped_column(Integer, nullable=False)
    reference_type = mapped_column(String(50))
    reference_id = mapped_column(UUID)
    reason = mapped_column(Text)
    created_by = mapped_column(UUID, ForeignKey("users.id"))
    created_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


doc_status = ENUM(
    'draft',
    'completed',
    'cancelled',
    'returned',
    name="doc_status",
    metadata=Base.metadata,
)


class Purchase(Base):
    __tablename__ = "purchases"
    __table_args__ = (
        UniqueConstraint("tenant_id", "supplier_id", "invoice_no"),
        Index("idx_purchases_tenant_date", "tenant_id", "branch_id", text("invoice_date DESC")),
        Index(
            "idx_purchases_custom_fields",
            "custom_fields",
            postgresql_using="gin",
            postgresql_ops={"custom_fields": "jsonb_path_ops"},
        ),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    branch_id = mapped_column(UUID, ForeignKey("branches.id", ondelete="CASCADE"), nullable=False)
    supplier_id = mapped_column(UUID, ForeignKey("suppliers.id"), nullable=False)
    invoice_no = mapped_column(String(100), nullable=False)
    invoice_date = mapped_column(Date, nullable=False)
    status = mapped_column(doc_status, nullable=False, server_default=text("'draft'"))
    subtotal = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    tax_total = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    discount_total = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    grand_total = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    paid_amount = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    due_amount = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    notes = mapped_column(Text)
    custom_fields = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_by = mapped_column(UUID, ForeignKey("users.id"))
    created_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class PurchaseItem(Base):
    __tablename__ = "purchase_items"

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    purchase_id = mapped_column(
        UUID,
        ForeignKey("purchases.id", ondelete="CASCADE"),
        nullable=False,
    )
    item_id = mapped_column(UUID, ForeignKey("items.id"), nullable=False)
    batch_id = mapped_column(UUID, ForeignKey("item_batches.id"))
    batch_no = mapped_column(String(100), nullable=False)
    expiry_date = mapped_column(Date, nullable=False)
    qty = mapped_column(Integer, CheckConstraint("qty > 0"), nullable=False)
    cost_rate = mapped_column(Numeric(12, 2), nullable=False)
    mrp = mapped_column(Numeric(12, 2), nullable=False)
    sale_rate = mapped_column(Numeric(12, 2), nullable=False)
    batch_custom_fields = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    tax_rate = mapped_column(Numeric(5, 2), nullable=False, server_default=text("0"))
    tax_amount = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    line_total = mapped_column(Numeric(12, 2), nullable=False)


sale_status = ENUM(
    'held',
    'completed',
    'cancelled',
    'partially_returned',
    'returned',
    name="sale_status",
    metadata=Base.metadata,
)


class Sale(Base):
    __tablename__ = "sales"
    __table_args__ = (
        UniqueConstraint("tenant_id", "branch_id", "invoice_no"),
        Index("idx_sales_tenant_date", "tenant_id", "branch_id", text("created_at DESC")),
        Index("idx_sales_customer", "tenant_id", "customer_id", "completed_at"),
        Index(
            "idx_sales_held",
            "tenant_id",
            "branch_id",
            postgresql_where=text("status = 'held'"),
        ),
        Index(
            "idx_sales_custom_fields",
            "custom_fields",
            postgresql_using="gin",
            postgresql_ops={"custom_fields": "jsonb_path_ops"},
        ),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    branch_id = mapped_column(UUID, ForeignKey("branches.id", ondelete="CASCADE"), nullable=False)
    invoice_no = mapped_column(String(100), nullable=False)
    customer_id = mapped_column(UUID, ForeignKey("customers.id"))
    family_member_id = mapped_column(UUID, ForeignKey("customer_family_members.id"))
    doctor_id = mapped_column(UUID, ForeignKey("doctors.id"))
    status = mapped_column(sale_status, nullable=False, server_default=text("'completed'"))
    source = mapped_column(String(20), nullable=False, server_default=text("'pos'"))
    completed_at = mapped_column(DateTime(timezone=True))
    subtotal = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    discount_total = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    tax_total = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    grand_total = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    paid_amount = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    due_amount = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    custom_fields = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_by = mapped_column(UUID, ForeignKey("users.id"))
    created_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class SaleItem(Base):
    __tablename__ = "sale_items"

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    sale_id = mapped_column(UUID, ForeignKey("sales.id", ondelete="CASCADE"), nullable=False)
    item_id = mapped_column(UUID, ForeignKey("items.id"))
    batch_id = mapped_column(UUID, ForeignKey("item_batches.id"))
    __table_args__ = (CheckConstraint("(service_name IS NULL AND item_id IS NOT NULL AND batch_id IS NOT NULL) OR (service_name IS NOT NULL AND item_id IS NULL AND batch_id IS NULL AND unit_cost IS NOT NULL)", name="ck_sale_line_kind"),)
    service_name = mapped_column(String(255))
    unit_cost = mapped_column(Numeric(12, 2), CheckConstraint("unit_cost >= 0"))
    qty = mapped_column(Integer, CheckConstraint("qty > 0"), nullable=False)
    returned_qty = mapped_column(Integer, nullable=False, server_default=text("0"))
    unit_price = mapped_column(Numeric(12, 2), nullable=False)
    discount_amount = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    tax_rate = mapped_column(Numeric(5, 2), nullable=False, server_default=text("0"))
    tax_amount = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    line_total = mapped_column(Numeric(12, 2), nullable=False)


payment_mode = ENUM(
    'cash',
    'upi',
    'card',
    'bank_transfer',
    'credit',
    name="payment_mode",
    metadata=Base.metadata,
)


payment_direction = ENUM(
    'inflow',
    'outflow',
    name="payment_direction",
    metadata=Base.metadata,
)


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        Index("idx_payments_tenant_date", "tenant_id", "branch_id", text("paid_at DESC")),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    branch_id = mapped_column(UUID, ForeignKey("branches.id", ondelete="CASCADE"), nullable=False)
    direction = mapped_column(payment_direction, nullable=False)
    mode = mapped_column(payment_mode, nullable=False)
    amount = mapped_column(Numeric(12, 2), CheckConstraint("amount > 0"), nullable=False)
    reference_type = mapped_column(String(50), nullable=False)
    reference_id = mapped_column(UUID, nullable=False)
    external_ref = mapped_column(String(150))
    paid_at = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("NOW()"))
    created_by = mapped_column(UUID, ForeignKey("users.id"))


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (
        Index("idx_ledger_party", "tenant_id", "party_type", "party_id", text("entry_date DESC")),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    branch_id = mapped_column(UUID, ForeignKey("branches.id", ondelete="CASCADE"), nullable=False)
    party_type = mapped_column(
        String(20),
        CheckConstraint("party_type IN ('customer', 'supplier')"),
        nullable=False,
    )
    party_id = mapped_column(UUID, nullable=False)
    debit = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    credit = mapped_column(Numeric(12, 2), nullable=False, server_default=text("0"))
    reference_type = mapped_column(String(50))
    reference_id = mapped_column(UUID)
    notes = mapped_column(Text)
    entry_date = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("tenant_id", "branch_id", "kind", "target_id", name="uq_notifications_target"),
        Index("idx_notifications_active", "tenant_id", "branch_id", "updated_at",
              postgresql_where=text("is_active")),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    branch_id = mapped_column(UUID, ForeignKey("branches.id", ondelete="CASCADE"), nullable=False)
    kind = mapped_column(String(30), nullable=False)
    target_id = mapped_column(UUID, nullable=False)
    item_id = mapped_column(UUID)
    supplier_id = mapped_column(UUID)
    expiry_band = mapped_column(Integer)
    title = mapped_column(Text, nullable=False)
    detail = mapped_column(Text, nullable=False)
    is_active = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    read_by = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    created_at = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("NOW()"))
    updated_at = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("NOW()"))


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("idx_audit_tenant_time", "tenant_id", text("created_at DESC")),
        Index("idx_audit_whatsapp_receipt", "tenant_id", "entity_id", unique=True,
              postgresql_where=text("action = 'whatsapp.inbound'")),
    )

    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"))
    platform_admin_id = mapped_column(UUID, ForeignKey("platform_admins.id"))
    user_id = mapped_column(UUID, ForeignKey("users.id"))
    actor_type = mapped_column(String(30), nullable=False, server_default=text("'user'"))
    action = mapped_column(String(100), nullable=False)
    entity_type = mapped_column(String(50), nullable=False)
    entity_id = mapped_column(UUID)
    old_values = mapped_column(JSONB)
    new_values = mapped_column(JSONB)
    ip_address = mapped_column(INET)
    created_at = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


def business_key(target, column):
    return ForeignKeyConstraint(["tenant_id", column], [target + ".tenant_id", target + ".id"], ondelete="CASCADE")


class BusinessRow:
    id = mapped_column(UUID, primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id = mapped_column(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    branch_id = mapped_column(UUID, nullable=False)


class FamilyGrant(BusinessRow, Base):
    __tablename__ = "family_grants"
    __table_args__ = (
        business_key("branches", "branch_id"), business_key("users", "user_id"),
        UniqueConstraint("tenant_id", "user_id", "branch_id"),
        CheckConstraint("role IN ('manager','accountant','viewer')"),
    )
    user_id = mapped_column(UUID, nullable=False)
    role = mapped_column(String(16), nullable=False)
    financial = mapped_column(Boolean, nullable=False, server_default=text("false"))


class BusinessContact(BusinessRow, Base):
    __tablename__ = "business_contacts"
    __table_args__ = (
        business_key("branches", "branch_id"), business_key("customers", "customer_id"),
        UniqueConstraint("tenant_id", "branch_id", "customer_id"),
        Index("ix_contact_follow_up", "tenant_id", "branch_id", "follow_up"),
    )
    customer_id = mapped_column(UUID, nullable=False)
    notes = mapped_column(Text, nullable=False, server_default=text("''"))
    follow_up = mapped_column(Date)


class Expense(BusinessRow, Base):
    __tablename__ = "business_expenses"
    __table_args__ = (
        business_key("branches", "branch_id"),
        ForeignKeyConstraint(["tenant_id", "created_by"], ["users.tenant_id", "users.id"]),
        Index("ix_expense_date", "tenant_id", "branch_id", "incurred_on"),
    )
    created_by = mapped_column(UUID, nullable=False)
    incurred_on = mapped_column(Date, nullable=False)
    category = mapped_column(String(32), nullable=False)
    description = mapped_column(String(255), nullable=False)
    amount = mapped_column(Numeric(12, 2), CheckConstraint("amount > 0"), nullable=False)
    receipt = mapped_column(LargeBinary, deferred=True)
    media_type = mapped_column(String(32))
    created_at = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    voided_at = mapped_column(DateTime(timezone=True))
    void_reason = mapped_column(Text)
