"""Shared identity, consent and transactional outbox operations."""
import hmac
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.features import tenant_features
from app.models import Customer, Notification, Tenant
from app.subscriptions import effective_subscription_status
from app.wa_models import Account, Consent, Conversation, Endpoint, Link, Message, Person, Template
from app.whatsapp_client import WhatsAppUnavailable, cipher, token_digest


def now():
    return datetime.now(UTC)


def phone(value):
    if not value or not re.fullmatch(r"\+?[\d ().-]+", value.strip(), re.ASCII):
        return None
    digits = re.sub("[^0-9]", "", value)
    if re.fullmatch("[6-9][0-9]{9}", digits) and not value.strip().startswith("+"):
        digits = "91" + digits
    return digits if re.fullmatch("[1-9][0-9]{7,14}", digits) else None


def digest(settings, value):
    return hmac.digest(settings.encryption_key.get_secret_value().encode(), value.encode(), "sha256").hex()


def seal(settings, text):
    return cipher(settings).encrypt(text.encode()).decode()


def unseal(settings, text):
    return cipher(settings).decrypt(text.encode()).decode()


def eligible(tenant):
    return tenant and tenant.is_active and tenant_features(tenant)["whatsapp_enabled"] and effective_subscription_status(tenant) != "expired"


async def find_link(repo, customer_id):
    return await repo.session.scalar(repo.select(Link).where(Link.customer_id == customer_id))


async def ensure_link(repo, customer):
    # Callers take the tenant writer lock. Never merge on name or phone alone.
    link = await find_link(repo, customer.id)
    if link:
        return link
    person = Person(id=uuid4(), preferred=repo.tenant_id)
    repo.session.add(person)
    await repo.session.flush()
    link = Link(id=uuid4(), customer_id=customer.id, person_id=person.id, preferences={},
                consent=False, paused=False)
    repo.add(link)
    await repo.session.flush()
    return link


def consent(repo, link, action, actor=None):
    repo.add(Consent(link_id=link.id, action=action, actor=actor,
                     choices={"granted": link.consent, "paused": link.paused, **link.preferences}))


async def detach(repo, link, actor, action):
    person = await repo.session.get(Person, link.person_id)
    if person.endpoint:
        endpoint = await repo.session.get(Endpoint, person.endpoint, with_for_update=True)
        if endpoint.active_link == link.id:
            endpoint.active_link = None
        if person.preferred == repo.tenant_id:
            person.preferred = None
    link.consent = False
    link.verified_at = link.challenge = link.expires = None
    link.preferences = {}
    link.paused = True
    consent(repo, link, action, actor)
    # A new phone holder must never inherit a verified identity or conversation.
    previous = await repo.session.scalar(repo.select(Conversation).where(Conversation.link_id == link.id))
    if previous:
        previous.status = "closed"
        previous.last_in = previous.assigned_to = None
        for row in await repo.session.scalars(repo.select(Message).where(Message.conversation_id == previous.id)):
            row.content = None
            if row.status == "queued":
                row.status, row.decision = "blocked", action
    replacement = Person(id=uuid4(), preferred=repo.tenant_id)
    repo.session.add(replacement)
    await repo.session.flush()
    link.person_id = replacement.id
    await repo.session.flush()
    # Only the global identity registry is consulted here. Preserve other
    # pharmacies' links and never remove an opt-out suppression key.
    if not await repo.session.scalar(select(Link.id).where(Link.person_id == person.id).limit(1)):
        await repo.session.delete(person)
        await repo.session.flush()
        if person.endpoint and not await repo.session.scalar(
            select(Person.id).where(Person.endpoint == person.endpoint).limit(1)
        ):
            from sqlalchemy import update
            await repo.session.execute(update(Message).where(
                Message.endpoint == person.endpoint, Message.tenant_id.is_(None)
            ).values(content=None))
            await repo.session.execute(update(Message).where(
                Message.endpoint == person.endpoint, Message.tenant_id.is_(None), Message.status == "queued"
            ).values(status="blocked", decision=action))
            if endpoint.stopped:
                endpoint.encrypted_phone = ""
            else:
                await repo.session.delete(endpoint)


async def thread(repo, link):
    await repo.session.execute(insert(Conversation).values(
        tenant_id=repo.tenant_id, link_id=link.id, status="closed",
    ).on_conflict_do_nothing(index_elements=["tenant_id", "link_id"]))
    return await repo.session.scalar(repo.select(Conversation).where(Conversation.link_id == link.id).with_for_update())


async def enqueue(session, account, endpoint, *, key, purpose, settings, text=None, repo=None,
                  conversation=None, link=None, template=None, actor=None, due=None, sale=None, priority=5):
    values = dict(id=uuid4(), phone_number_id=account.phone_number_id, endpoint=endpoint.id,
                  direction="out", status="queued", purpose=purpose, category=template.category if template else "service",
                  dedupe=token_digest(key), content=seal(settings, text) if text else None,
                  template_id=template.id if template else None, actor=actor, priority=priority, due_at=due or func.now(),
                  tenant_id=repo.tenant_id if repo else None, conversation_id=conversation.id if conversation else None,
                  customer_id=link.customer_id if link else None, sale_id=sale.id if sale else None)
    return await session.scalar(insert(Message).values(**values).on_conflict_do_nothing(
        index_elements=["dedupe"]).returning(Message.id))


