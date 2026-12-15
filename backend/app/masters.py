import re
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.admin import apply_changes, audit_change, commit
from app.custom_fields import Entity, validate_custom_fields
from app.dependencies import Context, Repository, TenantContext, require_roles
from app.master_schemas import (
    CustomerCreate, CustomerPatch, DoctorCreate, DoctorPatch, FamilyCreate, FamilyPatch,
    ItemCreate, ItemPatch, MasterInput, MasterPage, SupplierCreate, SupplierPatch,
)
from app.medicine_index import sync_saved_item
from app.models import Base, Customer, CustomerFamilyMember, Doctor, Item, Sale, Supplier, Tenant
from app.repository import TenantRepository
from app.wa_core import consent, detach, ensure_link, phone

router = APIRouter(prefix="/api/v1", tags=["masters"])
CustomerWriter = Annotated[TenantContext, Depends(require_roles("owner_admin", "pharmacist", "cashier"))]
SupplierWriter = Annotated[TenantContext, Depends(require_roles("owner_admin", "purchase_manager"))]
DoctorWriter = Annotated[TenantContext, Depends(require_roles("owner_admin", "pharmacist"))]
ItemWriter = Annotated[TenantContext, Depends(require_roles("owner_admin", "pharmacist", "purchase_manager"))]
SearchText = Annotated[str, Query(max_length=150)]
PageLimit = Annotated[int, Query(ge=1, le=100)]
PageOffset = Annotated[int, Query(ge=0)]


def master_data(row: Base) -> dict:
    return {column.name: getattr(row, column.name) for column in row.__table__.c
            if column.name not in {"tenant_id", "family_version"}}


def phone_match(value, column=Customer.phone):
    digits = re.sub("[^0-9]", "", value)
    if not re.fullmatch(r"\+?[0-9() .-]+", value.strip()) or not 8 <= len(digits) <= 15:
        return column == value
    options = [digits]
    if re.fullmatch(r"(91)?[6-9]\d{9}", digits):
        options = [digits[-10:], "91" + digits[-10:]]
    return func.regexp_replace(column, "[^0-9]", "", "g").in_(options)


async def matching_customer(repo, value):
    matches = list(await repo.session.scalars(repo.select(Customer).where(phone_match(value)).limit(2)))
    if len(matches) > 1:
        raise HTTPException(409, "Multiple records match this number. Verify the customer at the counter.")
    return matches[0] if matches else None


def filter_text(query, value: str, columns: tuple):
    if value := value.strip():
        tests = [column.icontains(value, autoescape=True) for column in columns]
        if any(column is Customer.phone for column in columns):
            tests.append(phone_match(value))
        query = query.where(or_(*tests))
    return query


async def master_page(
    repo: TenantRepository, model: type[Base], search: str, columns: tuple, limit: int, offset: int,
    *, active_only: bool = False,
) -> MasterPage:
    query = filter_text(repo.select(model), search, columns)
    if active_only:
        query = query.where(model.is_active.is_(True))
    total = await repo.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await repo.session.scalars(query.order_by(columns[0], model.id).limit(limit).offset(offset))
    return MasterPage(items=[master_data(row) for row in rows], total=total, limit=limit, offset=offset)


async def master_or_404[Model: Base](repo: TenantRepository, model: type[Model], id_: UUID) -> Model:
    row = await repo.get(model, id_)
    if row is None:
        raise HTTPException(404, "Record not found")
    return row


async def save_master[Model: Base](
    request: Request, actor: TenantContext, repo: TenantRepository, model: type[Model], entity: Entity,
    payload: MasterInput, *, id_: UUID | None = None, parent: Customer | None = None, commit_now: bool = True,
) -> Model:
    await repo.get(Tenant, repo.tenant_id, lock=True)
    query = repo.select(model).where(model.id == id_)
    if parent is not None:
        query = query.where(model.customer_id == parent.id)
    row = None if id_ is None else await repo.session.scalar(query.execution_options(populate_existing=True))
    if id_ is not None and row is None:
        raise HTTPException(404, "Record not found")
    before = master_data(row) if row is not None else None
    values = payload.model_dump(exclude_unset=row is not None, exclude={"custom_fields"})
    if model is Customer and "phone" in values and (not row or row.phone != values["phone"]):
        match = await matching_customer(repo, values["phone"])
        if match and match.id != id_:
            raise HTTPException(409, "This number already has a customer profile. Search by phone to reuse it.")
    if parent is not None:
        values["customer_id"] = parent.id
    values["custom_fields"] = await validate_custom_fields(
        repo, entity, payload.custom_fields, existing=row.custom_fields if row is not None else None,
    )
    if row is None:
        row = model(**values)
        repo.add(row)
    else:
        apply_changes(row, values)
        if isinstance(row, Item):
            row.updated_at = datetime.now(UTC)
    try:
        await repo.session.flush()
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) != "23505":
            raise
        raise HTTPException(409, "A record with these details already exists") from error
    if model is Customer:
        link = await ensure_link(repo, row)
        if before and phone(before["phone"]) != phone(row.phone):
            await detach(repo, link, actor.user_id, "phone.changed")
            row.whatsapp_opt_in = False
        elif before and before["whatsapp_opt_in"] and not row.whatsapp_opt_in:
            link.consent, link.paused, link.challenge = False, True, None
            link.preferences = {}
            consent(repo, link, "profile.withdraw", actor.user_id)
    action = "create" if before is None else "update"
    await audit_change(
        repo, request, actor, action=f"{entity}.{action}", entity_type=entity, entity_id=row.id,
        old_values=before, new_values=master_data(row),
    )
    if commit_now:
        await commit(repo)
    return row


