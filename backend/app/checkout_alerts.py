from fastapi import HTTPException

from app.customer_accounts import balances, policy_for
from app.models import CustomerCare
from app.wa_core import in_app, sale_event


async def check_checkout(repo, request, actor, sale, due):
    """Called under tenant, branch and batch locks, after validating the entire bill."""
    if not sale.customer_id:
        return
    policy = await policy_for(repo)
    if due and policy:
        outstanding, age, _ = await balances(repo, actor.tenant, sale.customer_id, sale.branch_id)
        if policy.max_days and age is not None and age >= policy.max_days:
            raise HTTPException(409, f"Oldest due is {age} days old. Collect payment before extending more credit.")
        if policy.credit_limit is not None and outstanding + due > policy.credit_limit:
            raise HTTPException(409, f"Credit limit exceeded. Available credit INR {max(0, policy.credit_limit - outstanding):.2f}.")
    care = await repo.get(CustomerCare, sale.customer_id)
    if care and care.conditions and not sale.family_member_id:
        await in_app(repo, sale.branch_id, sale.customer_id, "Pharmacist review requested")
    if due and care and care.credit_consent:
        await in_app(repo, sale.branch_id, sale.customer_id, "Customer balance needs review", kind="wa_credit")
    if "app" in request.scope:
        await sale_event(repo, sale, request.app.state.config)
    else:
        from app.wa_core import ensure_link
        from app.models import Customer
        await ensure_link(repo, await repo.get(Customer, sale.customer_id))
