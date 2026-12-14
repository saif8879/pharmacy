"""One family per tenant. Every operating business uses a real branch ledger."""

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, UploadFile
from pydantic import EmailStr, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import undefer

from app.admin import enforce_limit, lock_tenant, verify_unique_contact
from app.audit import record_audit_log
from app.dependencies import Context, Owner, Repository, TenantContext, accessible_branches
from app.finance import settle
from app.master_schemas import CustomerCreate, GstRate
from app.masters import PageLimit, PageOffset, matching_customer, phone_match, save_master
from app.models import (
    AuditLog,
    Branch,
    BusinessContact,
    Customer,
    Expense,
    FamilyGrant,
    Item,
    ItemBatch,
    Payment,
    Sale,
    SaleItem,
    User,
)
from app.report_data import SALE_STATES, tenant_zone
from app.reports import attachment
from app.sales import sale_detail, save_sale
from app.schemas import Input, Name, Password, ShortText
from app.security import hash_password
from app.transaction_schemas import Money, PositiveMoney, Quantity, Reason, SaleCreate, SaleLineInput, Settlement
from app.transactions import branch_document, commit, lock_branch
from app.whatsapp_delivery import invoice_pdf

router = APIRouter(prefix="/api/v1/family", tags=["Family businesses"])
Role = Literal["manager", "accountant", "viewer"]
Category = Literal["rent", "salaries", "inventory", "transportation", "electricity", "other"]


def account(actor):
    if actor.support_mode or actor.role not in ("owner_admin", "family_member"):
        raise HTTPException(403, "Family business access required")
    return actor.role == "owner_admin" and actor.user.branch_id is None


@dataclass
class Access:
    actor: TenantContext
    role: str
    financial: bool

    @property
    def branch(self):
        return self.actor.branch_id

    def require(self, *roles, finance=False):
        if self.role != "owner" and (self.role not in roles or (finance and not self.financial)):
            raise HTTPException(403, "This business permission is required")


async def business(branch_id: UUID, request: Request, response: Response, actor: Context, repo: Repository):
    account(actor)
    response.headers["Cache-Control"] = "no-store"
    scoped = replace(actor, branch_id=branch_id)
    if request.method != "GET":
        await lock_branch(repo, scoped)
    elif not await repo.session.scalar(accessible_branches(repo, actor.user).where(Branch.id == branch_id)):
        raise HTTPException(403, "Business access denied")
    if actor.role == "owner_admin":
        return Access(scoped, "owner", True)
    grant = await repo.session.scalar(
        repo.select(FamilyGrant).where(FamilyGrant.user_id == actor.user_id, FamilyGrant.branch_id == branch_id)
    )
    if not grant:
        raise HTTPException(403, "Business access denied")
    return Access(scoped, grant.role, grant.financial)


Business = Annotated[Access, Depends(business)]


async def log(repo, request, actor, branch, action, target, **details):
    await record_audit_log(
        repo,
        request,
        user_id=actor.user_id,
        action="family." + action,
        entity_type="business",
        entity_id=target,
        new_values={"branch_id": branch, **details},
    )


@router.get("/businesses")
async def businesses(actor: Context, repo: Repository, response: Response):
    manage = account(actor)
    response.headers["Cache-Control"] = "no-store"
    query = (
        repo.select(Branch).order_by(Branch.name, Branch.id) if manage else accessible_branches(repo, actor.user)
    )
    grants = {
        g.branch_id: g
        for g in await repo.session.scalars(repo.select(FamilyGrant).where(FamilyGrant.user_id == actor.user_id))
    }
    return {
        "manage": manage,
        "today": datetime.now(tenant_zone(actor.tenant)).date(),
        "items": [
            {
                "id": b.id,
                "name": b.name,
                "code": b.code,
                "address": b.address,
                "active": b.is_active,
                "role": grants[b.id].role if b.id in grants else "owner",
                "financial": grants[b.id].financial if b.id in grants else True,
            }
            for b in await repo.session.scalars(query)
            if actor.role == "owner_admin" or b.id in grants
        ],
    }


