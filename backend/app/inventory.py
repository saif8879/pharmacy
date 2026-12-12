from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import case, func, select

from app.audit import record_audit_log
from app.dependencies import Context, Repository, TenantContext, require_roles
from app.masters import PageLimit, PageOffset, SearchText, filter_text, master_data
from app.models import Item, ItemBatch, StockLedger
from app.transaction_schemas import Adjustment
from app.transactions import after_commit, branch_id_for, change_stock, commit, lock_batches, lock_branch, page

router = APIRouter(prefix="/api/v1/inventory", tags=["inventory"])
StockWriter = Annotated[TenantContext, Depends(require_roles("owner_admin", "purchase_manager", "pharmacist"))]


async def inventory_page(repo, branch_id, search, limit, offset, *, low_only=False):
    batches = repo.select(ItemBatch).where(ItemBatch.branch_id == branch_id).with_only_columns(
        ItemBatch.item_id, func.sum(ItemBatch.qty_on_hand).label("quantity"),
        func.min(case((
            (ItemBatch.qty_on_hand > 0) & (ItemBatch.expiry_date >= func.current_date()), ItemBatch.expiry_date,
        ))).label("nearest_expiry"),
        func.min(case((
            (ItemBatch.qty_on_hand > 0) & (ItemBatch.expiry_date >= func.current_date()), ItemBatch.sale_rate,
        ))).label("min_sale_rate"),
    ).group_by(ItemBatch.item_id).subquery()
    quantity = func.coalesce(batches.c.quantity, 0)
    query = repo.select(Item).where(Item.is_active.is_(True)).outerjoin(batches, batches.c.item_id == Item.id)
    query = filter_text(query, search, (Item.brand_name, Item.generic_name, Item.item_code, Item.barcode))
    if low_only:
        query = query.where(quantity <= Item.reorder_level)
    total = await repo.session.scalar(select(func.count()).select_from(query.subquery()))
    results = await repo.session.execute(query.add_columns(
        quantity, batches.c.nearest_expiry, batches.c.min_sale_rate,
    ).order_by(Item.brand_name, Item.id).limit(limit).offset(offset))
    return {
        "branch_id": branch_id, "total": total, "limit": limit, "offset": offset,
        "items": [
            {**master_data(item), "total_stock": stock, "nearest_expiry": expiry, "min_sale_rate": rate}
            for item, stock, expiry, rate in results
        ],
    }


@router.get("")
async def inventory(
    context: Context, repo: Repository, branch_id: UUID | None = None, q: SearchText = "",
    limit: PageLimit = 25, offset: PageOffset = 0,
):
    branch = await branch_id_for(repo, context, branch_id)
    return await inventory_page(repo, branch, q, limit, offset)


@router.get("/low-stock")
async def low_stock(
    context: Context, repo: Repository, branch_id: UUID | None = None, q: SearchText = "",
    limit: PageLimit = 25, offset: PageOffset = 0,
):
    branch = await branch_id_for(repo, context, branch_id)
    return await inventory_page(repo, branch, q, limit, offset, low_only=True)


@router.get("/batches")
async def batch_list(
    context: Context, repo: Repository, item_id: UUID | None = None, branch_id: UUID | None = None,
    limit: PageLimit = 25, offset: PageOffset = 0,
):
    branch = await branch_id_for(repo, context, branch_id)
    query = repo.select(ItemBatch).where(ItemBatch.branch_id == branch)
    if item_id is not None:
        query = query.where(ItemBatch.item_id == item_id)
    return await page(repo, query, (ItemBatch.expiry_date, ItemBatch.id), limit, offset)


@router.get("/near-expiry")
async def near_expiry(
    context: Context, repo: Repository, days: Annotated[int, Query(ge=0, le=3650)] = 90,
    branch_id: UUID | None = None, limit: PageLimit = 25, offset: PageOffset = 0,
):
    branch = await branch_id_for(repo, context, branch_id)
    query = repo.select(ItemBatch).where(
        ItemBatch.branch_id == branch, ItemBatch.qty_on_hand > 0,
        ItemBatch.expiry_date >= func.current_date(), ItemBatch.expiry_date <= func.current_date() + days,
    )
    return await page(repo, query, (ItemBatch.expiry_date, ItemBatch.id), limit, offset)


@router.get("/stock-history")
async def stock_history(
    context: Context, repo: Repository, item_id: UUID, branch_id: UUID | None = None,
    limit: PageLimit = 25, offset: PageOffset = 0,
):
    branch = await branch_id_for(repo, context, branch_id)
    query = repo.select(StockLedger).where(StockLedger.branch_id == branch, StockLedger.item_id == item_id)
    return await page(repo, query, (StockLedger.created_at.desc(), StockLedger.id.desc()), limit, offset)


@router.post("/adjustments", status_code=201)
async def adjust_stock(payload: Adjustment, request: Request, actor: StockWriter, repo: Repository):
    branch_id = await lock_branch(repo, actor)
    batch = (await lock_batches(repo, branch_id, {payload.batch_id}))[payload.batch_id]
    before = batch.qty_on_hand
    adjustment_id = uuid4()
    quantity = payload.qty if payload.movement_type == "adjustment_add" else -payload.qty
    change_stock(repo, actor, batch, payload.movement_type, quantity, reference_type="adjustment",
                 reference_id=adjustment_id, reason=payload.reason)
    await record_audit_log(
        repo, request, user_id=actor.user_id, action=f"inventory.{payload.movement_type}",
        entity_type="item_batch", entity_id=batch.id, old_values={"qty_on_hand": before},
        new_values={"qty_on_hand": batch.qty_on_hand, "adjustment_id": adjustment_id, "reason": payload.reason},
    )
    await commit(repo)
    warnings = await after_commit(request, repo, branch_id, {batch.item_id})
    return {**master_data(batch), "adjustment_id": adjustment_id, "warnings": warnings}
