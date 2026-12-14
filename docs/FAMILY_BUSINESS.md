# Family business workspace

Sign in as the account owner, open **Family business**, then use **Manage businesses**. Each business uses one branch of the existing account. Creating, renaming or deactivating one also changes that branch in the rest of the app. Existing subscription limits apply. These are operating units of the same account, with the account's currency, tax registration, customer directory and credit policy. Independent legal entities requiring separate registrations or financial isolation should use separate tenants.

## Access

The unrestricted account owner creates family logins under **Members**. Use a unique email and an individual password. Members sign in with the same pharmacy code. Select each business and grant access to the existing member. Revoking the final grant disables the login. The existing pharmacy staff roles retain their existing permissions in the rest of the app.

| Role | Access in the assigned business |
| --- | --- |
| Business owner | Manage sales, customers, payments, expenses, corrections, reports and activity. Only an account-wide owner manages the network and family logins. |
| Manager | Record sales and amounts tendered, use stock, review invoices, customer history and open amounts, edit notes and follow-ups. Financial access adds collections on old dues, expense entry, profit, activity and exports. |
| Accountant | Review sales and customers, maintain notes, collect dues, record expenses, see margins, export reports and review activity. This role requires financial access. |
| Viewer | Aggregate counts and quantities. Financial access adds aggregate figures including profit. No individual invoices, customer records, receipts or report downloads. |

Use a dedicated family login for someone who should only access this module. Access applies independently to each business. The comparison table leaves restricted values blank. Family logins cannot open the pharmacy patient history, WhatsApp inbox or pharmacy administrative APIs.

## Sales and customers

- Use the top bar to switch businesses. **Record sale** accepts stocked batches and services on one bill. Receive products through Purchases first. Service lines require a name, price, quantity and direct cost per unit. Enter zero only where there is no direct cost. Stocked products use the recorded tax and batch cost.
- Full payment is the default. Enter a smaller amount or choose Credit for unpaid sales. Select a customer when any balance remains. Cash, UPI, bank transfer and card are supported. Use the existing POS for held bills, split payments and product controls.
- Customer cards include the selected business's sales and payments. An existing sale automatically links that customer to the business. To reuse an existing profile before its first sale, the owner confirms the same name and mobile under **Add customer**. Contact details come from the shared customer record. Notes and follow-up dates belong to the business. More than one completed, non-fully-returned purchase counts as regular.
- A dated follow-up appears in the overview when due. Clear the date or choose another date after contact. No message is sent by this reminder.
- Collect old balances from the customer drawer. Payments settle that business's oldest outstanding invoices first. Use **Sales** to download invoices. Owners can record returns through the existing Sales history workflow.

## How to read the reports

Select Day, Week, Month or Year and a date inside the period. Weeks start on Monday. The current period ends today in the account time zone. The comparison uses the previous full calendar period. The dashboard shows the top eight customers and items. Financial operators can download all rows in Excel or PDF from Reports.

- Sales include tax after discounts and returns. Revenue excludes tax. Held and cancelled documents are excluded. Returns reduce the original sale period's quantities and income. A full return removes the sale from the count. The register retains the transaction.
- Net collections use actual payment dates, including later settlements and subtracting refunds. Credit creates a balance. Outstanding is the current amount due across all posted invoices of the selected business, independent of the date filter.
- Cost of goods sold uses net quantity and the unit cost recorded at completion. For older records the migration uses the batch purchase rate available at upgrade. Earlier cost changes cannot be reconstructed from that value.
- Gross profit equals revenue less direct costs. Net profit subtracts recorded operating expenses. Record costs on the incurred date. The Inventory category is for operating supplies. Recording a purchase already included in product cost as an expense would double count it.
- Upload a PDF, JPEG or PNG up to 5 MiB with an expense. Receipts are stored in PostgreSQL and downloaded through a permission-checked route. File size, stated type and file signature are checked. No antivirus scanner is included. An owner can void an expense with a reason. The original entry and audit trail remain visible.

## Operations

Back up the database before applying Alembic revision `0010_family_business`. Stop old application writers during the upgrade, especially when backfilling a large sales history. Deploy the API, worker, frontend and updated production Nginx configuration together. Run `alembic upgrade head` and `alembic check` in the backend environment. The downgrade refuses to drop recorded family data.

The integration checks in `backend/tests/test_family.py` use temporary tenants. For browser QA, run the frontend build, make Chrome, Node and Playwright available, and set `PHARMACY_TRANSACTIONS_TESTS=1` and `PHARMACY_FAMILY_BROWSER=1` against a disposable local PostgreSQL and Redis setup. From the backend directory run `python -m pytest tests/test_family.py`. The optional browser journey covers checkout, follow-up payments, permissions, switching businesses and report downloads.