def owner_only(owner):
    if not account(owner):
        raise HTTPException(403, "The family account owner manages membership")


@router.get("/members")
async def members(owner: Owner, repo: Repository):
    owner_only(owner)
    users = repo.select(User).where(User.role == "family_member").order_by(User.full_name)
    grants = list(await repo.session.scalars(repo.select(FamilyGrant)))
    return [
        {
            "id": u.id,
            "name": u.full_name,
            "email": u.email,
            "active": u.is_active,
            "grants": [
                {"branch_id": g.branch_id, "role": g.role, "financial": g.financial}
                for g in grants
                if g.user_id == u.id
            ],
        }
        for u in await repo.session.scalars(users)
    ]


class Permission(Input):
    role: Role
    financial: bool = False


class Member(Permission):
    name: Name
    email: EmailStr
    password: Password


async def grant_access(repo, request, owner, branch_id, user, permission):
    if permission.role == "accountant" and not permission.financial:
        raise HTTPException(422, "Accountants require financial access")
    if not user.is_active:
        await enforce_limit(repo, owner.tenant, User, "max_users", "user")
        user.is_active = True
    values = {"role": permission.role, "financial": permission.financial}
    await repo.session.execute(
        insert(FamilyGrant)
        .values(tenant_id=repo.tenant_id, branch_id=branch_id, user_id=user.id, **values)
        .on_conflict_do_update(index_elements=["tenant_id", "user_id", "branch_id"], set_=values)
    )
    await log(repo, request, owner, branch_id, "access_granted", user.id, **values)
    await commit(repo)
    return {"id": user.id}


@router.post("/{branch_id}/members", status_code=201)
async def add_member(data: Member, scope: Business, owner: Owner, request: Request, repo: Repository):
    owner_only(owner)
    email = data.email.lower()
    await enforce_limit(repo, owner.tenant, User, "max_users", "user")
    await verify_unique_contact(repo, email, None)
    user = User(
        id=uuid4(),
        email=email,
        full_name=data.name,
        password_hash=await hash_password(data.password),
        role="family_member",
        is_active=True,
    )
    repo.add(user)
    await repo.session.flush()
    return await grant_access(repo, request, owner, scope.branch, user, data)


async def member(repo, user_id):
    user = await repo.get(User, user_id)
    if not user or user.role != "family_member":
        raise HTTPException(404, "Member not found")
    return user


@router.put("/{branch_id}/members/{user_id}")
async def change_access(
    user_id: UUID, data: Permission, scope: Business, owner: Owner, request: Request, repo: Repository
):
    owner_only(owner)
    return await grant_access(repo, request, owner, scope.branch, await member(repo, user_id), data)


@router.delete("/{branch_id}/members/{user_id}", status_code=204)
async def revoke(user_id: UUID, branch_id: UUID, owner: Owner, request: Request, repo: Repository):
    owner_only(owner)
    await lock_tenant(repo, owner)
    user = await member(repo, user_id)
    grants = repo.select(FamilyGrant).where(FamilyGrant.user_id == user.id)
    grant = await repo.session.scalar(grants.where(FamilyGrant.branch_id == branch_id))
    if not grant:
        raise HTTPException(404, "Access not found")
    await repo.session.delete(grant)
    await repo.session.flush()
    if not await repo.session.scalar(grants.limit(1)):
        user.is_active = False
    await log(repo, request, owner, branch_id, "access_revoked", user.id)
    await commit(repo)
    return Response(status_code=204)


async def listing(repo, query, limit, offset):
    total = await repo.session.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    items = (await repo.session.execute(query.limit(limit).offset(offset))).mappings()
    return {"items": [dict(row) for row in items], "total": total, "limit": limit, "offset": offset}


def costs(repo, branch):
    return repo.select(Expense).where(Expense.branch_id == branch)


