# Central WhatsApp rollout

## Audit and plan

The existing FastAPI application already owns tenant customers, family records, POS, inventory, stock locks, ledger, support sessions, notifications and feature flags. Branches share customer records. The former webhook identified pharmacies by their separate sender IDs, created patients on inbound texts and staged medicine orders. The old invoice sender and proposed clinical alert path could transmit sensitive data. The central service uses the authenticated app for those details.

1. Add identity links and durable messaging tables with a frozen migration. Keep existing patient, branch, clinical and financial data under the current tenant.
2. Verify phone possession and customer intent. Route signed inbound events to one pharmacy only. Confirm changes to the preferred store.
3. Replace external send paths with one queue, policy check, delivery tracking and cost ledger. Retain restricted tasks inside authenticated pharmacy workflows.
4. Add the staff inbox and central administration, exercise real database concurrency, mocked Graph and browser flows, and document rollout.

These changes ship together. Run migration before starting the new workers and stop old senders first. Never run both sender generations at once.

## Deployment and cutover

This release changes routing and retires per-pharmacy connections. Obtain written approval for the platform's brand, sender identity and pharmacy representation from Meta and participating pharmacies before launch. Define which entity receives requests, processes data and responds to rights requests. Make the platform and intended store clear to customers. Do not operate a shared number in a way that impersonates independent businesses.

