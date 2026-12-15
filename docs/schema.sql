-- ============================================================================
-- Pharmacy SaaS Platform — Multi-Tenant PostgreSQL 16 Schema (MVP + JSONB)
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- ----------------------------------------------------------------------------
-- 1. Core Multi-Tenancy, Auth & RBAC
-- ----------------------------------------------------------------------------

CREATE TYPE subscription_status AS ENUM ('trial', 'active', 'past_due', 'expired');

CREATE TABLE subscription_plans (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR(100) NOT NULL UNIQUE,
    monthly_price NUMERIC(12, 2) NOT NULL,
    max_branches INTEGER NOT NULL,
    max_users INTEGER NOT NULL,
    default_feature_flags JSONB NOT NULL DEFAULT '{}'::jsonb,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    CONSTRAINT ck_subscription_plans_price CHECK (monthly_price >= 0),
    CONSTRAINT ck_subscription_plans_branches CHECK (max_branches BETWEEN 1 AND 10000),
    CONSTRAINT ck_subscription_plans_users CHECK (max_users BETWEEN 1 AND 10000)
);

CREATE TABLE tenants (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pharmcode       VARCHAR(64) UNIQUE NOT NULL, -- URL slug e.g. phar.com/pharmcode
    name            VARCHAR(255) NOT NULL,
    gst_number      VARCHAR(50),
    owner_contact   VARCHAR(50),
    address         TEXT,
    settings        JSONB NOT NULL DEFAULT '{}'::jsonb, -- tax defaults, printer prefs, notifications
    feature_flags   JSONB NOT NULL DEFAULT '{"whatsapp_enabled": false, "bulk_import_enabled": true, "tally_export_enabled": true, "custom_fields_enabled": true, "max_branches": 5, "max_users": 20}'::jsonb,
    suspended_reason TEXT,
    session_version INTEGER NOT NULL DEFAULT 0,
    plan_id         UUID REFERENCES subscription_plans(id),
    subscription_status subscription_status NOT NULL DEFAULT 'active',
    subscription_ends_at TIMESTAMPTZ,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX ix_tenants_plan_id ON tenants (plan_id);

CREATE TABLE platform_admins (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email VARCHAR(255) NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE tenant_whatsapp_configs (
    tenant_id            UUID PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    phone_number_id      VARCHAR(32) NOT NULL UNIQUE,
    waba_id              VARCHAR(32) NOT NULL,
    encrypted_access_token TEXT NOT NULL,
    verify_token         VARCHAR(64) NOT NULL UNIQUE,
    is_enabled           BOOLEAN NOT NULL DEFAULT FALSE,
    auto_send_invoice    BOOLEAN NOT NULL DEFAULT FALSE,
    refill_reminder_days INTEGER NOT NULL DEFAULT 30,
    template_language    VARCHAR(16) NOT NULL DEFAULT 'en_US',
    invoice_template     VARCHAR(100),
    refill_template      VARCHAR(100),
    payment_due_template VARCHAR(100),
    CONSTRAINT ck_whatsapp_refill_days CHECK (refill_reminder_days BETWEEN 1 AND 365)
);

CREATE TABLE branches (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    name            VARCHAR(255) NOT NULL,
    code            VARCHAR(50),
    address         TEXT,
    phone           VARCHAR(50),
    printer_config  JSONB NOT NULL DEFAULT '{}'::jsonb,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, code)
);
CREATE INDEX idx_branches_tenant ON branches (tenant_id);

CREATE TYPE user_role AS ENUM (
    'owner_admin',
    'pharmacist',
    'purchase_manager',
    'cashier',
    'accountant',
    'family_member'
);

CREATE TABLE users (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    branch_id       UUID REFERENCES branches(id) ON DELETE SET NULL, -- NULL = all branches (Owner/Admin)
    full_name       VARCHAR(255) NOT NULL,
    email           VARCHAR(255) NOT NULL,
    phone           VARCHAR(50),
    password_hash   TEXT NOT NULL,
    role            user_role NOT NULL,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    last_login_at   TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, email)
);
CREATE INDEX idx_users_tenant_role ON users (tenant_id, role);

-- ----------------------------------------------------------------------------
-- 2. Dynamic Custom Fields Registry (No-Migration Extensibility)
-- ----------------------------------------------------------------------------

