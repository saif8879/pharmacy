from uuid import UUID

from fastapi import APIRouter, HTTPException

from app.dependencies import Context, Repository
from app.models import Item, ItemBatch, Purchase, PurchaseItem
from app.purchases import Buyer
from app.transactions import branch_document, branch_id_for

router = APIRouter(tags=["barcode labels"])


def label(item, batch, batch_id):
    barcode = next((
        value for value in (item.barcode, item.item_code)
        if value and all(32 <= ord(char) <= 126 for char in value)
    ), None)
    return {
        "batch_id": batch_id, "item_id": item.id, "brand_name": item.brand_name,
        "batch_no": batch.batch_no, "expiry_date": batch.expiry_date, "mrp": batch.mrp, "barcode": barcode,
    }


@router.get("/api/v1/inventory/barcode-labels")
async def inventory_labels(
    context: Context, repo: Repository, item_id: UUID | None = None, batch_id: UUID | None = None,
):
    if item_id is None and batch_id is None:
        raise HTTPException(422, "Provide item_id or batch_id")
    branch = await branch_id_for(repo, context)
    query = repo.select(ItemBatch).where(ItemBatch.branch_id == branch)
    if item_id is not None:
        if await repo.get(Item, item_id) is None:
            raise HTTPException(404, "Item not found")
        query = query.where(ItemBatch.item_id == item_id)
    if batch_id is not None:
        query = query.where(ItemBatch.id == batch_id)
    batches = list(await repo.session.scalars(query.order_by(
        ItemBatch.expiry_date, ItemBatch.id,
    )))
    if batch_id is not None and not batches:
        raise HTTPException(404, "Batch not found")
    item_map = {
        item.id: item for item in await repo.session.scalars(repo.select(Item).where(
            Item.id.in_({batch.item_id for batch in batches}),
        ))
    }
    return {"items": [label(item_map[batch.item_id], batch, batch.id) for batch in batches]}


@router.get("/api/v1/purchases/{purchase_id}/barcode-labels")
async def purchase_labels(purchase_id: UUID, actor: Buyer, repo: Repository):
    branch = await branch_id_for(repo, actor)
    purchase = await branch_document(repo, Purchase, branch, purchase_id)
    if purchase.status != "completed":
        raise HTTPException(409, "Complete the purchase before printing barcode labels")
    lines = list(await repo.session.scalars(repo.select(PurchaseItem).where(
        PurchaseItem.purchase_id == purchase.id, PurchaseItem.batch_id.is_not(None),
    ).order_by(PurchaseItem.expiry_date, PurchaseItem.id)))
    items = {
        item.id: item for item in await repo.session.scalars(repo.select(Item).where(
            Item.id.in_({line.item_id for line in lines}),
        ))
    }
    labels = {}
    for line in lines:
        labels[line.batch_id] = label(items[line.item_id], line, line.batch_id)
    return {"items": list(labels.values())}
