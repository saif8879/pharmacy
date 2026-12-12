# Pharmacy Cloud MVP

Pharmacy Cloud is a multi-tenant workspace for counter sales, purchasing,
batch inventory, patient and supplier records, and financial reporting.

## Start the demo

Use Docker with Compose v2. Copy `.env.example` to `.env` if you have
not already created one. For example, in PowerShell:

```powershell
Copy-Item .env.example .env
```

Keep `.env` private and use fresh database, Typesense, and JWT secrets for any
shared environment. The example values are for local development. Start all
five services from the repository root with one command:

```sh
docker compose up -d --build
```

The backend applies Alembic on startup. Once the readiness URL returns HTTP 200,
you can explicitly check or apply migrations and load the demo:

```sh
docker compose exec backend alembic upgrade head
docker compose exec backend python scripts/seed.py
```

The seed adds opening purchases, batch stock, payments, ledger entries, and
sales for two isolated demo pharmacies. Sales and expiry dates are relative to
the first seed. Rerunning it leaves existing demo records and passwords in
place and resyncs the search index. It refuses to adopt an existing pharmacy
with a demo code that it did not create. If PostgreSQL commits and indexing
fails, bring Typesense back up and rerun the seed.

## Local URLs

| Surface | URL |
| --- | --- |
| Frontend login | [http://localhost:5173/login](http://localhost:5173/login) |
| MediCare workspace | [http://localhost:5173/medicare-mumbai](http://localhost:5173/medicare-mumbai) |
| Wellness workspace | [http://localhost:5173/wellness-pune](http://localhost:5173/wellness-pune) |
| FastAPI documentation | [http://localhost:8000/docs](http://localhost:8000/docs) |
| Service health | [http://localhost:8000/api/v1/health](http://localhost:8000/api/v1/health) |
| Service readiness | [http://localhost:8000/api/v1/ready](http://localhost:8000/api/v1/ready) |

## Demo logins

Use `PharmacyDemo!2026` for each local demo account. When creating the demo
for the first time on a shared development host, you can supply a different
password through `PHARMACY_DEMO_PASSWORD` on the seed process.

| Pharmacy code | Role | Email | Branch access |
| --- | --- | --- | --- |
| `medicare-mumbai` | Owner / admin | `owner@medicare-mumbai.example.com` | Main and Station |
| `medicare-mumbai` | Pharmacist | `pharmacist@medicare-mumbai.example.com` | Main |
| `medicare-mumbai` | Purchase manager | `purchases@medicare-mumbai.example.com` | Main |
| `medicare-mumbai` | Cashier | `cashier@medicare-mumbai.example.com` | Station |
| `medicare-mumbai` | Accountant | `accountant@medicare-mumbai.example.com` | Main |
| `wellness-pune` | Owner / admin | `owner@wellness-pune.example.com` | Pune |

## Demo walkthrough

1. Sign in as the MediCare owner. Open the dashboard for sales trends,
   collections, supplier dues, and inventory alerts.
2. Open Inventory and select **Low stock** or **Near expiry**. Selecting a
   medicine shows its branch batches and stock history.
3. Open Sales and inspect **Held bills** or **Sales history**. Search for
   `PyreCal` by name or scan the barcode displayed on its medicine record.
4. Open Purchases and Reports to see supplier invoices and outstanding balances.
   All eight reports can be downloaded as CSV. The Tally export offers
   an accounting CSV and a voucher XML. Match the party and GST ledger
   names in the destination Tally company before importing.
5. Sign in to Wellness in a separate browser session and search for
   `PyreCal` again. The name overlaps. The barcode, batches, and stock in
   each session belong to the signed-in pharmacy.

Demo product labels, patient details, GST rates, and prices are fictional.

## Inventory operations

- **Import medicines** in Inventory downloads a CSV template with the tenant's
  active item and batch custom fields. Upload a UTF-8 CSV or the first sheet of
  an XLSX workbook. Use one row per medicine and optional opening batch, with
  `item_code` as the matching key. Use ISO dates and separate multi-select values
  with `|`. Blank item cells preserve existing values. Preview validates the
  file before any changes are saved. Import saves valid rows and offers a CSV
  of the remaining errors. An existing opening batch receives no additional quantity.
- **Reorder suggestions** uses branch stock that hasn't expired and net sales
  over the last 30 days. It targets 14 days of stock or one unit above the
  reorder level, whichever is higher. Select medicines from one supplier to
  prefill a purchase, then enter the invoice and batch details to save it.
- **Print barcode labels** from an inventory item, a batch, or a completed
  purchase. Set copies for each batch. Match the printer's paper setting to
  A4 or a 58 mm thermal roll.
- The **Alerts** bell checks the active branch every minute while the app is
  open. **Check now** refreshes it on demand. Supplier payables use the supplier's
  payment terms, such as `Net 15` or `Due on receipt`. Missing or unrecognized
  terms use 30 days.

## Verify the stack

```sh
docker compose exec backend alembic check
docker compose exec -e PHARMACY_LIVE_TESTS=1 backend pytest -W error
docker compose exec frontend npm run build
```

The live test switch enables the database, Redis, Typesense, and seed integration
checks. Tests create temporary tenants separate from the two demo accounts.

For startup failures, check the individual services:

```sh
docker compose ps
docker compose logs --tail=100 backend postgres redis typesense frontend
```

Stop the local services with `docker compose down`. The PostgreSQL and Typesense
named volumes retain the demo data.

## Production deployment

Follow the [deployment runbook](docs/DEPLOYMENT.md) for production Compose, TLS,
environment settings, backups, restores, and rollback.
