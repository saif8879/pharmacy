from datetime import date
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, tuple_
from sqlalchemy.exc import IntegrityError

from app.custom_fields import validate_custom_fields
from app.dependencies import Repository, TenantContext, require_roles
from app.masters import PageLimit, PageOffset, master_data, master_or_404
from app.models import Item, ItemBatch, Purchase, PurchaseItem, StockLedger, Supplier
from app.transaction_schemas import PurchaseCreate, PurchasePatch, ReturnInput, Tender
from app.transactions import (
    ZERO, after_commit, branch_document, branch_id_for, change_stock, commit, date_range,
    document_detail, ledger, lock_batches, lock_branch, money, page, payment_total, prorate,
    record_payments, record_transaction,
)

router = APIRouter(prefix="/api/v1/purchases", tags=["purchases"])
Buyer = Annotated[TenantContext, Depends(require_roles("owner_admin", "purchase_manager"))]
PurchaseStatus = Literal["draft", "completed", "cancelled", "returned"]


async def purchase_lines(repo, purchase):
    return list(await repo.session.scalars(repo.select(PurchaseItem).where(
        PurchaseItem.purchase_id == purchase.id,
    ).order_by(PurchaseItem.id)))


async def purchase_detail(repo, purchase):
    result = await document_detail(repo, purchase, PurchaseItem, PurchaseItem.purchase_id, "purchase",
                                   return_ref="purchase_return")
    returned = await returned_quantities(repo, purchase.branch_id, [line["id"] for line in result["lines"]])
    for line in result["lines"]:
        line["returned_qty"] = returned.get(line["id"], 0)
    return result