async def in_app(repo, branch_id, target_id, title, kind="wa_review"):
    await repo.session.execute(insert(Notification).values(
        tenant_id=repo.tenant_id, branch_id=branch_id, target_id=target_id, kind=kind,
        title=title, detail="Review in the authenticated customer workspace.",
    ).on_conflict_do_update(constraint="uq_notifications_target", set_={
        "read_by": [], "is_active": True, "updated_at": now(), "title": title,
    }))


async def sale_event(repo, sale, settings, purpose="receipt", event_id=None, scheduled=None):
    if not sale.customer_id:
        return
    customer = await repo.get(Customer, sale.customer_id)
    link = await ensure_link(repo, customer)
    if purpose == "receipt" and sale.completed_at and (not link.last_purchase or link.last_purchase < sale.completed_at):
        link.last_purchase = sale.completed_at
    if not link.verified_at or not link.consent or link.paused or not link.preferences.get(purpose):
        return
    account = await repo.session.get(Account, 1)
    if not connected(account) or not eligible(await repo.get(Tenant, repo.tenant_id)) or purpose not in account.policy["purposes"]:
        return
    try:
        cipher(settings)
    except WhatsAppUnavailable:
        await in_app(repo, sale.branch_id, sale.customer_id, "Customer notification needs review", kind="wa_delivery")
        return
    template = await repo.session.scalar(select(Template).where(
        Template.waba == account.waba_id, Template.reviewed, Template.purpose == purpose,
        Template.status == "APPROVED").order_by(Template.id).limit(1))
    person = await repo.session.get(Person, link.person_id)
    endpoint = await repo.session.get(Endpoint, person.endpoint)
    if not template or endpoint.stopped:
        await in_app(repo, sale.branch_id, sale.customer_id, "Customer notification needs review", kind="wa_delivery")
        return
    conversation = await thread(repo, link)
    return await enqueue(repo.session, account, endpoint, key=f"{purpose}:{event_id or sale.id}", purpose=purpose,
                  repo=repo, link=link, conversation=conversation, template=template, settings=settings, sale=sale, text=template.body,
                  due=scheduled or now() + timedelta(minutes=link.preferences.get("delay_minutes", 0)))


def connected(account):
    return bool(account and account.is_enabled and account.verified_at and account.synced_at
                and now() - account.synced_at <= timedelta(days=1))


def window_open(date):
    return bool(date and now() - timedelta(hours=24) < date <= now())


# Free text is deliberately constrained to administrative language. Product,
# health, financial and promotional content never enters the outbound payload.
SERVICE_WORDS = frozenset("""
hello hi welcome thanks thank you for contacting us our team we are is am I will can could may
help assist your with request have received message working on this looking into it please wait
a moment get back to soon shortly call visit the store pharmacy counter during opening hours
today tomorrow open closed from until at morning evening monday tuesday wednesday thursday friday
saturday sunday yes no sorry delay inconvenience support available unavailable now happy good day
again bye take care contact here speak representative agent staff member update an issue resolved
how what do need more information about timings address location time before after pm and or
namaste dhanyavaad aap ki hai hum kar rahe hain kripya karein sampark dukaan khuli band baje tak
""".lower().split())


REDIRECT = "Please contact our team at the pharmacy counter."


async def restricted_question(repo, conversation):
    # Meta timestamps have one-second resolution. If messages tie, prefer review.
    if not conversation.last_in:
        return False
    return bool(await repo.session.scalar(repo.select(Message).where(
        Message.conversation_id == conversation.id, Message.direction == "in",
        Message.created_at == conversation.last_in, Message.decision == "internal_only",
    ).with_only_columns(Message.id).limit(1)))


def safe_service(text):
    return bool(text.strip()) and len(text) <= 500 and bool(re.fullmatch(r"[A-Za-z ,.?!]+", text)) and (
        bool(re.findall("[a-z]+", text.lower())) and set(re.findall("[a-z]+", text.lower())) <= SERVICE_WORDS
    )


def safe_template(text, purpose):
    # Closed vocabulary even for provider-approved templates. Never accept
    # free-form account details, URLs, clinical terms or template variables.
    extra = {
        "service": set(),
        "receipt": {"receipt", "ready", "view", "in", "app", "secure", "has", "been", "issued"},
        "payment": {"payment", "recorded", "has", "been", "in", "app", "secure"},
        "payment_due": {"payment", "pending", "due", "reminder", "check", "in", "app", "secure"},
    }
    words = set(re.findall("[a-z]+", text.lower()))
    return bool(purpose in extra and words and len(text) <= 500
                and re.fullmatch(r"[A-Za-z ,.?!]+", text)
                and words <= SERVICE_WORDS | extra[purpose]
                and classify(text) in {"service", "unclassified"})


def classify(text):
    value = text.lower()
    for category, words in {
        "commerce": ("order", "availability", "buy", "sell", "checkout", "stock", "discount", "offer"),
        "prescription": ("rx", "prescription", "refill", "dose", "dosage", "schedule h"),
        "otc": ("otc", "over the counter"),
        "health": ("medicine", "medical", "drug", "tablet", "diagnosis", "symptoms"),
    }.items():
        if any(word in value for word in words):
            return category
    return "service" if safe_service(value) else "unclassified"
