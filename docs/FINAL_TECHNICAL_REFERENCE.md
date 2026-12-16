# Final technical reference

This is a synthetic research prototype, not approved for real patient data.
This document is a source-traceable technical handover, not a clinical or
production-readiness assessment. It describes the working tree, including
uncommitted changes, and contains no real secrets or patient records.

## Status and evidence

The reusable adapter, CSV and individual JSON ingestion, v7 token linkage,
database-backed hospital/certificate registry, secured signed E2EE exchange,
outbound polling and synthetic three-hospital deployment are implemented.
The recorded audit exercised these features in isolated Docker deployments;
the existing demonstration's persistent state was not overwritten by those
tests. The internal API reference now has an operation example index and
static OpenAPI exports. OpenAPI response contracts document shapes rather than
performing runtime response validation; variable clinical and linkage content
is intentionally open-ended, and runtime error statuses are not exhaustively
encoded in OpenAPI.

Synthetic MVP features are implemented and exercised, but this evidence does
not establish production readiness or prove every failure scenario. A full
independent security review, real-world linkage validation, clinical approval,
CA and CRL governance, disaster recovery drills, monitoring, individual
operator attribution and deployment-specific network and access controls are
outstanding. The application certificate document still marks its broader
deployment review as incomplete. Requests and declines are not application
signed. Existing demo volumes were not migrated during the audit. Windows
runtime paths can still exceed operating-system path limits. No formal report
or production certification is implied by this handover.

Supporting documents: [hospital integration](HOSPITAL_INTEGRATION_GUIDE.md),
[internal API](INTERNAL_API_DOCUMENTATION.md), [linkage rules](LINKAGE_RULES.md),
[linkage evaluation](LINKAGE_EVALUATION.md), [application certificates](APPLICATION_CERTIFICATES.md),
[demo operation](DEMO_OPERATION.md), [adapter OpenAPI](adapter-openapi.json),
[broker OpenAPI](broker-openapi.json), and [synthetic audit](SYNTHETIC_AUDIT.md).

## Deployment and trust boundaries

`compose.yaml` runs a hospital adapter (`backend`), simulation frontend,
hospital PostgreSQL, broker PostgreSQL, broker application and Nginx broker
proxy. The frontend exposes loopback port 8082 by default; the proxy exposes
loopback 8443 for hospital mTLS and 9443 for the operator. Hospital interfaces,
hospital database and broker database use separate Compose networks. The
broker listens on a Unix socket shared only with the proxy; the hospital
adapter initiates broker calls. `compose.local-hospitals.yaml` starts additional
adapter/frontend/database sets with independently configured hospital IDs and
ports; the documented demo uses 8083 and 8084. Real sites can deploy
`hospital_adapter/compose.yaml` independently, exposing the local API on
loopback port 8000 by default. These are example configurations, not network
security policy for an actual hospital.

The primary demo uses a runtime bind mount per hospital, named hospital and
broker database volumes, and a broker socket volume. Each adapter mounts only
its own hospital credential directory read-only; the proxy mounts broker TLS
credentials; the broker application mounts its Unix socket, not hospital keys
or the CA signing key. The local simulation frontend receives a local adapter
token and HTTP basic-auth file. Standalone deployment mounts a local secrets
directory and TLS directory read-only and persists `/app/runtime`. These mounts
and the host remain administrative trust boundaries. Check permissions and
isolation on the actual host; container configuration alone is not a complete
security audit. See `compose.yaml`, `compose.local-hospitals.yaml`,
`hospital_adapter/compose.yaml`, `hospital_adapter/Dockerfile`,
`backend/Broker.Dockerfile`, and `broker/nginx.conf`.

