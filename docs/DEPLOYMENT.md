# Production deployment

## Environment and startup

For a one-command release, copy `.env.prod.example` to `.env.prod` in a clean
checkout tracking the intended release branch. Fill its required secrets and HTTPS
origins, then run `bash infra/scripts/deploy.sh` from the repository root. The script
fast-forwards to the published revision, builds both images, applies the
serialized migration, starts the stack, and checks readiness through Nginx.
Use `COMPOSE_PROJECT_NAME` for a separate staging project and give it a distinct
port and edge subnet. `DEPLOY_READY_URL` can point the check at the public HTTPS
endpoint. Use `DEPLOY_WAIT_TIMEOUT` to adjust the Compose startup wait.

Leave `DATABASE_URL` and `REDIS_URL` empty to use the bundled services. For
managed services, set the full connection URLs and retain the bundled service
credentials required by the Compose file. The bundled backup script targets the
local PostgreSQL service. Use your provider's backup and recovery workflow when
`DATABASE_URL` points to an external database.

### Manual deployment

- [ ] Use a Linux host with Docker Engine and Compose v2. Run commands from the repository root. Create `.env` from `.env.example`, restrict access to it, and use separate values for each environment.
- [ ] Set `APP_ENV=production` for standalone backend processes. Production Compose sets it for the backend automatically. Set `ALLOWED_ORIGINS` to a JSON array such as `["https://pharmacy.example.com"]`. Include only exact HTTPS origins used by the UI.
- [ ] Set `POSTGRES_DB` and `POSTGRES_USER`. Generate independent random values for `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `TYPESENSE_API_KEY`, and `JWT_SECRET`. Use URL-safe hex for `REDIS_PASSWORD` and at least 32 characters for `JWT_SECRET`. `openssl rand -hex 32` generates a suitable value for each. Retain credentials needed to recover the environment in your secret manager. Changing the PostgreSQL environment variables alone does not rotate credentials in an existing data volume.
- [ ] Leave `SENTRY_DSN` empty to disable error reporting. If enabled, review the Sentry destination before launch. The hook sends errors with a request ID and sanitized exception data.
- [ ] Set `WEB_CONCURRENCY` if the default of two Gunicorn workers needs adjustment. Limits default to 12 logins, 5 signups, and 240 general API requests per 60-second sliding window. Tune `RATE_LIMIT_LOGIN`, `RATE_LIMIT_SIGNUP`, `RATE_LIMIT_API`, and `RATE_LIMIT_WINDOW_SECONDS` for expected traffic. Login and signup use client IP. General requests use the signed identity or client IP. The API responds with `429` and `Retry-After` when a limit is reached, and `503` during a production Redis outage.
- [ ] Set release-specific `BACKEND_IMAGE` and `FRONTEND_IMAGE` tags, such as a Git SHA. To deploy published images, pull them and start with `--no-build`. Keep the previous release images available for rollback. The CI workflow tests and builds images on GitHub.
- [ ] Validate and start the stack.

```sh
docker compose -f docker-compose.prod.yml config --quiet
docker compose -f docker-compose.prod.yml up -d --build --wait
curl --fail http://127.0.0.1:8080/api/v1/health
curl --fail http://127.0.0.1:8080/api/v1/ready
```

The edge proxy binds to `127.0.0.1:8080` by default. Set `PROXY_PORT` to change the port. If the edge Docker subnet conflicts with an existing network, set `PROXY_SUBNET`, a `PROXY_DYNAMIC_RANGE` within the subnet, and a `PROXY_IP` inside the subnet but outside its dynamic range. The backend trusts forwarded connection metadata only from this proxy IP. PostgreSQL, Redis, and Typesense use an internal network. Provision real tenants through the production UI.

## TLS and Cloudflare

- [ ] Terminate TLS at a host proxy or load balancer and forward requests to the Compose proxy at `http://127.0.0.1:8080` on the same host. Preserve the public Host and route HTTP traffic to HTTPS. The Compose proxy adds HSTS, frame protection, MIME sniffing prevention, and a referrer policy.
- [ ] If using proxied Cloudflare DNS, use **Full (strict)** mode with a valid certificate for the public hostname on the host TLS proxy. Restrict origin access to Cloudflare's current proxy ranges or use Authenticated Origin Pulls. Bypass CDN caching for `/api/*`. Hashed frontend assets already carry immutable cache headers. [Cloudflare Full (strict)](https://developers.cloudflare.com/ssl/origin-configuration/ssl-modes/full-strict/)
- [ ] Preserve client IPs end to end so rate limits apply individually. At the host TLS proxy, accept a provider client IP header only from trusted provider addresses. Overwrite `X-Real-IP` with the resulting client address. In the Compose proxy, mount an Nginx config file under `/etc/nginx/trusted-proxy/` that trusts only the verified address from which the host proxy connects. Example for an observed Docker gateway of `172.30.98.1`:

```nginx
set_real_ip_from 172.30.98.1;
real_ip_header X-Real-IP;
```

Use the actual peer address for your host. Keep the Compose port on loopback and verify that forged forwarding headers from the public internet do not change the client identity.

- [ ] Test the public HTTPS hostname. Confirm the SPA loads on a nested route, `/api/v1/ready` reports healthy dependencies, and uploads accept CSV/XLSX files up to 5 MiB. Inspect the production request logs for the response's `X-Request-ID`. The backend logs structured events on stdout. Access to these logs should be restricted because they include tenant and user IDs.

## Migrations

