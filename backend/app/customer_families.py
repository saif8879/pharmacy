"""Current family membership. The billed customer and patient on each sale never change."""
import hmac
import json
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field, StrictBool
from sqlalchemy import String, cast, func, or_, select

from app.audit import record_audit_log
from app.customer_accounts import Reader, private
from app.dependencies import Owner, Repository
from app.masters import PageLimit, PageOffset, SearchText, master_or_404, phone_match
from app.models import Customer, CustomerFamilyMember, LedgerEntry, Payment, Sale
from app.report_data import SALE_STATES, family_id, family_label
from app.schemas import Input
from app.transactions import ZERO, commit, lock_branch

router = APIRouter(prefix="/api/v1", tags=["Customer families"])


def identity(person):
    return {"id": person.id, "name": person.name, "phone": person.phone}


def primary(customer):
    return {**identity(customer), "family_name": customer.family_name or f"{customer.name} family"}


async def members_for(repo, roots):
    groups = {root.id: {**primary(root), "members": []} for root in roots}
    if not groups:
        return groups
    accounts = repo.select(Customer).where(
        or_(Customer.id.in_(groups.keys()), Customer.family_primary_id.in_(groups.keys())),
    ).order_by(Customer.family_primary_id.is_not(None), Customer.name, Customer.id)
    profiles = {}
    for customer in await repo.session.scalars(accounts):
        root = customer.family_primary_id or customer.id
        if root not in groups:
            raise HTTPException(409, "Family changed. Please refresh.")
        profile = {**identity(customer), "dependents": []}
        groups[root]["members"].append(profile)
        profiles[customer.id] = profile
    await add_dependents(repo, profiles)
    return groups


async def add_dependents(repo, profiles):
    query = repo.select(CustomerFamilyMember).where(
        CustomerFamilyMember.customer_id.in_(profiles.keys()),
    ).order_by(CustomerFamilyMember.name, CustomerFamilyMember.id)
    for person in await repo.session.scalars(query):
        profiles[person.customer_id]["dependents"].append({**identity(person), "relation": person.relation})


def amounts(count=0, paid=ZERO, due=ZERO):
    return {"invoices": count, "purchases": paid + due, "paid": paid, "outstanding": due}


async def financials(repo, members):
    # Net paid already includes settlements and refunds. Never join lines or payments into these sums.
    query = repo.select(Sale).where(
        Sale.customer_id.in_([member["id"] for member in members]), Sale.status.in_(SALE_STATES),
    ).with_only_columns(
        Sale.customer_id, Sale.family_member_id, func.count(), func.sum(Sale.paid_amount), func.sum(Sale.due_amount),
    ).group_by(Sale.customer_id, Sale.family_member_id)
    totals = amounts()
    accounts = {}
    patients = {}
    for member in members:
        accounts[member["id"]] = member["totals"] = amounts()
        patients[member["id"], None] = member["personal"] = amounts()
        for dependent in member["dependents"]:
            patients[member["id"], dependent["id"]] = dependent["totals"] = amounts()
    for customer, patient, count, paid, due in await repo.session.execute(query):
        # Always count the billed invoice, even if a legacy patient reference is inconsistent.
        values = amounts(count, paid, due)
        if (customer, patient) in patients:
            patients[customer, patient].update(values)
        for key, value in values.items():
            accounts[customer][key] += value
            totals[key] += value
    return totals


@router.get("/customer-families")
async def search_families(actor: Owner, repo: Repository, response: Response, q: SearchText = "",
                          limit: PageLimit = 10, offset: PageOffset = 0, exclude: UUID | None = None):
    private(actor, response)
    query = repo.select(Customer).where(Customer.family_primary_id.is_(None))
    if exclude:
        customer = await master_or_404(repo, Customer, exclude)
        query = query.where(Customer.id != (customer.family_primary_id or customer.id))
    if value := q.strip():
        dependent = CustomerFamilyMember
        matches = repo.select(dependent).where(or_(
            dependent.name.icontains(value, autoescape=True), dependent.phone.icontains(value, autoescape=True),
            phone_match(value, dependent.phone),
        )).with_only_columns(dependent.customer_id)
        roots = repo.select(Customer).where(or_(
            Customer.name.icontains(value, autoescape=True), Customer.phone.icontains(value, autoescape=True),
            phone_match(value), cast(Customer.id, String).istartswith(value, autoescape=True),
            Customer.id.in_(matches),
        )).with_only_columns(family_id())
        query = query.where(or_(family_label().icontains(value, autoescape=True), Customer.id.in_(roots)))
    total = await repo.session.scalar(select(func.count()).select_from(query.subquery()))
    roots = await repo.session.scalars(query.order_by(Customer.name, Customer.id).limit(limit).offset(offset))
    groups = await members_for(repo, roots)
    return {"items": list(groups.values()), "limit": limit, "offset": offset, "total": total}


@router.get("/customers/{customer_id}/family")
async def family_summary(customer_id: UUID, actor: Reader, repo: Repository, response: Response):
    private(actor, response)
    customer = await master_or_404(repo, Customer, customer_id)
    root = await master_or_404(repo, Customer, customer.family_primary_id) if customer.family_primary_id else customer
    group = (await members_for(repo, [root]))[root.id]
    group["totals"] = await financials(repo, group["members"])
    return group


