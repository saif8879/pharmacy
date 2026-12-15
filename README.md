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

## Family business

Open **Family business** as an owner to manage businesses, member access,
sales, expenses, customer follow-ups and financial reports. Each business
uses an existing branch ledger. See the [family business guide](docs/FAMILY_BUSINESS.md)
for role permissions, calculation rules and deployment.

## Linking registered customers to a family

Apply Alembic revision `0011_customer_families` with `alembic upgrade head` before
starting the updated API. Existing customers remain independent until linked.
The migration leaves sales, payments, ledger entries and dependents untouched.

1. In **Customers**, open the profile that should join a family. An owner admin
   selects **Move to Existing Family**. Search by family name, primary name,
   phone or customer ID. A standalone customer can become the primary. Set a
   family name in the primary's profile or use the default based on their name.
2. Review the destination roster, the moving account's dependents, purchases
   and dues. Check any matching names, phones or transaction references against
   the original records. Confirming keeps both profiles and all original invoices.
   If the account changes during review, refresh and verify the updated figures.
3. Use **Show history for** to inspect a patient, a billing account or the whole
   family. **Reports → Family sales** groups posted invoices by current primary,
   even for earlier periods. Net purchases equal paid plus outstanding after
   returns. Fully returned invoices remain visible with zero net value. The
   report excludes walk-ins and honours branch and invoice date filters.
4. To change membership, open a linked customer's profile and choose **Unlink**
   or **Move to Existing Family**. Reassign linked accounts before moving their
   primary. Dependents follow their billing profile. In **Settings → Audit logs**,
   filter by `customer.family_link`, `customer.family_move` or `customer.family_unlink`.

## Customer accounts, credit and WhatsApp alerts

Use **Settings → Credit & alerts** as an owner. A single pharmacy account
shares its customers and limits across all its branches. Separate pharmacy
accounts remain isolated. Leave either limit blank to disable it. A zero
amount permits only fully paid sales. With a 30-day rule, any open invoice
aged 30 or more calendar days in the pharmacy time zone stops further credit.
The age starts at completion, including for a previously held bill. The limit
includes the unpaid portion of the current bill. Returns and payments reduce
the balance, and fully paid sales remain possible.

Owners and pharmacists can record conditions in the customer profile. At Sales,
select the customer or enter a complete mobile number and confirm the displayed
name. Cashiers see a review flag. Clinical and credit review notices stay in
the authorized branch workspace. A dependent's bill belongs to the selected
customer. Use **Switch billing account** at POS to bill another registered
family member. Credit limits, collections, care records and messaging consent
stay individual. Owners and accountants can collect outstanding invoices at
their issuing branch, oldest first. Account totals refresh every 2.5 seconds
while visible. Checkout rechecks the limits under database locks.

The platform uses one central sender. See the [WhatsApp setup and operating
guide](docs/CENTRAL_WHATSAPP.md) for the migration, consent, inbox, reporting,
pricing and privacy procedures. Customer-facing WhatsApp notices exclude
prescription details, diagnoses, medicines, balances and invoice attachments.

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

### Super Admin console

Open [Super Admin sign-in](http://localhost:5173/super-admin/login). The development
seed creates `superadmin@pharmacycloud.in` with password
`PharmacyPlatformDemo!2026`. Set `PHARMACY_DEMO_PLATFORM_PASSWORD` before the
initial development seed to choose a different password.

For production, set `PLATFORM_ADMIN_EMAIL` and
`PLATFORM_ADMIN_PASSWORD_HASH` to provision a dedicated operator at backend startup.
Generate an Argon2 hash in the running backend from a unique password. The command
prompts privately for the password and prints its hash.

```sh
docker compose exec backend python -c "from getpass import getpass; from app.security import PASSWORDS; print(PASSWORDS.hash(getpass('Platform administrator password: ')))"
```

Set the email and place the full hash inside **single quotes** in the private
`.env` file so Compose preserves the dollar signs. Recreate the backend and
rebuild the frontend with `docker compose up -d --build`. Rotate the password by
replacing the hash and recreating the backend. Existing platform sessions are
invalidated after the configuration change.

Super Admin can onboard a pharmacy, manage its feature flags and active user
and branch limits, and enable access to the central WhatsApp inbox. Suspending a pharmacy
revokes its sessions and blocks tenant access and authentication until
reactivation. A suspension reason is optional and recorded in the audit log.
Reactivated staff sign in again.

The **Plans** page manages tiers. Assign a plan from a pharmacy's **Subscription**
card to apply its default features and limits. Edits to a plan apply on future
assignments. Review individual pharmacy overrides under **Feature flags**.
Branches count toward the limit even when inactive. Only active users count
toward the user limit. An expired status or a passed expiry date puts the
workspace in read-only mode while keeping reports and exports available.

The development seed adds Starter, Growth, and Enterprise. MediCare Mumbai gets
Growth and Wellness Pune gets Starter on their first plan assignment.
**Login as Support (Impersonate)** opens a 15-minute, read-only session. The
operator and reason are recorded in the pharmacy's audit log. **Exit Support
Mode** revokes the session and returns to the pharmacy's Super Admin page.

### Automated checks

```sh
docker compose exec backend alembic check
docker compose exec -e PHARMACY_LIVE_TESTS=1 backend pytest -W error
docker compose exec frontend npm run build
```

The live test switch enables the database, Redis, Typesense, and seed integration
checks. Tests create temporary tenants separate from the two demo accounts.

Run the browser journeys against a disposable local or staging stack with the
demo seed loaded. The suite creates purchases, held bills, completed sales,
and inventory records in the demo tenant.

```sh
cd frontend
npm ci
npx playwright install chromium
npm run test:e2e
```

`E2E_BASE_URL` defaults to `http://localhost:5173`. Set it to the HTTPS staging URL
or the localhost proxy URL for a production-style Compose test stack.
Set `E2E_DEMO_PASSWORD` when the demo was seeded with a different password.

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
