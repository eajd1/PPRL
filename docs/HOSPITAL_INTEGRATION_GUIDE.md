# Hospital integration guide (prototype)

This guide describes the current adapter interface. Synthetic deployment and
end-to-end checks have been performed. Production deployment review is still
required; do not use this prototype with real patient data.

The hospital extracts data from its own system and sends it to its local
adapter. The adapter cleans identifiers and creates keyed linkage tokens locally.
It initiates all broker connections. The broker receives tokens, hospital and
local record identifiers, routing metadata and encrypted response envelopes.
The adapter stores identifiable data and decrypted notes locally; protect its
storage, backups, credentials, host and API as clinical systems. A controlled
synthetic test has exercised the full adapter-to-broker note workflow; that test
does not establish operational or clinical readiness.

## Installation and credentials

Docker and outbound HTTPS access to the broker are required. Follow
[the adapter instructions](../hospital_adapter/README.md) to prepare the
per-hospital configuration and secret mounts. The Compose example binds the API
to `127.0.0.1`. Deploy any remote access behind hospital-controlled network
security and authenticated, encrypted transport; never expose it publicly.
Use a unique, randomly generated API bearer token for each installation.
For read-only and read/write integration credentials, use the optional scoped
credential file described in [the adapter instructions](../hospital_adapter/README.md).
Read access includes sensitive patient data and notes; it is not a public or
anonymous role. This prototype does not implement per-patient authorisation.

An administrator verifies the hospital identity out of band and registers the
hospital and its client certificate on the broker. Generate the mTLS private
key and CSR inside hospital infrastructure; send the CSR to the CA operator,
not the private key. Provision the CA root independently. Install the issued
certificate as `hospital<ID>/client.crt`, the private key as `client.key` and
the CA root as `ca.crt` under the configured TLS directory. The broker registry
must be enabled and the administrator must approve the certificate before use.
The default broker Compose configuration uses the database registry; existing
certificates require explicit administrator approval before connections work.

For secured mode, generate separate RSA encryption and signing key pairs of at
least 3072 bits within the hospital and have the independent CA issue each a
purpose-specific certificate. Install your signing certificate and key, your
encryption keyring, and an independently supplied application CA and current
signed CRL. Register the public certificates with the broker administrator.
The adapter retrieves peers' certificates through the broker, but validates
their chain, signed hospital identity, purpose and revocation independently.
Keep all private keys local. Follow the complete
[certificate provisioning and rotation instructions](APPLICATION_CERTIFICATES.md).
The adapter defaults to secured mode and will not accept unsigned responses.
An explicit legacy mode retains the previous manually provisioned peer-key map
for old deliveries; its unsigned responses do not authenticate their sender.

Provision the same high-entropy linkage HMAC key, key label and token version to
participating hospitals through a secure channel. Keep it out of the broker and
source control. Changing it requires a coordinated re-tokenisation and linkage
migration; the current prototype does not automate that process.

The linkage-key file contains hexadecimal encoding of at least 32 random bytes,
not a password. If `PPRL_TOKEN_KEY` is set in the process environment, it takes
precedence over `PPRL_TOKEN_KEY_FILE`; do not set both unintentionally. The
adapter's local API bearer token is a different secret. Each hospital has its
own broker service credential, mTLS key and E2EE key, but participating
hospitals need the same linkage key and key ID for compatible matching.