Configuration includes `HOSPITAL_ID`, `HOSPITAL_DATABASE_URL`,
`PPRL_RUNTIME_DIR`, `PPRL_BROKER_URL`, `PPRL_BROKER_CREDENTIALS`,
`PPRL_ADAPTER_TOKEN_FILE` or `PPRL_ADAPTER_CREDENTIALS_FILE`,
`PPRL_TOKEN_KEY` or `PPRL_TOKEN_KEY_FILE`, `PPRL_KEY_ID`,
`PPRL_TOKEN_VERSION`, `PPRL_TLS_DIR` or explicit CA/certificate/key paths,
`PPRL_E2EE_MODE`, `PPRL_E2EE_CA_CERT_FILE`, `PPRL_E2EE_CRL_FILE`,
`PPRL_E2EE_INTERMEDIATES_FILE`, `PPRL_E2EE_SIGNING_CERT_FILE`,
`PPRL_E2EE_SIGNING_KEY_FILE`, `PPRL_E2EE_ENCRYPTION_KEYRING_FILE`,
`PPRL_APPLICATION_OID_BASE` and `PPRL_POLL_INTERVAL_SECONDS`. Broker settings
include `BROKER_DATABASE_URL`, `BROKER_ADMIN_TOKEN_HASH`, `BROKER_KEY_IDS`,
`BROKER_CERTIFICATE_REGISTRY`, `BROKER_MAX_BYTES` and `BROKER_MAX_ROWS`.
Consult `.env.example`, `.env.broker.example`, adapter example configuration
and the source for optional settings and exact defaults. Never use example
values as credentials. The default adapter poll/retry interval is five seconds
(`backend/app/main.py`, `information_retry_loop`); the broker worker waits one
second when idle (`backend/src/broker/worker.py`, `run_worker`).

## Data preprocessing and tokenisation

`backend/src/hospital/cleaning.py` is authoritative. CSV input requires a
header; `read_hospital_csv` normalises headers to lowercase snake case and
recognises `dob`/`birth_date`, `medicare`/`medicare_id`, `middle`,
`patient_id`, `site_id` and `gender` aliases. Required CSV column names are
`local_patient_id`, `first_name`, `last_name`, `date_of_birth`, `postcode`,
`phone`, `fake_medicare_id`, `private_healthcare` and `email` (values may be
blank). `sex` and `middle_name` are optional; `hospital_id` may be inferred
from a numeric filename. Duplicate normalised headings are rejected.
Individual JSON input uses `PatientRecordInput` and the same processing
pipeline; the local patient ID is required and other demographic fields
default to blank. The adapter checks that any supplied hospital ID agrees with
its identity (`backend/app/main.py`, `submit_patient_record`).

`clean_dataframe` removes exactly duplicated rows first, rejects rows with a
blank hospital or local patient ID, requires one hospital ID in each file,
retains extra clinical columns locally, and records cleaning counts and
rejected row details. Names are trimmed, case-folded, Unicode NFKD decomposed,
combining marks removed, and only alphabetic characters retained; any digit or
an empty result makes a nonblank name invalid and blank. DOB accepts the
explicit formats in `DATE_FORMATS`: ISO forms, compact YYYYMMDD, Australian
day-first numeric forms and listed English month-name forms. It outputs
YYYY-MM-DD; the implementation subtracts 100 years from any parsed future
date, not only dates entered with two-digit years. Unsupported or invalid
dates become blank. Sex maps the aliases in `SEX_MAP` to M, F, O or U; blank
and unrecognised values become U, with unrecognised values counted invalid.
Postcodes must be digits of at most four characters and are zero-padded to
four. Phone cleaning removes nondigits, accepts an 0061, 61 or 0 prefix and
requires nine remaining national digits, returning `+61` plus those digits.
The fake Medicare and private healthcare IDs strip whitespace, `/` and `-`,
then require exactly ten ASCII digits; there is no checksum validation. Email
is trimmed and lowercased and must match `[^@\s]+@[^@\s]+\.[^@\s]+`.
Missing values are normally blank, except sex U; invalid values are blank or
U as above and counted in reports. These are prototype heuristics, not a
clinical identity standard.

