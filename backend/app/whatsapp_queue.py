"""Legacy Redis payloads are intentionally quarantined during central cutover.

New jobs live in the transactional PostgreSQL outbox, see wa_core.enqueue.
"""
QUEUE = "wa:outbound"