async def shared_payment_reference(repo, customer_id, destination_ids):
    reference = func.lower(func.trim(Payment.external_ref))
    references = repo.select(Payment).join(
        Sale, (Sale.id == Payment.reference_id) & (Sale.tenant_id == Payment.tenant_id),
    ).where(
        Payment.reference_type.in_(("sale", "sale_return")), reference != "", Sale.status.in_(SALE_STATES),
    ).with_only_columns(reference)
    source = references.where(Sale.customer_id == customer_id)
    return await repo.session.scalar(references.where(
        Sale.customer_id.in_(destination_ids), reference.in_(source),
    ).limit(1))


async def warnings_for(repo, source, destination):
    warnings = []
    if source.family_primary_id:
        warnings.append("This customer will leave their current family. Its totals will change.")
    # Older imports may use different formats for the same mobile number.
    other = repo.select(Customer).where(Customer.id != source.id, phone_match(source.phone))
    dependent = repo.select(CustomerFamilyMember).where(phone_match(source.phone, CustomerFamilyMember.phone))
    if await repo.session.scalar(other.with_only_columns(Customer.id).limit(1)) or await repo.session.scalar(
        dependent.with_only_columns(CustomerFamilyMember.id).limit(1)
    ):
        warnings.append("Another customer or dependent uses this mobile number. Verify their identity.")
    if destination:
        members = destination["members"]
        people = members + [person for member in members for person in member["dependents"]]
        if any(" ".join(person["name"].casefold().split()) == " ".join(source.name.casefold().split())
               for person in people):
            warnings.append("A member with this name already exists. Both records will remain separate.")
        destination_ids = [member["id"] for member in members]
        if await shared_payment_reference(repo, source.id, destination_ids):
            warnings.append("A payment reference also appears in the destination family. Check for duplicate payments.")
        references = repo.select(LedgerEntry).where(
            LedgerEntry.party_type == "customer", LedgerEntry.reference_id.is_not(None),
        ).with_only_columns(LedgerEntry.reference_id)
        overlap = references.where(LedgerEntry.party_id.in_(destination_ids), LedgerEntry.reference_id.in_(
            references.where(LedgerEntry.party_id == source.id),
        ))
        if await repo.session.scalar(overlap.limit(1)):
            warnings.append("The same transaction appears in both customer ledgers. Verify the original invoices.")
    return warnings


async def review(repo, actor, request, customer, destination_id):
    if destination_id == customer.id:
        raise HTTPException(409, "A customer cannot join their own profile.")
    if destination_id == customer.family_primary_id:
        raise HTTPException(409, "This customer already has that family status. Refresh the profile.")
    if await repo.session.scalar(repo.select(Customer).where(Customer.family_primary_id == customer.id).limit(1)):
        raise HTTPException(409, "Move or unlink the other registered customers before moving this primary.")
    previous = None
    if customer.family_primary_id:
        previous = primary(await master_or_404(repo, Customer, customer.family_primary_id))
    destination = None
    if destination_id:
        target = await master_or_404(repo, Customer, destination_id)
        if target.family_primary_id:
            raise HTTPException(409, "Select the primary customer of the destination family.")
        destination = (await members_for(repo, [target]))[target.id]
        destination["totals"] = await financials(repo, destination["members"])
    source = {**primary(customer), "dependents": []}
    await add_dependents(repo, {customer.id: source})
    await financials(repo, [source])
    warnings = await warnings_for(repo, customer, destination)
    data = {"customer": source, "previous": previous, "destination": destination, "warnings": warnings}
    # Bind confirmation to this admin, roster, amounts, warnings and association revision (including unlink/relink).
    payload = json.dumps([repo.tenant_id, actor.user_id, customer.family_version, data], sort_keys=True, default=str)
    key = request.app.state.config.jwt_secret.get_secret_value().encode()
    token = hmac.digest(key, b"customer-family-review:" + payload.encode(), "sha256").hex()
    return {**data, "review_token": token}


@router.get("/customers/{customer_id}/family/review")
async def preview(customer_id: UUID, actor: Owner, request: Request, response: Response, repo: Repository,
                  destination_id: UUID | None = None):
    private(actor, response)
    return await review(repo, actor, request, await master_or_404(repo, Customer, customer_id), destination_id)


class Confirmation(Input):
    destination_id: UUID | None
    review_token: str = Field(pattern=r"^[0-9a-f]{64}$")
    acknowledge_warnings: StrictBool = False


@router.put("/customers/{customer_id}/family")
async def change_family(customer_id: UUID, data: Confirmation, actor: Owner, request: Request, repo: Repository):
    # Same lock ordering as checkout, settlements, returns and master edits.
    await lock_branch(repo, actor)
    customer = await repo.get(Customer, customer_id, lock=True)
    if not customer:
        raise HTTPException(404, "Customer not found")
    snapshot = await review(repo, actor, request, customer, data.destination_id)
    if not hmac.compare_digest(snapshot["review_token"], data.review_token):
        raise HTTPException(409, "Family or account details changed. Review the latest details before confirming.")
    if snapshot["warnings"] and not data.acknowledge_warnings:
        raise HTTPException(409, "Acknowledge the warnings before continuing.")
    old_id = customer.family_primary_id
    action = "unlink" if not data.destination_id else "move" if old_id else "link"
    customer.family_primary_id = data.destination_id
    customer.family_version += 1
    await record_audit_log(
        repo, request, user_id=actor.user_id, action=f"customer.family_{action}",
        entity_type="customer", entity_id=customer.id,
        old_values={"family_primary_id": old_id, "version": customer.family_version - 1},
        new_values={"family_primary_id": data.destination_id, "version": customer.family_version,
                    "acknowledged_warnings": snapshot["warnings"], "totals": snapshot["customer"]["totals"]},
    )
    await commit(repo)
    return {"id": customer_id, "family_primary_id": data.destination_id, "action": action}
