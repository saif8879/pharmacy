from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func

from app.audit import record_audit_log
from app.wa_core import sale_event
from app.dependencies import Repository, TenantContext, require_roles
from app.masters import PageLimit, PageOffset, master_data, master_or_404
from app.models import Customer, LedgerEntry, Purchase, Sale, Supplier
from app.transaction_schemas import PartyType, Settlement, Tender
from app.transactions import ZERO, after_commit, branch_id_for, commit, ledger, lock_branch, record_payments

router = APIRouter(prefix="/api/v1", tags=["payments and ledger"])
FinanceUser = Annotated[TenantContext, Depends(require_roles("owner_admin", "accountant"))]


async def validate_party(repo, party_type, party_id):
    return await master_or_404(repo, Supplier if party_type == "supplier" else Customer, party_id)


def ledger_query(repo, branch_id, party_type, party_id):
    return repo.select(LedgerEntry).where(
        LedgerEntry.branch_id == branch_id, LedgerEntry.party_type == party_type, LedgerEntry.party_id == party_id,
    )


def balance_change(party_type):
    if party_type == "supplier":
        return LedgerEntry.credit - LedgerEntry.debit
    return LedgerEntry.debit - LedgerEntry.credit


@router.post("/payments/settle", status_code=201)
async def settle(payload: Settlement, request: Request, actor: FinanceUser, repo: Repository):
    branch_id = await lock_branch(repo, actor)
    await validate_party(repo, payload.party_type, payload.party_id)
    supplier = payload.party_type == "supplier"
    model = Purchase if supplier else Sale
    party_id = Purchase.supplier_id if supplier else Sale.customer_id
    query = repo.select(model).where(
        model.branch_id == branch_id, party_id == payload.party_id, model.due_amount > ZERO,
        model.status.in_(("completed",) if supplier else ("completed", "partially_returned")),
    ).order_by(model.created_at if supplier else func.coalesce(Sale.completed_at, Sale.created_at),
               model.id).with_for_update()
    documents = list(await repo.session.scalars(query))
    balance_query = ledger_query(repo, branch_id, payload.party_type, payload.party_id).with_only_columns(
        func.coalesce(func.sum(balance_change(payload.party_type)), 0),
    )
    balance = await repo.session.scalar(balance_query)
    outstanding = min(sum((document.due_amount for document in documents), ZERO), balance)
    if payload.amount > outstanding:
        raise HTTPException(400, "Settlement exceeds outstanding balance in the active branch")
    remaining = payload.amount
    direction = "outflow" if supplier else "inflow"
    reference_type = "purchase" if supplier else "sale"
    payments = []
    allocations = []
    for document in documents:
        allocated = min(remaining, document.due_amount)
        document.due_amount -= allocated
        document.paid_amount += allocated
        tender = Tender(mode=payload.mode, amount=allocated, external_ref=payload.external_ref)
        payments.extend(record_payments(repo, actor, branch_id, [tender], direction, reference_type, document.id))
        ledger(
            repo, branch_id, payload.party_type, payload.party_id, "settlement", document.id,
            debit=allocated if supplier else ZERO, credit=ZERO if supplier else allocated,
        )
        allocations.append({"document_id": document.id, "amount": allocated})
        remaining -= allocated
        if not remaining:
            break
    await repo.session.flush()
    if not supplier:
        await sale_event(repo, documents[0], request.app.state.config, "payment", payments[0].id)
    await record_audit_log(
        repo, request, user_id=actor.user_id, action="payment.settle", entity_type="payment",
        entity_id=payments[0].id, old_values={"outstanding": outstanding}, new_values={
            "party_type": payload.party_type, "party_id": payload.party_id, "direction": direction,
            "amount": payload.amount, "outstanding": outstanding - payload.amount, "allocations": allocations,
        },
    )
    await commit(repo)
    warnings = await after_commit(request, repo, branch_id, set())
    return {
        "payments": [master_data(payment) for payment in payments], "allocations": allocations,
        "outstanding": outstanding - payload.amount, "warnings": warnings,
    }


@router.get("/ledger")
async def party_ledger(
    party_type: PartyType, party_id: UUID, actor: FinanceUser, repo: Repository, branch_id: UUID | None = None,
    limit: PageLimit = 25, offset: PageOffset = 0,
):
    selected = await branch_id_for(repo, actor, branch_id)
    await validate_party(repo, party_type, party_id)
    query = ledger_query(repo, selected, party_type, party_id)
    change = balance_change(party_type)
    totals = query.with_only_columns(func.count(), func.coalesce(func.sum(change), 0))
    total, balance = (await repo.session.execute(totals)).one()
    running = func.sum(change).over(order_by=(LedgerEntry.entry_date, LedgerEntry.id), rows=(None, 0))
    rows = await repo.session.execute(query.add_columns(running).order_by(
        LedgerEntry.entry_date.desc(), LedgerEntry.id.desc(),
    ).limit(limit).offset(offset))
    return {
        "party_type": party_type, "party_id": party_id, "branch_id": selected, "balance": balance,
        "items": [{**master_data(entry), "running_balance": running_balance} for entry, running_balance in rows],
        "total": total, "limit": limit, "offset": offset,
    }
