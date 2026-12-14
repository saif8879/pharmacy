"""Global control plane and pharmacy-scoped communication records."""
from sqlalchemy import (
    Boolean, CheckConstraint, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer,
    Numeric, String, Text, UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import mapped_column as col

from app.models import Base


def key():
    return col(UUID, primary_key=True, server_default=text("gen_random_uuid()"))


def tenant(optional=False):
    return col(UUID, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=optional)


def stamp():
    return col(DateTime(timezone=True), nullable=False, server_default=text("now()"))


def flag(default=False):
    return col(Boolean, nullable=False, server_default=text("true" if default else "false"))


class Account(Base):
    __tablename__ = "whatsapp_accounts"
    __table_args__ = (CheckConstraint("id = 1", name="one_platform_sender"),)
    id = col(Integer, primary_key=True, autoincrement=False)
    phone_number_id = col(String(32), nullable=False)
    waba_id = col(String(32), nullable=False)
    display_phone = col(String(20), nullable=False)
    encrypted_access_token = col(Text, nullable=False)
    verify_token = col(String(64), nullable=False)
    is_enabled = flag()
    zone = col(String(64), nullable=False)
    policy = col(JSONB, nullable=False)
    verified_at = col(DateTime(timezone=True))
    last_event = col(DateTime(timezone=True))
    synced_at = col(DateTime(timezone=True))


class Endpoint(Base):
    """Phone possession is not proof that two people are the same person."""
    __tablename__ = "wa_endpoints"
    id = col(String(64), primary_key=True)
    encrypted_phone = col(Text, nullable=False)
    stopped = flag()
    active_link = col(UUID)
    active_until = col(DateTime(timezone=True))
    proposed_link = col(UUID)
    proposed_until = col(DateTime(timezone=True))
    last_in = col(DateTime(timezone=True))
    last_prompt = col(DateTime(timezone=True))


class Person(Base):
    __tablename__ = "customer_identities"
    id = key()
    endpoint = col(String(64), ForeignKey("wa_endpoints.id"), index=True)
    preferred = col(UUID, ForeignKey("tenants.id", ondelete="SET NULL"))
    proof = col(String(64), unique=True)
    created_at = stamp()


class Link(Base):
    __tablename__ = "customer_pharmacy_links"
    __table_args__ = (
        UniqueConstraint("tenant_id", "customer_id"),
        UniqueConstraint("tenant_id", "person_id"),
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"], ondelete="CASCADE"),
        Index("ix_wa_person_links", "person_id", "verified_at"),
    )
    id = key()
    tenant_id = tenant()
    customer_id = col(UUID, nullable=False)
    person_id = col(UUID, ForeignKey("customer_identities.id"), nullable=False)
    verified_at = col(DateTime(timezone=True))
    challenge = col(String(64), unique=True)
    expires = col(DateTime(timezone=True))
    paused = flag()
    consent = flag()
    preferences = col(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    last_purchase = col(DateTime(timezone=True))
    created_at = stamp()


class Consent(Base):
    __tablename__ = "customer_consents"
    id = key()
    tenant_id = tenant()
    link_id = col(UUID, ForeignKey("customer_pharmacy_links.id", ondelete="CASCADE"), nullable=False, index=True)
    actor = col(UUID)
    action = col(String(48), nullable=False)
    choices = col(JSONB, nullable=False)
    created_at = stamp()


class Conversation(Base):
    __tablename__ = "whatsapp_conversations"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "link_id"], ["customer_pharmacy_links.tenant_id", "customer_pharmacy_links.id"], ondelete="CASCADE"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "link_id"),
        Index("ix_wa_inbox", "tenant_id", "status", "updated_at"),
    )
    id = key()
    tenant_id = tenant()
    link_id = col(UUID, nullable=False)
    status = col(String(16), nullable=False, server_default="open")
    assigned_to = col(UUID, ForeignKey("users.id", ondelete="SET NULL"))
    last_in = col(DateTime(timezone=True))
    updated_at = stamp()


class Template(Base):
    __tablename__ = "whatsapp_templates"
    __table_args__ = (UniqueConstraint("waba", "name", "language"),)
    id = key()
    waba = col(String(32), nullable=False)
    name = col(String(128), nullable=False)
    language = col(String(20), nullable=False)
    category = col(String(36), nullable=False)
    purpose = col(String(32))
    status = col(String(32), nullable=False)
    body = col(Text, nullable=False)
    usable = flag()
    reviewed = flag()