async def deactivate(request: Request, actor: TenantContext, repo: TenantRepository, model, id_: UUID):
    await repo.get(Tenant, repo.tenant_id, lock=True)
    row = await master_or_404(repo, model, id_)
    if row.is_active:
        before = master_data(row)
        row.is_active = False
        if isinstance(row, Item):
            row.updated_at = datetime.now(UTC)
        entity = "item" if isinstance(row, Item) else "supplier"
        await audit_change(
            repo, request, actor, action=f"{entity}.deactivate", entity_type=entity, entity_id=id_,
            old_values=before, new_values=master_data(row),
        )
    await commit(repo)
    return row


def family_query(repo: TenantRepository, customer_id: UUID):
    return repo.select(CustomerFamilyMember).where(
        CustomerFamilyMember.customer_id == customer_id,
    ).order_by(CustomerFamilyMember.name, CustomerFamilyMember.id)


@router.get("/customers")
async def list_customers(repo: Repository, q: SearchText = "", limit: PageLimit = 25, offset: PageOffset = 0):
    return await master_page(repo, Customer, q, (Customer.name, Customer.phone), limit, offset)


@router.post("/customers", status_code=201)
async def create_customer(payload: CustomerCreate, request: Request, actor: CustomerWriter, repo: Repository):
    return master_data(await save_master(request, actor, repo, Customer, "customer", payload))


@router.get("/customers/{customer_id}")
async def customer_detail(customer_id: UUID, repo: Repository, actor: Context):
    customer = await master_or_404(repo, Customer, customer_id)
    family = await repo.session.scalars(family_query(repo, customer.id))
    history = []
    accounts = []
    if not actor.support_mode and actor.role in ("owner_admin", "pharmacist", "cashier", "accountant"):
        root = customer.family_primary_id or customer.id
        related = repo.select(Customer).where(
            or_(Customer.id == root, Customer.family_primary_id == root), Customer.id != customer.id,
        ).order_by(Customer.name, Customer.id).with_only_columns(Customer.id, Customer.name, Customer.phone)
        accounts = [dict(row) for row in (await repo.session.execute(related)).mappings()]
        recent = repo.select(Sale).where(
            Sale.customer_id == customer_id, Sale.status.in_(("completed", "partially_returned", "returned")),
        ).with_only_columns(Sale.id, Sale.branch_id, Sale.invoice_no, Sale.status, Sale.grand_total,
                            Sale.paid_amount, Sale.due_amount, Sale.completed_at).order_by(
            func.coalesce(Sale.completed_at, Sale.created_at).desc(), Sale.id.desc()).limit(5)
        history = [dict(row) for row in (await repo.session.execute(recent)).mappings()]
    return {**master_data(customer), "family_members": [master_data(member) for member in family],
            "family_accounts": accounts, "sales_history": history}


@router.patch("/customers/{customer_id}")
async def update_customer(
    customer_id: UUID, payload: CustomerPatch, request: Request, actor: CustomerWriter, repo: Repository,
):
    return master_data(await save_master(request, actor, repo, Customer, "customer", payload, id_=customer_id))


@router.get("/customers/{customer_id}/family-members")
async def list_family(customer_id: UUID, repo: Repository):
    await master_or_404(repo, Customer, customer_id)
    return [master_data(member) for member in await repo.session.scalars(family_query(repo, customer_id))]


@router.post("/customers/{customer_id}/family-members", status_code=201)
async def create_family(
    customer_id: UUID, payload: FamilyCreate, request: Request, actor: CustomerWriter, repo: Repository,
):
    parent = await master_or_404(repo, Customer, customer_id)
    return master_data(await save_master(request, actor, repo, CustomerFamilyMember, "family_member", payload,
                                         parent=parent))


