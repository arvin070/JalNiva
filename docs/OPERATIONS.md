# Operations: logging, monitoring, backups and recovery

These procedures apply to `docker-compose.prod.yml`. Commands assume
`C="docker compose -f docker-compose.prod.yml --env-file .env.production"`.

## Secure configuration checklist

- `ENVIRONMENT=production`. The backend refuses to start with the development JWT secret
  or one shorter than 32 characters, and forces secure (HTTPS-only) cookies.
- Strong `POSTGRES_PASSWORD` and `JWT_SECRET`, kept in `.env.production` (git-ignored).
- `CORS_ORIGINS` is limited to the public HTTPS origin.
- TLS certificates are in `infrastructure/nginx/certs/`. Nginx sends HSTS, `nosniff`,
  `X-Frame-Options DENY` and a referrer policy.
- Database and Redis are only on the internal Docker network.
- `AUTHORIZED_DOWNLOAD_HOSTS` stays empty unless data downloads from named government
  hosts are approved.
- `LLM_PROVIDER=none` unless a model has been approved. A hosted provider receives
  question text and tool facts (never restricted documents), so check that this is
  acceptable first.
- Accounts are created by invitation only. Login failures lock an account temporarily.

## Logging

- Every service logs to Docker's `json-file` driver with rotation (5 × 20 MB).
- The backend writes structured JSON lines with a `request_id`. Error responses carry
  the same id, so a user's reported id leads straight to the log line:

  ```bash
  $C logs backend | grep <request_id>
  ```

- **Audit trail**: every state-changing action is written to the append-only
  `audit_logs` table (a database trigger refuses UPDATE and DELETE). Permission history
  (`permit_events`, `permit_evidence`) is also append-only and hash-chained. Officers
  read the audit trail in the Audit log screen.

## Monitoring

- `GET /health/live` reports that the process is up. `GET /health/ready` checks the
  database (PostGIS) and Redis, with latency. Docker restarts unhealthy services.
- `scripts/healthcheck.sh https://<host>` exits non-zero when the API is not ready, the
  newest backup is older than 36 h, or the disk is more than 90 % full. Run it from cron
  and alert on failure:

  ```cron
  */10 * * * * cd /opt/jalniva && scripts/healthcheck.sh https://<host> || mail -s "JALNIVA check failed" ops@…
  ```

- `docker stats` shows memory against the limits (backend 2 GB, db 1.5 GB). Large raster
  jobs are the usual cause of high memory. The backend refuses DEMs above
  `MAX_HYDROLOGY_CELLS`.
- Processing jobs: the `/projects/{id}/jobs` API lists queued, running, failed and
  succeeded jobs. Jobs still queued or running when the backend restarts are recovered
  on start-up.
- API latency baseline: `scripts/profile_api.py` (results in
  [reports/performance.md](../reports/performance.md)).

## Backups

- The `backup` service writes `pg_dump -Fc` every `BACKUP_INTERVAL_SECONDS` (default
  daily) to the `backups` volume, checks each dump with `pg_restore --list`, and deletes
  dumps older than `BACKUP_KEEP_DAYS`.
- **Uploaded files** (datasets, documents, photos, exports) are in the `storage` volume
  and are **not** included in the database dump. Back them up together with the dumps,
  for example nightly:

  ```bash
  docker run --rm -v jalniva-prod_storage:/s -v /srv/backup:/b alpine tar czf /b/storage_$(date +%F).tgz -C /s .
  ```

- Copy both off the server (another disk or site). A backup on the same disk is not a
  backup.

## Recovery procedures

| Situation | Procedure |
|---|---|
| Backend unhealthy | `$C logs --tail=200 backend`; `$C restart backend`. Interrupted jobs are recovered on start. |
| Bad deployment | Re-tag the previous images (`jalniva-backend:prod`, `jalniva-web:prod`) and run `$C up -d`. Migrations do not run backwards automatically; restore the pre-upgrade backup if a migration must be undone. |
| Database corruption or loss | `$C stop backend`, then `scripts/restore_db.sh <dump>` (asks for confirmation; replaces the database), then restore the matching `storage` archive. |
| Lost server | Install as in [INSTALLATION](INSTALLATION.md), restore the newest dump and storage archive, then check `/health/ready` and log in. |
| Lost `.env.production` | Restoring needs the same `POSTGRES_PASSWORD`; a new `JWT_SECRET` only signs everyone out. Keep a sealed copy of the file. |

**Test the restore procedure** on a spare machine at least once before relying on it.
The restore scripts were written for M36 but have **not** been run against a real
outage.
