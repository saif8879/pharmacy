from typing import Annotated
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Query, Request

from app.dependencies import Context, Owner, Repository, accessible_branches
from app.masters import filter_text
from app.medicine_index import (
    StockSummary, index_unavailable, reindex_items, search_result, searchable_item_keys, stock_summaries,
)
from app.models import Branch, Customer, Item, Supplier

router = APIRouter(prefix="/api/v1/search", tags=["search"])
QueryText = Annotated[str, Query(min_length=1, max_length=150)]
SearchLimit = Annotated[int, Query(ge=1, le=50)]


async def medicine_results(
    request: Request, repo: Repository, q: str, branch_id: UUID | None, limit: int,
) -> list[dict]:
    if not q.strip():
        raise HTTPException(422, "Enter a search term")
    if branch_id is None:
        return []
    keys = await searchable_item_keys(repo)
    try:
        result = await request.app.state.typesense.search_medicines(
            repo.tenant_id, q.strip(), limit=limit, custom_keys=keys,
        )
    except httpx.HTTPError as error:
        raise index_unavailable() from error

    ids = [
        UUID(hit["document"]["id"]) for hit in result["hits"]
        if hit["document"]["tenant_id"] == str(repo.tenant_id)
    ]
    if not ids:
        return []
    items = {row.id: row for row in await repo.session.scalars(repo.select(Item).where(
        Item.id.in_(ids), Item.is_active.is_(True),
    ))}
    stock = await stock_summaries(repo, list(items), branch_id=branch_id)
    return [search_result(items[id_], stock.get(id_, StockSummary()), keys) for id_ in ids if id_ in items]


@router.get("/medicines")
async def search_medicines(
    request: Request, context: Context, repo: Repository, q: QueryText,
    branch_id: UUID | None = None, limit: SearchLimit = 20,
):
    if branch_id is not None:
        query = accessible_branches(repo, context.user).where(Branch.id == branch_id)
        if await repo.session.scalar(query) is None:
            raise HTTPException(403, "Branch access denied")
    branch = branch_id or context.branch_id
    return {"branch_id": branch, "items": await medicine_results(request, repo, q, branch, limit)}


@router.get("/global")
async def global_search(
    request: Request, context: Context, repo: Repository, q: QueryText, limit: SearchLimit = 10,
):
    medicines = await medicine_results(request, repo, q, context.branch_id, limit)
    customers = filter_text(repo.select(Customer), q, (Customer.name, Customer.phone))
    suppliers = filter_text(repo.select(Supplier).where(Supplier.is_active.is_(True)),
                            q, (Supplier.name, Supplier.phone, Supplier.contact_name))
    customer_rows = await repo.session.scalars(customers.order_by(Customer.name, Customer.id).limit(limit))
    supplier_rows = await repo.session.scalars(suppliers.order_by(Supplier.name, Supplier.id).limit(limit))
    return {
        "medicines": medicines,
        "customers": [{"id": row.id, "name": row.name, "phone": row.phone} for row in customer_rows],
        "suppliers": [{"id": row.id, "name": row.name, "phone": row.phone} for row in supplier_rows],
    }


@router.post("/reindex")
async def reindex(request: Request, owner: Owner, repo: Repository):
    return {"processed": await reindex_items(repo, request.app.state.typesense)}