@router.post("/{branch_id}/expenses", status_code=201)
async def record_expense(
    scope: Business,
    repo: Repository,
    request: Request,
    category: Annotated[Category, Form()],
    description: Annotated[Name, Form()],
    amount: Annotated[PositiveMoney, Form()],
    incurred_on: Annotated[date, Form()],
    receipt: UploadFile | None = None,
):
    scope.require("manager", "accountant", finance=True)
    if incurred_on > datetime.now(tenant_zone(scope.actor.tenant)).date():
        raise HTTPException(422, "An expense cannot be in the future")
    row = Expense(
        id=uuid4(),
        created_by=scope.actor.user_id,
        branch_id=scope.branch,
        category=category,
        incurred_on=incurred_on,
        description=description,
        amount=amount,
    )
    if receipt:
        body = await receipt.read(5 * 1024 * 1024 + 1)
        if len(body) > 5 * 1024 * 1024:
            raise HTTPException(413, "Receipt exceeds 5 MB")
        kinds = {b"%PDF-": "application/pdf", b"\xff\xd8\xff": "image/jpeg", b"\x89PNG\r\n\x1a\n": "image/png"}
        row.media_type = next((v for magic, v in kinds.items() if body.startswith(magic)), None)
        if not row.media_type or row.media_type != receipt.content_type:
            raise HTTPException(422, "Upload a PDF, JPEG or PNG receipt")
        row.receipt = body
    repo.add(row)
    await log(
        repo,
        request,
        scope.actor,
        scope.branch,
        "expense_recorded",
        row.id,
        category=category,
        amount=amount,
        incurred_on=incurred_on,
    )
    await commit(repo)
    return {"id": row.id}


@router.get("/{branch_id}/expenses")
async def expenses(
    scope: Business, repo: Repository, start: date, end: date, limit: PageLimit = 25, offset: PageOffset = 0
):
    scope.require("manager", "accountant", finance=True)
    query = costs(repo, scope.branch).join(
        User, (User.id == Expense.created_by) & (User.tenant_id == Expense.tenant_id)
    )
    return await listing(
        repo,
        query.where(Expense.incurred_on.between(start, end))
        .with_only_columns(
            Expense.id,
            Expense.incurred_on,
            Expense.description,
            Expense.category,
            Expense.amount,
            Expense.voided_at,
            Expense.void_reason,
            Expense.media_type,
            User.full_name.label("recorded_by"),
        )
        .order_by(Expense.incurred_on.desc(), Expense.created_at.desc(), Expense.id),
        limit,
        offset,
    )


@router.get("/{branch_id}/expenses/{id}/receipt")
async def download_receipt(id: UUID, scope: Business, repo: Repository, request: Request):
    scope.require("manager", "accountant", finance=True)
    row = await repo.session.scalar(
        costs(repo, scope.branch).where(Expense.id == id).options(undefer(Expense.receipt))
    )
    if not row or not row.receipt:
        raise HTTPException(404, "Receipt not found")
    ext = row.media_type.split("/")[-1]
    await log(repo, request, scope.actor, scope.branch, "receipt_download", id)
    await commit(repo)
    return Response(
        row.receipt,
        media_type=row.media_type,
        headers={**attachment(f"expense-{id}.{ext}"), "X-Content-Type-Options": "nosniff"},
    )


class Void(Input):
    reason: Reason


@router.post("/{branch_id}/expenses/{id}/void")
async def void(id: UUID, data: Void, scope: Business, repo: Repository, request: Request):
    scope.require()
    row = await branch_document(repo, Expense, scope.branch, id, lock=True)
    if row.voided_at:
        raise HTTPException(409, "Already voided")
    row.voided_at, row.void_reason = datetime.now(UTC), data.reason
    await log(repo, request, scope.actor, scope.branch, "expense_voided", id, reason=data.reason)
    await commit(repo)
    return {"id": id}


def completed(repo, branch):
    return repo.select(Sale).where(Sale.branch_id == branch, Sale.status.in_(SALE_STATES))


def contacts(repo, branch):
    return repo.select(BusinessContact).where(BusinessContact.branch_id == branch)


