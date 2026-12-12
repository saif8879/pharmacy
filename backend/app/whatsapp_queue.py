import json
from time import time

from redis.exceptions import RedisError

from app.features import tenant_features
from app.models import Customer, Tenant, TenantWhatsAppConfig

QUEUE = "wa:outbound"
JOB_TTL = 90 * 24 * 60 * 60
ENQUEUE = """
if redis.call('SET', KEYS[1], '1', 'NX', 'EX', ARGV[1]) then
    redis.call('ZADD', KEYS[2], ARGV[2], ARGV[3])
    return 1
end
return 0
"""
CLAIM = """
local jobs = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, 1)
if #jobs == 0 then return nil end
redis.call('ZADD', KEYS[1], ARGV[2], jobs[1])
return jobs[1]
"""


async def enqueue(redis, tenant_id, kind, target_id, *, slot=""):
    job = json.dumps({"tenant_id": str(tenant_id), "kind": kind, "target_id": str(target_id), "slot": slot},
                     sort_keys=True, separators=(",", ":"))
    key = f"wa:queued:{tenant_id}:{kind}:{target_id}:{slot}"
    return await redis.eval(ENQUEUE, 2, key, QUEUE, JOB_TTL, int(time()), job)


async def queue_completed_invoice(request, repo, sale, warnings):
    if sale.customer_id is None:
        return
    tenant = await repo.get(Tenant, repo.tenant_id)
    if tenant is None or not tenant.is_active or not tenant_features(tenant)["whatsapp_enabled"]:
        return
    config = await repo.session.scalar(repo.select(TenantWhatsAppConfig).where(
        TenantWhatsAppConfig.is_enabled.is_(True), TenantWhatsAppConfig.auto_send_invoice.is_(True),
    ))
    if config is None:
        return
    patient = await repo.get(Customer, sale.customer_id)
    if patient is not None and patient.whatsapp_opt_in:
        try:
            await enqueue(request.app.state.redis, repo.tenant_id, "invoice", sale.id)
        except RedisError:
            warnings.append("whatsapp_invoice_enqueue_failed")
