from datetime import UTC, date, datetime, time
from decimal import Decimal, ROUND_HALF_UP
from uuid import UUID

import httpx
from fastapi import HTTPException, Request
from redis.exceptions import RedisError
from sqlalchemy import func, select

from app.admin import commit as commit
from app.audit import record_audit_log
from app.dependencies import Repository, TenantContext, accessible_branches
from app.features import disabled_pharmacy
from app.masters import master_data
from app.medicine_index import StockSummary, item_document, searchable_item_keys, stock_summaries
from app.models import Branch, Item, ItemBatch, LedgerEntry, Payment, StockLedger, Tenant, User
from app.transaction_schemas import Tender

ZERO = Decimal("0.00")
MAX_MONEY = Decimal("9999999999.99")
MAX_QTY = 2147483647


def money(value: Decimal) -> Decimal:
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if not ZERO <= rounded <= MAX_MONEY:
        raise HTTPException(422, "Amount exceeds the supported range")
    return rounded


def prorate(total: Decimal, quantity: int, returned: int, requested: int) -> Decimal:
    return money(total * (returned + requested) / quantity) - money(total * returned / quantity)


async def branch_id_for(repo: Repository, actor: TenantContext, requested: UUID | None = None) -> UUID:
    branch_id = requested or actor.branch_id
    if branch_id is None:
        raise HTTPException(409, "An active branch is required")
    branch = await repo.session.scalar(accessible_branches(repo, actor.user).where(Branch.id == branch_id))
    if branch is None:
        raise HTTPException(403, "Branch access denied")
    return branch.id


async def lock_branch(repo: Repository, actor: TenantContext) -> UUID:
    # All writers acquire the tenant lock before any branch, document, or batch lock.
    role = actor.role
    tenant = await repo.get(Tenant, repo.tenant_id, lock=True)
    user = await repo.session.scalar(
        repo.select(User).where(User.id == actor.user_id).execution_options(populate_existing=True),
    )
    if tenant is not None and not tenant.is_active:
        raise disabled_pharmacy()
    if tenant is None or user is None or not user.is_active or user.role != role:
        raise HTTPException(403, "Current user permissions changed")
    branch_id = await branch_id_for(repo, actor)
    await repo.get(Branch, branch_id, lock=True)
    return branch_id


async def branch_document(repo: Repository, model, branch_id: UUID, id_: UUID, *, lock: bool = False):
    query = repo.select(model).where(model.id == id_, model.branch_id == branch_id)
    if lock:
        query = query.with_for_update()
    document = await repo.session.scalar(query)
    if document is None:
        raise HTTPException(404, "Document not found")
    return document


async def lock_batches(repo: Repository, branch_id: UUID, ids: set[UUID]) -> dict[UUID, ItemBatch]:
    query = repo.select(ItemBatch).where(
        ItemBatch.branch_id == branch_id, ItemBatch.id.in_(ids),
    ).order_by(ItemBatch.id).with_for_update().execution_options(populate_existing=True)
    batches = {batch.id: batch for batch in await repo.session.scalars(query)}
    if ids != batches.keys():
        raise HTTPException(404, "Batch not found in the active branch")
    return batches


def change_stock(
    repo: Repository, actor: TenantContext, batch: ItemBatch, movement: str, qty_change: int,
    *, reference_type: str, reference_id: UUID, reason: str | None = None,
) -> None:
    quantity = batch.qty_on_hand + qty_change
    if quantity < 0:
        raise HTTPException(400, "Insufficient batch stock")
    if quantity > MAX_QTY:
        raise HTTPException(422, "Batch quantity exceeds the supported range")
    batch.qty_on_hand = quantity
    batch.updated_at = datetime.now(UTC)
    repo.add(StockLedger(
        branch_id=batch.branch_id, item_id=batch.item_id, batch_id=batch.id,
        movement_type=movement, qty_change=qty_change, qty_after=quantity,
        reference_type=reference_type, reference_id=reference_id, reason=reason, created_by=actor.user_id,
    ))


