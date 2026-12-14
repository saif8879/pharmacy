"""Central account, customer verification, inbox, event queue and allocation ledger."""
from alembic import op

revision = "0008_central_messaging"
down_revision = "0007_customer_accounts"
branch_labels = None
depends_on = None

DDL = """
ALTER TABLE customers ADD CONSTRAINT uq_customer_network_ref UNIQUE (tenant_id, id);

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
"""


def upgrade():
    for statement in DDL.split(";"):
        if statement.strip():
            op.execute(statement)


def downgrade():
    op.drop_table("whatsapp_messages")
    op.drop_table("whatsapp_conversations")
    op.drop_table("wa_privacy_requests")
    op.drop_table("customer_consents")
    op.drop_table("customer_pharmacy_links")
    op.drop_table("customer_identities")
    op.drop_table("whatsapp_templates")
    op.drop_table("whatsapp_rate_cards")
    op.drop_table("whatsapp_accounts")
    op.drop_table("wa_endpoints")
    op.drop_table("message_delivery_events")
    op.drop_index("ix_customer_phone_digits", table_name="customers")
    op.drop_constraint("uq_customer_network_ref", "customers", type_="unique")