`collect_patient_conflicts`, `choose_patient_value`,
`validate_patient_resolutions` and `build_patient_linkage_table` group by
hospital and local patient ID while retaining visits separately. A field with
one nonblank value is consistent; a strictly most frequent value is a
majority; tied maxima have no automatic selection. The normal ties-only review
policy asks for tied fields; older prepared jobs can retain the all-conflicts
policy. A reviewer must select an observed cleaned value or explicitly blank
for every presented conflict, using the supplied revision. Resolutions restart
local finalisation; stale or inconsistent decisions are rejected. Selection
details and local visit history remain inside the hospital boundary.

`backend/src/hospital/combining.py`, `build_combination_strings`, constructs
the 11 ordered v7 combinations shown in [linkage rules](LINKAGE_RULES.md).
Components are joined by `|`; any missing component makes the token blank.
`backend/src/hospital/token_generator.py`, `make_token`, HMACs UTF-8
`version`, combination name and combination value separated by U+001F, using
HMAC-SHA-256 and a shared hospital-side key of at least 32 bytes. Equivalent
records require the same secret, version, key ID, method, normalisation and
position. The key is not sent to the broker. Alternate local hashing methods
exist in the module, but the current record-wise broker submission validates
v7 and `hmac_sha256`; do not treat other methods as interchangeable.

## Linkage decisions and record versions

`backend/src/broker/matching.py`, `candidate_patients`, finds existing
cross-site memberships with at least one equal nonblank token at the same
position, version, key ID and method, using each record's active matching
version. `WeightedScorer.score` compares compatible nonblank tokens and takes
only the highest matching weight in each evidence group: A max 8, B max 5,
C max 5, D max 5. The maximum score is 23; 10 or more is match, 6–9 review,
and below 6 below threshold. The exact token positions and weights are in
[linkage rules](LINKAGE_RULES.md); no mandatory Group B rule is applied.

For v7, `assess` requires all existing peer records to be compatible, at least
one peer score at least 10, and every peer score at least 6 for a candidate
group to qualify. A relevant second candidate produces
`multiple_candidate_patients`; a same-site additional local ID produces
`second_local_id_from_same_hospital`; inconsistent group evidence produces
`group_disagreement` or `review_range_evidence`. An existing member is not
silently moved: competing evidence or loss of group support creates review.
Open cases for an updated record are superseded by the new assessment. On
review the latest version is recorded but the previous active matching version
is retained; otherwise the new version becomes active. With no relevant
candidate a new global patient and membership are created; a record with no
tokens receives `insufficient_evidence`. Assessments and audit events retain
the decision context. `process_submission` sorts rows by local ID and clears
the staging payload after successful processing.

Every accepted submission creates immutable `record_versions`; nonblank
positions are indexed in `record_tokens`. `latest_version_id` and
`matching_version_id` are distinct so a reviewed update cannot silently
replace active evidence. `historical_scoring.py` supplies compatibility for
older accepted queues and stored versions; new transport validation restricts
new submissions to the configured v7 scheme. No retrospective re-tokenisation
or automatic cross-version matching is implied.

## Persistence, transactions and queues

Broker models are in `backend/src/broker/models.py`; PostgreSQL migrations are
`backend/migrations/versions/0001_initial.py` through
`0007_application_certificates.py`. The broker stores tokens, record IDs,
linkage decisions, registry/certificate metadata, requests and operational
audit data. It does not need plaintext demographics, clinical notes, the shared
HMAC key, hospital E2EE private keys, AES keys or the CA signing key.
Submission acceptance uses PostgreSQL transaction-scoped advisory locking;
record-wise receipts and digest state persist until complete. The matcher uses
an advisory lock and a transaction per submission, with a savepoint so matching
failure rolls back partial link changes and marks failure (`worker.process_next`).