def crm(repo, branch):
    totals = (
        completed(repo, branch)
        .where(Sale.status != "returned")
        .with_only_columns(
            Sale.customer_id,
            func.count().label("visits"),
            func.sum(Sale.paid_amount + Sale.due_amount).label("purchases"),
            func.sum(Sale.due_amount).label("outstanding"),
            func.max(Sale.completed_at).label("last_purchase"),
        )
        .group_by(Sale.customer_id)
        .subquery()
    )
    info = contacts(repo, branch).subquery()
    return (
        repo.select(Customer)
        .outerjoin(totals, totals.c.customer_id == Customer.id)
        .outerjoin(info, info.c.customer_id == Customer.id)
        .where(
            or_(
                totals.c.customer_id.is_not(None),
                info.c.id.is_not(None),
                Customer.id.in_(completed(repo, branch).with_only_columns(Sale.customer_id)),
            )
        )
        .with_only_columns(
            Customer.id,
            Customer.name,
            Customer.phone,
            Customer.address,
            info.c.notes,
            info.c.follow_up,
            func.coalesce(totals.c.visits, 0).label("visits"),
            func.coalesce(totals.c.purchases, 0).label("purchases"),
            func.coalesce(totals.c.outstanding, 0).label("outstanding"),
            totals.c.last_purchase,
            case((totals.c.visits > 1, "regular"), else_="new").label("segment"),
        )
    )


async def linked(repo, scope, customer_id):
    if not await repo.session.scalar(crm(repo, scope.branch).where(Customer.id == customer_id)):
        raise HTTPException(404, "Customer not found in this business")


@router.get("/{branch_id}/customers")
async def customers(
    scope: Business, repo: Repository, q: str = "", due: bool = False, limit: PageLimit = 25, offset: PageOffset = 0
):
    scope.require("manager", "accountant")
    query = crm(repo, scope.branch)
    if q.strip():
        query = query.where(
            or_(
                Customer.name.icontains(q.strip(), autoescape=True),
                Customer.phone.icontains(q.strip(), autoescape=True),
                phone_match(q.strip()),
            )
        )
    if due:
        query = query.where(
            query.selected_columns.follow_up <= datetime.now(tenant_zone(scope.actor.tenant)).date()
        )
    return await listing(
        repo,
        query.order_by(query.selected_columns.follow_up.asc().nullslast(), Customer.name, Customer.id),
        limit,
        offset,
    )


class Contact(Input):
    notes: str = Field("", max_length=3000)
    follow_up: date | None = None


class NewContact(Contact):
    name: Name
    phone: ShortText
    address: str | None = Field(None, max_length=1000)
    custom_fields: dict = Field(default_factory=dict)


async def note(repo, scope, request, customer_id, data, *, new=False):
    values = dict(notes=data.notes, follow_up=data.follow_up)
    op = insert(BusinessContact).values(
        tenant_id=repo.tenant_id, branch_id=scope.branch, customer_id=customer_id, **values
    )
    if new:
        op = op.on_conflict_do_nothing()
    else:
        op = op.on_conflict_do_update(index_elements=["tenant_id", "branch_id", "customer_id"], set_=values)
    if not await repo.session.scalar(op.returning(BusinessContact.id)):
        raise HTTPException(409, "Customer already linked. Edit the existing contact.")
    await log(
        repo,
        request,
        scope.actor,
        scope.branch,
        "customer_added" if new else "follow_up",
        customer_id,
        follow_up=data.follow_up,
    )
    await commit(repo)
    return {"id": customer_id}


@router.post("/{branch_id}/customers", status_code=201)
async def create_customer(data: NewContact, scope: Business, request: Request, repo: Repository):
    scope.require("manager")
    customer = await matching_customer(repo, data.phone)
    if customer:
        if scope.role != "owner" or customer.name.casefold() != data.name.casefold():
            raise HTTPException(
                409, "Existing profile. Ask the owner to confirm and link the same name and number."
            )
    else:
        payload = CustomerCreate(
            name=data.name, phone=data.phone, address=data.address, custom_fields=data.custom_fields
        )
        customer = await save_master(request, scope.actor, repo, Customer, "customer", payload, commit_now=False)
    return await note(repo, scope, request, customer.id, data, new=True)


