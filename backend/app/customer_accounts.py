from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import func

from app.audit import record_audit_log
from app.dependencies import Owner, Repository, TenantContext, require_roles
from app.masters import PageLimit, PageOffset, master_or_404
from app.models import Branch, CreditPolicy, Customer, CustomerCare, CustomerFamilyMember, Item, Payment, Sale, SaleItem
from app.report_data import SALE_STATES, family_id, tenant_zone
from app.schemas import Input
from app.transaction_schemas import Money
from app.transactions import ZERO, commit, lock_branch

router = APIRouter(prefix="/api/v1", tags=["Customer accounts"])
Reader = Annotated[TenantContext, Depends(require_roles("owner_admin", "pharmacist", "cashier", "accountant"))]
Clinical = Annotated[TenantContext, Depends(require_roles("owner_admin", "pharmacist"))]


class Policy(Input):
    credit_limit: Money | None = None
    max_days: int | None = Field(None, ge=1, le=36500)


class Care(Input):
    conditions: str = Field(max_length=500)
    medical_consent: bool
    credit_consent: bool
    version: int = Field(ge=0)


async def policy_for(repo):
    return await repo.session.scalar(repo.select(CreditPolicy))


def private(actor, response):
    if actor.support_mode:
        raise HTTPException(403, "Customer account access is unavailable in support mode")
    response.headers["Cache-Control"] = "no-store"


@router.get("/settings/credit")
async def read_policy(actor: Owner, repo: Repository, response: Response):
    private(actor, response)
    row = await policy_for(repo)
    return Policy.model_validate(row, from_attributes=True) if row else Policy()


@router.put("/settings/credit")
async def update_policy(data: Policy, actor: Owner, request: Request, repo: Repository):
    await lock_branch(repo, actor)
    row = await policy_for(repo)
    if not row:
        row = CreditPolicy()
        repo.add(row)
    row.max_days, row.credit_limit = data.max_days, data.credit_limit
    await record_audit_log(repo, request, user_id=actor.user_id, action="credit.policy_update",
                           entity_type="tenant", entity_id=repo.tenant_id, new_values=data.model_dump())
    await commit(repo)
    return data


@router.put("/customers/{customer_id}/care")
async def update_care(customer_id: UUID, data: Care, actor: Clinical, request: Request, repo: Repository):
    await lock_branch(repo, actor)
    await master_or_404(repo, Customer, customer_id)
    care = await repo.get(CustomerCare, customer_id, lock=True)
    if (care.version if care else 0) != data.version:
        raise HTTPException(409, "This profile changed. Reopen the editor to review the latest version.")
    if not care:
        care = CustomerCare(id=customer_id)
        repo.add(care)
    care.conditions = " ".join(data.conditions.split())
    care.medical_consent = data.medical_consent
    care.credit_consent = data.credit_consent
    care.version = data.version + 1
    await record_audit_log(repo, request, user_id=actor.user_id, action="customer.care_update",
                           entity_type="customer", entity_id=customer_id, new_values={
                               "conditions_recorded": bool(care.conditions), "version": care.version,
                               "medical_consent": care.medical_consent, "credit_consent": care.credit_consent,
                           })
    await commit(repo)
    return {"version": care.version}


def customer_sales(repo, customer_id):
    return repo.select(Sale).where(Sale.customer_id == customer_id, Sale.status.in_(SALE_STATES))


async def balances(repo, tenant, customer_id, branch):
    posted = func.coalesce(Sale.completed_at, Sale.created_at)
    query = customer_sales(repo, customer_id).where(Sale.due_amount > 0).with_only_columns(
        func.sum(Sale.due_amount), func.min(posted),
        func.sum(Sale.due_amount).filter(Sale.branch_id == branch),
    )
    total, oldest, local = (await repo.session.execute(query)).one()
    zone = tenant_zone(tenant)
    age = (datetime.now(zone).date() - oldest.astimezone(zone).date()).days if oldest else None
    return total or ZERO, age, local or ZERO