async def matched_batches(repo, branch_id, keys, *, lock=False):
    query = repo.select(ItemBatch).where(ItemBatch.branch_id == branch_id, tuple_(
        ItemBatch.item_id, ItemBatch.batch_no,
    ).in_(keys)).order_by(ItemBatch.id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return {(batch.item_id, batch.batch_no): batch for batch in await repo.session.scalars(query)}


async def active_items(repo, item_ids):
    rows = await repo.session.scalars(repo.select(Item).where(Item.id.in_(item_ids), Item.is_active.is_(True)))
    items = {item.id: item for item in rows}
    if items.keys() != item_ids:
        raise HTTPException(404, "One or more items are missing or inactive")
    return items


async def replace_lines(repo, purchase, inputs, old_lines):
    keys = {(line.item_id, line.batch_no) for line in inputs}
    if len(keys) != len(inputs):
        raise HTTPException(422, "Use one line per item and batch number")
    items = await active_items(repo, {line.item_id for line in inputs})
    batches = await matched_batches(repo, purchase.branch_id, keys)
    for line in old_lines:
        await repo.session.delete(line)

    lines = []
    for entry in inputs:
        item = items[entry.item_id]
        rate = entry.tax_rate if entry.tax_rate is not None else item.gst_rate
        cost = money(entry.qty * entry.cost_rate)
        tax = money(cost * rate / 100)
        batch = batches.get((item.id, entry.batch_no))
        await validate_custom_fields(
            repo, "batch", entry.batch_custom_fields, existing=batch.custom_fields if batch else None,
        )
        line = PurchaseItem(
            id=uuid4(), purchase_id=purchase.id, item_id=item.id, batch_no=entry.batch_no,
            expiry_date=entry.expiry_date, qty=entry.qty, cost_rate=entry.cost_rate, mrp=entry.mrp,
            sale_rate=entry.sale_rate if entry.sale_rate is not None else entry.mrp,
            batch_custom_fields=entry.batch_custom_fields, tax_rate=rate, tax_amount=tax, line_total=money(cost + tax),
        )
        repo.add(line)
        lines.append(line)
    purchase.subtotal = money(sum((line.qty * line.cost_rate for line in lines), ZERO))
    purchase.tax_total = money(sum((line.tax_amount for line in lines), ZERO))
    purchase.grand_total = money(purchase.subtotal + purchase.tax_total)
    purchase.due_amount = purchase.grand_total
    return lines


async def inward(repo, actor, purchase, lines, tenders: list[Tender]):
    await active_items(repo, {line.item_id for line in lines})
    paid = payment_total(tenders)
    if paid > purchase.grand_total:
        raise HTTPException(400, "Payment exceeds purchase total")
    existing = await matched_batches(
        repo, purchase.branch_id, {(line.item_id, line.batch_no) for line in lines}, lock=True,
    )
    for line in lines:
        batch = existing.get((line.item_id, line.batch_no))
        if batch is not None and batch.expiry_date != line.expiry_date:
            raise HTTPException(409, "Existing batch has a different expiry date")
        custom_fields = await validate_custom_fields(
            repo, "batch", line.batch_custom_fields, existing=batch.custom_fields if batch else None,
        )
        if batch is None:
            batch = ItemBatch(
                id=uuid4(), branch_id=purchase.branch_id, item_id=line.item_id, batch_no=line.batch_no,
                expiry_date=line.expiry_date, qty_on_hand=0,
            )
            repo.add(batch)
        batch.mrp = line.mrp
        batch.purchase_rate = line.cost_rate
        batch.sale_rate = line.sale_rate
        batch.custom_fields = custom_fields
        line.batch_id = batch.id
        # The database must see a new batch before inserting rows that reference it.
        await repo.session.flush([batch])
        change_stock(
            repo, actor, batch, "purchase_inward", line.qty,
            reference_type="purchase", reference_id=purchase.id,
        )

    purchase.status = "completed"
    purchase.paid_amount = paid
    purchase.due_amount = money(purchase.grand_total - paid)
    record_payments(repo, actor, purchase.branch_id, tenders, "outflow", "purchase", purchase.id)
    ledger(repo, purchase.branch_id, "supplier", purchase.supplier_id, "purchase", purchase.id,
           credit=purchase.grand_total, debit=paid)
    return {line.item_id for line in lines}


async def save_purchase(request, actor, repo, branch_id, purchase, payload, *, created=False):
    before = None if created else master_data(purchase)
    supplier = await master_or_404(repo, Supplier, payload.supplier_id or purchase.supplier_id)
    if not supplier.is_active:
        raise HTTPException(409, "Supplier is inactive")
    fields = await validate_custom_fields(
        repo, "purchase", payload.custom_fields, existing=purchase.custom_fields,
    )
    lines = [] if created else await purchase_lines(repo, purchase)
    for field in payload.model_fields_set & {"invoice_no", "invoice_date", "notes"}:
        setattr(purchase, field, getattr(payload, field))
    purchase.supplier_id = supplier.id
    purchase.custom_fields = fields
    if created:
        repo.add(purchase)
    try:
        await repo.session.flush()
        if payload.lines is not None:
            lines = await replace_lines(repo, purchase, payload.lines, lines)
        affected = set()
        if payload.status == "completed":
            affected = await inward(repo, actor, purchase, lines, payload.payments)
        await record_transaction(
            repo, request, actor, purchase, entity="purchase", before=before,
            action="purchase.inward" if payload.status == "completed" else "purchase.draft",
        )
        await commit(repo)
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) != "23505":
            raise
        raise HTTPException(409, "A purchase with this supplier invoice number already exists") from error
    result = await purchase_detail(repo, purchase)
    if purchase.status == "completed":
        result["warnings"] = await after_commit(request, repo, branch_id, affected)
    return result


@router.post("", status_code=201)
async def create_purchase(payload: PurchaseCreate, request: Request, actor: Buyer, repo: Repository):
    branch_id = await lock_branch(repo, actor)
    purchase = Purchase(
        id=uuid4(), branch_id=branch_id, supplier_id=payload.supplier_id, invoice_no=payload.invoice_no,
        invoice_date=payload.invoice_date, status="draft", created_by=actor.user_id, custom_fields={},
    )
    return await save_purchase(request, actor, repo, branch_id, purchase, payload, created=True)


@router.patch("/{purchase_id}")
async def edit_purchase(purchase_id: UUID, payload: PurchasePatch, request: Request, actor: Buyer, repo: Repository):
    branch_id = await lock_branch(repo, actor)
    purchase = await branch_document(repo, Purchase, branch_id, purchase_id, lock=True)
    if purchase.status != "draft":
        raise HTTPException(409, "Only draft purchases can be edited")
    return await save_purchase(request, actor, repo, branch_id, purchase, payload)


