# Hospital PPRL and PostgreSQL matching broker

Current scheme: **v7, 11 tokens, four groups, maximum score 23**.
The token definitions and weights are the requested set. Matching requires at least
12 points; review starts at 6. Group B is not mandatory. There is no fallback
path for new submissions. Each group contributes its strongest matching token.

See [the v7 guide](docs/v7-token-upgrade.md) for the exact tokens, upgrade and test
instructions, and [CHANGED_FILES_V7.md](CHANGED_FILES_V7.md) for the change list.
The hospital consolidation review and the secure broker delivery remain.

```text
Hospital browser -> local hospital API -> cleaning -> combinations -> HMAC
  -> individual JSON token records over HTTPS/TLS 1.3 + hospital client certificate + service credential
  -> broker Nginx :8443 -> private Unix socket -> broker API -> PostgreSQL matching
Operator browser -> HTTPS :9443 -> original React broker-dashboard + admin token
```

Nginx verifies the hospital certificate against the CA and replaces identity
headers. The API checks the certificate's SHA-256 fingerprint allowlist and
requires the service credential and JSON hospital identity to agree. Hospital and
administrator routes are separated. The broker has no TCP listener or published
API port; PostgreSQL is on an internal network with no host port. The broker has
network access to its database. Its React frontend and matching APIs are unchanged.

## Start

Existing credentials and certificates are preserved. On a fresh checkout only:

```powershell
python backend/scripts/setup_demo.py
python scripts/generate_certificates.py --broker-host broker-proxy --broker-host localhost --broker-host 127.0.0.1
```

Then:

```powershell
python scripts/configure_hospital_database.py
certutil -user -addstore Root certs/unified/ca/ca.crt
docker compose up --build -d
```

- Hospital: http://localhost:8082
- Original broker dashboard: https://localhost:9443
- Dashboard login: `BROKER_ADMIN_TOKEN` from `.env.admin` in the dashboard form.

## Hospital database

Run `python scripts/configure_hospital_database.py` before starting this version,
including when updating an existing installation. It creates `.env.hospital-db`
and `.env.hospital-postgres` with separate application and administrator passwords.
Existing settings are kept and passwords are not printed.

`hospital-postgres` stores the hospital data in the `pprl-hospital-db` volume.
It has no published port. The hospital backend and the optional pgAdmin service join its private network;
the broker keeps its existing database and is not connected to this one.

Uploads are recorded immediately. After cleaning, accepted visit rows are saved
even if consolidation needs review. Confirmed patient details are saved after
local review and token generation succeed. The tables are `uploads`, `patients`,
`patient_visits`, `upload_visits` and `patient_versions`, under schema `hospital`.
Patients are identified by hospital ID and local patient ID. Identical cleaned
rows are reused on re-upload, while upload and patient-version history remain.
Without a stable visit ID, changed rows are retained as distinct observations.
Clinical date and text columns are preserved as supplied; they are not given
additional clinical validation by this storage step.

The existing upload page shows the saved patient and visit-row counts. To check
the database directly:

```powershell
docker compose exec hospital-postgres psql -U hospital_admin -d hospital_data -c "SELECT status, hospital_id, patient_count, accepted_rows FROM hospital.uploads;"
```

Patient names, DOB, contact details and healthcare identifiers are saved in
`patient_versions.proposed_details` and `patient_versions.confirmed_details`.
`patients.current_version_id` points to the current confirmed details. Each cleaned
visit also keeps its observed values in `patient_visits.data`.

For pgAdmin, run `docker compose -f compose.yaml -f compose.pgadmin.yaml up -d`
and open http://localhost:5050. Register host `hospital-postgres`, port `5432`,
database `hospital_data`, username `hospital_app`, and the `HOSPITAL_DB_PASSWORD`
from `.env.hospital-postgres`. Tables are under schema `hospital`.

The standalone `compose.local-hospitals.yaml` also includes the hospital database.
Keep using a different Compose project name (`-p hospital1`, `-p hospital2`, etc.)
for each hospital so its database volume and private network remain separate.
Run the credential setup above before starting these hospital containers and
rebuild the `pprl-backend` image from this source before recreating them.
The existing encrypted information-request and retry flow is unchanged.

The shared demo separates simulated hospitals by `hospital_id`; its combined
backend mounts each hospital's TLS bundle separately. Real hospital nodes should
use separate deployments and databases. Uploads are stored locally;
this change does not add clinical data sharing or a public patient-data API.
Existing completed jobs are not imported automatically. Upload their original
CSVs as new jobs to save them. Keep different synthetic test populations in
separate test databases. No broker volume reset is needed.

Upload the synthetic CSVs in `backend/dataset/`, then use **Send to broker** and
**View / refresh broker results**. Hospital raw data stays local; individual JSON token records are
submitted over mTLS, staged durably, and matched in PostgreSQL once complete. Saved hospital jobs remain in
`backend/runtime`; the existing PostgreSQL volume is retained. Temporary
record-only CSV storage is not used by the matching application.

The file structure remains `backend/`, `frontend/`, `broker-dashboard/` and
`broker/` (TLS proxy configuration). See [broker/README.md](broker/README.md) for details.

## Review consolidation conflicts locally

Upload a hospital CSV in the hospital workspace as usual. For each hospital/local
patient ID and linkage field, the unique most-frequent nonblank cleaned value is
automatically chosen. Only a tie for the highest count pauses the file at **Review
required**, before combinations or tokens are created. Select **Review patient
details** to see tied fields, their observed values and occurrence counts. Choose
one observed value or explicitly leave the field blank, then select **Confirm and
generate tokens**. Files without tied fields finish automatically.