For example, on a secured hospital provisioning host with OpenSSL installed,
generate the mTLS key and CSR locally (replace the subject according to your
CA's enrolment policy):

```sh
umask 077
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out client.key
openssl req -new -key client.key -out client.csr -subj '/CN=example-hospital'
```

Submit only `client.csr` to the CA operator. Provision the CA root through the
agreed independent channel. Generate separate encryption and signing keys and
CSRs as described in [application certificates](APPLICATION_CERTIFICATES.md).
Store files outside source control and grant access only to the adapter's
service identity. The Compose container runs as UID 10001; mounts must be
readable by that identity and its runtime volume writable by it. The sample
uses SQLite inside the persistent runtime volume; an independently managed
PostgreSQL connection can be supplied in `HOSPITAL_DATABASE_URL`. The local
store is the adapter's store and does not connect to the hospital EHR.

| Setting | Purpose |
| --- | --- |
| `HOSPITAL_ID` | Numeric ID approved by the broker administrator. |
| `PPRL_BROKER_URL` | HTTPS broker origin reachable from this hospital. |
| `PPRL_BROKER_CREDENTIALS` | Local JSON mapping of this hospital ID to its service credential. |
| `PPRL_ADAPTER_TOKEN_FILE` | Local bearer-token file, used only for calls to this adapter. |
| `PPRL_ADAPTER_CREDENTIALS_FILE` | Alternative JSON file of token hashes and read/write scopes; configure it instead of the single token file. |
| `PPRL_TOKEN_KEY_FILE` | Protected file containing the shared hexadecimal linkage key. |
| `PPRL_KEY_ID`, `PPRL_TOKEN_VERSION` | Shared non-secret key label and token configuration; the current version is `v7`. |
| `PPRL_TLS_CA_FILE`, `PPRL_TLS_CERT_FILE`, `PPRL_TLS_KEY_FILE` | Optional explicit trusted CA, mTLS client certificate and client private-key paths. |
| `PPRL_E2EE_MODE` | `secured` (default) or explicitly `legacy` for unsigned old deliveries. |
| `PPRL_APPLICATION_OID_BASE` | Organisation-controlled application certificate profile arc, configured identically on the CA issuer, broker and all adapters. The default is for synthetic demonstrations only. |
| `PPRL_E2EE_CA_CERT_FILE`, `PPRL_E2EE_CRL_FILE`, `PPRL_E2EE_INTERMEDIATES_FILE` | Independently provisioned trust, full CRLs and optional intermediate PEM bundle. |
| `PPRL_E2EE_SIGNING_CERT_FILE`, `PPRL_E2EE_SIGNING_KEY_FILE` | This hospital's application signing certificate and private key. |
| `PPRL_E2EE_ENCRYPTION_KEYRING_FILE` | Local encryption certificate and private-key paths indexed by fingerprint. |
| `PPRL_E2EE_PRIVATE_KEY_FILE`, `PPRL_E2EE_PUBLIC_KEYS_FILE` | Legacy mode only: local decryption key and manually trusted peer public-key map. |
| `PPRL_POLL_INTERVAL_SECONDS` | Positive polling interval; defaults to 5 seconds. |
| `HOSPITAL_DATABASE_URL`, `PPRL_RUNTIME_DIR` | Adapter-owned database and local runtime storage. |

The sample Compose file sets the file paths inside the container. Host paths
for mounted files are supplied through `PPRL_ADAPTER_SECRETS_DIR` and
`PPRL_ADAPTER_TLS_DIR`; `PPRL_ADAPTER_ENV_FILE` selects the hospital settings
file and `PPRL_ADAPTER_PORT` selects the loopback port. Restart after changing
the adapter bearer-token file: it is read at process startup.

## Patient input

The API accepts CSV uploads and individual JSON patient observations. Extract
data using hospital-approved tools; no connection to the hospital database is needed.
The following CSV headers are required: `local_patient_id`, `first_name`,
`last_name`, `date_of_birth`, `postcode`, `phone`, `fake_medicare_id`,
`private_healthcare`, `email`. Individual values may be blank. `sex`,
`middle_name` and `hospital_id` are optional headers. If `hospital_id` is
omitted, the filename must contain the hospital number. Extra visit and clinical
columns are stored locally. Use stable local IDs; submitting an updated CSV
creates another upload/version rather than editing the source EHR.
Use UTF-8 CSV with a header row. `patient_id` is accepted as an alias for
`local_patient_id`, `site_id` for `hospital_id`, and `dob` or `birth_date` for
`date_of_birth`. Dates in ISO `YYYY-MM-DD` form are recommended. Keep local IDs
stable and preserve leading zeros. A file cannot mix hospital IDs, and the
secured adapter rejects an ID that does not match its configuration. Multiple
rows for one patient represent local visits. The adapter preserves clinical
columns locally; it does not validate the clinical meaning of those columns.

Synthetic example, saved locally as `hospital1.csv`:

```csv
hospital_id,local_patient_id,first_name,last_name,date_of_birth,postcode,phone,fake_medicare_id,private_healthcare,email
1,SYN-001,Alice,Example,1990-02-03,2000,0412345678,1234567890,0987654321,alice@example.test
```

To submit one observation as JSON, call `POST /api/patients` with the adapter
bearer token and `Content-Type: application/json`:

```json
{
  "local_patient_id": "SYN-001",
  "hospital_id": "1",
  "first_name": "Alice",
  "last_name": "Example",
  "date_of_birth": "1990-02-03",
  "postcode": "2000",
  "phone": "0412345678",
  "email": "alice@example.test",
  "fake_medicare_id": "1234567890",
  "private_healthcare": "0987654321",
  "clinical_fields": {"visit_date": "2026-01-10", "note": "Synthetic clinical note"}
}
```

`local_patient_id` is required and must be a nonblank string of at most 128
characters. `hospital_id` is optional; if provided, it must match the adapter's
configured numeric ID. The named demographic fields, including optional
`middle_name` and `sex`, are strings and default to blank. Unknown top-level
fields and non-string values are rejected. Each demographic value is limited
to 10,000 characters. `clinical_fields` is an optional
object of up to 100 string values; field names use lowercase letters, digits
and underscores, start with a letter, and cannot duplicate patient identity
or demographic fields. Values are limited to 10,000 characters. Clinical
fields remain local until selected for an encrypted information response.
The adapter writes the submitted values to its protected local runtime and
database, just as it does for a CSV upload; include those locations in the
hospital's access-control, backup and retention policies.

The endpoint returns `202` with the same job object as a CSV upload. Poll the
job and submit its generated tokens using the existing `/broker-submission`
endpoint; the hospital never communicates with the broker. Re-submit the same
stable local patient ID to create an updated local version. A JSON submission
is one observation; use CSV for multiple visit rows in one batch. A mismatched
hospital ID returns 403; invalid input returns 422 and an oversized record 413.

```sh
curl -H "Authorization: Bearer $ADAPTER_TOKEN" -H 'Content-Type: application/json' \
  --data-binary @patient.json http://127.0.0.1:8000/api/patients
```

```python
import os
import httpx

patient = {"local_patient_id": "SYN-001", "first_name": "Alice",
           "last_name": "Example", "date_of_birth": "1990-02-03"}
response = httpx.post("http://127.0.0.1:8000/api/patients", json=patient,
                      headers={"Authorization": "Bearer " + os.environ["ADAPTER_TOKEN"]}, timeout=30)
response.raise_for_status()
print(response.json()["job_id"])
```

## Local API workflow

All requests to the secured adapter require `Authorization: Bearer <token>`.
Avoid placing real tokens in shell history. The following examples assume a
protected local environment variable `ADAPTER_TOKEN` and synthetic data.

```sh
curl -H "Authorization: Bearer $ADAPTER_TOKEN" http://127.0.0.1:8000/api/health
curl -H "Authorization: Bearer $ADAPTER_TOKEN" -F 'files=@hospital1.csv' http://127.0.0.1:8000/api/jobs
```

For example, a successful upload returns a JSON object containing a generated
`job_id`, `status`, and a `files` array. Each file has a `file_id` such as
`001`. The IDs in the response must be used in subsequent calls; do not infer
them from a patient identifier. A Python integration can submit an exported
file as follows (the example uses `httpx`, already used by this project):

```python
import os
import httpx

headers = {"Authorization": "Bearer " + os.environ["ADAPTER_TOKEN"]}
with open("hospital1.csv", "rb") as source:
    response = httpx.post("http://127.0.0.1:8000/api/jobs", headers=headers,
                          files={"files": ("hospital1.csv", source, "text/csv")},
                          timeout=30)
    response.raise_for_status()
    print(response.json()["job_id"])
```

Health returns `{"status":"ok", "token_version":"v7", ...}` when the local
store is available. It does not prove that the remote broker is reachable.
Use authenticated `GET /api/connectivity` to check the broker connection and
registry credentials; success returns `{"broker":"connected"}`. Broker errors
are returned rather than patient or request data.

The upload returns `202` and a `job_id`. Poll `GET /api/jobs/{job_id}`; when
the file reports `success`, send it with
`POST /api/jobs/{job_id}/files/{file_id}/broker-submission`. Poll
`GET /api/jobs/{job_id}/files/{file_id}/broker-results` for delivery and linkage
status. A job with `awaiting_review` needs the consolidation-conflicts and
consolidation-resolutions endpoints before it can be submitted.

Read `GET /api/jobs/{job_id}/files/{file_id}/consolidation-conflicts` to obtain
the review `revision`, patient IDs, fields and observed values. Review all pages
using `offset` and `limit`. Choose one observed value or an explicit empty
string for every listed field, then send a complete decision list with the same
revision. For a synthetic review with one conflict:

```json
{
  "revision": "<revision returned by the conflict endpoint>",
  "decisions": [{"local_patient_id": "SYN-001", "field": "first_name", "value": "alice"}]
}
```

Send that object to `POST
/api/jobs/{job_id}/files/{file_id}/consolidation-resolutions`. A stale revision
returns 409, an unobserved or incomplete decision returns 422, and successful
submission returns 202. Poll the job again before sending tokens. Clinical
staff or an authorised local process must decide how to resolve real conflicts;
the synthetic evaluation's blank choices are not a clinical policy.

```sh
curl -H "Authorization: Bearer $ADAPTER_TOKEN" http://127.0.0.1:8000/api/jobs/$JOB_ID
curl -X POST -H "Authorization: Bearer $ADAPTER_TOKEN" \
  http://127.0.0.1:8000/api/jobs/$JOB_ID/files/$FILE_ID/broker-submission
curl -H "Authorization: Bearer $ADAPTER_TOKEN" \
  http://127.0.0.1:8000/api/jobs/$JOB_ID/files/$FILE_ID/broker-results
```

For clinical information, submit `{"patient_id":"SYN-001"}` to
`POST /api/information-requests/links`, then to
`POST /api/information-requests` to create a request. Poll
`GET /api/information-requests` and `GET /api/information-requests/{request_id}`.
An authorised responder can submit `{"note":"Synthetic clinical note"}` to
`POST /api/information-requests/{request_id}/response`, or review and approve
selected local records using the `preview` and `selected-response` endpoints.
Retrieve saved responses from `GET /api/information-responses`. Responses are
encrypted locally before broker transfer; encrypted outbox items are retried.

```sh
curl -H "Authorization: Bearer $ADAPTER_TOKEN" -H 'Content-Type: application/json' \
  -d '{"patient_id":"SYN-001"}' http://127.0.0.1:8000/api/information-requests/links
curl -H "Authorization: Bearer $ADAPTER_TOKEN" -H 'Content-Type: application/json' \
  -d '{"patient_id":"SYN-001"}' http://127.0.0.1:8000/api/information-requests
curl -H "Authorization: Bearer $ADAPTER_TOKEN" -H 'Content-Type: application/json' \
  -d '{"note":"Synthetic clinical note"}' \
  http://127.0.0.1:8000/api/information-requests/$REQUEST_ID/response
```

Creating a request returns `201` with an `id` and `recipient_count`; a note
response returns `{"status":"pending"}` while delivery is retried. Incoming
and outgoing status must be checked separately. Do not assume that a pending
response has been received.

To review an incoming request, use `GET
/api/information-requests/{request_id}/preview`. It returns the local patient
details, visit IDs and a revision. `selected-response` accepts the revision,
selected linkage `fields`, selected `visit_ids`, and an optional `note`; the
adapter checks that the selection and revision still match local storage. The
receiving hospital's current encryption certificate must be registered and
independently verifiable before sending. Use
`POST /api/information-requests/{request_id}/decline` to decline instead.
`GET /api/information-responses?direction=received` lists locally stored
responses, and `GET /api/information-responses/{history_id}?direction=received`
retrieves one. These endpoints require the adapter-owned database to be enabled.

After inspecting the preview, an authorised responder can submit a selection:

```sh
curl -X POST -H "Authorization: Bearer $ADAPTER_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"revision":"<preview revision>","fields":[],"visit_ids":["<preview visit ID>"],"note":"Synthetic note"}' \
  http://127.0.0.1:8000/api/information-requests/$REQUEST_ID/selected-response
```

A successful submission returns `{"status":"pending"}`. Replace the values in
angle brackets with the exact revision and visit ID returned by the preview.
The decline endpoint takes no body and returns `{"status":"declined"}`.
Received history and request details report `sender_authentication` as
`signed_verified` or `unverified_or_legacy`. A pending response is not yet
delivered, and an older unverified response has no verified sender signature.

If the adapter returns 401, check its local API token. A 503 can indicate a
broker, local database, certificate or encryption-key configuration problem.
Check local logs without disclosing identifiers or secrets. For certificate
renewal, generate a new key and CSR locally, obtain a new signed certificate,
have the administrator approve it, switch the adapter to it, then revoke the
old certificate after verification. Overlapping certificates and revocation
have been exercised against the synthetic mTLS integration stack.

| Symptom | Action |
| --- | --- |
| 401 from local API | Check the local bearer token and restart after token rotation. |
| 403 from local API | Check whether the caller's configured `read` or `write` scope permits the requested operation. |
| 403 from broker connectivity | Check certificate approval, hospital status, mTLS certificate and matching service credential with the broker administrator. |
| 409 on a review or response | Refresh the local review; another decision or response may already be pending. |
| 422 on upload or request | Check required CSV headers, field values and the request schema. Do not log patient details to troubleshoot. |
| 503 when sending a note | Check broker access, recipient certificate registration, locally provisioned CA/CRLs and signing key configuration; no insecure fallback is used. |
| Pending response remains pending | Check outbound connectivity, the recipient's decryption key and local storage; preserve the encrypted outbox for retry. |

Monitor certificate expiry, broker and local health, request backlog and
encrypted outbox status. Back up the adapter-owned database, runtime files and
keys under hospital policy, and test restoration in an isolated environment.
Protect logs and audit records from unauthorised access. Retain older encryption
keys in the keyring while pending deliveries require them and coordinate CRL
updates and certificate validity during rotation. The broker cannot recover a
lost private key or decrypt notes.
