from datetime import UTC, date, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import BigInteger, cast, func

from app.custom_fields import validate_custom_fields
from app.checkout_alerts import check_checkout
from app.dependencies import Repository, TenantContext, require_roles
from app.masters import PageLimit, PageOffset, master_data, master_or_404
from app.models import Branch, Customer, CustomerFamilyMember, Doctor, Item, ItemBatch, Sale, SaleItem, Tenant
from app.transaction_schemas import ResumeSale, ReturnInput, SaleCreate, SaleTender
from app.transactions import (
    ZERO, after_commit, branch_document, branch_id_for, change_stock, commit, date_range,
    document_detail, ledger, lock_batches, lock_branch, money, page, payment_total, prorate,
    record_payments, record_transaction,
)

router = APIRouter(prefix="/api/v1/sales", tags=["sales"])
Seller = Annotated[TenantContext, Depends(require_roles("owner_admin", "pharmacist", "cashier"))]
SaleStatus = Literal["held", "completed", "cancelled", "partially_returned", "returned"]


async def sale_lines(repo, sale):
    return list(await repo.session.scalars(repo.select(SaleItem).where(
        SaleItem.sale_id == sale.id,
    ).order_by(SaleItem.id)))


async def validate_people(repo, customer_id, family_member_id, doctor_id):
    if customer_id is not None:
        await master_or_404(repo, Customer, customer_id)
    if family_member_id is not None:
        member = await master_or_404(repo, CustomerFamilyMember, family_member_id)
        if member.customer_id != customer_id:
            raise HTTPException(400, "Family member must belong to the selected customer")
    if doctor_id is not None:
        await master_or_404(repo, Doctor, doctor_id)


async def next_invoice(repo, branch_id):
    query = repo.select(Sale).where(
        Sale.branch_id == branch_id, Sale.invoice_no.op("~")(r"^S-[0-9]{1,18}$"),
    ).with_only_columns(func.max(cast(func.substr(Sale.invoice_no, 3), BigInteger)))
    last = await repo.session.scalar(query)
    return f"S-{(last or 0) + 1:09d}"


async def build_lines(repo, sale, inputs, batches):
    items = {item.id: item for item in await repo.session.scalars(repo.select(Item).where(
        Item.id.in_({batch.item_id for batch in batches.values()}), Item.is_active.is_(True),
    ))}
    lines = []
    for entry in inputs:
        if entry.batch_id is None:
            taxable = money(entry.qty * entry.unit_price) - entry.discount_amount
            if taxable < 0:
                raise HTTPException(400, "Service discount exceeds subtotal")
            tax = money(taxable * entry.tax_rate / 100)
            line = SaleItem(id=uuid4(), sale_id=sale.id, service_name=entry.service_name, qty=entry.qty,
                            unit_price=entry.unit_price, unit_cost=entry.unit_cost, returned_qty=0,
                            discount_amount=entry.discount_amount, tax_rate=entry.tax_rate,
                            tax_amount=tax, line_total=money(taxable + tax))
            repo.add(line)
            lines.append(line)
            continue
        batch = batches[entry.batch_id]
        item = items.get(batch.item_id)
        if item is None:
            raise HTTPException(409, "An item is inactive")
        price = entry.unit_price if entry.unit_price is not None else batch.sale_rate
        rate = entry.tax_rate if entry.tax_rate is not None else item.gst_rate
        total = money(entry.qty * price)
        if entry.discount_amount > total:
            raise HTTPException(400, "Line discount exceeds line subtotal")
        taxable = total - entry.discount_amount
        tax = money(taxable * rate / 100)
        line = SaleItem(
            id=uuid4(), sale_id=sale.id, item_id=item.id, batch_id=batch.id, qty=entry.qty, returned_qty=0,
            unit_price=price, discount_amount=entry.discount_amount, tax_rate=rate,
            tax_amount=tax, line_total=money(taxable + tax),
        )
        repo.add(line)
        lines.append(line)
    sale.subtotal = money(sum((line.qty * line.unit_price for line in lines), ZERO))
    sale.discount_total = money(sum((line.discount_amount for line in lines), ZERO))
    sale.tax_total = money(sum((line.tax_amount for line in lines), ZERO))
    sale.grand_total = money(sum((line.line_total for line in lines), ZERO))
    sale.paid_amount = ZERO
    sale.due_amount = sale.grand_total
    return lines