For example, `ram: 3, raymon: 1` automatically selects `ram`; `ram: 2, raymon: 2`
requires a decision. A unique maximum does not need more than half of the rows:
`ram: 2, raymon: 1, ramon: 1` also selects `ram`. Counts are calculated after
cleaning and the existing exact-duplicate removal, ignoring blanks.

To select blanks for the whole review, use **Leave all review fields blank**.
This replaces choices for all review patients and pages, including pages not yet
opened. It affects only fields in this file's review list; automatically chosen
values and other patient fields stay intact. You can change individual choices
afterward. Select **Confirm and generate tokens** to save the decisions and
continue. Each blank skips combinations requiring that field. The bulk button
itself does not save decisions or generate tokens; a failed page request keeps
your previous choices.

All tied fields shown for a new file need a decision. A single nonblank value mixed
with blanks is not a conflict. Blank decisions omit every combination that needs
that field. Counts do not establish the correct identity: consult the local
source records when deciding. This first version permits observed cleaned values
and explicit blanks; to correct a value that does not appear in the choices,
correct the source CSV and upload it as a new job.

The cleaned visit rows remain intact. Confirmed choices produce one linkage row
and one token vector per local patient. Local conflict and decision JSON files
are kept under the job's runtime directory; they are not sent to the broker.
Decisions are saved when Confirm is selected, not while merely changing dropdowns.
Waiting jobs survive backend restarts, and failed token generation can be retried
from the review dialog with the saved choices. Completed files in a mixed batch
remain downloadable while another file is waiting.

Existing completed jobs and previously prepared review lists are not changed.
Older waiting jobs can still be completed using their original choices; upload
the source CSV as a new job to apply the reduced, ties-only review list. Rebuild
with `docker compose up --build -d`; no database
migration or volume reset is required by the code. For this new token scheme,
regenerate all tokens as new jobs using v7. Token positions have changed: for
example token7 is phone and token8 is email. Missing required components leave a
combination blank. Existing memberships are not automatically reassessed or
migrated. Use a separate test project and database for a clean comparison.

The command-line pipeline also stops for conflicts (exit code 2) and writes a
local conflict JSON report. To use the review dialog, upload the original CSV in
the hospital workspace as a new job; the dialog cannot import a CLI output directory.

## Verify

```powershell
python -m pytest -q
python scripts/check_secure_broker.py
```

Database integration tests require a separate disposable `pprl_test*` database.
They skip when `BROKER_TEST_DATABASE_URL` is not set. Stop with
`docker compose down`; do not add `--volumes` unless deliberately deleting data.

## Upgrade from the previous scheme

Preserve your key, key ID, service credentials and certificate bundle. Set
`PPRL_TOKEN_VERSION=v7` in your existing `.env` and rebuild both hospital and
broker services. Generate new tokens from the source CSVs; do not relabel older
exports. Exports now have five metadata/identity columns plus token1 through
token11, giving 16 columns. The JSON delivery sends all 11 positions per patient,
including blank positions.

New API submissions must be v7. Stored history and complete queues accepted
under earlier versions retain their historical interpretation. A separate
`historical_scoring.py` module exists only for those historical cases; it does
not provide any fallback rule for v7.

The archive contains source, configuration and synthetic input datasets, but
omits generated runtime jobs, old evaluation outputs and caches. Preserve your
existing runtime when applying changed source files to a working deployment.
Certificates must come from your existing working installation.

For a clean test, follow the separate-project instructions in the v7 guide.
Run the unchanged read-only `backend/scripts/evaluate_demo.py` against that test
broker after all hospital files have been submitted. It writes aggregate metrics
and every cross-hospital pair to the evaluation CSV. It does not rerun linkage.

## Patient information requests

The broker stores linked identities in `patient_memberships` and `hospital_records`; a global match CSV is not required. After matching, a hospital can enter its own patient ID in **Get information for a patient ID**. The broker queues a request for each other linked hospital, using that hospital's own patient ID. Each hospital polls for requests while its workspace is open; a notification appears and staff can submit a separate note. The requester sees waiting and received statuses and the notes. Before transmission, the responding hospital encrypts each note with AES-256-GCM and wraps its one-time key with the requester's provisioned RSA-3072 public key using OAEP-SHA-256. The broker stores request metadata and response status in PostgreSQL and holds only the opaque encrypted envelope in memory during delivery; it has no hospital application-encryption private keys. The responding hospital keeps an encrypted retry envelope in `runtime/information/outbox` until the requesting hospital decrypts and saves the note in `runtime/information/received`, then acknowledges delivery. Existing credential bundles can be upgraded once with `python scripts/generate_information_encryption_keys.py`; fresh bundles receive these keys from `scripts/generate_certificates.py`. Keep both hospital backends running for automatic retries; the requesting workspace must poll to receive notes.

Set `HOSPITAL_ID` to the numeric identity of each hospital backend and configure its corresponding service credential and TLS certificate. The default combined demonstration backend has no hospital identity selected, so this feature requires `HOSPITAL_ID` even in that setup. For separate hospital instances, use the hospital deployment configuration with separate runtime storage and ports. Rebuild the services to apply the broker database migration.

This prototype has hospital-level broker authentication but no individual user authentication or authorization in the hospital workspace. Notes and patient identifiers are stored in the broker database. Do not use real patient information until appropriate access controls, audit, retention and data protection have been implemented.