- [ ] Back up PostgreSQL before an upgrade. Review the Alembic revision and its compatibility with the previous backend. Use a maintenance window for incompatible changes.
- [ ] The backend entrypoint acquires a PostgreSQL advisory lock and applies Alembic before Gunicorn starts. To apply migrations deliberately before starting the new backend, use the same image and settings:

```sh
docker compose -f docker-compose.prod.yml run --rm --entrypoint alembic backend upgrade head
docker compose -f docker-compose.prod.yml exec backend alembic check
```

The liveness endpoint checks the application process. Readiness separately checks PostgreSQL, Redis, and Typesense. Configure the load balancer to use readiness.

## WhatsApp Cloud API

- [ ] Set `WHATSAPP_APP_SECRET` to the Meta app secret and generate a Fernet key for `ENCRYPTION_KEY` with `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`. Keep the key in the recovery secret store alongside the backup configuration. The API and worker need the same key. Treat a key change as a credential rotation and re-enter each tenant's access token.
- [ ] In **Super Admin → Pharmacies → Manage → WhatsApp configuration**, store the Meta Phone Number ID, WhatsApp Business Account ID, access token, and a high-entropy verify token. Enable both the connection and the tenant's WhatsApp feature flag. Use the copied callback URL in the Meta dashboard with the same verify token and subscribe the app to the WABA's `messages` field. A shared Meta app verifies the callback once. Signed events must match each tenant's WABA and phone IDs. [Meta WhatsApp Business Platform](https://developers.facebook.com/docs/whatsapp/)
- [ ] Use **Send test message** with an authorized E.164 test recipient and an approved template. The test reports acceptance by Graph. Use approved utility templates for proactive sends. Configure an invoice template with a document header and no body variables. A regular PDF message requires an open customer service window. Refill and payment templates currently take no variables. [Meta message template reference](https://developers.facebook.com/docs/graph-api/reference/whats-app-business-hsm/)
- [ ] Use E.164 numbers with a leading `+` for outbound contacts. The worker checks patient opt-in at delivery. If a linked family number has separately opted in through its own patient record it can receive its invoice. Otherwise the invoice goes to the opted-in primary contact. Review your Meta messaging permissions and applicable requirements before enabling patient messaging.
- [ ] The webhook uses the pharmacy's default active branch. Try `Availability <medicine>`, `Order <medicine> x 2`, `Refill`, and `Family <name> | <relationship>`. Order requests appear as held bills for counter review. `STOP` and `START` toggle messaging consent.
- [ ] The `whatsapp-worker` service consumes the Redis queue. Enable auto-send to queue invoice PDFs on sale completion. In Super Admin, use **Queue eligible reminders** or schedule a call to `POST /api/v1/super-admin/tenants/{tenant_id}/whatsapp/reminders` with a Super Admin session. Refill eligibility uses the most recent eligible purchase and the configured number of days. Payment reminders can queue once per customer per calendar week. Check worker logs for delivery failures. A failed invoice can be shared from the Sales History screen.

## Backups and restore

- [ ] Use a restricted, encrypted backup directory on durable storage. Schedule the script with cron on the Docker host. It uses `pg_dump`, validates the gzip file, and removes local backups older than 14 days by default. Run it manually before the first scheduled execution.

```sh
BACKUP_DIR=/var/backups/pharmacy bash infra/scripts/backup_db.sh
```

Example cron job for 02:15 in the host's timezone:

```cron
15 2 * * * cd /opt/pharmacy && BACKUP_DIR=/var/backups/pharmacy bash infra/scripts/backup_db.sh
```

Set `COMPOSE_ENV_FILE=.env.prod` when the deploy script provisioned the stack
from that file.

- [ ] Set `BACKUP_RETENTION_DAYS` to override local retention. To upload a copy, set `BACKUP_S3_URI` to a private bucket or prefix and provide a restricted AWS CLI credential through the backup runner. For R2, also set `BACKUP_S3_ENDPOINT` to the account's HTTPS S3 endpoint. Set a remote lifecycle separately. Monitor the backup exit code and age of the most recent off-host copy.
- [ ] Practice restoring to a separate project and a fresh PostgreSQL volume. Start only PostgreSQL before restoring so the application cannot migrate or write to the target database first. Run the following against this separate project using the production environment file and PostgreSQL 16 client already in the image.

```bash
set -o pipefail
docker compose --env-file .env -p pharmacy-restore -f docker-compose.prod.yml up -d --wait postgres
gzip -dc /var/backups/pharmacy/pharmacy-TIMESTAMP-ID.sql.gz |
  docker compose --env-file .env -p pharmacy-restore -f docker-compose.prod.yml exec -T postgres sh -ec \
    'exec psql -X --single-transaction -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

- [ ] Verify row counts, migration revision, and tenant access in the restored database. When promoting a restored database, use fresh Redis state, initialize a fresh Typesense collection, and invoke `POST /api/v1/search/reindex` as an owner for each restored tenant. Use a separate edge port, subnet, IP range, and proxy IP if you also start the restore project's proxy alongside production. Fresh Redis requires users to sign in again. [PostgreSQL pg_dump](https://www.postgresql.org/docs/16/app-pgdump.html)

## Rollback

- [ ] Stop or drain writes. Record the current migration revision and take a backup before changing images or data.
- [ ] If the previous application recognizes the current Alembic revision and supports its schema, restore the previous release's image tags and run `docker compose -f docker-compose.prod.yml up -d --no-build --wait`. Confirm readiness and exercise login, stock, and search before resuming traffic.
- [ ] If the previous application requires an earlier schema, apply only a reviewed and tested downgrade with writers stopped, or restore the pre-upgrade backup into an empty database. Restoring that snapshot drops writes made after it, so reconcile them before resuming traffic. Keep the current volume available for recovery.