Hospital storage (`backend/src/hospital/database.py`, `HospitalStore`) supports
PostgreSQL and SQLite, creates tables with SQLAlchemy metadata and uses a
process lock and database transaction, plus a PostgreSQL advisory transaction
lock. There is no equivalent Alembic migration history for hospital tables;
`create_all` does not upgrade arbitrary existing schemas. Local tables contain
cleaned patient details, visits and clinical response history and must be
protected as identifiable clinical data. Outgoing request bindings prevent
accepting responses from an unexpected peer. `save_verified_response` stores
the response, message ID/digest replay marker and signed-envelope/public-cert
evidence atomically; conflicting replay is rejected and identical replay is
idempotent. `checkpoint_certificate` and `checkpoint_crl` persist rollback
checkpoints. The precise constraints and columns are catalogued below.

The adapter runtime contains job manifests, uploaded/cleaned data, token
artifacts, delivery state and local information history. The
`information/outbox` files contain encrypted envelopes and retry metadata;
clinical plaintext is kept in local history, not in the broker relay or the
outbox envelope. The broker relay itself is process-memory only. When a broker
restarts, the sender's persistent encrypted outbox retries until acknowledgement;
multiple broker workers do not share that in-memory relay. The receiver verifies,
decrypts and durably saves before acknowledging; its local filesystem and
database both require protected backup and retention. See
`retry_information_responses`, `information_retry_loop`,
`information_delivery.receive`, and `broker/information.py`.

## Certificate and cryptographic design

Each hospital holds distinct mTLS, RSA encryption and RSA signing private keys.
Nginx verifies mTLS; the broker derives the SHA-256 DER fingerprint from the
verified forwarded certificate and checks the active registry and authenticated
hospital identity. The CA signing key is independent of the broker. The broker
distributes public application certificates, but adapters verify certificate
chain, identity URI, purpose-specific EKU/policy/key usage, key strength,
validity and locally provisioned signed CRLs. Certificate and CRL checkpoints
limit rollback after newer state is observed. Broker withholding, first-use
rollback within valid revocation data and delayed CRL distribution remain
possible. The demo OID is not an organisation-owned production allocation.
See `backend/src/certificate_profiles.py`,
`backend/src/hospital/application_certificates.py`, and
[application certificates](APPLICATION_CERTIFICATES.md).

`secure_information.encrypt_response` and `signed_envelope.py` use fresh
AES-256-GCM keys and 12-byte nonces, RSA-OAEP-SHA256 wrapping, and
RSA-PSS-SHA256 signatures. The versioned signed envelope binds request,
sender, recipient, key fingerprints, algorithms, creation time and encrypted
content via canonical sorted compact ASCII-escaped JSON; signed metadata is
also authenticated as GCM associated data. The recipient verifies the local
request binding, certificate, signature, replay state and decryption before
persisting and acknowledging. Retained older local encryption keys allow
pending deliveries through routine rotation, subject to current certificate
validity and revocation checks. Explicit legacy mode is unsigned and must not
be described as sender authenticated. A compromised broker still controls
delivery and can delay, drop, replay or withhold information and manipulate
unsigned routing; signatures do not prevent denial of service.

## Recorded verification

The latest recorded full backend run was **144 passed, 0 failed, 0 skipped**,
with one dependency deprecation warning, using a migrated disposable PostgreSQL
database. A subsequent documentation-specific run passed **3 tests**; it is
separate from the full-suite count. The isolated primary Compose test and the
three-hospital workflow each passed once in the final synthetic audit, before
the later documentation-only response-contract additions. A
separate secured exchange test passed after rebuilding its isolated stack; it
covered certificate registration and lookup, signed encryption, old-key
delivery during rotation, unsigned rejection, local evidence, adapter and broker
restart recovery, and retry/acknowledgement. Unit tests cover certificate and
CRL validation, tampering, rollback, replay and registry authorisation. These
are synthetic tests, not exhaustive adversarial or production tests. The
specific test files and conditions are in `backend/tests/` and `tests/`; the
deleted historical matching tests were not executed and should not be counted.