1. Back up PostgreSQL and recovery keys separately. Follow [encrypted storage, off-host copies and restore testing](DEPLOYMENT.md#backups-and-restore). Restrict access to DB, Redis, operator sessions and worker logs. Require TLS on public traffic and remote database connections. Enable encrypted volumes and backup storage. The dump script compresses data and depends on that storage for encryption.
2. Enter a maintenance window. Stop the legacy worker and take old API replicas out of rotation. Disable earlier app subscriptions and revoke obsolete Meta tokens after cutover. Keep the old credential rows and Redis queue isolated for controlled review. Never replay old patient jobs. Legacy settings and reminder routes return 410 to operators.
3. Provide the same high-entropy Fernet `ENCRYPTION_KEY` and Meta `WHATSAPP_APP_SECRET` to API and worker using a secret manager. Generate the former outside logs with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Set `WHATSAPP_GRAPH_VERSION` to a supported version. Back up the encryption key securely. It protects payloads, numbers, token and keyed lookup values. Changing it requires a planned re-encryption and reindex of existing data. Never commit secrets or enable query-string logging on the callback. Configure the platform login using the [Super Admin instructions](../README.md#super-admin-console).
4. From the repository root, run the following with the matching Compose file and environment. Use the production image delivery process for production. The example uses local Compose.

```sh
docker compose stop whatsapp-worker
docker compose build backend frontend
docker compose up -d postgres redis typesense
docker compose run --rm --no-deps backend alembic upgrade head
docker compose run --rm --no-deps backend python -m scripts.backfill_communication
docker compose up -d backend frontend whatsapp-worker
docker compose exec -T backend alembic check
docker compose ps
```

The backfill is resumable in batches of 500. Every local customer receives a provisional global UUID and a tenant link without messaging permission. No name or mobile-number match merges two patients. Sales, debts, stock, family members and history remain in the existing modules. Branches within a tenant share customer and credit history. Separate pharmacies share a verified identity only. A verified UUID conveys no permission to query another tenant.

5. In **Super Admin → WhatsApp → Connection**, enter one WABA ID, its phone number ID, the international display number including +, the Meta billing time zone, a restricted system-user access token with messaging and management permissions, and a random webhook verification token. Save disabled first. Credential inputs are write-only. Sender replacement requires a reviewed migration. For token rotation, provide the new access token, save and sync again.
6. Register `https://YOUR-HOST/api/v1/webhooks/whatsapp` with the same verification token and subscribe the application to the WABA messages field. Make sure the reverse proxy preserves the raw body and signature header. Confirm the webhook verification timestamp. Use **Templates → Sync from Meta** to check the number against the [WABA phone inventory](https://developers.facebook.com/docs/whatsapp/business-management-api/guides) and refresh templates. Enable the sender only after successful checks. The worker checks every 15 minutes for refreshes due after 12 hours. Sending fails closed after 24 hours without successful sync.
7. Configure policy purposes, speed, notification limits, budget and retention. Only routing and administrative support are enabled by default. Enable the WhatsApp feature for each participating pharmacy. Owners and pharmacists can access the inbox. Support sessions cannot. Run a consented pilot on test recipients, verify actual delivery and pricing callbacks, and reconcile against Meta before broad rollout.
8. For rollback disable the central sender and stop workers. Preserve message and consent ledgers. Roll forward or use a tested isolated restore. Do not start a legacy sender against the migrated dataset.

## Customer and team workflow

- Use **Customers → WhatsApp preferences** to record permission by purpose. Verify the person and phone at the counter. Give them the single-use command and, for a new person, their private key in person. The first confirmation uses `LINK <code>` from the registered WhatsApp number within ten minutes. Codes are generated automatically. Keep them out of logs, screenshots and shared devices.
- When Rahul visits Andheri after Matunga, use the same local intake workflow. He confirms with `LINK <new-code> <existing-personal-key>`. The provisional identity is retired and both local records now reference one UUID. A different family member on that phone uses `LINK <new-code> NEW`. Within a single pharmacy the existing primary customer and family-member model applies. One mobile number cannot open two independent primary accounts in the same pharmacy. A shared WhatsApp device is not a private channel between family members.
- An active assignment takes precedence for 24 hours. Otherwise the confirmed preferred pharmacy is used when unambiguous. `SWITCH` requests a choice. `USE <pharmcode>` selects a store. `PREFER <pharmcode>` followed by `CONFIRM` within five minutes changes the default. Shared contacts must use `USE <pharmcode> <personal-key> <question>` for each question. Unassigned content is withheld from all stores. Resend the question after selection. Verify a changed number again.
- A pharmacist or owner claims the conversation, replies, hands it off or closes it. The inbox polls for changes. Manual text and quick replies use restricted administrative vocabulary during the customer service window. Outside it and for scheduled follow-ups, staff need an approved, reviewed service template and specific permission. Unsupported attachments are not downloaded. Staff activity is audited.
- Receipt and payment events use the transaction outbox. Configure a matching reviewed static utility template and enable the purpose at platform and customer levels. Schedule payment reminders against an open invoice. Delivery checks the latest permissions, assignments, age of the service window, invoice status, account and limits. A scheduled pharmacist review stays in the authenticated branch notification bell. A new review for the same customer and branch replaces that pending review. The system does not infer a medication schedule from a sale.
- `STOP`, `CANCEL` and `UNSUBSCRIBE` revoke contact across verified relationships. `START` clears suppression only. Re-obtain permission. Pause, withdrawal and opt-out block queued sends. Review blocked jobs before attempting a new action.
- For a correction, suspected duplicate or deletion, request review in customer preferences. Super Admin must verify identity and retention obligations before approving. Approval detaches that communication link and clears its conversation content. Correct the local record and reverify with the proper identity key when applicable. Never merge medical or accounting records automatically. This process preserves legally required financial history. It does not erase backups or third-party copies.


## Policy and India review

This is an engineering review for an India-only administrative messaging deployment as of 14 December 2026. Arrange pharmacy, privacy and Meta review before customer use. Requirements can differ by product, state, customer age, sender representation and channel.

| Purpose | Enforced treatment |
| --- | --- |
| Routing | Signed inbound message and open window, with no patient or order details in prompts |
| Administrative support | Verified pharmacy link, permission, active staff assignment, restricted language and 24-hour limit for typed replies |
| Receipt, payment, due reminder or service follow-up | Reviewed, static, Meta-approved utility template, purpose opt-in, frequency limits and current eligibility |
| Medicine, diagnosis, prescription, availability, promotion, transaction or unknown product | No product messaging, drug order, checkout, sales draft, invoice PDF or clinical recommendation over WhatsApp. Private and unclassified questions permit only the fixed referral to the counter while the window is open. |

The [WhatsApp Business Messaging Policy](https://whatsappbusiness.com/policy/) limits regulated verticals and commerce. The possible OTC exception requires eligibility checks. This deployment blocks OTC and prescription messaging entirely. No admin toggle can bypass those controls. There is no age or licence verification path that unlocks them. Administrative service text uses a deliberately small English and Hinglish vocabulary. Template review rejects variables, other components and arbitrary content. Any change requires review again. The software cannot independently determine the legality of a pharmacy or a customer consent.

- Review the [DPDP commencement notification](https://www.meity.gov.in/static/uploads/2025/11/c56ceae6c383460ca69577428d36828b.pdf) and [DPDP Rules](https://www.meity.gov.in/static/uploads/2025/11/53450e6e5dc0bfa85ebd78686cadad39.pdf) against the deployment date. Commencement is staged. Document notices, lawful processing, consent evidence, age and guardian checks, processor agreements, grievance handling, breach response, security, erasure and retention. Check applicable IT Act and SPDI obligations during transition. Avoid registering minors for messaging without the necessary verification and approvals.
- Pharmacists retain prescription, licence, dispensing and retention decisions. Check [CDSCO Drugs Rules, including Rule 65](https://cdsco.gov.in/opencms/resources/UploadCDSCOWeb/2022/drug_rules/Drugs%20Rules,%201945.pdf), later amendments, the Pharmacy Act and [drug advertising restrictions](https://www.indiacode.nic.in/indiacode/bitstream/123456789/1412/1/A1954-21.pdf). Review state-specific requirements. Do not use administrative templates as disguised regulated messages.
- The fallback is the authenticated app. No SMS provider is enabled. Before considering SMS, review [TRAI sender guidance](https://trai.gov.in/advice-to-senders), consent, registration and approved templates.

## Pricing and reconciliation

Use **Super Admin → WhatsApp → Pricing**. For this India/INR deployment, obtain the applicable dated INR rate card from [Meta pricing](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing). Verify the billing currency, market, category, account time zone, applicable tax and all tiers before enabling traffic. No default prices or GST rates are seeded. The import accepts the following normalized JSON fields. Convert the downloaded official card into an array of these objects, up to 5,000 per import. This is a manual import. The application does not fetch account invoices or guess the prices.

| Rate field | Meaning |
| --- | --- |
| market, currency | IN, INR for this deployment |
| category | service, utility, authentication, authentication-international or marketing |
| effective | YYYY-MM-DD, the first day of the rate schedule |
| tier | First covered message number, beginning at 1. Supply the complete schedule for each effective date. |
| price, tax | Pre-tax INR amount per message and GST percentage. Use decimal strings. |
| source | Official Meta pricing URL. The server records the import time. |

Load rates before delivery. The database rejects duplicate keys and rolls back the import. The ledger shows the rate used at pricing time. Missing rates leave charges unknown. Earlier unpriced rows are not automatically repriced by later imports.

[Meta status events](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/messages/status) determine provider billability, category and free-entry status when present. A read receipt can establish delivery. Incoming, failed and undelivered messages add no delivered charges. In the absence of pricing information the application estimates the first 1,000 service deliveries per central number and account calendar month as free. The October 2026 model counts utility templates independently of the service window. Free entry is taken from provider classifications. Eligibility is never inferred from elapsed time alone. Late events, tiers and missing callbacks can change the difference between estimates and the invoice.

Import verified allocations as a JSON array of records containing `wamid`, `invoice`, `actual` and `tax`. Here actual is the pre-tax INR amount and tax is the INR tax amount. The latter is an amount, whereas the rate card uses a percentage. All rows must reference delivered outbound messages. Unknown, conflicting, or positive allocations to known free messages are rejected. Repeating an identical allocation is safe. Keep invoice totals and evidence of any allocation method separately. If Meta provides only aggregate totals, do not describe unsupported per-message allocations as exact charges. The dashboard separates unreconciled, unpriced, estimated and matched amounts. Routing overhead without a tenant appears as unallocated. The budget alert uses known pre-tax actuals where available and otherwise estimates for the central calendar month.

## Worker and checks

The PostgreSQL outbox is committed with the business event. Workers claim records with row locking and SKIP LOCKED. Redis coordinates the central rate limit and periodic maintenance. Scale workers with `docker compose up -d --scale whatsapp-worker=2` after measuring DB pool headroom and Meta throughput. Monitor the oldest queued job, dead event count, blocked decisions, last successful sync, webhook timestamp, application readiness, provider rejections and spend threshold. Forward only redacted logs. Monitor `wa_event_error`, `wa_validation_error` and `wa_worker_error`.

Failed processing retries with backoff up to five worker attempts. A timeout after possible acceptance becomes a dead or uncertain delivery. Review the callback and Meta records before any manual resend. Incoming events are deduplicated by provider identifier and delivery events by status and pricing data. Processed raw payloads are cleared immediately. Hourly housekeeping expires retained content using the configured retention period. Audit and accounting metadata require a separate retention schedule. Set explicit operational limits for data residency, retention, backups, support access and incident response before production.

Run the following against a disposable test environment with no live sender credentials.

```sh
docker compose exec -T -e PHARMACY_LIVE_TESTS=1 backend pytest -q -W error
cd frontend
npm run build
npm run test:e2e -- customer-accounts.spec.ts
```

For the full Chrome journey, build the frontend and run `PHARMACY_AUTH_TESTS=1 PHARMACY_WA_BROWSER=1 python -m pytest -q tests/test_phase10.py` from backend with test PostgreSQL, Redis, Node, Playwright and Chrome available. Set `PLAYWRIGHT_EXECUTABLE_PATH` if needed. The fixture serves the production frontend with temporary staff and operator accounts. Graph calls are simulated. The burst check inserts 1,000 signed messages twice and exercises concurrent consumers. It is not a sustained throughput benchmark. Validate live sender ownership, callbacks, rate limits, opt-in evidence, template approval, real bills, restore drills and target load separately before launch.