@router.get("")
async def list_purchases(
    actor: Buyer, repo: Repository, branch_id: UUID | None = None, supplier_id: UUID | None = None,
    status: PurchaseStatus | None = None, date_from: date | None = None, date_to: date | None = None,
    limit: PageLimit = 25, offset: PageOffset = 0,
):
    branch = await branch_id_for(repo, actor, branch_id)
    query = date_range(repo.select(Purchase).where(Purchase.branch_id == branch), Purchase.invoice_date,
                       date_from, date_to)
    if supplier_id is not None:
        query = query.where(Purchase.supplier_id == supplier_id)
    if status is not None:
        query = query.where(Purchase.status == status)
    return await page(repo, query, (Purchase.invoice_date.desc(), Purchase.id.desc()), limit, offset)


@router.get("/{purchase_id}")
async def get_purchase(purchase_id: UUID, actor: Buyer, repo: Repository):
    branch = await branch_id_for(repo, actor)
    purchase = await branch_document(repo, Purchase, branch, purchase_id)
    return await purchase_detail(repo, purchase)


async def returned_quantities(repo, branch_id, line_ids):
    query = repo.select(StockLedger).where(
        StockLedger.branch_id == branch_id, StockLedger.reference_type == "purchase_item",
        StockLedger.reference_id.in_(line_ids), StockLedger.movement_type == "purchase_return",
    ).with_only_columns(StockLedger.reference_id, -func.sum(StockLedger.qty_change)).group_by(StockLedger.reference_id)
    return dict((await repo.session.execute(query)).all())


@router.post("/{purchase_id}/return")
async def return_purchase(purchase_id: UUID, payload: ReturnInput, request: Request, actor: Buyer, repo: Repository):
    branch_id = await lock_branch(repo, actor)
    purchase = await branch_document(repo, Purchase, branch_id, purchase_id, lock=True)
    if purchase.status != "completed":
        raise HTTPException(409, "Only completed purchases can be returned")
    before = master_data(purchase)
    lines = {line.id: line for line in await purchase_lines(repo, purchase)}
    returned = await returned_quantities(repo, branch_id, list(lines))
    selected = {entry.line_id: entry.qty for entry in payload.lines}
    for line_id, qty in selected.items():
        line = lines.get(line_id)
        if line is None or line.batch_id is None or returned.get(line_id, 0) + qty > line.qty:
            raise HTTPException(400, "Return quantity exceeds the purchased quantity or line is unavailable")
    batches = await lock_batches(repo, branch_id, {lines[id_].batch_id for id_ in selected})
    previously_returned = sum(
        (prorate(line.line_total, line.qty, 0, returned.get(line.id, 0)) for line in lines.values()), ZERO,
    )
    reduced = ZERO
    for line_id, qty in selected.items():
        line = lines[line_id]
        batch = batches[line.batch_id]
        reduced += prorate(line.line_total, line.qty, returned.get(line_id, 0), qty)
        change_stock(repo, actor, batch, "purchase_return", -qty, reference_type="purchase_item",
                     reference_id=line_id, reason=payload.reason)
        returned[line_id] = returned.get(line_id, 0) + qty

    net_total = money(purchase.grand_total - previously_returned - reduced)
    refund = payment_total(payload.payments)
    refundable = money(max(ZERO, purchase.paid_amount - net_total))
    if refund > refundable:
        raise HTTPException(400, {"message": "Supplier refund exceeds the amount owed", "refundable": str(refundable)})
    purchase.paid_amount -= refund
    purchase.due_amount = money(max(ZERO, net_total - purchase.paid_amount))
    if all(returned.get(line.id, 0) == line.qty for line in lines.values()):
        purchase.status = "returned"
    record_payments(repo, actor, branch_id, payload.payments, "inflow", "purchase_return", purchase.id)
    ledger(repo, branch_id, "supplier", purchase.supplier_id, "purchase_return", purchase.id,
           debit=reduced, credit=refund)
    await record_transaction(
        repo, request, actor, purchase, entity="purchase", action="purchase.return", before=before,
        details={"reason": payload.reason, "returned_lines": [entry.model_dump() for entry in payload.lines]},
    )
    await commit(repo)
    result = await purchase_detail(repo, purchase)
    result["warnings"] = await after_commit(request, repo, branch_id, {batch.item_id for batch in batches.values()})
    return result
