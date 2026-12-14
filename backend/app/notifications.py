import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from redis.exceptions import RedisError
from sqlalchemy import func, select

from app.dependencies import Context, Repository
from app.masters import PageLimit, PageOffset
from app.models import Item, ItemBatch, Notification, Purchase, Supplier, Tenant
from app.report_data import tenant_zone
from app.transactions import branch_id_for, commit, lock_branch

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])
PAYABLE_ROLES = {"owner_admin", "purchase_manager", "accountant"}
CHECK_INTERVAL = 60


def term_days(value):
    terms = (value or "").strip().lower()
    if terms in {"cod", "due on receipt", "cash on delivery"}:
        return 0
    match = re.fullmatch(r"(?:net\s*[- ]?\s*)?(\d{1,3})(?:\s*days?)?", terms)
    return int(match[1]) if match else 30


async def stock_alerts(repo, branch, today):
    stock = repo.select(ItemBatch).where(ItemBatch.branch_id == branch).with_only_columns(
        ItemBatch.item_id, func.sum(ItemBatch.qty_on_hand).label("quantity"),
    ).group_by(ItemBatch.item_id).subquery()
    quantity = func.coalesce(stock.c.quantity, 0)
    items = repo.select(Item).where(Item.is_active.is_(True))
    low = await repo.session.execute(items.outerjoin(stock, stock.c.item_id == Item.id).where(
        quantity <= Item.reorder_level,
    ).with_only_columns(Item.id, Item.brand_name, Item.reorder_level, quantity))
    for item_id, brand, level, remaining in low:
        yield dict(kind="low_stock", target_id=item_id, item_id=item_id, title=f"Low stock · {brand}",
                   detail=f"{remaining} units in stock · reorder level {level}")

    active_items = items.with_only_columns(Item.id, Item.brand_name).subquery()
    expiring = await repo.session.execute(repo.select(ItemBatch).where(
        ItemBatch.branch_id == branch, ItemBatch.qty_on_hand > 0,
        ItemBatch.expiry_date.between(today, today + timedelta(days=90)),
    ).join(active_items, active_items.c.id == ItemBatch.item_id).add_columns(active_items.c.brand_name))
    for batch, brand in expiring:
        days = (batch.expiry_date - today).days
        band = next(threshold for threshold in (30, 60, 90) if days <= threshold)
        yield dict(kind="near_expiry", target_id=batch.id, item_id=batch.item_id, expiry_band=band,
                   title=f"Expiry within {band} days · {brand}",
                   detail=f"{batch.batch_no} · {batch.expiry_date:%d %b %Y} · {batch.qty_on_hand} units")


async def payable_alerts(repo, branch, today):
    suppliers = repo.select(Supplier).with_only_columns(Supplier.id, Supplier.name, Supplier.payment_terms).subquery()
    unpaid = await repo.session.execute(repo.select(Purchase).where(
        Purchase.branch_id == branch, Purchase.status == "completed", Purchase.due_amount > 0,
        Purchase.invoice_date < today,
    ).join(suppliers, suppliers.c.id == Purchase.supplier_id).add_columns(suppliers.c.name, suppliers.c.payment_terms))
    for purchase, name, terms in unpaid:
        due_date = purchase.invoice_date + timedelta(days=term_days(terms))
        if due_date < today:
            yield dict(kind="overdue_payable", target_id=purchase.id, supplier_id=purchase.supplier_id,
                       title=f"Overdue payable · {name}",
                       detail=f"{purchase.invoice_no} · ₹{purchase.due_amount:,.2f} due {due_date:%d %b %Y}")