@router.put("/{branch_id}/customers/{customer_id}")
async def annotate(customer_id: UUID, data: Contact, scope: Business, request: Request, repo: Repository):
    scope.require("manager", "accountant")
    await linked(repo, scope, customer_id)
    return await note(repo, scope, request, customer_id, data)


@router.post("/{branch_id}/payments", status_code=201)
async def collect(data: Settlement, scope: Business, repo: Repository, request: Request):
    scope.require("manager", "accountant", finance=True)
    if data.party_type != "customer":
        raise HTTPException(422, "Select a customer")
    await linked(repo, scope, data.party_id)
    return await settle(data, request, scope.actor, repo)


@router.get("/{branch_id}/stock")
async def stock(scope: Business, repo: Repository, q: str = ""):
    scope.require("manager")
    return [
        dict(row)
        for row in (
            await repo.session.execute(
                repo.select(ItemBatch)
                .join(Item, (Item.id == ItemBatch.item_id) & (Item.tenant_id == ItemBatch.tenant_id))
                .where(
                    ItemBatch.branch_id == scope.branch,
                    ItemBatch.qty_on_hand > 0,
                    Item.is_active,
                    ItemBatch.expiry_date >= func.current_date(),
                    or_(
                        Item.brand_name.icontains(q, autoescape=True),
                        ItemBatch.batch_no.icontains(q, autoescape=True),
                    ),
                )
                .with_only_columns(
                    ItemBatch.id,
                    Item.brand_name,
                    ItemBatch.batch_no,
                    ItemBatch.sale_rate,
                    Item.gst_rate,
                    ItemBatch.qty_on_hand,
                    ItemBatch.expiry_date,
                )
                .order_by(Item.brand_name, ItemBatch.expiry_date, ItemBatch.id)
                .limit(50)
            )
        ).mappings()
    ]


class Service(Input):
    service_name: Name
    batch_id: None = None
    unit_cost: Money
    unit_price: PositiveMoney
    qty: Quantity
    discount_amount: Money = 0
    tax_rate: GstRate = 0


class BusinessSale(SaleCreate):
    status: Literal["completed"] = "completed"
    family_member_id: None = None
    doctor_id: None = None
    lines: list[SaleLineInput | Service] = Field(min_length=1, max_length=200)


@router.post("/{branch_id}/sales", status_code=201)
async def create_sale(data: BusinessSale, scope: Business, repo: Repository, request: Request):
    scope.require("manager")
    if data.customer_id:
        await linked(repo, scope, data.customer_id)
    if any(isinstance(line, SaleLineInput) and line.tax_rate is not None for line in data.lines):
        raise HTTPException(422, "Use the recorded product tax rate")
    result = await save_sale(data, request, scope.actor, repo)
    return {k: result[k] for k in ("id", "invoice_no", "grand_total", "due_amount", "warnings")}


def invoices(repo, branch):
    day = func.coalesce(Sale.completed_at, Sale.created_at)
    return (
        completed(repo, branch)
        .outerjoin(Customer, (Customer.id == Sale.customer_id) & (Customer.tenant_id == Sale.tenant_id))
        .outerjoin(User, (User.id == Sale.created_by) & (User.tenant_id == Sale.tenant_id))
        .with_only_columns(
            Sale.id,
            Sale.invoice_no,
            day.label("sold_at"),
            func.coalesce(Customer.name, "Walk-in").label("customer"),
            Sale.discount_total,
            (Sale.paid_amount + Sale.due_amount).label("total"),
            Sale.paid_amount.label("paid"),
            Sale.due_amount.label("pending"),
            User.full_name.label("created_by"),
            Sale.status,
            case(
                (Sale.status == "returned", "returned"),
                (Sale.due_amount == 0, "paid"),
                (Sale.paid_amount > 0, "partial"),
                else_="unpaid",
            ).label("payment_status"),
        )
        .order_by(day.desc(), Sale.id)
    )