CREATE TYPE custom_field_type AS ENUM (
    'text',
    'number',
    'boolean',
    'date',
    'select',
    'multi_select'
);

CREATE TABLE custom_field_definitions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    entity_type     VARCHAR(50) NOT NULL, -- 'item', 'batch', 'customer', 'family_member', 'supplier', 'doctor', 'sale', 'purchase'
    field_key       VARCHAR(100) NOT NULL,
    field_label     VARCHAR(150) NOT NULL,
    field_type      custom_field_type NOT NULL,
    options         JSONB NOT NULL DEFAULT '[]'::jsonb,
    default_value   JSONB,
    is_required     BOOLEAN NOT NULL DEFAULT FALSE,
    is_searchable   BOOLEAN NOT NULL DEFAULT FALSE, -- TRUE => indexed in Typesense as cf_{field_key}
    show_in_list    BOOLEAN NOT NULL DEFAULT FALSE,
    display_order   INTEGER NOT NULL DEFAULT 0,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, entity_type, field_key)
);
CREATE INDEX idx_cfd_tenant_entity ON custom_field_definitions (tenant_id, entity_type) WHERE is_active = TRUE;

-- ----------------------------------------------------------------------------
-- 3. Masters & People Directories
-- ----------------------------------------------------------------------------

CREATE TABLE suppliers (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    name            VARCHAR(255) NOT NULL,
    contact_name    VARCHAR(255),
    phone           VARCHAR(50),
    email           VARCHAR(255),
    gst_number      VARCHAR(50),
    payment_terms   VARCHAR(100),
    address         TEXT,
    custom_fields   JSONB NOT NULL DEFAULT '{}'::jsonb,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_suppliers_tenant_name ON suppliers (tenant_id, name);
CREATE INDEX idx_suppliers_custom_fields ON suppliers USING GIN (custom_fields jsonb_path_ops);

CREATE TABLE customers (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    name            VARCHAR(255) NOT NULL,
    phone           VARCHAR(50) NOT NULL,
    whatsapp_opt_in BOOLEAN NOT NULL DEFAULT FALSE,
    age             SMALLINT,
    gender          VARCHAR(20),
    address         TEXT,
    custom_fields   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, phone)
);
CREATE INDEX idx_customers_tenant_name ON customers (tenant_id, name);
CREATE INDEX idx_customers_custom_fields ON customers USING GIN (custom_fields jsonb_path_ops);