async def check_alerts(repo, actor):
    branch = await lock_branch(repo, actor)
    tenant = await repo.get(Tenant, repo.tenant_id)
    now = datetime.now(UTC)
    today = now.astimezone(tenant_zone(tenant)).date()
    existing = {
        (row.kind, row.target_id): row for row in await repo.session.scalars(
            repo.select(Notification).where(Notification.branch_id == branch, Notification.kind.not_in(("wa_review", "wa_refill", "wa_credit", "wa_delivery"))).with_for_update(),
        )
    }
    candidates = [alert async for alert in stock_alerts(repo, branch, today)]
    candidates.extend([alert async for alert in payable_alerts(repo, branch, today)])
    for candidate in candidates:
        current = existing.pop((candidate["kind"], candidate["target_id"]), None)
        if current is None:
            repo.add(Notification(branch_id=branch, **candidate))
        elif not current.is_active or current.expiry_band != candidate.get("expiry_band"):
            current.is_active = True
            current.read_by = []
            current.updated_at = now
            for key, value in candidate.items():
                setattr(current, key, value)
        else:
            current.title = candidate["title"]
            current.detail = candidate["detail"]
    for current in existing.values():
        if current.is_active:
            current.is_active = False
            current.updated_at = now
    await commit(repo)


def visible(repo, branch, role):
    query = repo.select(Notification).where(Notification.branch_id == branch, Notification.is_active.is_(True))
    if role not in ("owner_admin", "pharmacist"):
        query = query.where(Notification.kind.not_in(("wa_review", "wa_refill", "wa_credit", "wa_delivery")))
    query = query.where(Notification.updated_at <= datetime.now(UTC))
    if role not in PAYABLE_ROLES:
        query = query.where(Notification.kind != "overdue_payable")
    return query


def alert_data(row, context):
    if row.kind in ("wa_review", "wa_refill", "wa_credit", "wa_delivery"):
        href = f"/customers?id={row.target_id}"
    elif row.kind == "overdue_payable":
        href = (f"/suppliers?id={row.supplier_id}" if context.role == "accountant"
                else f"/purchases?view=history&id={row.target_id}")
    else:
        view = "low" if row.kind == "low_stock" else "expiry"
        href = f"/inventory?view={view}&id={row.item_id}"
    return {
        "id": row.id, "kind": row.kind, "title": row.title, "detail": row.detail,
        "read": str(context.user_id) in row.read_by, "href": href, "created_at": row.updated_at,
    }


@router.get("")
async def notifications(
    request: Request, context: Context, repo: Repository, limit: PageLimit = 25, offset: PageOffset = 0,
):
    branch = await branch_id_for(repo, context)
    if not (context.support_mode or context.subscription_expired):
        try:
            check = await request.app.state.redis.set(
                f"notifications:check:{repo.tenant_id}:{branch}", "1", ex=CHECK_INTERVAL, nx=True,
            )
        except RedisError:
            check = True
        if check:
            await check_alerts(repo, context)
    query = visible(repo, branch, None if context.support_mode else context.role)
    total = await repo.session.scalar(select(func.count()).select_from(query.subquery()))
    unread = await repo.session.scalar(select(func.count()).select_from(
        query.where(~Notification.read_by.contains([str(context.user_id)])).subquery(),
    ))
    rows = await repo.session.scalars(query.order_by(
        Notification.read_by.contains([str(context.user_id)]), Notification.updated_at.desc(), Notification.id,
    ).limit(limit).offset(offset))
    return {"items": [alert_data(row, context) for row in rows], "unread_count": unread, "total": total,
            "limit": limit, "offset": offset}


@router.post("/check", status_code=204)
async def run_check(context: Context, repo: Repository):
    await check_alerts(repo, context)
    return Response(status_code=204)


@router.patch("/{notification_id}/read")
async def mark_read(notification_id: UUID, context: Context, repo: Repository):
    branch = await branch_id_for(repo, context)
    row = await repo.session.scalar(visible(repo, branch, None if context.support_mode else context.role).where(
        Notification.id == notification_id,
    ).with_for_update())
    if row is None:
        raise HTTPException(404, "Notification not found")
    reader = str(context.user_id)
    if reader not in row.read_by:
        row.read_by = [*row.read_by, reader]
        await commit(repo)
    return alert_data(row, context)