class Message(Base):
    """A transactional outbox row is also the allocation ledger for one message."""
    __tablename__ = "whatsapp_messages"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "conversation_id"], ["whatsapp_conversations.tenant_id", "whatsapp_conversations.id"], ondelete="CASCADE"),
        Index("ix_wa_thread", "tenant_id", "conversation_id", "created_at"),
        Index("ix_wa_schedule", "due_at", "priority", postgresql_where=text("status = 'queued'")),
        Index("ix_wa_usage", "phone_number_id", "delivered_at", "category"),
        Index("ix_wa_activity", "tenant_id", "created_at"),
        Index("ix_wa_contact", "endpoint", "created_at"),
        Index("ix_wa_customer_sent", "tenant_id", "customer_id", "sent_at"),
        Index("ix_wa_delivery_period", text("coalesce(delivered_at, created_at)")),
    )
    id = key()
    tenant_id = tenant(True)
    conversation_id = col(UUID)
    customer_id = col(UUID, ForeignKey("customers.id", ondelete="SET NULL"))
    endpoint = col(String(64), nullable=False)
    phone_number_id = col(String(32), nullable=False)
    wamid = col(String(255), unique=True)
    dedupe = col(String(128), unique=True, nullable=False)
    direction = col(String(4), nullable=False)
    status = col(String(24), nullable=False)
    purpose = col(String(32), nullable=False)
    category = col(String(36), nullable=False)
    content = col(Text)
    template_id = col(UUID, ForeignKey("whatsapp_templates.id"))
    actor = col(UUID, ForeignKey("users.id", ondelete="SET NULL"))
    sale_id = col(UUID, ForeignKey("sales.id", ondelete="SET NULL"))
    due_at = stamp()
    created_at = stamp()
    attempts = col(Integer, nullable=False, server_default="0")
    priority = col(Integer, nullable=False, server_default="5")
    decision = col(String(120))
    sent_at = col(DateTime(timezone=True))
    delivered_at = col(DateTime(timezone=True))
    pricing_type = col(String(64))
    billable = col(Boolean)
    free_tier = col(Boolean)
    rate_id = col(UUID, ForeignKey("whatsapp_rate_cards.id"))
    rate = col(Numeric(16, 6))
    estimate = col(Numeric(16, 6))
    estimated_tax = col(Numeric(16, 6))
    actual = col(Numeric(16, 6))
    actual_tax = col(Numeric(16, 6))
    invoice = col(String(128))
    market = col(String(8), nullable=False, server_default="IN")
    currency = col(String(3), nullable=False, server_default="INR")


class Event(Base):
    """Signed, deduplicated inbound and delivery jobs. No plaintext payloads."""
    __tablename__ = "message_delivery_events"
    __table_args__ = (Index("ix_wa_events_due", "due_at", postgresql_where=text("status = 'queued'")),)
    id = key()
    key = col(String(64), nullable=False, unique=True)
    wamid = col(String(255), nullable=False, index=True)
    event = col(String(32), nullable=False)
    payload = col(Text)
    status = col(String(20), nullable=False, server_default="queued")
    attempts = col(Integer, nullable=False, server_default="0")
    due_at = stamp()
    created_at = stamp()


class Rate(Base):
    __tablename__ = "whatsapp_rate_cards"
    __table_args__ = (UniqueConstraint("market", "currency", "category", "effective", "tier"),)
    id = key()
    market = col(String(8), nullable=False)
    currency = col(String(3), nullable=False)
    category = col(String(36), nullable=False)
    effective = col(Date, nullable=False)
    tier = col(Integer, nullable=False)
    price = col(Numeric(16, 6), nullable=False)
    tax = col(Numeric(6, 3), nullable=False)
    source = col(Text, nullable=False)
    updated_at = stamp()


class PrivacyRequest(Base):
    __tablename__ = "wa_privacy_requests"
    id = key()
    tenant_id = tenant()
    link_id = col(UUID, ForeignKey("customer_pharmacy_links.id", ondelete="CASCADE"), nullable=False)
    kind = col(String(32), nullable=False)
    status = col(String(20), nullable=False, server_default="pending")
    created_at = stamp()
    resolved_at = col(DateTime(timezone=True))
