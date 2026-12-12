import json
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from uuid import UUID

import httpx
from fastapi import HTTPException
from sqlalchemy import func

from app.features import tenant_features
from app.models import Branch, CustomFieldDefinition, Item, ItemBatch, Tenant
from app.repository import TenantRepository
from app.search import TypesenseClient


@dataclass(frozen=True)
class StockSummary:
    total_stock: int = 0
    nearest_expiry: date | None = None
    min_sale_rate: Decimal | None = None


async def stock_summaries(
    repo: TenantRepository, item_ids: list[UUID], *, branch_id: UUID | None = None,
) -> dict[UUID, StockSummary]:
    if not item_ids:
        return {}
    branches = repo.select(Branch).where(Branch.is_active.is_(True)).with_only_columns(Branch.id)
    batches = repo.select(ItemBatch).where(
        ItemBatch.item_id.in_(item_ids), ItemBatch.branch_id.in_(branches), ItemBatch.qty_on_hand > 0,
        ItemBatch.expiry_date >= func.current_date(),
    )
    if branch_id is not None:
        batches = batches.where(ItemBatch.branch_id == branch_id)
    query = batches.with_only_columns(
        ItemBatch.item_id, func.sum(ItemBatch.qty_on_hand), func.min(ItemBatch.expiry_date),
        func.min(ItemBatch.sale_rate),
    ).group_by(ItemBatch.item_id)
    return {
        item_id: StockSummary(quantity, expiry, rate)
        for item_id, quantity, expiry, rate in await repo.session.execute(query)
    }


async def searchable_item_keys(repo: TenantRepository) -> tuple[str, ...]:
    tenant = await repo.get(Tenant, repo.tenant_id)
    if not tenant_features(tenant)["custom_fields_enabled"]:
        return ()
    fields = await repo.session.scalars(repo.select(CustomFieldDefinition).where(
        CustomFieldDefinition.entity_type == "item", CustomFieldDefinition.is_active.is_(True),
        CustomFieldDefinition.is_searchable.is_(True),
    ).with_only_columns(CustomFieldDefinition.field_key).order_by(CustomFieldDefinition.field_key))
    return tuple(fields)


def item_document(item: Item, summary: StockSummary, custom_keys: tuple[str, ...]) -> dict:
    document = {
        "id": str(item.id), "tenant_id": str(item.tenant_id), "brand_name": item.brand_name,
        "total_stock": summary.total_stock,
    }
    for field in ("generic_name", "company_name", "barcode", "item_code"):
        if (value := getattr(item, field)) is not None:
            document[field] = value
    if summary.nearest_expiry is not None:
        document["nearest_expiry"] = int(datetime.combine(summary.nearest_expiry, time.min, UTC).timestamp())
    if summary.min_sale_rate is not None:
        document["min_sale_rate"] = float(summary.min_sale_rate)
    for key in custom_keys:
        if (value := item.custom_fields.get(key)) is not None:
            # Dynamic field names are shared by tenants. A consistent string type avoids schema collisions.
            document[f"cf_{key}"] = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return document


async def sync_item_to_typesense(
    typesense: TypesenseClient, item: Item, aggregated_stock_summary: StockSummary,
    custom_keys: tuple[str, ...],
) -> None:
    if item.is_active:
        await typesense.upsert_item(item_document(item, aggregated_stock_summary, custom_keys))
    else:
        await typesense.remove_items(item.tenant_id, [item.id])


def index_unavailable(*, saved: bool = False, item_id: UUID | None = None) -> HTTPException:
    detail = {"message": "Medicine search index is unavailable"}
    if saved:
        detail["saved"] = True
        detail["reindex_endpoint"] = "/api/v1/search/reindex"
    if item_id is not None:
        detail["item_id"] = str(item_id)
    return HTTPException(503, detail)


async def sync_saved_item(repo: TenantRepository, typesense: TypesenseClient, item_id: UUID) -> None:
    # Read committed state under the tenant lock so concurrent changes cannot publish an older snapshot last.
    await repo.get(Tenant, repo.tenant_id, lock=True)
    item = await repo.get(Item, item_id, lock=True)
    if item is None:
        return
    summaries = await stock_summaries(repo, [item_id])
    keys = await searchable_item_keys(repo)
    try:
        await sync_item_to_typesense(typesense, item, summaries.get(item_id, StockSummary()), keys)
    except httpx.HTTPError as error:
        raise index_unavailable(saved=True, item_id=item_id) from error


async def reindex_items(repo: TenantRepository, typesense: TypesenseClient, *, saved: bool = False) -> int:
    await repo.get(Tenant, repo.tenant_id, lock=True)
    keys = await searchable_item_keys(repo)
    query = repo.select(Item).order_by(Item.id).limit(200)
    cursor = None
    count = 0
    try:
        while True:
            page = query if cursor is None else query.where(Item.id > cursor)
            items = (await repo.session.scalars(page)).all()
            if not items:
                return count
            cursor = items[-1].id
            active = [item for item in items if item.is_active]
            summaries = await stock_summaries(repo, [item.id for item in active])
            await typesense.upsert_items([
                item_document(item, summaries.get(item.id, StockSummary()), keys) for item in active
            ])
            await typesense.remove_items(repo.tenant_id, [item.id for item in items if not item.is_active])
            count += len(items)
    except (httpx.HTTPError, RuntimeError, ValueError) as error:
        raise index_unavailable(saved=saved) from error


def search_result(item: Item, summary: StockSummary, keys: tuple[str, ...]) -> dict:
    return {
        "id": item.id, "brand_name": item.brand_name, "generic_name": item.generic_name,
        "company_name": item.company_name, "barcode": item.barcode, "item_code": item.item_code,
        **asdict(summary),
        **{f"cf_{key}": item.custom_fields[key] for key in keys if key in item.custom_fields},
    }