CREATE TABLE customer_care (
    id UUID PRIMARY KEY REFERENCES customers(id) ON DELETE CASCADE,
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    conditions VARCHAR(500) NOT NULL DEFAULT '',
    medical_consent BOOLEAN NOT NULL DEFAULT FALSE,
    credit_consent BOOLEAN NOT NULL DEFAULT FALSE,
    version INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE credit_policies (
    tenant_id UUID PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    credit_limit NUMERIC(12,2) CHECK (credit_limit >= 0),
    max_days INTEGER CHECK (max_days BETWEEN 1 AND 36500),
    recipients JSONB NOT NULL DEFAULT '{}'::jsonb,
    medical_template VARCHAR(100),
    credit_template VARCHAR(100)
);

CREATE TABLE customer_family_members (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    customer_id     UUID NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    name            VARCHAR(255) NOT NULL,
    relation        VARCHAR(50), -- e.g. Spouse, Parent, Child
    phone           VARCHAR(50),
    age             SMALLINT,
    gender          VARCHAR(20),
    custom_fields   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_family_customer ON customer_family_members (tenant_id, customer_id);
CREATE INDEX idx_family_custom_fields ON customer_family_members USING GIN (custom_fields jsonb_path_ops);

CREATE TABLE doctors (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    name            VARCHAR(255) NOT NULL,
    registration_no VARCHAR(100),
    phone           VARCHAR(50),
    clinic_name     VARCHAR(255),
    custom_fields   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_doctors_tenant_name ON doctors (tenant_id, name);

CREATE TABLE items (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    item_code       VARCHAR(100),
    barcode         VARCHAR(100),
    brand_name      VARCHAR(255) NOT NULL,
    generic_name    VARCHAR(255),
    company_name    VARCHAR(255),
    category        VARCHAR(100),
    schedule        VARCHAR(50), -- e.g. H, H1, OTC
    hsn_code        VARCHAR(30),
    gst_rate        NUMERIC(5,2) NOT NULL DEFAULT 0.00,
    reorder_level   INTEGER NOT NULL DEFAULT 10,
    rack_location   VARCHAR(100),
    custom_fields   JSONB NOT NULL DEFAULT '{}'::jsonb,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, item_code)
);
CREATE INDEX idx_items_tenant_barcode ON items (tenant_id, barcode);
CREATE INDEX idx_items_tenant_brand ON items (tenant_id, brand_name);
CREATE INDEX idx_items_custom_fields ON items USING GIN (custom_fields jsonb_path_ops);

-- ----------------------------------------------------------------------------
-- 4. Batch-Level Inventory & Immutable Stock Ledger
-- ----------------------------------------------------------------------------

CREATE TABLE item_batches (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    branch_id       UUID NOT NULL REFERENCES branches(id) ON DELETE CASCADE,
    item_id         UUID NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    batch_no        VARCHAR(100) NOT NULL,
    expiry_date     DATE NOT NULL,
    mrp             NUMERIC(12,2) NOT NULL,
    purchase_rate   NUMERIC(12,2) NOT NULL,
    sale_rate       NUMERIC(12,2) NOT NULL,
    qty_on_hand     INTEGER NOT NULL DEFAULT 0 CHECK (qty_on_hand >= 0),
    custom_fields   JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, branch_id, item_id, batch_no)
);
CREATE INDEX idx_batches_expiry ON item_batches (tenant_id, branch_id, expiry_date);
CREATE INDEX idx_batches_item_stock ON item_batches (tenant_id, branch_id, item_id, qty_on_hand);
CREATE INDEX idx_batches_custom_fields ON item_batches USING GIN (custom_fields jsonb_path_ops);

CREATE TYPE stock_movement_type AS ENUM (
    'purchase_inward',
    'purchase_return',
    'sale_outward',
    'sale_return',
    'adjustment_add',
    'adjustment_deduct',
    'damage_writeoff'
);

CREATE TABLE stock_ledger (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    branch_id       UUID NOT NULL REFERENCES branches(id) ON DELETE CASCADE,
    item_id         UUID NOT NULL REFERENCES items(id),
    batch_id        UUID NOT NULL REFERENCES item_batches(id),
    movement_type   stock_movement_type NOT NULL,
    qty_change      INTEGER NOT NULL, -- positive for inward, negative for outward
    qty_after       INTEGER NOT NULL,
    reference_type  VARCHAR(50),      -- 'sale', 'purchase', 'adjustment'
    reference_id    UUID,
    reason          TEXT,
    created_by      UUID REFERENCES users(id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_stock_ledger_item ON stock_ledger (tenant_id, branch_id, item_id, created_at DESC);

-- ----------------------------------------------------------------------------
-- 5. Purchases & Inward Workflow
-- ----------------------------------------------------------------------------

CREATE TYPE doc_status AS ENUM ('draft', 'completed', 'cancelled', 'returned');

CREATE TABLE purchases (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    branch_id       UUID NOT NULL REFERENCES branches(id) ON DELETE CASCADE,
    supplier_id     UUID NOT NULL REFERENCES suppliers(id),
    invoice_no      VARCHAR(100) NOT NULL,
    invoice_date    DATE NOT NULL,
    status          doc_status NOT NULL DEFAULT 'draft',
    subtotal        NUMERIC(12,2) NOT NULL DEFAULT 0,
    tax_total       NUMERIC(12,2) NOT NULL DEFAULT 0,
    discount_total  NUMERIC(12,2) NOT NULL DEFAULT 0,
    grand_total     NUMERIC(12,2) NOT NULL DEFAULT 0,
    paid_amount     NUMERIC(12,2) NOT NULL DEFAULT 0,
    due_amount      NUMERIC(12,2) NOT NULL DEFAULT 0,
    notes           TEXT,
    custom_fields   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_by      UUID REFERENCES users(id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, supplier_id, invoice_no)
);
CREATE INDEX idx_purchases_tenant_date ON purchases (tenant_id, branch_id, invoice_date DESC);
CREATE INDEX idx_purchases_custom_fields ON purchases USING GIN (custom_fields jsonb_path_ops);

CREATE TABLE purchase_items (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    purchase_id     UUID NOT NULL REFERENCES purchases(id) ON DELETE CASCADE,
    item_id         UUID NOT NULL REFERENCES items(id),
    batch_id        UUID REFERENCES item_batches(id),
    batch_no        VARCHAR(100) NOT NULL,
    expiry_date     DATE NOT NULL,
    qty             INTEGER NOT NULL CHECK (qty > 0),
    cost_rate       NUMERIC(12,2) NOT NULL,
    mrp             NUMERIC(12,2) NOT NULL,
    sale_rate       NUMERIC(12,2) NOT NULL,
    batch_custom_fields JSONB NOT NULL DEFAULT '{}'::jsonb,
    tax_rate        NUMERIC(5,2) NOT NULL DEFAULT 0,
    tax_amount      NUMERIC(12,2) NOT NULL DEFAULT 0,
    line_total      NUMERIC(12,2) NOT NULL
);

-- ----------------------------------------------------------------------------
-- 6. Sales / POS, Held Bills & Returns
-- ----------------------------------------------------------------------------

CREATE TYPE sale_status AS ENUM ('held', 'completed', 'cancelled', 'partially_returned', 'returned');

CREATE TABLE sales (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id           UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    branch_id           UUID NOT NULL REFERENCES branches(id) ON DELETE CASCADE,
    invoice_no          VARCHAR(100) NOT NULL,
    customer_id         UUID REFERENCES customers(id),
    family_member_id    UUID REFERENCES customer_family_members(id),
    doctor_id           UUID REFERENCES doctors(id),
    status              sale_status NOT NULL DEFAULT 'completed',
    source              VARCHAR(20) NOT NULL DEFAULT 'pos',
    completed_at        TIMESTAMPTZ,
    subtotal            NUMERIC(12,2) NOT NULL DEFAULT 0,
    discount_total      NUMERIC(12,2) NOT NULL DEFAULT 0,
    tax_total           NUMERIC(12,2) NOT NULL DEFAULT 0,
    grand_total         NUMERIC(12,2) NOT NULL DEFAULT 0,
    paid_amount         NUMERIC(12,2) NOT NULL DEFAULT 0,
    due_amount          NUMERIC(12,2) NOT NULL DEFAULT 0,
    custom_fields       JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_by          UUID REFERENCES users(id),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, branch_id, invoice_no)
);
CREATE INDEX idx_sales_tenant_date ON sales (tenant_id, branch_id, created_at DESC);
CREATE INDEX idx_sales_held ON sales (tenant_id, branch_id) WHERE status = 'held';
CREATE INDEX idx_sales_custom_fields ON sales USING GIN (custom_fields jsonb_path_ops);

CREATE INDEX idx_sales_customer ON sales (tenant_id, customer_id, completed_at);

CREATE TABLE sale_items (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    sale_id         UUID NOT NULL REFERENCES sales(id) ON DELETE CASCADE,
    item_id         UUID REFERENCES items(id),
    batch_id        UUID REFERENCES item_batches(id),
    service_name    VARCHAR(255),
    unit_cost       NUMERIC(12,2) CHECK (unit_cost >= 0),
    CONSTRAINT ck_sale_line_kind CHECK ((service_name IS NULL AND item_id IS NOT NULL AND batch_id IS NOT NULL) OR (service_name IS NOT NULL AND item_id IS NULL AND batch_id IS NULL AND unit_cost IS NOT NULL)),
    qty             INTEGER NOT NULL CHECK (qty > 0),
    returned_qty    INTEGER NOT NULL DEFAULT 0,
    unit_price      NUMERIC(12,2) NOT NULL,
    discount_amount NUMERIC(12,2) NOT NULL DEFAULT 0,
    tax_rate        NUMERIC(5,2) NOT NULL DEFAULT 0,
    tax_amount      NUMERIC(12,2) NOT NULL DEFAULT 0,
    line_total      NUMERIC(12,2) NOT NULL
);

-- ----------------------------------------------------------------------------
-- 7. Payments, Creditor/Debtor Ledger & Audit Trail
-- ----------------------------------------------------------------------------

CREATE TYPE payment_mode AS ENUM ('cash', 'upi', 'card', 'bank_transfer', 'credit');
CREATE TYPE payment_direction AS ENUM ('inflow', 'outflow');

CREATE TABLE payments (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    branch_id       UUID NOT NULL REFERENCES branches(id) ON DELETE CASCADE,
    direction       payment_direction NOT NULL,
    mode            payment_mode NOT NULL,
    amount          NUMERIC(12,2) NOT NULL CHECK (amount > 0),
    reference_type  VARCHAR(50) NOT NULL, -- 'sale', 'purchase', 'sale_return', 'supplier_due'
    reference_id    UUID NOT NULL,
    external_ref    VARCHAR(150),         -- UPI UTR / Card slip ref
    paid_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by      UUID REFERENCES users(id)
);
CREATE INDEX idx_payments_tenant_date ON payments (tenant_id, branch_id, paid_at DESC);

CREATE TABLE ledger_entries (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    branch_id       UUID NOT NULL REFERENCES branches(id) ON DELETE CASCADE,
    party_type      VARCHAR(20) NOT NULL CHECK (party_type IN ('customer', 'supplier')),
    party_id        UUID NOT NULL,
    debit           NUMERIC(12,2) NOT NULL DEFAULT 0,
    credit          NUMERIC(12,2) NOT NULL DEFAULT 0,
    reference_type  VARCHAR(50),
    reference_id    UUID,
    notes           TEXT,
    entry_date      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_ledger_party ON ledger_entries (tenant_id, party_type, party_id, entry_date DESC);

CREATE TABLE audit_logs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID REFERENCES tenants(id) ON DELETE CASCADE,
    platform_admin_id UUID REFERENCES platform_admins(id),
    user_id         UUID REFERENCES users(id),
    actor_type      VARCHAR(30) NOT NULL DEFAULT 'user', -- 'user', 'platform_admin', 'whatsapp_agent', 'bolti_voice_agent'
    action          VARCHAR(100) NOT NULL,
    entity_type     VARCHAR(50) NOT NULL,
    entity_id       UUID,
    old_values      JSONB,
    new_values      JSONB,
    ip_address      INET,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_audit_tenant_time ON audit_logs (tenant_id, created_at DESC);
CREATE UNIQUE INDEX idx_audit_whatsapp_receipt ON audit_logs (tenant_id, entity_id) WHERE action = 'whatsapp.inbound';

CREATE TABLE notifications (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    branch_id       UUID NOT NULL REFERENCES branches(id) ON DELETE CASCADE,
    kind            VARCHAR(30) NOT NULL,
    target_id       UUID NOT NULL,
    item_id         UUID,
    supplier_id     UUID,
    expiry_band     INTEGER,
    title           TEXT NOT NULL,
    detail          TEXT NOT NULL,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    read_by         JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_notifications_target UNIQUE (tenant_id, branch_id, kind, target_id)
);
CREATE INDEX idx_notifications_active ON notifications (tenant_id, branch_id, updated_at) WHERE is_active;

-- Central messaging
ALTER TABLE customers ADD CONSTRAINT uq_customer_network_ref UNIQUE (tenant_id, id);
-- Registered accounts remain invoice owners. A null pointer denotes a primary or independent account.
ALTER TABLE customers
    ADD COLUMN family_name varchar(255),
    ADD COLUMN family_primary_id uuid,
    ADD COLUMN family_version integer NOT NULL DEFAULT 0,
    ADD CONSTRAINT fk_customer_primary FOREIGN KEY (tenant_id, family_primary_id)
        REFERENCES customers (tenant_id, id),
    ADD CONSTRAINT ck_customer_not_self CHECK (family_primary_id <> id);
CREATE INDEX ix_customer_family_primary ON customers (tenant_id, family_primary_id);

CREATE INDEX ix_customer_phone_digits ON customers (tenant_id, regexp_replace(phone, '[^0-9]', '', 'g'));

CREATE TABLE message_delivery_events (
	id UUID DEFAULT gen_random_uuid() NOT NULL,
	key VARCHAR(64) NOT NULL,
	wamid VARCHAR(255) NOT NULL,
	event VARCHAR(32) NOT NULL,
	payload TEXT,
	status VARCHAR(20) DEFAULT 'queued' NOT NULL,
	attempts INTEGER DEFAULT '0' NOT NULL,
	due_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (key)
);

CREATE INDEX ix_message_delivery_events_wamid ON message_delivery_events (wamid);

CREATE INDEX ix_wa_events_due ON message_delivery_events (due_at) WHERE status = 'queued';

CREATE TABLE wa_endpoints (
	id VARCHAR(64) NOT NULL,
	encrypted_phone TEXT NOT NULL,
	stopped BOOLEAN DEFAULT false NOT NULL,
	active_link UUID,
	active_until TIMESTAMP WITH TIME ZONE,
	proposed_link UUID,
	proposed_until TIMESTAMP WITH TIME ZONE,
	last_in TIMESTAMP WITH TIME ZONE,
	last_prompt TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (id)
);

CREATE TABLE whatsapp_accounts (
	id INTEGER NOT NULL,
	phone_number_id VARCHAR(32) NOT NULL,
	waba_id VARCHAR(32) NOT NULL,
	display_phone VARCHAR(20) NOT NULL,
	encrypted_access_token TEXT NOT NULL,
	verify_token VARCHAR(64) NOT NULL,
	is_enabled BOOLEAN DEFAULT false NOT NULL,
	zone VARCHAR(64) NOT NULL,
	policy JSONB NOT NULL,
	verified_at TIMESTAMP WITH TIME ZONE,
	last_event TIMESTAMP WITH TIME ZONE,
	synced_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (id),
	CONSTRAINT one_platform_sender CHECK (id = 1)
);

CREATE TABLE whatsapp_rate_cards (
	id UUID DEFAULT gen_random_uuid() NOT NULL,
	market VARCHAR(8) NOT NULL,
	currency VARCHAR(3) NOT NULL,
	category VARCHAR(36) NOT NULL,
	effective DATE NOT NULL,
	tier INTEGER NOT NULL,
	price NUMERIC(16, 6) NOT NULL,
	tax NUMERIC(6, 3) NOT NULL,
	source TEXT NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (market, currency, category, effective, tier)
);

CREATE TABLE whatsapp_templates (
	id UUID DEFAULT gen_random_uuid() NOT NULL,
	waba VARCHAR(32) NOT NULL,
	name VARCHAR(128) NOT NULL,
	language VARCHAR(20) NOT NULL,
	category VARCHAR(36) NOT NULL,
	purpose VARCHAR(32),
	status VARCHAR(32) NOT NULL,
	body TEXT NOT NULL,
	usable BOOLEAN DEFAULT false NOT NULL,
	reviewed BOOLEAN DEFAULT false NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (waba, name, language)
);

CREATE TABLE customer_identities (
	id UUID DEFAULT gen_random_uuid() NOT NULL,
	endpoint VARCHAR(64),
	preferred UUID,
	proof VARCHAR(64),
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(endpoint) REFERENCES wa_endpoints (id),
	FOREIGN KEY(preferred) REFERENCES tenants (id) ON DELETE SET NULL,
	UNIQUE (proof)
);

CREATE INDEX ix_customer_identities_endpoint ON customer_identities (endpoint);

CREATE TABLE customer_pharmacy_links (
	id UUID DEFAULT gen_random_uuid() NOT NULL,
	tenant_id UUID NOT NULL,
	customer_id UUID NOT NULL,
	person_id UUID NOT NULL,
	verified_at TIMESTAMP WITH TIME ZONE,
	challenge VARCHAR(64),
	expires TIMESTAMP WITH TIME ZONE,
	paused BOOLEAN DEFAULT false NOT NULL,
	consent BOOLEAN DEFAULT false NOT NULL,
	preferences JSONB DEFAULT '{}'::jsonb NOT NULL,
	last_purchase TIMESTAMP WITH TIME ZONE,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (tenant_id, customer_id),
	UNIQUE (tenant_id, person_id),
	UNIQUE (tenant_id, id),
	FOREIGN KEY(tenant_id, customer_id) REFERENCES customers (tenant_id, id) ON DELETE CASCADE,
	FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE,
	FOREIGN KEY(person_id) REFERENCES customer_identities (id),
	UNIQUE (challenge)
);

CREATE INDEX ix_wa_person_links ON customer_pharmacy_links (person_id, verified_at);

CREATE TABLE customer_consents (
	id UUID DEFAULT gen_random_uuid() NOT NULL,
	tenant_id UUID NOT NULL,
	link_id UUID NOT NULL,
	actor UUID,
	action VARCHAR(48) NOT NULL,
	choices JSONB NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE,
	FOREIGN KEY(link_id) REFERENCES customer_pharmacy_links (id) ON DELETE CASCADE
);

CREATE INDEX ix_customer_consents_link_id ON customer_consents (link_id);

CREATE TABLE wa_privacy_requests (
	id UUID DEFAULT gen_random_uuid() NOT NULL,
	tenant_id UUID NOT NULL,
	link_id UUID NOT NULL,
	kind VARCHAR(32) NOT NULL,
	status VARCHAR(20) DEFAULT 'pending' NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	resolved_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (id),
	FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE,
	FOREIGN KEY(link_id) REFERENCES customer_pharmacy_links (id) ON DELETE CASCADE
);

CREATE TABLE whatsapp_conversations (
	id UUID DEFAULT gen_random_uuid() NOT NULL,
	tenant_id UUID NOT NULL,
	link_id UUID NOT NULL,
	status VARCHAR(16) DEFAULT 'open' NOT NULL,
	assigned_to UUID,
	last_in TIMESTAMP WITH TIME ZONE,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(tenant_id, link_id) REFERENCES customer_pharmacy_links (tenant_id, id) ON DELETE CASCADE,
	UNIQUE (tenant_id, id),
	UNIQUE (tenant_id, link_id),
	FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE,
	FOREIGN KEY(assigned_to) REFERENCES users (id) ON DELETE SET NULL
);

CREATE INDEX ix_wa_inbox ON whatsapp_conversations (tenant_id, status, updated_at);

CREATE TABLE whatsapp_messages (
	id UUID DEFAULT gen_random_uuid() NOT NULL,
	tenant_id UUID,
	conversation_id UUID,
	customer_id UUID,
	endpoint VARCHAR(64) NOT NULL,
	phone_number_id VARCHAR(32) NOT NULL,
	wamid VARCHAR(255),
	dedupe VARCHAR(128) NOT NULL,
	direction VARCHAR(4) NOT NULL,
	status VARCHAR(24) NOT NULL,
	purpose VARCHAR(32) NOT NULL,
	category VARCHAR(36) NOT NULL,
	content TEXT,
	template_id UUID,
	actor UUID,
	sale_id UUID,
	due_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	attempts INTEGER DEFAULT '0' NOT NULL,
	priority INTEGER DEFAULT '5' NOT NULL,
	decision VARCHAR(120),
	sent_at TIMESTAMP WITH TIME ZONE,
	delivered_at TIMESTAMP WITH TIME ZONE,
	pricing_type VARCHAR(64),
	billable BOOLEAN,
	free_tier BOOLEAN,
	rate_id UUID,
	rate NUMERIC(16, 6),
	estimate NUMERIC(16, 6),
	estimated_tax NUMERIC(16, 6),
	actual NUMERIC(16, 6),
	actual_tax NUMERIC(16, 6),
	invoice VARCHAR(128),
	market VARCHAR(8) DEFAULT 'IN' NOT NULL,
	currency VARCHAR(3) DEFAULT 'INR' NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(tenant_id, conversation_id) REFERENCES whatsapp_conversations (tenant_id, id) ON DELETE CASCADE,
	FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE,
	FOREIGN KEY(customer_id) REFERENCES customers (id) ON DELETE SET NULL,
	UNIQUE (wamid),
	UNIQUE (dedupe),
	FOREIGN KEY(template_id) REFERENCES whatsapp_templates (id),
	FOREIGN KEY(actor) REFERENCES users (id) ON DELETE SET NULL,
	FOREIGN KEY(sale_id) REFERENCES sales (id) ON DELETE SET NULL,
	FOREIGN KEY(rate_id) REFERENCES whatsapp_rate_cards (id)
);

CREATE INDEX ix_wa_activity ON whatsapp_messages (tenant_id, created_at);

CREATE INDEX ix_wa_contact ON whatsapp_messages (endpoint, created_at);

CREATE INDEX ix_wa_schedule ON whatsapp_messages (due_at, priority) WHERE status = 'queued';

CREATE INDEX ix_wa_thread ON whatsapp_messages (tenant_id, conversation_id, created_at);

CREATE INDEX ix_wa_usage ON whatsapp_messages (phone_number_id, delivered_at, category);

CREATE INDEX ix_wa_customer_sent ON whatsapp_messages (tenant_id, customer_id, sent_at);
CREATE INDEX ix_wa_delivery_period ON whatsapp_messages (coalesce(delivered_at, created_at));


-- Family business controls within a tenant
ALTER TABLE branches ADD CONSTRAINT uq_branch_tenant_id UNIQUE (tenant_id,id);
ALTER TABLE users ADD CONSTRAINT uq_user_tenant_id UNIQUE (tenant_id,id);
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