The recorded v7 evaluation used 182 synthetic records and 11,025 cross-hospital
pairs: TP 100, FP 0, FN 2, TN 10,923, two pending reviews, precision 1.000,
recall 0.980392 and F1 0.990099. Tied consolidation fields were explicitly
left blank for this evaluation; the rule is not a clinical policy. The
evaluation preceded the later internal retry-directory shortening and
documentation/response-schema changes; the
linkage algorithm was not changed afterward. See [evaluation](LINKAGE_EVALUATION.md)
and `backend/scripts/evaluate_demo.py` for the method and limitations.

## Database schema inventory

The following column catalog is generated from the current SQLAlchemy models.
PK marks primary-key columns; FK identifies referenced table and column.
Nullable, uniqueness, indexes and default behavior are represented in the
models and migrations; consult those sources before migration or operational
changes. `alembic_version` is additionally maintained by Alembic in the broker
database and is not an application model.

Broker table roles: `hospitals`, `hospital_certificates`,
`application_certificates` and `registry_audit_events` hold participant
authorisation, public certificates and administrator events. `submissions`,
`record_transfers` and `incoming_tokens` persist incoming token submissions
and idempotent record-wise receipt. `hospital_records`, `record_versions` and
`record_tokens` represent site-scoped records, immutable token versions and
indexed evidence. `global_patients` and `patient_memberships` represent linked
groups. `match_assessments`, `review_cases` and `audit_events` retain scoring,
review and operational decisions. `information_requests` and
`information_recipients` store routing and delivery status, not plaintext
notes. Alembic's `alembic_version` has the primary-key `version_num` column.

Hospital table roles: `uploads` tracks imported files; `patients` and
`patient_versions` hold local identity and versioned proposed/confirmed details;
`patient_visits` and `upload_visits` retain cleaned clinical visits and upload
provenance. `information_responses` stores local sent/received clinical
history. `outgoing_request_bindings` binds a request to the expected peers;
`received_messages` provides durable replay protection, and
`signed_response_evidence` retains the encrypted signed envelope and sender's
public certificate. `certificate_checkpoints` and `crl_checkpoints` record
latest accepted state for rollback detection. This local information is
sensitive, including backups and source paths.

### Broker PostgreSQL

Source: `backend/src/broker/models.py`. Types shown are SQLAlchemy logical types; dialect-specific physical types can differ. `!` means NOT NULL.

#### `global_patients`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `UUID` | PK, ! |
| `first_received_at` | `DATETIME` | ! |
| `latest_received_at` | `DATETIME` | !, indexed |

#### `hospitals`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `VARCHAR(120)` | PK, ! |
| `credential_hash` | `VARCHAR(64)` | !, unique |
| `enabled` | `BOOLEAN` | ! |
| `name` | `VARCHAR(200)` | nullable |
| `registered_at` | `DATETIME` | nullable |
| `approved_at` | `DATETIME` | nullable |

Additional constraints: unique (`credential_hash`).

#### `application_certificates`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `UUID` | PK, ! |
| `hospital_id` | `VARCHAR(120)` | FK ? `hospitals.id`, !, indexed |
| `purpose` | `VARCHAR(20)` | ! |
| `certificate_pem` | `TEXT` | ! |
| `fingerprint` | `VARCHAR(64)` | !, unique |
| `serial_number` | `VARCHAR(80)` | ! |
| `issuer` | `TEXT` | ! |
| `issued_at` | `DATETIME` | ! |
| `expires_at` | `DATETIME` | ! |
| `status` | `VARCHAR(20)` | ! |
| `is_current` | `BOOLEAN` | ! |
| `registered_at` | `DATETIME` | ! |
| `approved_at` | `DATETIME` | ! |