@router.get("/{branch_id}/sales")
async def sales(
    scope: Business,
    repo: Repository,
    start: date | None = None,
    end: date | None = None,
    customer_id: UUID | None = None,
    limit: PageLimit = 25,
    offset: PageOffset = 0,
):
    scope.require("manager", "accountant")
    from app.report_data import ReportScope

    zone = tenant_zone(scope.actor.tenant)
    query = ReportScope(repo, scope.branch, zone, datetime.now(zone).date(), start, end).period(
        invoices(repo, scope.branch), func.coalesce(Sale.completed_at, Sale.created_at), timestamp=True
    )
    if customer_id:
        query = query.where(Sale.customer_id == customer_id)
    result = await listing(repo, query, limit, offset)
    by_id = {row["id"]: row for row in result["items"]}
    for row in by_id.values():
        row.update(lines=[], payments=[])
    for ref, name, qty, returned, rate, discount in await repo.session.execute(
        repo.select(SaleItem)
        .outerjoin(Item, (Item.id == SaleItem.item_id) & (Item.tenant_id == SaleItem.tenant_id))
        .where(SaleItem.sale_id.in_(by_id.keys()))
        .with_only_columns(
            SaleItem.sale_id,
            func.coalesce(Item.brand_name, SaleItem.service_name),
            SaleItem.qty,
            SaleItem.returned_qty,
            SaleItem.unit_price,
            SaleItem.discount_amount,
        )
    ):
        by_id[ref]["lines"].append(dict(name=name, qty=qty, returned=returned, rate=rate, discount=discount))
    for p in await repo.session.scalars(
        repo.select(Payment)
        .where(
            Payment.branch_id == scope.branch,
            Payment.reference_type.in_(("sale", "sale_return")),
            Payment.reference_id.in_(by_id.keys()),
        )
        .order_by(Payment.paid_at)
    ):
        by_id[p.reference_id]["payments"].append(
            dict(at=p.paid_at, amount=p.amount, direction=p.direction, mode=p.mode)
        )
    return result


@router.get("/{branch_id}/sales/{id}/invoice")
async def invoice(id: UUID, scope: Business, repo: Repository, request: Request):
    scope.require("manager", "accountant")
    sale = await branch_document(repo, Sale, scope.branch, id)
    if sale.status not in SALE_STATES:
        raise HTTPException(409, "Only posted invoices are available")
    detail = await sale_detail(repo, sale)
    detail["created_at"] = (sale.completed_at or sale.created_at).astimezone(tenant_zone(scope.actor.tenant))
    await log(repo, request, scope.actor, scope.branch, "invoice_download", id)
    await commit(repo)
    return Response(invoice_pdf(detail), media_type="application/pdf", headers=attachment(f"invoice-{id}.pdf"))


@router.get("/{branch_id}/activity")
async def activity(scope: Business, repo: Repository, limit: PageLimit = 25, offset: PageOffset = 0):
    scope.require("manager", "accountant", finance=True)
    sales = completed(repo, scope.branch).with_only_columns(Sale.id)
    receipts = (
        repo.select(Payment)
        .where(Payment.branch_id == scope.branch, Payment.reference_type == "sale")
        .with_only_columns(Payment.id)
    )
    query = (
        repo.select(AuditLog)
        .outerjoin(User, (AuditLog.user_id == User.id) & (User.tenant_id == AuditLog.tenant_id))
        .where(
            or_(
                (AuditLog.action.like("family.%") & (AuditLog.new_values["branch_id"].astext == str(scope.branch))),
                (AuditLog.action.in_(("sale.completed", "sale.return")) & AuditLog.entity_id.in_(sales)),
                ((AuditLog.action == "payment.settle") & AuditLog.entity_id.in_(receipts)),
                (AuditLog.action.in_(("branch.create", "branch.update")) & (AuditLog.entity_id == scope.branch)),
            )
        )
        .with_only_columns(
            AuditLog.id, AuditLog.action, AuditLog.created_at, User.full_name.label("member"), AuditLog.entity_id
        )
    )
    return await listing(repo, query.order_by(AuditLog.created_at.desc(), AuditLog.id), limit, offset)
