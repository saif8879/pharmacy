from datetime import datetime, timedelta
from uuid import UUID

from fastapi import APIRouter
from sqlalchemy import func, select

from app.dependencies import Context, Repository
from app.masters import PageLimit, PageOffset, SearchText, filter_text
from app.models import Item, ItemBatch, Purchase, PurchaseItem, Sale, SaleItem, Supplier, Tenant
from app.report_data import ReportScope, tenant_zone
from app.transactions import branch_id_for

router = APIRouter(prefix="/api/v1/inventory", tags=["inventory"])
VELOCITY_DAYS = 30
COVERAGE_DAYS = 14


@router.get("/reorder-suggestions")
async def reorder_suggestions(
    context: Context, repo: Repository, branch_id: UUID | None = None, q: SearchText = "",
    limit: PageLimit = 25, offset: PageOffset = 0,
):
    branch = await branch_id_for(repo, context, branch_id)
    zone = tenant_zone(await repo.get(Tenant, repo.tenant_id))
    today = datetime.now(zone).date()
    period = ReportScope(repo, branch, zone, today, today - timedelta(days=VELOCITY_DAYS - 1), today)
    sales, _ = period.sales()
    posted = sales.with_only_columns(Sale.id).subquery()
    sold = repo.select(SaleItem).join(posted, posted.c.id == SaleItem.sale_id).with_only_columns(
        SaleItem.item_id, func.sum(SaleItem.qty - SaleItem.returned_qty).label("sold"),
    ).group_by(SaleItem.item_id).subquery()
    batches = repo.select(ItemBatch).where(
        ItemBatch.branch_id == branch, ItemBatch.expiry_date >= today,
    ).with_only_columns(
        ItemBatch.item_id, func.sum(ItemBatch.qty_on_hand).label("stock"),
    ).group_by(ItemBatch.item_id).subquery()
    purchases = repo.select(Purchase).where(
        Purchase.branch_id == branch, Purchase.status == "completed", Purchase.invoice_date <= today,
    ).subquery()
    suppliers = repo.select(Supplier).with_only_columns(Supplier.id, Supplier.name, Supplier.is_active).subquery()
    latest = repo.select(PurchaseItem).join(purchases, purchases.c.id == PurchaseItem.purchase_id).with_only_columns(
        PurchaseItem.item_id, PurchaseItem.cost_rate, purchases.c.supplier_id,
        func.row_number().over(
            partition_by=PurchaseItem.item_id,
            order_by=(purchases.c.invoice_date.desc(), purchases.c.created_at.desc(), PurchaseItem.id.desc()),
        ).label("position"),
    ).subquery()
    stock = func.coalesce(batches.c.stock, 0)
    sold_qty = func.coalesce(sold.c.sold, 0)
    velocity = sold_qty / VELOCITY_DAYS
    target = func.greatest(Item.reorder_level + 1, func.ceil(velocity * COVERAGE_DAYS))
    recommended = target - stock
    query = repo.select(Item).where(Item.is_active.is_(True), recommended > 0).outerjoin(
        batches, Item.id == batches.c.item_id,
    ).outerjoin(sold, Item.id == sold.c.item_id)
    query = filter_text(query, q, (Item.brand_name, Item.generic_name, Item.item_code, Item.barcode))
    total = await repo.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await repo.session.execute(query.outerjoin(
        latest, (Item.id == latest.c.item_id) & (latest.c.position == 1),
    ).outerjoin(suppliers, latest.c.supplier_id == suppliers.c.id).with_only_columns(
        Item.id.label("item_id"), Item.brand_name, Item.item_code, Item.gst_rate, Item.reorder_level,
        stock.label("current_stock"),
        sold_qty.label("sold_last_30_days"), velocity.label("average_daily_sales"),
        (stock / func.nullif(velocity, 0)).label("days_of_stock_remaining"), recommended.label("recommended_qty"),
        latest.c.supplier_id.label("last_supplier_id"), suppliers.c.name.label("last_supplier_name"),
        suppliers.c.is_active.label("last_supplier_active"), latest.c.cost_rate.label("last_cost_rate"),
    ).order_by(stock.asc(), Item.brand_name, Item.id).limit(limit).offset(offset))
    return {
        "branch_id": branch, "total": total, "limit": limit, "offset": offset,
        "velocity_days": VELOCITY_DAYS, "coverage_days": COVERAGE_DAYS,
        "items": [{
            **row, "last_cost_rate": row.last_cost_rate if context.role in {
                "owner_admin", "purchase_manager", "accountant",
            } else None,
            "average_daily_sales": round(row.average_daily_sales, 2),
            "days_of_stock_remaining": (
                round(row.days_of_stock_remaining, 1) if row.days_of_stock_remaining is not None else None
            ),
            "recommended_qty": int(row.recommended_qty),
        } for row in rows.mappings()],
    }