Additional constraints: unique (`fingerprint`).

#### `hospital_certificates`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `UUID` | PK, ! |
| `hospital_id` | `VARCHAR(120)` | FK ? `hospitals.id`, !, indexed |
| `fingerprint` | `VARCHAR(64)` | !, unique |
| `serial_number` | `VARCHAR(80)` | ! |
| `issued_at` | `DATETIME` | ! |
| `expires_at` | `DATETIME` | ! |
| `status` | `VARCHAR(20)` | ! |

Additional constraints: unique (`fingerprint`).

#### `hospital_records`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `UUID` | PK, ! |
| `site_id` | `VARCHAR(120)` | FK ? `hospitals.id`, ! |
| `local_patient_id` | `VARCHAR(200)` | ! |
| `first_received_at` | `DATETIME` | ! |
| `latest_received_at` | `DATETIME` | ! |
| `content_changed_at` | `DATETIME` | ! |
| `latest_version_id` | `UUID` | FK ? `record_versions.id` |
| `matching_version_id` | `UUID` | FK ? `record_versions.id` |
| `status` | `VARCHAR(40)` | ! |

Additional constraints: unique (`site_id`, `local_patient_id`).

#### `information_requests`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `UUID` | PK, ! |
| `requester_site` | `VARCHAR(120)` | FK ? `hospitals.id`, !, indexed |
| `requester_patient_id` | `VARCHAR(200)` | ! |
| `created_at` | `DATETIME` | ! |

#### `submissions`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `sequence` | `BIGINT` | PK, ! |
| `id` | `UUID` | !, unique |
| `site_id` | `VARCHAR(120)` | FK ? `hospitals.id`, !, indexed |
| `idempotency_key` | `VARCHAR(120)` | ! |
| `digest` | `VARCHAR(64)` | ! |
| `received_at` | `DATETIME` | ! |
| `completed_at` | `DATETIME` | nullable |
| `status` | `VARCHAR(30)` | !, indexed |
| `row_count` | `INTEGER` | ! |
| `duplicate_count` | `INTEGER` | ! |
| `payload` | `JSONB` | ! |
| `results` | `JSONB` | ! |
| `error` | `TEXT` | nullable |

Additional constraints: unique (`site_id`, `idempotency_key`); unique (`id`).

#### `audit_events`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `BIGINT` | PK, ! |
| `submission_id` | `UUID` | FK ? `submissions.id`, ! |
| `record_id` | `UUID` | FK ? `hospital_records.id` |
| `event` | `VARCHAR(80)` | ! |
| `created_at` | `DATETIME` | ! |
| `details` | `JSONB` | ! |

#### `information_recipients`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `request_id` | `UUID` | PK, FK ? `information_requests.id`, ! |
| `site_id` | `VARCHAR(120)` | PK, FK ? `hospitals.id`, ! |
| `local_patient_id` | `VARCHAR(200)` | ! |
| `responded_at` | `DATETIME` | nullable |
| `declined_at` | `DATETIME` | nullable |

#### `patient_memberships`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `record_id` | `UUID` | PK, FK ? `hospital_records.id`, ! |
| `patient_id` | `UUID` | FK ? `global_patients.id`, !, indexed |
| `site_id` | `VARCHAR(120)` | FK ? `hospitals.id`, ! |
| `linked_at` | `DATETIME` | ! |

Additional constraints: unique (`patient_id`, `site_id`).

#### `record_transfers`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `submission_id` | `UUID` | PK, FK ? `submissions.id`, ! |
| `expected_count` | `INTEGER` | ! |
| `filename` | `VARCHAR(120)` | ! |
| `token_version` | `VARCHAR(30)` | ! |
| `key_id` | `VARCHAR(120)` | ! |
| `method` | `VARCHAR(30)` | ! |