@router.patch("/customers/{customer_id}/family-members/{member_id}")
async def update_family(
    customer_id: UUID, member_id: UUID, payload: FamilyPatch, request: Request,
    actor: CustomerWriter, repo: Repository,
):
    parent = await master_or_404(repo, Customer, customer_id)
    return master_data(await save_master(request, actor, repo, CustomerFamilyMember, "family_member", payload,
                                         id_=member_id, parent=parent))


@router.delete("/customers/{customer_id}/family-members/{member_id}", status_code=204)
async def delete_family(customer_id: UUID, member_id: UUID, request: Request, actor: CustomerWriter, repo: Repository):
    await repo.get(Tenant, repo.tenant_id, lock=True)
    await master_or_404(repo, Customer, customer_id)
    member = await repo.session.scalar(family_query(repo, customer_id).where(CustomerFamilyMember.id == member_id))
    if member is None:
        raise HTTPException(404, "Family member not found")
    try:
        await audit_change(
            repo, request, actor, action="family_member.delete", entity_type="family_member", entity_id=member.id,
            old_values=master_data(member),
        )
        await repo.session.delete(member)
        await commit(repo)
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) != "23503":
            raise
        raise HTTPException(409, "A sale references this family member") from error
    return Response(status_code=204)


@router.get("/suppliers")
async def list_suppliers(
    repo: Repository, q: SearchText = "", limit: PageLimit = 25, offset: PageOffset = 0,
    include_inactive: bool = False,
):
    return await master_page(repo, Supplier, q, (Supplier.name, Supplier.phone, Supplier.contact_name,
                             Supplier.gst_number), limit, offset, active_only=not include_inactive)


@router.post("/suppliers", status_code=201)
async def create_supplier(payload: SupplierCreate, request: Request, actor: SupplierWriter, repo: Repository):
    return master_data(await save_master(request, actor, repo, Supplier, "supplier", payload))


@router.get("/suppliers/{supplier_id}")
async def supplier_detail(supplier_id: UUID, repo: Repository):
    return master_data(await master_or_404(repo, Supplier, supplier_id))


@router.patch("/suppliers/{supplier_id}")
async def update_supplier(
    supplier_id: UUID, payload: SupplierPatch, request: Request, actor: SupplierWriter, repo: Repository,
):
    return master_data(await save_master(request, actor, repo, Supplier, "supplier", payload, id_=supplier_id))


@router.delete("/suppliers/{supplier_id}", status_code=204)
async def delete_supplier(supplier_id: UUID, request: Request, actor: SupplierWriter, repo: Repository):
    await deactivate(request, actor, repo, Supplier, supplier_id)
    return Response(status_code=204)


@router.get("/doctors")
async def list_doctors(repo: Repository, q: SearchText = "", limit: PageLimit = 25, offset: PageOffset = 0):
    return await master_page(repo, Doctor, q, (Doctor.name, Doctor.registration_no, Doctor.phone,
                             Doctor.clinic_name), limit, offset)


@router.post("/doctors", status_code=201)
async def create_doctor(payload: DoctorCreate, request: Request, actor: DoctorWriter, repo: Repository):
    return master_data(await save_master(request, actor, repo, Doctor, "doctor", payload))


@router.patch("/doctors/{doctor_id}")
async def update_doctor(doctor_id: UUID, payload: DoctorPatch, request: Request, actor: DoctorWriter, repo: Repository):
    return master_data(await save_master(request, actor, repo, Doctor, "doctor", payload, id_=doctor_id))


@router.get("/items")
async def list_items(
    repo: Repository, q: SearchText = "", limit: PageLimit = 25, offset: PageOffset = 0,
    include_inactive: bool = False,
):
    return await master_page(repo, Item, q, (Item.brand_name, Item.generic_name, Item.company_name,
                             Item.item_code, Item.barcode), limit, offset, active_only=not include_inactive)


@router.post("/items", status_code=201)
async def create_item(payload: ItemCreate, request: Request, actor: ItemWriter, repo: Repository):
    item = await save_master(request, actor, repo, Item, "item", payload)
    await sync_saved_item(repo, request.app.state.typesense, item.id)
    return master_data(item)


@router.get("/items/{item_id}")
async def item_detail(item_id: UUID, repo: Repository):
    return master_data(await master_or_404(repo, Item, item_id))


@router.patch("/items/{item_id}")
async def update_item(item_id: UUID, payload: ItemPatch, request: Request, actor: ItemWriter, repo: Repository):
    item = await save_master(request, actor, repo, Item, "item", payload, id_=item_id)
    await sync_saved_item(repo, request.app.state.typesense, item.id)
    return master_data(item)


@router.delete("/items/{item_id}", status_code=204)
async def delete_item(item_id: UUID, request: Request, actor: ItemWriter, repo: Repository):
    await deactivate(request, actor, repo, Item, item_id)
    await sync_saved_item(repo, request.app.state.typesense, item_id)
    return Response(status_code=204)
