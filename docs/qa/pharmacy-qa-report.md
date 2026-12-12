# Pharmacy Cloud QA report

**Tested December 12, 2026** · Main local Docker Compose stack · Seeded demo tenants

The latest live backend suite passed all **30 cases** with warnings treated as errors. TypeScript checking and the Vite build passed. The demo seed completed for both fictional pharmacies, the readiness endpoint reported healthy dependencies, and Alembic reported no new upgrade operations.

The scope is the current repository and local browser workflows. The product blueprint spans broader UX, mobile, and architectural requirements. Use this report to distinguish what was verified locally from what still requires a separate environment or manual acceptance.

## Issues observed during testing

During QA the worktree acquired new WhatsApp code and dependencies. First, Uvicorn's live reload failed because the running image lacked `cryptography`. A fresh Compose build installed the declared dependency and exposed a second startup blocker. Importing [the WhatsApp webhook](../../backend/app/whatsapp_webhook.py#L143) raised a Python `SyntaxError` at the trailing comma in a set comprehension. The readiness request failed and pytest stopped during collection with eight import errors. Alembic's check completed successfully after the rebuild.

The webhook source was corrected before the latest run. Readiness passed and the walkthrough was recorded on the main stack. The earlier committed baseline `dad56da` passed 28 backend cases. The latest run covers two additional WhatsApp cases.

The first full retest had 29 passes and one `httpx.ReadTimeout` in the existing WhatsApp integration test during Typesense teardown. That test passed in isolation and the subsequent full run passed in 20.85 seconds. A browser attempt through a Docker bridge IP reached the login endpoint but did not establish a browser session. The successful sign-in used the app's normal localhost origin, which supports the frontend's `crypto.randomUUID()` call.

## Environment and evidence

| Check | Result | Evidence |
| --- | --- | --- |
| Backend integration suite | 30 passed, 0 skipped | Python 3.12.16, pytest 9.2.0, live PostgreSQL 16, Redis 7, and Typesense 30.2 |
| Frontend production build | Passed | `tsc --noEmit && vite build`, Vite 6.4.6, 2,374 modules transformed |
| Migration consistency | Passed | `alembic check` reported no new upgrade operations |
| Demo fixtures | Loaded | `medicare-mumbai` and `wellness-pune` seeded and indexed |
| Browser walkthrough | See browser evidence below | Chromium in Playwright 1.58.2, recorded with fictional demo data |

Live mode enables the database, Redis and Typesense branches of the suite. The test command disables the pytest cache plugin because the container previously reported a cache write permission warning on the mounted directory.

## Live automated coverage

| Area | Cases | Checks and observed result |
| --- | ---: | --- |
| Foundation | 4 | Role guard allows and denies expected roles. Repository reads and inserts are tenant-scoped. Service health checks respond. PostgreSQL row locking serializes competing updates and tenant isolation holds. |
| Operations | 9 | Six origin configurations are validated. CORS, service probes, and error-log sanitization behave as expected. Production rate limiting fails closed when Redis is unavailable. Redis sliding-window limits are atomic and separate. |
| Authentication and administration | 3 | Signup, login, refresh and logout; two-tenant separation, branch switching and forbidden branch access; onboarding, role restrictions, user changes and audit entries. |
| Master data and search | 4 | Custom-field validation and Redis cache behavior, family record isolation, medicine query tenant filter contract, supplier and doctor records, and document synchronization against live Typesense. |
| Purchases, stock, and sales | 2 | Draft purchase → inward → return → supplier settlement. POS hold, insufficient-stock rollback, return, stock ledger, and KPI behavior. |
| Reports and integrations | 2 | Dashboard summaries, reports, CSV exports and Tally export. WhatsApp routes enforce tenant isolation and audit writes when creating a held draft. |
| Inventory tools and alerts | 3 | Bulk import preview, row validation, repeat-import behavior, and search visibility. Reorder calculation, supplier and branch scope. Alert generation, read state, duplicate prevention and resolution. |
| Demo end-to-end fixture | 1 | Repeat seeding preserves counts, all configured roles have expected permissions, branch sales and stock data exist, and overlapping medicine names remain isolated in search. |
| WhatsApp webhook and delivery | 2 | Webhook signature and challenge, tenant-scoped medicine search, idempotent ordering, invoice PDF sharing, opt-out, and Redis invoice and payment reminder behavior. External messaging calls are simulated in these tests. |

## Reproduce

Run these commands from the repository root with the development stack up.

```powershell
docker compose exec -T -e PHARMACY_LIVE_TESTS=1 backend pytest -p no:cacheprovider -W error -v
docker compose run --rm --no-deps frontend npm run build
docker compose exec -T backend alembic check
docker compose exec -T backend python scripts/seed.py
```

The backend tests use temporary tenants. The seed command creates or reuses the two repository demo tenants. The browser recording uses those demo accounts.

## Coverage limits

- One browser engine and desktop viewport were used for the main walkthrough, with a compact-width navigation check. A full browser, device, accessibility, and keyboard-only matrix remains open.
- Printer hardware, physical barcode scanners, cash drawers, and actual imports into Tally require device or destination-system acceptance.
- WhatsApp was exercised through the local application API. Real message delivery and a deployed Bolti voice integration require external test environments.
- Production deployment, backup restoration, tenant-scale load, long-running reliability, and dependency outage recovery beyond the tested cases remain outside this run.
- Backend coverage is scenario-based. It does not establish branch coverage for every input, payment permutation, import file variant, or role/action combination.

## Browser evidence

- [Recorded walkthrough](final/pharmacy-walkthrough.webm)
- [Browser scenario results](final/browser-results.json)
- [Browser test and recording script](walkthrough.cjs)

Chromium passed **31 of 31 checks** and reported **0 uncaught page errors**. The video records a 1440 × 900 viewport with on-screen captions and a compact-width navigation segment.

| Scenario | Result |
| --- | --- |
| Signed-out users are redirected to sign-in | PASS |
| An incorrect password is rejected | PASS |
| MediCare owner sign-in and dashboard | PASS |
| The owner can switch between two branches | PASS |
| Ctrl+K finds PyreCal and opens its batch details with Enter | PASS |
| Barcode label preview opens from a batch | PASS |
| Inventory view: Batch view | PASS |
| Inventory view: Low stock | PASS |
| Inventory view: Near expiry | PASS |
| Inventory view: Reorder suggestions | PASS |
| Medicine import opens the upload drawer | PASS |
| POS keyboard search adds medicine and excess quantity blocks sale | PASS |
| POS offers Cash, UPI, Card and editable split tender | PASS |
| Sales history opens the invoice list | PASS |
| Invoice detail has a print view and a thermal paper option | PASS |
| Sales returns show quantity limits on an existing invoice | PASS |
| The Held bills drawer displays saved draft bills | PASS |
| Purchase detail displays received batches and outstanding balances | PASS |
| Purchase history filters draft invoices and opens the inward form | PASS |
| Customer profiles show family members and sales history | PASS |
| Suppliers directory opens a seeded supplier record | PASS |
| All eight reports generate CSV and Tally generates XML and CSV | PASS |
| Owner settings shows branches, roles, custom fields and audit logs | PASS |
| WhatsApp settings shows configuration and feature controls | PASS |
| Alerts opens the branch notification drawer | PASS |
| pharmacist role navigation and direct-route denial | PASS |
| purchases role navigation and direct-route denial | PASS |
| cashier role navigation and direct-route denial | PASS |
| accountant role navigation and direct-route denial | PASS |
| Wellness sign-in cannot open the MediCare workspace URL | PASS |
| Mobile navigation opens from the compact dashboard | PASS |
