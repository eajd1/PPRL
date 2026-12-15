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

### Requesting specific information

After finding a local patient, select **Request information from linked
hospitals**. Choose the personal fields and clinical categories you need, then
select **Send request**. At least one choice is required; **Cancel** sends
nothing. New requests for the same patient remain separate.

Clinical choices are visit dates, admission dates, discharge dates, diagnosis /
diagnosis codes, treatment, notes and other uploaded visit fields. Choose **Other
uploaded visit fields** only when additional columns beyond those named
categories are needed. Personal details are separate choices.

The incoming list and response review show the requested details. Responders
still explicitly select which available personal fields and visits to share, or
decline. For new requests, preview and response construction are limited to the
requested fields. Selecting a visit sends only its requested clinical columns;
it does not include the rest of that visit. An additional note is offered only
when notes were requested. Unavailable visit selections are disabled. The
requester checks received content against its original request before saving
or acknowledging it. Responses remain encrypted through the existing delivery
process, and saved responses retain the requested-detail selection.

Broker migration `0005_information_scope` adds one nullable JSON column to
`information_requests`. It stores field names, not patient values. Existing
requests retain NULL and remain available through the previous manual review
flow; the interface labels them as older requests with no recorded selection.
New request creation requires this body shape:

```json
{
  "patient_id": "038",
  "requested_details": {
    "fields": ["first_name"],
    "clinical_fields": ["diagnosis", "treatment"]
  }
}
```

This applies to both hospital `POST /api/information-requests` and broker
`POST /api/v1/information-requests`. Link lookup still accepts only `patient_id`.
Update API callers that create requests along with the frontend.

The broker uses `compose.broker.yaml` on its own. It has no hospital settings
and does not require `HOSPITAL_ID`. Keep `-p pprl` to reuse the existing broker
database, socket volume and `pprl_default` network. Hospital instances continue
to use `compose.local-hospitals.yaml` and their separate environment files.

Update the broker and all hospital backends/frontends together before using new
requests. For the existing three-hospital setup, run from the project root:

```powershell
docker build -t pprl-backend -f backend/Dockerfile .
docker build -t pprl-frontend -f frontend/Dockerfile .
foreach ($site in 1..3) {
    docker compose --env-file ".env.local-hospital$site" -p "hospital$site" -f compose.local-hospitals.yaml stop backend frontend
}
docker compose -p pprl -f compose.broker.yaml up -d --build broker
if ($LASTEXITCODE -ne 0) { throw "Broker update failed. Check its logs before restarting the hospitals." }
foreach ($site in 1..3) {
    docker compose --env-file ".env.local-hospital$site" -p "hospital$site" -f compose.local-hospitals.yaml up -d --force-recreate backend frontend
    if ($LASTEXITCODE -ne 0) { break }
}
```

The broker applies its migration on startup. Keep the existing database volumes,
credentials and encryption-key bundles. No new environment file is needed.
Refresh each hospital page with Ctrl + F5. The notification close button now
shows **×** and retains its close action.

### Saved hospital records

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

The shared demo separates simulated hospitals by `hospital_id`; real hospital
nodes should use separate deployments and databases. Uploads are stored locally;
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

## Search saved hospital records

Set `HOSPITAL_ID=1` in the project-root `.env` for Hospital 1 (use the matching ID
for another hospital). Separate hospital instances already set it through
`LOCAL_HOSPITAL_ID`. The hospital ID comes from backend configuration, not the
search form. Rebuild the backend and frontend after applying this update.

Search a local patient ID under **Get information for a patient ID** to see the
latest confirmed personal details and saved visit observations from the hospital
database. IDs keep leading zeros: `038` and `38` are different IDs. Visit history
is shown in pages of 20, with each visit expandable to show all saved fields.
Patients awaiting local review show their saved observations without presenting
proposed details as confirmed. Completed uploads made before database storage
was enabled need uploading again to appear here.

The local API is `POST /api/patients/lookup`, with JSON such as
`{"patient_id":"038","offset":0,"limit":20}`. Responses are not cached.
Search also checks broker links and displays whether the patient has not been
submitted, is awaiting linkage, has no linked hospitals, or is linked to named
hospitals. The latest request shows each hospital's waiting, received or declined
status beneath the search result. Searching does not create another request.
Use **Request information from linked hospitals** to send one; the Sent tab then
opens and the result shows the waiting status. Requests for the same patient
remain separate. Broker failures are displayed without hiding local details.

