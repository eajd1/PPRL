# Current matching scheme

New submissions use **v7 / 11 tokens**, scoring version `grouped-23-v7-1`.
Groups A/B/C/D contribute at most 8/5/5/5 points. Match threshold is 12 and review
threshold is 6. Group B is not mandatory and v7 has no fallback path. See the
[v7 guide](../docs/v7-token-upgrade.md) for tokens, rollout and verification.
The endpoints and security configuration below are retained.

# PostgreSQL broker and dashboard

The broker receives individual protected JSON token records from hospital backends and matches each completed submission. It stores stable global patient IDs, hospital/local-ID mappings, token history, receipt times and review evidence. This release is for local synthetic-data demonstrations.

This is the single broker guide. Run the commands below from the repository root. `broker/` contains the TLS proxy configuration,
`backend/src/broker/` contains the PostgreSQL matching API, and `broker-dashboard/`
contains the React frontend.

Hospital submissions use one JSON token record per HTTPS request over mTLS. No CSV is transferred by the hospital client. Broker acknowledgements, status and matching results are JSON. Raw patient CSVs, token CSV artifacts and intermediate files remain at the hospital.

## Start the application

The original React `broker-dashboard`, PostgreSQL persistence, matching, reviews
and global patient IDs remain intact. Security practices from the security branch
are applied to this implementation; the branch's record-only receiver and UI are
not deployed.

```text
Hospital -> JSON token records over HTTPS/TLS 1.3 + client certificate + service credential
  -> Nginx :8443 -> private Unix socket -> original API -> PostgreSQL matching
Operator -> HTTPS :9443 -> original React dashboard + administrator token
```

On a fresh checkout only, provision coordinated credentials and certificate bundles:

```powershell
python backend/scripts/setup_demo.py
python scripts/generate_certificates.py --broker-host broker-proxy --broker-host localhost --broker-host 127.0.0.1
```

Both scripts refuse to overwrite existing credentials. Preserve the existing
HMAC key, database credentials, administrator token and PostgreSQL volume.

```powershell
certutil -user -addstore Root certs/unified/ca/ca.crt
docker compose up --build -d
```

Hospital UI: http://localhost:8082. Dashboard: https://localhost:9443. Paste the
`BROKER_ADMIN_TOKEN` value from `.env.admin` into the original dashboard form.
No additional HTTP Basic/operator login is used.

Nginx requires a CA-verified hospital client certificate and overwrites proxy
identity headers. FastAPI uses the SHA-256 fingerprint allowlist, not the CN, to
identify the hospital. That identity must match both the existing service
credential and the JSON `hospitalID`. Missing certificates, unlisted fingerprints
and mismatched identities fail closed. Administrator routes are only proxied by
the HTTPS dashboard listener and still require its administrator token.

The broker listens only on `/run/pprl/broker.sock`; no API TCP port is published.
Only Nginx and the broker mount the socket volume. The broker retains network
access to PostgreSQL on an internal Docker network. PostgreSQL has no host port.
Matching and result APIs are retained. The hospital uses the record endpoint described below; the older CSV endpoint remains available for compatibility with existing tools.

For local pgAdmin access without publishing PostgreSQL, create a local,
git-ignored `.env.pgadmin` file containing `PGADMIN_DEFAULT_EMAIL` and
`PGADMIN_DEFAULT_PASSWORD`. Start the optional pgAdmin container on the private
broker network:

```powershell
docker compose -f compose.yaml -f compose.pgadmin.yaml up -d pgadmin
```

Open http://localhost:5050 and sign in with the pgAdmin credentials in
`.env.pgadmin`. Register a server using host `postgres`, port `5432`, database
`pprl`, user `pprl`, and the password from `.env.postgres`. PostgreSQL remains
accessible only from containers on the private broker network.

Certificate private keys and CA bundles are mounted read-only. The CA signing
key stays on the provisioning machine and is never mounted in a container.
The local demo mounts all three hospital bundles. Separate hospitals should
receive only their own bundle and service credential.

For a separate hospital, set numeric `HOSPITAL_ID`, `HOSPITAL_TLS_DIR` and
`PPRL_BROKER_URL=https://BROKER_HOST:8443`, then run:

```powershell
docker compose -f compose.yaml -f compose.hospital.yaml up --build -d backend frontend
```

For a broker-only host:

```powershell
docker compose -f compose.yaml -f compose.broker.yaml up --build -d postgres broker broker-proxy
```

For LAN/internet access, issue the broker certificate with `--broker-host` for its
actual IP or DNS name. Set `BROKER_BIND_IP=0.0.0.0` to accept hospital connections.
Keep the dashboard local by default, or explicitly set `DASHBOARD_BIND_IP` to the
required interface for HTTPS administrator access. Keep PostgreSQL and the API
unpublished. Use valid matching certificate names and firewall access appropriate
to the intended hospital clients. Never bypass CA or hostname verification.

Read-only live checks:

```powershell
python scripts/check_secure_broker.py
```

## Record-wise hospital transport

The hospital reads its generated token CSV locally and sends one request per token:

```http
POST /api/v1/submissions/records
Content-Type: application/json
```

```json
{"hospitalID":"hospital1","patientID":"000123","token":"<64-character HMAC token>"}
```

All 11 token positions are transmitted, including blanks as `"token":""`.
Patient IDs remain strings, including leading zeroes. No token values are rehashed.
The service credential and mTLS certificate must identify the same hospital as
`hospitalID`. The shared HMAC key never leaves the hospital.

