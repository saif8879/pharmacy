import json
from dataclasses import replace
from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from redis.exceptions import RedisError
from sqlalchemy import func, select

from app.dependencies import Context, Repository
from app.models import LedgerEntry, Purchase, Sale, StockLedger, Tenant
from app.report_data import (
    PURCHASE_STATES, SALE_STATES, ReportScope, daily_collections, daily_sales, item_sales, low_stock, near_expiry,
    report_rows, tenant_zone,
)
from app.reports import collection_totals
from app.transactions import branch_id_for, kpi_cache_key

router = APIRouter(prefix="/api/v1/dashboard", tags=["dashboard"])


async def count_rows(repo, query):
    return await repo.session.scalar(select(func.count()).select_from(query.order_by(None).subquery()))


async def recent_activity(scope: ReportScope):
    rows = []
    for kind, model, label in (
        ("sale", Sale, Sale.invoice_no), ("purchase", Purchase, Purchase.invoice_no),
        ("adjustment", StockLedger, StockLedger.movement_type),
    ):
        if kind == "adjustment":
            query = scope.by_branch(model).where(StockLedger.reference_type == "adjustment")
            happened_at = model.created_at
        elif kind == "sale":
            query, happened_at = scope.posted(Sale, "sale", "sale.completed", SALE_STATES)
        else:
            query, happened_at = scope.posted(Purchase, "purchase", "purchase.inward", PURCHASE_STATES)
        query = query.with_only_columns(
            model.id, label.label("label"), happened_at.label("created_at"),
        ).order_by(happened_at.desc(), model.id.desc()).limit(10)
        rows.extend({"type": kind, **row} for row in await report_rows(scope, query))
    return sorted(rows, key=lambda row: (row["created_at"], row["id"]), reverse=True)[:10]


async def build_summary(scope: ReportScope):
    today = replace(scope, from_date=scope.today, to_date=scope.today)
    recent = replace(today, from_date=today.today - timedelta(days=29))
    sales_rows = await report_rows(recent, daily_sales(recent, 90))
    by_date = {row["date"]: row for row in sales_rows}
    trend = []
    for offset in range(29, -1, -1):
        day = scope.today - timedelta(days=offset)
        row = by_date.get(day, {})
        trend.append({"date": day, "sales_total": row.get("grand_total", 0), "invoice_count": row.get("invoice_count", 0)})
    collections = collection_totals(await report_rows(today, daily_collections(today, 90)))
    low = low_stock(scope, 90)
    expiry = near_expiry(scope, 90)
    payables = scope.by_branch(LedgerEntry).where(LedgerEntry.party_type == "supplier").with_only_columns(
        func.sum(LedgerEntry.credit - LedgerEntry.debit).label("balance"),
    ).group_by(LedgerEntry.party_id).subquery()
    dues = await scope.repo.session.scalar(select(func.coalesce(func.sum(payables.c.balance), 0)).where(
        payables.c.balance > 0,
    ))
    top_query = item_sales(recent, 90)
    top = top_query.subquery()
    return {
        "as_of": scope.today,
        "branch_id": scope.branch_id,
        "today": {**trend[-1], "collections": collections["by_mode"]},
        "low_stock_count": await count_rows(scope.repo, low),
        "near_expiry_count": await count_rows(scope.repo, expiry),
        "supplier_dues": dues,
        "sales_trend_7d": trend[-7:],
        "sales_trend_30d": trend,
        "top_items": await report_rows(scope, top_query.limit(5)),
        "top_items_by_revenue": await report_rows(scope, select(top).order_by(top.c.net_revenue.desc(), top.c.item_id).limit(5)),
        "recent_activity": await recent_activity(scope),
        "alerts": {
            "low_stock": await report_rows(scope, low.limit(5)),
            "near_expiry": await report_rows(scope, expiry.limit(5)),
        },
    }


@router.get("/summary")
async def summary(request: Request, context: Context, repo: Repository):
    if context.role not in {"owner_admin", "accountant"}:
        raise HTTPException(403, "Financial dashboard access denied")
    branch = await branch_id_for(repo, context)
    zone = tenant_zone(context.tenant)
    today = datetime.now(zone).date()
    key = kpi_cache_key(repo.tenant_id, branch)
    redis = request.app.state.redis
    try:
        raw = await redis.get(key)
        cached = json.loads(raw) if raw else None
        if isinstance(cached, dict) and cached.get("as_of") == today.isoformat():
            return cached
    except (RedisError, ValueError):
        pass

    await repo.get(Tenant, repo.tenant_id, lock=True)
    data = jsonable_encoder(await build_summary(ReportScope(repo, branch, zone, today)))
    try:
        await redis.set(key, json.dumps(data), ex=60)
    except RedisError:
        pass
    return data