@router.get("/customers/{customer_id}/account")
async def customer_account(customer_id: UUID, actor: Reader, repo: Repository, response: Response):
    private(actor, response)
    customer = await master_or_404(repo, Customer, customer_id)
    care = await repo.get(CustomerCare, customer_id)
    policy = await policy_for(repo)
    total, age, local = await balances(repo, actor.tenant, customer_id, actor.branch_id)
    clinical = actor.role in ("owner_admin", "pharmacist")
    return {
        "name": customer.name, "phone": customer.phone, "outstanding": total, "branch_due": local,
        "oldest_days": age, "credit_limit": policy.credit_limit if policy else None,
        "max_days": policy.max_days if policy else None,
        "care": (Care.model_validate(care, from_attributes=True) if care else
                 Care(conditions="", version=0, medical_consent=False, credit_consent=False)) if clinical else None,
        "medical_flag": bool(actor.role != "accountant" and care and care.conditions),
        "medical_alert": bool(actor.role != "accountant" and care and care.medical_consent and care.conditions),
        "credit_alert": bool(care and care.credit_consent),
    }


@router.get("/customers/{customer_id}/activity")
async def activity(customer_id: UUID, actor: Reader, repo: Repository, response: Response,
                   limit: PageLimit = 10, offset: PageOffset = 0,
                   scope: Literal["individual", "family"] = "individual", patient_id: UUID | None = None):
    private(actor, response)
    customer = await master_or_404(repo, Customer, customer_id)
    query = customer_sales(repo, customer_id)
    if scope == "family":
        accounts = repo.select(Customer).where(
            family_id() == (customer.family_primary_id or customer.id),
        ).with_only_columns(Customer.id)
        query = repo.select(Sale).where(Sale.customer_id.in_(accounts), Sale.status.in_(SALE_STATES))
    if patient_id:
        query = query.where(func.coalesce(Sale.family_member_id, Sale.customer_id) == patient_id)
    total = await repo.session.scalar(query.with_only_columns(func.count()))
    sales = await repo.session.scalars(query.order_by(
        func.coalesce(Sale.completed_at, Sale.created_at).desc(), Sale.id.desc(),
    ).limit(limit).offset(offset))
    records = {s.id: {"id": s.id, "branch_id": s.branch_id, "invoice": s.invoice_no,
                      "customer_id": s.customer_id, "family_member_id": s.family_member_id,
                      "net_total": s.paid_amount + s.due_amount,
                      "date": s.completed_at or s.created_at, "total": s.grand_total, "status": s.status,
                      "paid": s.paid_amount, "due": s.due_amount, "payments": [], "items": []} for s in sales}
    if records:
        branches = await repo.session.scalars(repo.select(Branch).where(
            Branch.id.in_({r["branch_id"] for r in records.values()})))
        names = {b.id: b.name for b in branches}
        customers = await repo.session.scalars(repo.select(Customer).where(
            Customer.id.in_({r["customer_id"] for r in records.values()})))
        people = {c.id: c.name for c in customers}
        dependents = {r["family_member_id"] for r in records.values() if r["family_member_id"]}
        if dependents:
            people.update({p.id: p.name for p in await repo.session.scalars(
                repo.select(CustomerFamilyMember).where(CustomerFamilyMember.id.in_(dependents)))})
        for record in records.values():
            record["branch"] = names.get(record["branch_id"])
            record["customer"] = people.get(record["customer_id"])
            record["patient"] = people.get(record["family_member_id"] or record["customer_id"])
        if actor.role in ("owner_admin", "pharmacist"):
            items = repo.select(SaleItem).where(SaleItem.sale_id.in_(records.keys())).outerjoin(
                Item, (Item.id == SaleItem.item_id) & (Item.tenant_id == SaleItem.tenant_id),
            ).with_only_columns(SaleItem.sale_id, func.coalesce(Item.brand_name, SaleItem.service_name), SaleItem.qty, SaleItem.returned_qty)
            for sale_id, name, qty, returned in await repo.session.execute(items):
                records[sale_id]["items"].append({"name": name, "qty": qty, "returned": returned})
        payments = repo.select(Payment).where(
            Payment.reference_type.in_(("sale", "sale_return")), Payment.reference_id.in_(records.keys()),
        ).order_by(Payment.paid_at, Payment.id)
        for p in await repo.session.scalars(payments):
            records[p.reference_id]["payments"].append({
                "date": p.paid_at, "amount": p.amount, "mode": p.mode, "direction": p.direction,
            })
    return {"items": list(records.values()), "limit": limit, "offset": offset, "total": total}