`Idempotency-Key`, `X-Submission-Digest`, `X-Original-Filename`, `X-Token-Version`,
`X-Key-ID`, `X-Method`, `X-Record-Index` (zero-based), `X-Token-Index` (1 through 11) and
`X-Token-Count` carry batch identity and metadata. Expected count is patients multiplied by 11.
Each acknowledgement includes the existing submission ID plus received/expected
record counts. Filenames should contain no patient information.

PostgreSQL durably stages each record. Identical retries are idempotent; changed
content or metadata under the same identifier returns 409. Partial transfers
survive restarts and remain `receiving`, excluded from matching. After all records
arrive, the broker checks the complete digest and existing token validation,
assembles the original matching payload, and queues the unchanged matching worker.
A failed matching run can be requeued with the same identifier.

The hospital schedules delivery in the background so slow networks do not hold
open the browser request. Existing send/retry buttons and result polling continue
to work without frontend changes. A retry resends the same indexed records;
previously stored records are acknowledged without duplication.

The `0002_record_transport` migration adds only transport staging tables and keeps
existing submissions, patient IDs, matching history and database data intact.


## APIs and isolation

Hospital endpoints require a bearer service credential and an approved mTLS certificate. Record transport uses JSON and the headers documented above. The compatibility CSV endpoint uses multipart field `file` and `Idempotency-Key`. Duplicate identifiers with different bytes return 409. Replayed requests return the original submission. A failed matching transaction can be requeued by resending the same file and identifier.

- `POST /api/v1/submissions/records` (hospital JSON transport)
- `POST /api/v1/submissions` (compatibility CSV API)
- `GET /api/v1/submissions/{id}`
- `GET /api/v1/submissions/{id}/results?offset=0&limit=20`

Administrator-only endpoints include `/api/v1/admin/overview`, `/patients`, `/patients/{id}`, `/records/{id}/versions`, `/submissions`, `/submissions/{id}`, `/reviews` and `/reviews/{id}`. Lists are paginated. Patients can be searched by global or local patient ID. Submissions support status filtering. Tokens are never returned in dashboard responses; review evidence contains rule positions and scores.

Hospital routes are `/api/jobs/{job}/files/{file}/broker-submission` and `/broker-results`. Hospital A cannot retrieve hospital B's submissions through the broker API. The existing hospital application has no human-user authentication and its demo configuration can hold all three service credentials; this is not a production hospital isolation boundary.

The broker validates declared format and compatibility; it cannot prove that a hospital generated a token correctly. Full OIDC, clinical-record requests, model training and human match resolution are outside this release.

## Queue, database and recovery

Validated input is durably staged in PostgreSQL before the API returns 202. One in-process worker claims work under a PostgreSQL advisory transaction lock. Each submission's patient records are processed in stable local-ID order. Memberships, versions, assessments, audit events and results commit together. On process termination, the transaction rolls back and the queued submission is recoverable. A caught processing failure rolls back partial changes and marks the submission failed for an explicit retry.

PostgreSQL is not published on a host port. The application uses SQLAlchemy/psycopg and Alembic; migration runs before Uvicorn starts. The first migration's SQL is independent of future ORM changes. `docker compose down` preserves named volumes. Do not add `--volumes` unless intentionally deleting stored demonstration data.

For a backup, avoid piping binary dumps through Windows PowerShell. Create the dump inside the database container and copy it out:

```powershell
docker compose exec -T postgres pg_dump -U pprl -d pprl -Fc -f /tmp/pprl.dump
docker compose cp postgres:/tmp/pprl.dump ./pprl.dump
```

Restore into a **new** database for verification:

```powershell
docker compose cp ./pprl.dump postgres:/tmp/pprl-restore.dump
docker compose exec -T postgres createdb -U pprl pprl_restore
docker compose exec -T postgres pg_restore -U pprl -d pprl_restore --no-owner /tmp/pprl-restore.dump
```

Backups contain sensitive linkage information. Keep them out of Git and retain access controls.


## Pair results CSV exports

`evaluate_token_schemes.py --output ./evaluation.json` now also writes `./evaluation_pairs.csv`.
Both schemes and all cohorts are in that one CSV, identified by `scheme` and `cohort` columns.
The read-only `evaluate_demo.py` writes `backend/runtime/evaluation/evaluation_pairs.csv`
alongside its existing JSON summary. JSON reports include the CSV path and pair row counts.

Every cross-hospital pair is included; same-hospital pairs are excluded. Columns contain each side's
hospital ID, local patient ID, ground-truth identity, global patient ID and record status, plus
`ground_truth_match`, `predicted_match` and `outcome`. No patient names, contact details, tokens or secrets
are exported. Local IDs are written unchanged; import them as text in spreadsheets to retain leading zeros.

Filter `outcome=true_positive` for correctly linked pairs, `false_negative` for true patient pairs the
broker missed or held for review, and `false_positive` for incorrect links. `true_negative` identifies
correctly unlinked different patients. An unassigned pending-review record counts as unlinked and its status is visible. Established memberships
remain linked even when an update awaits review; two blank global IDs never count as a match. `predicted_match` means actual shared global-ID
membership, not just a candidate score. Historical membership evaluation is labelled `existing-memberships`.

Pair output grows quadratically with record count, so rows are streamed to disk. The scheme comparison
publishes its pair CSV only after both evaluations finish successfully. Generated pair files are evaluation
artifacts and do not need committing to Git.