def payment_total(payments: list[Tender]) -> Decimal:
    return money(sum((payment.amount for payment in payments if payment.mode != "credit"), ZERO))


def record_payments(repo, actor, branch_id, tenders, direction, reference_type, reference_id):
    rows = []
    for tender in tenders:
        if tender.mode == "credit":
            continue
        row = Payment(
            branch_id=branch_id, direction=direction, mode=tender.mode, amount=tender.amount,
            external_ref=tender.external_ref, reference_type=reference_type,
            reference_id=reference_id, created_by=actor.user_id,
        )
        repo.add(row)
        rows.append(row)
    return rows


def ledger(repo, branch_id, party_type, party_id, reference_type, reference_id, *, debit=ZERO, credit=ZERO):
    if party_id is not None and (debit or credit):
        repo.add(LedgerEntry(
            branch_id=branch_id, party_type=party_type, party_id=party_id,
            reference_type=reference_type, reference_id=reference_id, debit=debit, credit=credit,
        ))


async def record_transaction(repo, request, actor, document, *, entity, action, details=None, before=None,
                             actor_type="user"):
    await record_audit_log(
        repo, request, user_id=actor.user_id, actor_type=actor_type, action=action, entity_type=entity, entity_id=document.id,
        old_values=before, new_values={**master_data(document), **(details or {})},
    )


def kpi_cache_key(tenant_id: UUID, branch_id: UUID) -> str:
    return f"kpi:{tenant_id}:{branch_id}:today"


async def after_commit(request: Request, repo: Repository, branch_id: UUID, item_ids: set[UUID]) -> list[str]:
    warnings = []
    state = request.app.state
    try:
        await state.redis.delete(kpi_cache_key(repo.tenant_id, branch_id))
    except RedisError:
        warnings.append("kpi_cache_invalidation_failed")
    if not item_ids:
        return warnings
    # Read committed stock under the same writer lock to avoid publishing an older snapshot last.
    await repo.get(Tenant, repo.tenant_id, lock=True)
    items = list(await repo.session.scalars(repo.select(Item).where(Item.id.in_(item_ids))))
    summaries = await stock_summaries(repo, [item.id for item in items])
    keys = await searchable_item_keys(repo)
    try:
        await state.typesense.upsert_items([
            item_document(item, summaries.get(item.id, StockSummary()), keys) for item in items if item.is_active
        ])
        await state.typesense.remove_items(repo.tenant_id, [item.id for item in items if not item.is_active])
    except (httpx.HTTPError, RuntimeError, ValueError):
        warnings.append("medicine_index_sync_failed")
    return warnings


def date_range(query, column, date_from: date | None, date_to: date | None, *, timestamp=False):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, "date_from must be on or before date_to")
    if date_from:
        query = query.where(column >= (datetime.combine(date_from, time.min, UTC) if timestamp else date_from))
    if date_to:
        query = query.where(column <= (datetime.combine(date_to, time.max, UTC) if timestamp else date_to))
    return query


async def page(repo, query, sort, limit, offset):
    total = await repo.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await repo.session.scalars(query.order_by(*sort).limit(limit).offset(offset))
    return {"items": [master_data(row) for row in rows], "total": total, "limit": limit, "offset": offset}


async def document_detail(repo, document, model, foreign_key, ref: str, *, return_ref: str):
    lines = await repo.session.scalars(repo.select(model).where(foreign_key == document.id).order_by(model.id))
    payments = await repo.session.scalars(repo.select(Payment).where(
        Payment.branch_id == document.branch_id, Payment.reference_id == document.id,
        Payment.reference_type.in_((ref, return_ref)),
    ).order_by(Payment.paid_at, Payment.id))
    return {
        **master_data(document), "lines": [master_data(line) for line in lines],
        "payments": [master_data(payment) for payment in payments],
    }