async def complete_sale(repo, request, actor, sale, lines, batches, tenders: list[SaleTender]):
    paid = payment_total(tenders)
    if paid > sale.grand_total:
        raise HTTPException(400, "Payment exceeds sale total")
    due = money(sale.grand_total - paid)
    deferred = money(sum((tender.amount for tender in tenders if tender.mode == "credit"), ZERO))
    if deferred > due:
        raise HTTPException(400, "Credit tender exceeds the outstanding amount")
    if due and sale.customer_id is None:
        raise HTTPException(400, "Select a customer for a sale with an outstanding balance")

    items = set(await repo.session.scalars(repo.select(Item).where(
        Item.id.in_({line.item_id for line in lines}), Item.is_active.is_(True),
    ).with_only_columns(Item.id)))
    today = await repo.session.scalar(func.current_date().select())
    for line in sorted((line for line in lines if line.batch_id), key=lambda entry: (entry.batch_id, entry.id)):
        batch = batches[line.batch_id]
        if batch.item_id != line.item_id or batch.expiry_date < today or line.item_id not in items:
            raise HTTPException(400, "Batch is expired or unavailable for sale")
        line.unit_cost = batch.purchase_rate
        change_stock(repo, actor, batch, "sale_outward", -line.qty, reference_type="sale", reference_id=sale.id)

    sale.invoice_no = await next_invoice(repo, sale.branch_id)
    await repo.session.flush()
    sale.completed_at = datetime.now(UTC)
    await check_checkout(repo, request, actor, sale, due)
    sale.status = "completed"
    sale.paid_amount = paid
    sale.due_amount = due
    record_payments(repo, actor, sale.branch_id, tenders, "inflow", "sale", sale.id)
    ledger(repo, sale.branch_id, "customer", sale.customer_id, "sale", sale.id, debit=sale.grand_total, credit=paid)


async def sale_detail(repo, sale):
    result = await document_detail(repo, sale, SaleItem, SaleItem.sale_id, "sale", return_ref="sale_return")
    lines = result["lines"]
    item_ids = {line["item_id"] for line in lines}
    batch_ids = {line["batch_id"] for line in lines}
    items = {item.id: item for item in await repo.session.scalars(repo.select(Item).where(Item.id.in_(item_ids)))}
    batches = {batch.id: batch for batch in await repo.session.scalars(repo.select(ItemBatch).where(
        ItemBatch.id.in_(batch_ids), ItemBatch.branch_id == sale.branch_id,
    ))}
    for line in lines:
        line.pop("unit_cost", None)
        item = items.get(line["item_id"])
        batch = batches.get(line["batch_id"])
        line.update(
            brand_name=item.brand_name if item else line["service_name"], hsn_code=item.hsn_code if item else None,
            batch_no=batch.batch_no if batch else None, expiry_date=batch.expiry_date if batch else None,
        )
    tenant = await repo.get(Tenant, repo.tenant_id)
    branch = await repo.get(Branch, sale.branch_id)
    result["seller"] = {
        "name": tenant.name, "gst_number": tenant.gst_number, "address": tenant.address,
        "branch_name": branch.name, "branch_address": branch.address, "branch_phone": branch.phone,
    }
    for key, model, id_ in (
        ("customer", Customer, sale.customer_id), ("family_member", CustomerFamilyMember, sale.family_member_id),
        ("doctor", Doctor, sale.doctor_id),
    ):
        person = await repo.get(model, id_) if id_ is not None else None
        result[key] = {"id": person.id, "name": person.name} if person else None
    return result


