# AGENTS.md — Pharmacy SaaS Platform Engineering Guide

## Project Context
We are building a production-ready, multi-tenant cloud **Pharmacy SaaS Platform** (MVP target: ~500 tenants).
Always consult the source-of-truth specs in `/docs`:
- `docs/pharmacy_saas_blueprint.pdf` — UX principles, screen layouts, workflows, and architecture.
- `docs/schema.sql` — Canonical PostgreSQL 16 database schema.

---

## Locked Technology Stack
- **Backend:** Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2.0 (async), Alembic, Uvicorn.
- **Database:** PostgreSQL 16 (shared DB with strict `tenant_id` isolation).
- **Cache / Sessions / Queues:** Redis 7.
- **Search:** Typesense (instant POS medicine search + global command bar search).
- **Frontend:** React.js (Vite, TypeScript, Tailwind CSS, TanStack Query, React Router, Lucide Icons).
- **Local Infra:** `docker-compose.yml` running Postgres, Redis, Typesense, Backend, and Frontend.

---

## Design System (WhatsApp Green Theme)
Use these exact tokens in Tailwind config and UI components:
- **Primary Brand:** `#25D366` (WhatsApp Green — primary CTAs, active highlights)
- **Primary Hover / Accessible Green:** `#128C7E` (Teal Green — hover states, links, active nav)
- **Deep Accent:** `#075E54` (Dark Teal — badges, high-contrast headers, active borders)
- **Soft Brand Surface:** `#ECFDF5` / `#F0FDF4` (active row fills, success banners)
- **Neutrals:** `#F8FAFC` (canvas), `#FFFFFF` (cards/tables), `#E2E8F0` (borders), `#0F172A` (primary text), `#475569` (secondary text)
- **Semantic Alerts:** `#DC2626` (Low/Out of Stock, Danger), `#EA580C` (Near Expiry, Warning), `#16A34A` (Paid/Completed)

### UX Principles (Enforce Across All Screens)
1. **Global App Shell:** Short left sidebar (`Dashboard`, `Sales`, `Purchases`, `Inventory`, `Customers`, `Suppliers`, `Reports`, `Settings`) + Top bar with **Command Palette (`Ctrl+K` / `Cmd+K`)**, Alerts bell, Quick Actions (`New Sale`, `New Purchase`, `Check Stock`), and User/Branch Profile.
2. **Role-Based Clarity:** Hide/restrict routes and actions by role (`owner_admin`, `pharmacist`, `purchase_manager`, `cashier`, `accountant`).
3. **Progressive Disclosure:** Use slide-over drawers and modals for quick tasks (Add Customer, Add Family Member, Item/Batch Detail, Held Bills) rather than deep nested pages.
4. **Speed at the Counter (POS):** Sales/POS must be keyboard-first (auto-focused Typesense search, arrow-key navigation, Enter to add, inline qty editing, live stock/batch/expiry visibility, insufficient-stock warnings, one-click Cash/UPI/Card/Split payment, Hold/Resume Bill, printable invoice).

---

## Non-Negotiable Engineering Invariants
1. **Strict Multi-Tenancy:**
   - Every tenant-scoped query MUST filter by `tenant_id` (enforced via FastAPI dependency injection / base repository—never ad-hoc).
   - Support tenant URL context (`/{pharmcode}/...`) and multi-branch switching.
2. **ACID Stock & Financial Integrity:**
   - All stock mutations (Sale, Purchase Inward, Sales Return, Purchase Return, Adjustment/Damage) MUST execute inside PostgreSQL transactions using `SELECT ... FOR UPDATE` on `item_batches`.
   - Never allow negative `qty_on_hand`.
   - Every stock change writes an immutable row to `stock_ledger`; sensitive actions write to `audit_logs`.
3. **Typesense Real-Time Sync:**
   - Sync `items` (plus aggregated `total_stock`, `nearest_expiry`, `min_sale_rate`) to Typesense on every create/update/stock mutation.
   - Always inject `filter_by=tenant_id:={current_tenant_id}` server-side on every Typesense query.
   - Include wildcard field `{"name": "cf_.*", "type": "auto", "optional": true}` in the Typesense schema to support searchable custom fields.
4. **Hybrid JSONB Custom Fields (No-Migration Extensibility):**
   - `items`, `item_batches`, `customers`, `customer_family_members`, `suppliers`, `doctors`, `sales`, and `purchases` support `custom_fields JSONB`.
   - Manage field schemas via `custom_field_definitions` and `/api/v1/custom-fields` (cached in Redis per `tenant_id:entity_type`).
   - Dynamically validate `custom_fields` payloads in FastAPI and render them in React via a reusable `<DynamicFieldsForm />` component.
5. **Redis Caching & Sessions:**
   - Store JWT refresh sessions in Redis (`session:{tenant_id}:{user_id}:{jti}`).
   - Cache dashboard KPIs (`kpi:{tenant_id}:{branch_id}:today`, TTL 60s) and invalidate on sale/purchase commit.
6. **Integration Readiness:**
   - Version all APIs under `/api/v1/...`.
   - Expose permission-checked, auditable endpoints ready for future WhatsApp patient flows and AI voice agent (Bolti) actions (lookup availability, create sale draft, customer/family lookup).

---

## Development & Verification Rules
- **No Mock Stubs:** Never replace real API calls with hardcoded frontend mock arrays.
- **Schema Sync:** All database changes must be managed via Alembic migrations matching `docs/schema.sql`.
- **Mandatory Checks Before Completing Any Phase:**
  - Backend: Run `pytest` (must verify tenant isolation, ACID stock locking, and RBAC).
  - Frontend: Run `npm run build` (must pass TypeScript and Vite build with zero errors).
- **Phased Execution:** Complete one phase at a time, verify it works, and wait for confirmation before starting the next phase.