#### `record_versions`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `UUID` | PK, ! |
| `record_id` | `UUID` | FK ? `hospital_records.id`, !, indexed |
| `submission_id` | `UUID` | FK ? `submissions.id`, !, indexed |
| `received_at` | `DATETIME` | ! |
| `token_version` | `VARCHAR(30)` | ! |
| `key_id` | `VARCHAR(120)` | ! |
| `method` | `VARCHAR(30)` | ! |
| `tokens` | `JSONB` | ! |

Additional constraints: unique (`record_id`, `submission_id`).

#### `registry_audit_events`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `UUID` | PK, ! |
| `hospital_id` | `VARCHAR(120)` | FK ? `hospitals.id`, !, indexed |
| `certificate_id` | `UUID` | FK ? `hospital_certificates.id` |
| `application_certificate_id` | `UUID` | FK ? `application_certificates.id` |
| `event` | `VARCHAR(40)` | ! |
| `actor` | `VARCHAR(40)` | ! |
| `created_at` | `DATETIME` | ! |

#### `incoming_tokens`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `submission_id` | `UUID` | PK, FK ? `record_transfers.submission_id`, ! |
| `record_index` | `INTEGER` | PK, ! |
| `patient_id` | `VARCHAR(200)` | ! |
| `token_position` | `INTEGER` | ! |
| `value` | `VARCHAR(64)` | ! |

#### `match_assessments`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `BIGINT` | PK, ! |
| `version_id` | `UUID` | FK ? `record_versions.id`, !, indexed |
| `candidate_patient_id` | `UUID` | FK ? `global_patients.id`, ! |
| `candidate_record_id` | `UUID` | FK ? `hospital_records.id`, ! |
| `score` | `INTEGER` | ! |
| `evidence` | `JSONB` | ! |
| `scoring_version` | `VARCHAR(40)` | ! |

#### `record_tokens`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `version_id` | `UUID` | PK, FK ? `record_versions.id`, ! |
| `position` | `INTEGER` | PK, ! |
| `value` | `VARCHAR(64)` | ! |
| `token_version` | `VARCHAR(30)` | ! |
| `key_id` | `VARCHAR(120)` | ! |
| `method` | `VARCHAR(30)` | ! |

#### `review_cases`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `UUID` | PK, ! |
| `record_id` | `UUID` | FK ? `hospital_records.id`, !, indexed |
| `version_id` | `UUID` | FK ? `record_versions.id`, ! |
| `reason` | `VARCHAR(80)` | ! |
| `status` | `VARCHAR(20)` | !, indexed |
| `created_at` | `DATETIME` | ! |

### Hospital PostgreSQL or SQLite

Source: `backend/src/hospital/database.py`. Types shown are SQLAlchemy logical types; dialect-specific physical types can differ. `!` means NOT NULL.

#### `certificate_checkpoints`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `hospital_id` | `VARCHAR(120)` | PK, ! |
| `purpose` | `VARCHAR(20)` | PK, ! |
| `fingerprint` | `VARCHAR(64)` | ! |
| `issued_at` | `DATETIME` | ! |

#### `crl_checkpoints`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `issuer_fingerprint` | `VARCHAR(64)` | PK, ! |
| `number` | `INTEGER` | ! |
| `last_update` | `DATETIME` | ! |
| `digest` | `VARCHAR(64)` | ! |

#### `information_responses`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `VARCHAR(32)` | PK, ! |
| `hospital_id` | `VARCHAR(120)` | !, indexed |
| `direction` | `VARCHAR(12)` | ! |
| `request_id` | `VARCHAR(36)` | ! |
| `peer_site` | `VARCHAR(120)` | ! |
| `local_patient_id` | `VARCHAR(200)` | ! |
| `recorded_at` | `DATETIME` | ! |
| `status` | `VARCHAR(30)` | ! |
| `selection_digest` | `VARCHAR(64)` | nullable |
| `payload` | `JSON` | ! |