async def stage_sale(payload, repo, branch_id, created_by, *, source="pos"):
    await validate_people(repo, payload.customer_id, payload.family_member_id, payload.doctor_id)
    fields = await validate_custom_fields(repo, "sale", payload.custom_fields)
    ids = {line.batch_id for line in payload.lines if line.batch_id}
    if payload.status == "completed":
        batches = await lock_batches(repo, branch_id, ids)
    else:
        query = repo.select(ItemBatch).where(ItemBatch.branch_id == branch_id, ItemBatch.id.in_(ids))
        batches = {batch.id: batch for batch in await repo.session.scalars(query)}
        if batches.keys() != ids:
            raise HTTPException(404, "Batch not found in the active branch")
    sale = Sale(
        id=uuid4(), branch_id=branch_id, invoice_no=f"H-{uuid4()}", status="held",
        customer_id=payload.customer_id, family_member_id=payload.family_member_id,
        doctor_id=payload.doctor_id, custom_fields=fields, created_by=created_by, source=source,
    )
    repo.add(sale)
    await repo.session.flush()
    lines = await build_lines(repo, sale, payload.lines, batches)
    return sale, lines, batches


async def save_sale(payload: SaleCreate, request: Request, actor: TenantContext, repo: Repository, *,
                    actor_type: str = "user"):
    branch_id = await lock_branch(repo, actor)
    source = "whatsapp" if actor_type == "whatsapp_agent" else "pos"
    sale, lines, batches = await stage_sale(payload, repo, branch_id, actor.user_id, source=source)
    if payload.status == "completed":
        await complete_sale(repo, request, actor, sale, lines, batches, payload.payments)
    await record_transaction(repo, request, actor, sale, entity="sale", action=f"sale.{sale.status}",
                             actor_type=actor_type)
    await commit(repo)
    result = await sale_detail(repo, sale)
    if sale.status == "completed":
        result["warnings"] = await after_commit(request, repo, branch_id, {batch.item_id for batch in batches.values()})
    return result


@router.post("", status_code=201)
async def create_sale(payload: SaleCreate, request: Request, actor: Seller, repo: Repository):
    return await save_sale(payload, request, actor, repo)


@router.get("/held")
async def list_held(actor: Seller, repo: Repository, limit: PageLimit = 25, offset: PageOffset = 0):
    branch = await branch_id_for(repo, actor)
    query = repo.select(Sale).where(Sale.branch_id == branch, Sale.status == "held")
    return await page(repo, query, (Sale.created_at.desc(), Sale.id.desc()), limit, offset)


@router.post("/{sale_id}/resume")
async def resume_sale(sale_id: UUID, payload: ResumeSale, request: Request, actor: Seller, repo: Repository):
    branch_id = await lock_branch(repo, actor)
    sale = await branch_document(repo, Sale, branch_id, sale_id, lock=True)
    if sale.status != "held":
        raise HTTPException(409, "Only held sales can be resumed")
    before = master_data(sale)
    await validate_people(repo, sale.customer_id, sale.family_member_id, sale.doctor_id)
    sale.custom_fields = await validate_custom_fields(repo, "sale", {}, existing=sale.custom_fields)
    lines = await sale_lines(repo, sale)
    batches = await lock_batches(repo, branch_id, {line.batch_id for line in lines})
    await complete_sale(repo, request, actor, sale, lines, batches, payload.payments)
    await record_transaction(repo, request, actor, sale, entity="sale", action="sale.completed", before=before)
    await commit(repo)
    result = await sale_detail(repo, sale)
    result["warnings"] = await after_commit(request, repo, branch_id, {batch.item_id for batch in batches.values()})
    return result


@router.delete("/{sale_id}", status_code=204)
async def discard_sale(sale_id: UUID, request: Request, actor: Seller, repo: Repository):
    branch_id = await lock_branch(repo, actor)
    sale = await branch_document(repo, Sale, branch_id, sale_id, lock=True)
    if sale.status != "held":
        raise HTTPException(409, "Only held sales can be discarded")
    before = master_data(sale)
    sale.status = "cancelled"
    await record_transaction(repo, request, actor, sale, entity="sale", action="sale.discarded", before=before)
    await commit(repo)
    return Response(status_code=204)