Local searches work independently of broker availability. The separate
**Request information from linked hospitals** button starts the existing broker
request flow. Incoming requests open a local database review before staff select their response.

Run `node tests/patient_lookup_dom.js` to check the search page behaviour.

## Patient information requests

Incoming, Sent requests and Received responses remain usable even when empty.
They show ten records per page and an explicit empty message. Incoming has
**Include completed requests and sent-response history** to show delivered and
declined requests. Each request retains its own ID and time, including repeat
requests for the same patient. Details open in a separate dialog.

The responding hospital keeps the approved snapshot in its local
`hospital.information_responses` table. Its status is queued or awaiting receipt
until the requester acknowledges delivery. The requesting backend polls for
responses in the background, decrypts them, and saves them to its own hospital
database before acknowledging receipt. Received responses can be opened without
the broker being available, and survive browser refreshes and backend restarts.
An open sent-request dialog refreshes when a response arrives.

The new hospital history table is created when the rebuilt backend starts;
no volume reset is needed. Existing received-response files are imported into
that history on startup. Copies of older responses that are absent from both
the original runtime and database cannot be reconstructed from an acknowledged
broker request. Previously sent responses have no local sent snapshot unless
one was saved by this version.

Decryption, local storage and acknowledgement failures appear on the request
page. Failed decryption is not treated as successful receipt, and the sender's
encrypted retry remains available. Restore the matching original encryption-key
bundle if a pending response cannot be decrypted; generating replacement keys
will not decrypt responses encrypted for the original keys.

Select **Review details** on an incoming request. The backend resolves the local
patient from that request and loads the hospital database. Select the personal
fields and clinical visits to share, with an optional note. Personal fields are
not selected automatically. Clinical visit selections exclude the known linkage
and identity columns; all included clinical fields are visible for review.
Selections persist while paging visits. **Send selected details** checks the
patient revision again; if the record changed, reopen the review. Each response
captures the approved values at send time. **Cancel** closes the dialog and keeps
the request pending. **Decline** asks for confirmation and tells the requester
that this hospital declined. Separate requests are not combined or blocked.

Responses are limited to 100 selected visits and 128 KiB of plaintext per
response. Select fewer visits if the size limit is exceeded. Existing note-only
responses remain readable. Retry files retain the exact encrypted envelope;
retries do not silently switch to newer patient values.

Each response is encrypted in the responding hospital backend with AES-256-GCM.
Its one-time key is wrapped with the requester's provisioned RSA-3072 public key
using OAEP-SHA-256. Request and hospital IDs are bound to the encrypted message.
Hospital-to-broker connections use mutual TLS 1.3 and a separate service
credential. The broker stores request metadata, patient-ID mappings and decision
status; it relays opaque response envelopes in memory. It has no hospital
application-encryption private keys. The sender retains its encrypted outbox
until the requester decrypts, saves the response locally and acknowledges it.
Both hospital backends must remain running for background delivery and retries.
The browser only needs to be open to display progress.

This protects transfer contents but does not make the prototype ready for real
patient data. The local workspace uses HTTP and has no individual staff login
or role checks. Patient databases and received response files contain plaintext
on the hospital host. Protecting hospital hosts, storage and keys, adding staff
access controls and auditing, and using HTTPS for hospital browsers remain
necessary for a real deployment. The broker is trusted for sender routing;
responses do not carry an independent hospital digital signature.

Rebuild the broker to apply migration `0004_information_decisions` without a
volume reset. For the separate-hospital setup:

```powershell
docker build -t pprl-backend -f backend/Dockerfile .
docker build -t pprl-frontend -f frontend/Dockerfile .
docker compose -p pprl -f compose.broker.yaml up -d --build broker
foreach ($site in 1..3) {
    docker compose --env-file ".env.local-hospital$site" -p "hospital$site" -f compose.local-hospitals.yaml up -d --force-recreate backend frontend
    if ($LASTEXITCODE -ne 0) { break }
}
```

The existing HMAC keys, service credentials, certificates and database settings
are kept. Existing bundles can receive the application-encryption keys with
`python scripts/generate_information_encryption_keys.py` if not already prepared.
The request workflow does not change token definitions or matching rules.
