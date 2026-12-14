from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text

from app.wa_models import Message, Rate

CATEGORIES = {"service", "marketing", "authentication", "authentication-international", "utility"}
FREE = {"free_entry_point", "free_customer_service", "referral_conversion", "free_template"}


def month_start(instant, zone):
    return instant.astimezone(ZoneInfo(zone)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def service_free(pricing, previous):
    if pricing.get("type") in FREE or pricing.get("subtype") == "free_tier":
        return True
    if isinstance(pricing.get("billable"), bool):
        return not pricing["billable"]
    return pricing.get("type") != "regular" and previous < 1000


async def price(session, account, msg, pricing):
    # The provider's classification wins. Only invoice reconciliation writes actuals.
    category = pricing.get("category")
    if category in CATEGORIES:
        msg.category = category
    typ = pricing.get("type")
    if category == "referral_conversion":
        typ = "referral_conversion"
    if typ:
        msg.pricing_type = str(typ)[:64]
    if isinstance(pricing.get("billable"), bool):
        msg.billable = pricing["billable"]
    elif typ in FREE or pricing.get("subtype") == "free_tier":
        msg.billable = False
    elif typ == "regular":
        msg.billable = True
    if not msg.delivered_at:
        return
    msg.rate_id = msg.rate = msg.estimate = msg.estimated_tax = None
    msg.free_tier = False
    if msg.billable is False or (msg.billable is None and msg.pricing_type in FREE):
        msg.free_tier = msg.category == "service" and msg.pricing_type not in {"free_entry_point", "referral_conversion"}
        msg.estimate = msg.estimated_tax = Decimal(0)
        return
    day = msg.delivered_at.astimezone(ZoneInfo(account.zone)).date()
    cards = list(await session.scalars(select(Rate).where(
        Rate.market == msg.market, Rate.currency == msg.currency, Rate.category == msg.category,
        Rate.effective <= day,
    ).order_by(Rate.effective.desc(), Rate.tier.desc())))
    if cards:
        cards = [c for c in cards if c.effective == cards[0].effective]
    # Count only for unresolved service allowance or volume-tier selection.
    threshold = 1000 if msg.category == "service" and msg.billable is None else 0
    limit = max(threshold, cards[0].tier - 1 if cards else 0)
    previous = await prior_deliveries(session, account, msg, limit) if limit else 0
    if threshold and service_free({"type": msg.pricing_type}, previous):
        msg.free_tier = True
        msg.estimate = msg.estimated_tax = Decimal(0)
        return
    card = next((c for c in cards if c.tier <= previous + 1), None)
    if card:
        msg.rate_id, msg.rate, msg.estimate = card.id, card.price, card.price
        msg.estimated_tax = (card.price * card.tax / 100).quantize(Decimal(".000001"))


async def prior_deliveries(session, account, msg, limit):
    month = month_start(msg.delivered_at, account.zone)
    bucket = f"{msg.phone_number_id}:{month.date()}:{msg.category}"
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:bucket, 0))"), {"bucket": bucket})
    count = select(Message.id).where(
        Message.phone_number_id == msg.phone_number_id, Message.direction == "out",
        Message.category == msg.category, Message.delivered_at >= month,
        Message.delivered_at <= msg.delivered_at, Message.id != msg.id,
        Message.pricing_type.is_(None) | Message.pricing_type.not_in(["free_entry_point", "referral_conversion"]),
    )
    if msg.category != "service":
        count = count.where(Message.billable.is_not(False), Message.market == msg.market)
    return await session.scalar(select(func.count()).select_from(count.limit(limit).subquery()))


async def apply_status(session, account, event, data):
    match = Message.wamid == event.wamid
    try:
        callback = UUID(data["biz_opaque_callback_data"])
        match = match | ((Message.id == callback) & Message.wamid.is_(None))
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    msg = await session.scalar(select(Message).where(
        Message.direction == "out", Message.phone_number_id == account.phone_number_id, match,
    ).with_for_update())
    if not msg:
        raise LookupError("Unmatched message status")
    msg.wamid = event.wamid
    rank = {"sent": 1, "failed": 2, "delivered": 3, "read": 4}
    if rank[event.event] > rank.get(msg.status, 0):
        msg.status = event.event
    when = datetime.fromtimestamp(int(data["timestamp"]), UTC)
    changed = event.event in ("delivered", "read") and (not msg.delivered_at or when < msg.delivered_at)
    if changed:
        msg.delivered_at = when
    if event.event == "failed" and not msg.delivered_at:
        msg.decision = "provider_failed"
        return
    if changed or data.get("pricing"):
        await price(session, account, msg, data.get("pricing") or {})
