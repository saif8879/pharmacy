from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field, model_validator

from app.audit import record_audit_log
from app.wa_core import ensure_link
from app.custom_fields import validate_custom_fields
from app.dependencies import Repository, TenantContext, require_feature, require_roles
from app.master_schemas import FamilyCreate
from app.masters import apply_changes, family_query, master_data, matching_customer
from app.models import Customer, CustomerFamilyMember, Sale
from app.report_data import SALE_STATES
from app.sales import save_sale
from app.schemas import Input, Name, ShortText
from app.search_routes import QueryText, SearchLimit, medicine_results
from app.transaction_schemas import SaleCreate, SaleLineInput
from app.transactions import branch_id_for, commit, lock_branch

router = APIRouter(prefix="/api/v1/integrations/whatsapp", tags=["WhatsApp integration"],
                   dependencies=[Depends(require_feature("whatsapp_enabled"))])
WhatsAppActor = Annotated[TenantContext, Depends(require_roles("owner_admin", "pharmacist"))]
PhoneQuery = Annotated[ShortText, Query()]


class FamilyInput(FamilyCreate):
    id: UUID | None = None


class PatientInput(Input):
    whatsapp_opt_in: bool | None = None
    phone: ShortText
    name: Name
    custom_fields: dict[str, Any] = Field(default_factory=dict)
    family_members: list[FamilyInput] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def unique_member_ids(self):
        ids = [member.id for member in self.family_members if member.id is not None]
        if len(ids) != len(set(ids)):
            raise ValueError("Provide each family member ID only once")
        return self


class SaleDraft(Input):
    customer_id: UUID
    family_member_id: UUID | None = None
    doctor_id: UUID | None = None
    custom_fields: dict[str, Any] = Field(default_factory=dict)
    lines: list[SaleLineInput] = Field(min_length=1, max_length=200)


async def audit(repo, request, actor, *, action, entity, entity_id=None, details=None):
    await record_audit_log(
        repo, request, user_id=actor.user_id, actor_type="whatsapp_agent", action=action, entity_type=entity,
        entity_id=entity_id, new_values=details,
    )


async def patient_by_phone(repo, phone):
    return await matching_customer(repo, phone)


async def opted_in_patient(repo, id_):
    patient = await repo.get(Customer, id_)
    if patient is None or not patient.whatsapp_opt_in:
        raise HTTPException(404, "Opted-in patient not found")
    return patient


def person_summary(person):
    return {"id": person.id, "name": person.name, "phone": person.phone}


@router.get("/patient-lookup")
async def patient_lookup(phone: PhoneQuery, request: Request, response: Response, actor: WhatsAppActor, repo: Repository):
    branch = await branch_id_for(repo, actor)
    patient = await patient_by_phone(repo, phone)
    if patient is None or not patient.whatsapp_opt_in:
        await audit(repo, request, actor, action="whatsapp.patient_lookup", entity="customer",
                    details={"found": False, "branch_id": branch})
        await commit(repo)
        raise HTTPException(404, "Opted-in patient not found")
    family = await repo.session.scalars(family_query(repo, patient.id))
    sales = repo.select(Sale).where(
        Sale.branch_id == branch, Sale.customer_id == patient.id, Sale.status.in_(SALE_STATES),
    ).with_only_columns(
        Sale.id, Sale.invoice_no, Sale.status, Sale.grand_total, Sale.created_at,
    ).order_by(Sale.created_at.desc(), Sale.id.desc()).limit(5)
    orders = [dict(row) for row in (await repo.session.execute(sales)).mappings()]
    data = {
        "patient": {**person_summary(patient), "whatsapp_opt_in": True},
        "family_members": [{**person_summary(member), "relation": member.relation} for member in family],
        "recent_orders": orders,
    }
    await audit(repo, request, actor, action="whatsapp.patient_lookup", entity="customer", entity_id=patient.id,
                details={"found": True, "branch_id": branch})
    await commit(repo)
    response.headers["Cache-Control"] = "no-store"
    return data


@router.post("/patient")
async def upsert_patient(payload: PatientInput, request: Request, response: Response, actor: WhatsAppActor, repo: Repository):
    branch = await lock_branch(repo, actor)
    patient = await patient_by_phone(repo, payload.phone)
    created = patient is None
    fields = await validate_custom_fields(
        repo, "customer", payload.custom_fields, existing=patient.custom_fields if patient else None,
    )
    if patient is None:
        patient = Customer(id=uuid4(), phone=payload.phone)
        repo.add(patient)
    patient.name = payload.name
    if payload.whatsapp_opt_in is not None:
        patient.whatsapp_opt_in = payload.whatsapp_opt_in
    patient.custom_fields = fields
    await repo.session.flush()
    link = await ensure_link(repo, patient)
    if not patient.whatsapp_opt_in:
        link.consent, link.paused, link.challenge = False, True, None
        link.preferences = {}
    member_ids = []
    for entry in payload.family_members:
        member = None
        if entry.id is not None:
            member = await repo.session.scalar(family_query(repo, patient.id).where(
                CustomerFamilyMember.id == entry.id,
            ))
            if member is None:
                raise HTTPException(404, "Family member not found for this patient")
        values = entry.model_dump(exclude_unset=member is not None, exclude={"id", "custom_fields"})
        values["custom_fields"] = await validate_custom_fields(
            repo, "family_member", entry.custom_fields, existing=member.custom_fields if member else None,
        )
        if member is None:
            member = CustomerFamilyMember(id=uuid4(), customer_id=patient.id, **values)
            repo.add(member)
        else:
            apply_changes(member, values)
        member_ids.append(member.id)
    await audit(repo, request, actor, action="whatsapp.patient_create" if created else "whatsapp.patient_update",
                entity="customer", entity_id=patient.id,
                details={"whatsapp_opt_in": patient.whatsapp_opt_in, "family_member_ids": member_ids, "branch_id": branch})
    await commit(repo)
    family = await repo.session.scalars(family_query(repo, patient.id))
    response.status_code = 201 if created else 200
    response.headers["Cache-Control"] = "no-store"
    # A phone's consent does not extend to other registered accounts.
    details = master_data(patient)
    details.pop("family_primary_id", None)
    details.pop("family_name", None)
    return {"patient": details, "family_members": [master_data(member) for member in family]}


# No WhatsApp order or availability route. These helpers require a staff
# session and remain available solely inside the authenticated counter.
counter_router = APIRouter(prefix="/api/v1/counter", tags=["Authenticated pharmacy counter"])


@counter_router.get("/medicine-availability")
async def medicine_availability(
    q: QueryText, request: Request, actor: WhatsAppActor, repo: Repository, limit: SearchLimit = 20,
):
    branch = await branch_id_for(repo, actor)
    matches = await medicine_results(request, repo, q, branch, limit)
    await audit(repo, request, actor, action="whatsapp.medicine_availability", entity="item",
                details={"branch_id": branch, "match_count": len(matches)})
    await commit(repo)
    return {"branch_id": branch, "items": [{
        field: match[field] for field in ("id", "brand_name", "generic_name", "total_stock", "nearest_expiry", "min_sale_rate")
    } for match in matches]}


@counter_router.post("/sale-draft", status_code=201)
async def create_draft(payload: SaleDraft, request: Request, actor: WhatsAppActor, repo: Repository):
    await lock_branch(repo, actor)
    await opted_in_patient(repo, payload.customer_id)
    sale = SaleCreate(status="held", **payload.model_dump())
    return await save_sale(sale, request, actor, repo)