Additional constraints: unique (`hospital_id`, `direction`, `request_id`, `peer_site`).

#### `outgoing_request_bindings`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `request_id` | `VARCHAR(36)` | PK, ! |
| `hospital_id` | `VARCHAR(120)` | ! |
| `local_patient_id` | `VARCHAR(200)` | ! |
| `recipients` | `JSON` | ! |
| `created_at` | `DATETIME` | ! |

#### `patients`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `VARCHAR(32)` | PK, ! |
| `hospital_id` | `VARCHAR(120)` | ! |
| `local_patient_id` | `VARCHAR(200)` | ! |
| `created_at` | `DATETIME` | ! |
| `current_version_id` | `VARCHAR(32)` | FK ? `patient_versions.id` |

Additional constraints: unique (`hospital_id`, `local_patient_id`).

#### `uploads`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `VARCHAR(32)` | PK, ! |
| `job_id` | `VARCHAR(32)` | ! |
| `file_id` | `VARCHAR(10)` | ! |
| `hospital_id` | `VARCHAR(120)` | indexed |
| `filename` | `VARCHAR(120)` | ! |
| `source_sha256` | `VARCHAR(64)` | ! |
| `source_path` | `TEXT` | ! |
| `received_at` | `DATETIME` | ! |
| `completed_at` | `DATETIME` | nullable |
| `status` | `VARCHAR(30)` | ! |
| `input_rows` | `INTEGER` | nullable |
| `accepted_rows` | `INTEGER` | nullable |
| `patient_count` | `INTEGER` | nullable |

Additional constraints: unique (`job_id`, `file_id`).

#### `patient_versions`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `VARCHAR(32)` | PK, ! |
| `patient_id` | `VARCHAR(32)` | FK ? `patients.id`, !, indexed |
| `upload_id` | `VARCHAR(32)` | FK ? `uploads.id`, !, indexed |
| `status` | `VARCHAR(30)` | ! |
| `proposed_details` | `JSON` | ! |
| `confirmed_details` | `JSON` | nullable |
| `review_fields` | `JSON` | ! |
| `review_choices` | `JSON` | ! |
| `confirmed_at` | `DATETIME` | nullable |

Additional constraints: unique (`patient_id`, `upload_id`).

#### `patient_visits`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `id` | `VARCHAR(32)` | PK, ! |
| `patient_id` | `VARCHAR(32)` | FK ? `patients.id`, !, indexed |
| `fingerprint` | `VARCHAR(64)` | ! |
| `visit_date` | `TEXT` | ! |
| `admission_date` | `TEXT` | ! |
| `discharge_date` | `TEXT` | ! |
| `diagnosis` | `TEXT` | ! |
| `treatment` | `TEXT` | ! |
| `note` | `TEXT` | ! |
| `data` | `JSON` | ! |

Additional constraints: unique (`patient_id`, `fingerprint`).

#### `received_messages`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `message_id` | `VARCHAR(32)` | PK, ! |
| `envelope_digest` | `VARCHAR(64)` | ! |
| `hospital_id` | `VARCHAR(120)` | ! |
| `sender_site` | `VARCHAR(120)` | ! |
| `request_id` | `VARCHAR(36)` | ! |
| `response_id` | `VARCHAR(32)` | FK ? `information_responses.id`, ! |
| `created_at` | `DATETIME` | ! |

#### `signed_response_evidence`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `message_id` | `VARCHAR(32)` | PK, FK ? `received_messages.message_id`, ! |
| `envelope` | `JSON` | ! |
| `signing_certificate_pem` | `TEXT` | ! |

#### `upload_visits`

| Column | Type | Keys and constraints |
| --- | --- | --- |
| `upload_id` | `VARCHAR(32)` | PK, FK ? `uploads.id`, ! |
| `visit_id` | `VARCHAR(32)` | PK, FK ? `patient_visits.id`, ! |
| `row_number` | `INTEGER` | ! |