async def stage_sale_return(
    sale_id: UUID, payload: ReturnInput, request: Request, actor: TenantContext, repo: Repository,
) -> tuple[Sale, set[UUID]]:
    branch_id = await lock_branch(repo, actor)
    sale = await branch_document(repo, Sale, branch_id, sale_id, lock=True)
    if sale.status not in ("completed", "partially_returned"):
        raise HTTPException(409, "Only completed or partially returned sales can be returned")
    before = master_data(sale)
    lines = {line.id: line for line in await sale_lines(repo, sale)}
    selected = {entry.line_id: entry.qty for entry in payload.lines}
    for line_id, qty in selected.items():
        line = lines.get(line_id)
        if line is None or line.returned_qty + qty > line.qty:
            raise HTTPException(400, "Return quantity exceeds the remaining sale quantity or line is unavailable")
    batches = await lock_batches(repo, branch_id, {lines[id_].batch_id for id_ in selected if lines[id_].batch_id})
    reduced = ZERO
    for line_id, qty in selected.items():
        line = lines[line_id]
        reduced += prorate(line.line_total, line.qty, line.returned_qty, qty)
        line.returned_qty += qty
        if not line.batch_id:
            continue
        change_stock(repo, actor, batches[line.batch_id], "sale_return", qty, reference_type="sale",
                     reference_id=sale.id, reason=payload.reason)
    net_total = money(sale.paid_amount + sale.due_amount - reduced)
    refund = money(max(ZERO, sale.paid_amount - net_total))
    if payment_total(payload.payments) != refund:
        raise HTTPException(400, {"message": "Refund payments must equal the amount owed", "refund": str(refund)})
    sale.paid_amount -= refund
    sale.due_amount = money(net_total - sale.paid_amount)
    sale.status = "returned" if all(line.returned_qty == line.qty for line in lines.values()) else "partially_returned"
    record_payments(repo, actor, branch_id, payload.payments, "outflow", "sale_return", sale.id)
    ledger(repo, branch_id, "customer", sale.customer_id, "sale_return", sale.id, debit=refund, credit=reduced)
    await record_transaction(
        repo, request, actor, sale, entity="sale", action="sale.return", before=before,
        details={"reason": payload.reason, "returned_lines": [entry.model_dump() for entry in payload.lines]},
    )
    return sale, {batch.item_id for batch in batches.values()}


@router.post("/{sale_id}/return")
async def return_sale(sale_id: UUID, payload: ReturnInput, request: Request, actor: Seller, repo: Repository):
    sale, item_ids = await stage_sale_return(sale_id, payload, request, actor, repo)
    await commit(repo)
    result = await sale_detail(repo, sale)
    result["warnings"] = await after_commit(request, repo, sale.branch_id, item_ids)
    return result


@router.get("")
async def list_sales(
    actor: Seller, repo: Repository, branch_id: UUID | None = None, customer_id: UUID | None = None,
    status: SaleStatus | None = None, date_from: date | None = None, date_to: date | None = None,
    limit: PageLimit = 25, offset: PageOffset = 0,
):
    branch = await branch_id_for(repo, actor, branch_id)
    query = date_range(repo.select(Sale).where(Sale.branch_id == branch), Sale.created_at, date_from, date_to,
                       timestamp=True)
    if customer_id is not None:
        query = query.where(Sale.customer_id == customer_id)
    if status is not None:
        query = query.where(Sale.status == status)
    return await page(repo, query, (Sale.created_at.desc(), Sale.id.desc()), limit, offset)


@router.get("/{sale_id}")
async def get_sale(sale_id: UUID, actor: Seller, repo: Repository):
    branch = await branch_id_for(repo, actor)
    return await sale_detail(repo, await branch_document(repo, Sale, branch, sale_id))
