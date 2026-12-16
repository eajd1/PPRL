# Internal API documentation

This system is a synthetic research prototype and is not approved for real
patient data. Restrict all interfaces and use synthetic examples only.

The authenticated adapter and broker are separate interfaces. The adapter's
bearer token is local to the hospital. Broker hospital requests use the
hospital service credential and a certificate verified by Nginx and authorised
by the database registry. Administrator routes require the administrator
bearer token on the operator proxy. Nginx must overwrite forwarded identity
headers, and the broker Unix socket must be inaccessible to untrusted clients.
The primary Compose deployment sets `BROKER_CERTIFICATE_REGISTRY=true`.

The root and simulation Compose files use the secured adapter entry point.

## Application certificate directory

The following broker endpoints are restricted to the operator or authenticated
hospital interface. All JSON requests use `Content-Type: application/json`.
Administrator requests use the administrator bearer token on the operator
listener. Hospital directory requests use the hospital service bearer token
and Nginx-verified mTLS on the hospital listener. Hospital IDs are numeric;
certificate IDs are UUIDs and key IDs are lowercase SHA-256 DER fingerprints.

| Method and path | Caller, request and response |
| --- | --- |
| POST `/api/v1/admin/hospitals/{site}/application-certificates` | Administrator submits `{"purpose":"encryption","certificate_pem":"-----BEGIN CERTIFICATE-----..."}` (or `signing`). Returns 201 with certificate metadata including `id`, `hospital_id`, `purpose`, `certificate_pem`, `fingerprint`, `key_id`, `serial_number`, `issuer`, `issued_at`, `expires_at`, `status`, `is_current`, `registered_at`, `approved_at`. The PEM shown is abbreviated, not a valid request. A newly approved certificate becomes current for its purpose. |
| GET `/api/v1/admin/hospitals/{site}/application-certificates` | Administrator; no body. Returns 200 `{"items":[...metadata...]}`. |
| POST `/api/v1/admin/application-certificates/{certificate_id}/revoke` | Administrator; no body. Returns 200 `{"id":"<uuid>","status":"revoked"}`. Also revoke with the CA and distribute a fresh signed CRL independently. |
| GET `/api/v1/certificates/{site}/{purpose}?key_id=<fingerprint>` | Authenticated hospital; no body. Returns 200 metadata including PEM for the active current certificate, or an active historical certificate if `key_id` is supplied. Independently verify the signed certificate and CRL; do not trust directory metadata. |

These operations can return 401/403 for authentication or authorisation,
404 for a missing or disabled hospital/certificate, 409 for duplicate or
incompatible key registration, and 422 for malformed data or an invalid
certificate profile. A broker-controlled approval or revocation status is not
independent proof of trust. The precise signed envelope, trust and revocation
rules are documented in [application certificates](APPLICATION_CERTIFICATES.md).

For example, an administrator can approve a public application certificate
using a protected token file and an independently verified PEM file. This
example sends only a public certificate; private keys stay at the hospital:

```sh
jq -n --rawfile cert hospital1-encryption.crt \
  '{purpose:"encryption",certificate_pem:$cert}' > certificate-request.json
curl --cacert operator-ca.crt -H "Authorization: Bearer $(cat admin-token)" \
  -H 'Content-Type: application/json' --data-binary @certificate-request.json \
  https://broker.example.invalid:9443/api/v1/admin/hospitals/1/application-certificates
```

A successful `201` response contains the approved public PEM and fields such
as `id`, `hospital_id`, `purpose`, `fingerprint`, `key_id`, `status` and
`is_current`, in addition to the validity and registration timestamps listed
above. A repeated certificate is rejected with 409. Operators must never send
the CA signing key or a hospital private key to this endpoint. The adapter's
directory lookup is made over its own configured mTLS client credentials; it
independently validates the returned certificate and CRLs.

The generated [adapter OpenAPI schema](adapter-openapi.json) and
[broker OpenAPI schema](broker-openapi.json) list the implemented paths,
parameters and Pydantic request bodies. Regenerate them with
`python scripts/export_api_schemas.py` after route changes. They are static
developer artifacts, not publicly served documentation. Several endpoints
return variable dictionaries. The exports now describe structured success
responses, but variable clinical fields, linkage results and encrypted relay
envelopes retain open-ended portions, and not all runtime error statuses are
modelled. These response contracts are documentation only: they do not filter
or validate live responses. Consult the source and integration tests for the
implementation of variable content. After regenerating the schemas, run
`python scripts/export_api_examples.py` to refresh the example index below.

## Hospital adapter routes

The secured adapter requires a bearer token on every route. `GET /api/health`
returns local health and configuration metadata. Its Swagger routes are
disabled. Except for CSV uploads, JSON requests use `Content-Type:
application/json`. Errors use `{"detail": ...}`; 401 indicates failed local
authentication, 422 invalid input, 404 a missing item, 409 a conflicting state,
and 503 an unavailable dependency or configuration.

The optional scoped credential map assigns `read` and/or `write` to token
hashes. All GETs, `POST /api/patients/lookup` and `POST
/api/information-requests/links` require `read`; other methods require `write`.
A valid credential without the needed scope receives 403. The static adapter
OpenAPI schema marks each operation with `x-pprl-required-permission`. The
single-token mode grants both permissions. Read permissions can expose local
patient information and notes; scope separation is not per-patient access control.

### Common errors

Application errors usually return JSON such as
`{"detail":"Hospital database is unavailable"}`. Validation errors return
422 with a `detail` array identifying the invalid location, message and type.
Unauthenticated adapter calls return 401, and credentials lacking the required
scope return 403. Hospital broker calls additionally require a verified mTLS
certificate and an active matching registry entry; invalid or unauthorised
identities are rejected with 401 or 403. Administrator calls must use the
operator listener and administrator bearer credential. Specific 404, 409, 413,
422 and 503 cases are listed with each operation below. Transport failures can
also occur before an API response, including TLS handshake rejection.

| Method and path | Purpose |
| --- | --- |
| POST `/api/jobs` | Multipart `files` CSV uploads; returns job and file IDs, status 202. |
| POST `/api/patients` | Submit one JSON patient observation through the same processing pipeline; returns a job, status 202. |
| GET `/api/jobs/{job_id}` | Processing status and file results. |
| GET `/api/connectivity` | Check an authenticated outbound broker request without returning broker data. |
| GET `/api/jobs/{job_id}/files/{file_id}/consolidation-conflicts` | Local review details. |
| POST `/api/jobs/{job_id}/files/{file_id}/consolidation-resolutions` | Submit local review decisions. |
| GET `/api/jobs/{job_id}/files/{file_id}/preview` | Local preview. |
| GET `/api/jobs/{job_id}/files/{file_id}/download/{kind}` | Download an output artifact locally. |
| GET `/api/jobs/{job_id}/download` | Download job outputs as a ZIP. |
| POST `/api/jobs/{job_id}/files/{file_id}/broker-submission` | Queue token-only delivery. |
| GET `/api/jobs/{job_id}/files/{file_id}/broker-results` | Delivery and linkage results; supports `offset` and `limit`. |
| POST `/api/patients/lookup` | Local patient lookup using `patient_id`, `offset`, `limit`. |
| POST `/api/information-requests/links` | Check links using `patient_id`. |
| POST `/api/information-requests` | Request information using `patient_id`; returns request ID. |
| GET `/api/information-requests` | Incoming and outgoing requests and delivery status. |
| GET `/api/information-requests/{request_id}` | Request and locally decrypted response details. |
| POST `/api/information-requests/{request_id}/response` | Encrypt and send `{"note":"..."}`. |
| GET `/api/information-requests/{request_id}/preview` | Preview local records for an incoming request. |
| POST `/api/information-requests/{request_id}/selected-response` | Approve selected details, visits and note. |
| POST `/api/information-requests/{request_id}/decline` | Decline an incoming request. |
| GET `/api/information-responses` | Local sent or received history. |
| GET `/api/information-responses/{history_id}` | Local response history detail. |

### Adapter request and response details

All `{job_id}` values are 32 lowercase hexadecimal characters; `{file_id}` is
returned in the job response. `{request_id}` is a UUID. The following examples
are synthetic. File downloads are local sensitive outputs and should be handled
under hospital policy.

| Endpoint | Request and success response | Other endpoint-specific responses |
| --- | --- | --- |
| `GET /api/health` | No body; 200 contains `status`, `token_version`, `key_id`, `max_files`, `max_file_bytes`, `hospital_database`. | 503 if the configured local database is unavailable. |
| `GET /api/connectivity` | No body; 200 `{"broker":"connected"}` after an authenticated broker request. | Broker authorization failures or 503 for connectivity/configuration errors. |
| `POST /api/jobs` | Multipart form with one or more `files`; 202 job object with `job_id`, `status`, and `files` containing `file_id`. | 422 invalid file count; individual file errors appear in the job. |
| `POST /api/patients` | JSON patient observation described in the [hospital guide](HOSPITAL_INTEGRATION_GUIDE.md#patient-input); 202 returns the same job object as a CSV upload. Call the existing job submission endpoint after processing to request linkage. Requires local write permission. | 403 hospital identity mismatch; 413 oversized record; 422 invalid fields; 503 missing adapter identity. Patient identifiers and clinical fields remain local. |
| `GET /api/jobs/{job_id}` | No body; 200 job object including processing counts, file statuses and available artifact links. | 404 unknown or malformed job. |
| `GET /api/jobs/{job_id}/files/{file_id}/consolidation-conflicts` | Optional `offset` and `limit`; 200 `hospital_id`, `patients`, `total`, `revision`, `status`, `saved_decisions`. | 404 no review; 409 review data changed. |
| `POST /api/jobs/{job_id}/files/{file_id}/consolidation-resolutions` | JSON `revision` and `decisions` of `{local_patient_id,field,value}`; 202 job object. | 409 stale revision or conflicting prior decision; 422 missing, duplicate or unobserved decisions. |
| `GET /api/jobs/{job_id}/files/{file_id}/preview` | Optional `offset`, `limit`; 200 `columns`, `rows`, `offset`, `limit`, `total_rows`. | 404 no output; 409 awaiting review. |
| `GET /api/jobs/{job_id}/files/{file_id}/download/{kind}` | `kind` is an available artifact key such as `tokens`; 200 CSV or JSON file. | 404 no output; 409 awaiting review. |
| `GET /api/jobs/{job_id}/download` | No body; 200 ZIP of successful token files. | 409 processing; 404 no successful files. |
| `POST /api/jobs/{job_id}/files/{file_id}/broker-submission` | No body; 200 local delivery state, normally `status: accepted` while sending. | 404 no output; 409 awaiting review; 503 broker configuration unavailable. |
| `GET /api/jobs/{job_id}/files/{file_id}/broker-results` | Optional `offset`, `limit`; 200 has `delivery`, `items`, `total`, `offset`, `limit`, and, after broker submission, broker status. | 503 broker unavailable; retry uses saved delivery state. |
| `POST /api/patients/lookup` | `{"patient_id":"SYN-001","offset":0,"limit":20}`; 200 local patient details, visits, revision and pagination. | 404 not found; 503 local store unavailable. |
| `POST /api/information-requests/links` | `{"patient_id":"SYN-001"}`; 200 `patient_id`, `status`, `linked_hospitals`, `latest_request`. | Broker authorization/availability errors. |
| `POST /api/information-requests` | Same patient body; 201 `{"id":"<UUID>","recipient_count":1}`. | 404 no local linked membership. |
| `GET /api/information-requests` | Optional `incoming_offset`, `outgoing_offset`, `limit`, `incoming_history`; 200 incoming/outgoing lists, totals and delivery errors. Locally saved responses include `sender_authentication`: `signed_verified` or `unverified_or_legacy`. | Broker availability/authorization errors; 503 if local history is unavailable. |
| `GET /api/information-requests/{request_id}` | No body; 200 incoming or outgoing request details. Outgoing details may contain locally decrypted `response`. | 404 request unavailable to this hospital. |
| `POST /api/information-requests/{request_id}/response` | `{"note":"Synthetic note"}`; 200 `{"status":"pending"}`. | 409 conflicting pending response; 422 blank/oversize note; 503 invalid key or storage failure. |
| `GET /api/information-requests/{request_id}/preview` | Optional `offset`, `limit`; 200 local `request`, `details`, `revision`, `visits`, and pagination. | 404 no incoming request/local record; 409 request already handled; 503 local store unavailable. |
| `POST /api/information-requests/{request_id}/selected-response` | JSON `revision`, `fields`, `visit_ids`, `note`; 200 `{"status":"pending"}`. | 409 stale revision or conflicting response; 422 invalid selection; 503 key/storage failure. |
| `POST /api/information-requests/{request_id}/decline` | No body; 200 `{"status":"declined"}`. | 404 not incoming; 409 response is being delivered. |
| `GET /api/information-responses` | Optional `direction` (`received` or `sent`), `offset`, `limit`; 200 paginated `items` and `delivery_errors`. | 503 local history unavailable. |
| `GET /api/information-responses/{history_id}` | Optional `direction`; 200 history item including `payload`. | 404 malformed or unknown history ID; 503 local history unavailable. |

For conflict review, token preview and broker results, `offset` defaults to 0
and `limit` to 20; offset must be nonnegative and limit must be 1–100. Local
patient lookup accepts the same bounds in its JSON body. The information-request
list defaults `incoming_offset` and `outgoing_offset` to 0, `limit` to 10 and
`incoming_history` to false; its limit is 1–50. The information preview uses
offset 0 and limit 20 by default, with limit 1–50. Response history defaults to
`direction=received`, offset 0 and limit 10, with limit 1–50; `direction` must
be `received` or `sent` on both history endpoints. Invalid query values return
422. Job and file IDs come from the job response, and history IDs come from
the history list; callers should not invent or infer them.

Patient search bodies require a nonblank `patient_id` of 1–200 characters and
reject extra properties. Manual notes must contain 1–10,000 characters after
trimming. Selected responses require a 64-character `revision`, allow at most
10 `fields`, at most 100 `visit_ids`, and a note of at most 2,000 characters;
the complete encoded selected response is limited to 128 KiB. Unknown fields,
duplicate selections, visits absent from the preview and an empty selection
without a note are rejected with 422. A revision that no longer matches local
patient data returns 409. In secured mode, creating an outgoing request also
requires a persistent local request binding; failures return 503 and a changed
linked-hospital list returns 409.

Local patient lookup returns `hospital_id`, `local_patient_id`, `revision`,
`details`, `details_status`, `visit_total`, `offset` and `visits`. The revision
is an opaque digest of the local patient version and visit count; a change
invalidates a previously opened selection preview. Details can be null while
awaiting consolidation. The selected-response preview adds `request` and
returns each visit as `{"id":...,"fields":{...}}`. Its visit fields omit
patient identifiers and linkage fields. A selection accepts only detail field
names and visit IDs present in the current preview, without duplicates; it must
select at least one field or visit, or supply a note. Its clinical data is
read from local storage, not trusted from a client-provided copy.

History list items contain `id`, `request_id`, `peer_site`,
`local_patient_id`, `recorded_at`, `status` and `direction`. Received items
also contain `sender_authentication`; the detail endpoint adds `payload` and
`selection_digest`. The list response is paginated with `items`, `total`,
`offset` and `limit`, and includes `delivery_errors`. Local history contains
clinical data and must stay within the hospital boundary.

Jobs return `job_id`, `status`, `created_at`, `successful_files`,
`failed_files` and `files`. Each file entry includes `file_id`, `filename` and
`status`; later states may add counts, errors and local download links. The
initial 202 response means that processing has been accepted, not that every
file was valid. A file awaiting consolidation review cannot be downloaded or
submitted to the broker. Job status and per-file status must both be checked.

For example, a conflict decision can be submitted with `Content-Type:
application/json` and the local bearer token:

```json
{"revision":"<revision from conflict response>","decisions":[{"local_patient_id":"SYN-001","field":"first_name","value":"alice"}]}
```

`pending` means the sender has accepted the response for delivery; it does not
mean the recipient has received it. Received plaintext notes and local patient
lookup responses remain inside the hospital boundary.

### Example: selected information response

The responding hospital first retrieves the request preview using its local
read credential. It then approves a selection using a local write credential:

```sh
curl -H "Authorization: Bearer $ADAPTER_TOKEN" \
  http://127.0.0.1:8000/api/information-requests/REQUEST_UUID/preview
curl -X POST -H "Authorization: Bearer $ADAPTER_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"revision":"PREVIEW_REVISION","fields":[],"visit_ids":["VISIT_ID"],"note":"Synthetic note"}' \
  http://127.0.0.1:8000/api/information-requests/REQUEST_UUID/selected-response
```

Use the actual revision and visit ID from the preview. A successful submission
returns `200 {"status":"pending"}`; it indicates that the sender accepted
the response, not that the recipient received it. A stale revision produces
409. The adapter encrypts and signs the selected material locally and retries
the encrypted outbox. The receiving adapter verifies and persists the response
before acknowledging delivery. Its request detail identifies verified signed
responses with `sender_authentication: signed_verified`. Legacy responses are
identified as `unverified_or_legacy` when explicitly allowed.

### Example: local patient observation

```sh
curl -X POST -H "Authorization: Bearer $ADAPTER_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"local_patient_id":"SYN-001","first_name":"Alice","last_name":"Example","date_of_birth":"1990-02-03","postcode":"2000"}' \
  http://127.0.0.1:8000/api/patients
```

A successful request returns 202 with a `job_id` and file entries. Poll
`GET /api/jobs/{job_id}` until processing finishes, resolve any consolidation
review, and use the returned file ID with the broker-submission endpoint to
start linkage. This example contains synthetic data; see the hospital guide
for the full input schema. Authentication failures return 401, insufficient
scope returns 403, and validation failures return 422.

## Restricted broker routes

Hospital callers use `POST /api/v1/submissions` for a token CSV or
`POST /api/v1/submissions/records` for the record-wise protocol, and
`GET /api/v1/submissions/{sid}` and `/results` for status and results. The
record-wise protocol requires the submission digest, idempotency key, token
position and scheme headers implemented in `record_transport.py`. It accepts
tokens and local record IDs, never plaintext demographics.

Hospital-scoped note routes are `POST /api/v1/information-requests/links`,
`POST` and `GET /api/v1/information-requests`, `GET
/api/v1/information-requests/{request_id}`, and `POST` to its `/response`,
`/decline`, and `/ack/{responding_site}` suffixes. The response body is an
encrypted envelope; plaintext note content is not accepted by that broker route.
Adapters poll the listing for incoming requests and encrypted deliveries.
`GET /api/health` is the database health probe.

### Broker transport and polling contracts

These routes are called by adapters through the mTLS hospital listener, never
by the hospital's EHR directly. In addition to the bearer service credential,
Nginx supplies the verified certificate metadata to the private broker socket.
The health probe returns 200 `{"status":"ok"}` or 503 if the database is
unavailable. Missing credentials yield 401; an unregistered, revoked or
mismatched verified certificate yields 403. The hospital ID in a record must
match the authenticated identity.

| Endpoint | Request and success response | Other endpoint-specific responses |
| --- | --- | --- |
| `POST /api/v1/submissions` | Multipart `file` containing token CSV and `Idempotency-Key`; 202 submission object with `id`, `site_id`, timestamps, `status`, row/duplicate counts and `error`. | 413 size limit; 422 invalid token CSV; 409 reused key with different content. |
| `POST /api/v1/submissions/records` | JSON token record and the headers described below; 202 `id`, `site_id`, `status`, `received_at`, `received_count`, `expected_count`, `error`. | 403 hospital mismatch; 409 conflicting index or submission; 422 invalid metadata, record or digest; 413 size limit. |
| `GET /api/v1/submissions/{sid}` | No body; 200 submission object for the authenticated hospital. | 404 unknown or another hospital's submission. |
| `GET /api/v1/submissions/{sid}/results` | Optional `offset`, `limit`; 200 `status`, `items`, `total`, `offset`, `limit`. | 404 unknown or another hospital's submission. |
| `POST /api/v1/information-requests/links` | `{"patient_id":"SYN-001"}`; 200 link status and linked hospital IDs. | 422 invalid patient ID. |
| `POST /api/v1/information-requests` | Same patient body; 201 request UUID and recipient count. | 404 no membership; 422 invalid body. |
| `GET /api/v1/information-requests` | Optional incoming/outgoing offsets, `limit`, `incoming_history`; 200 request lists, counts and encrypted `deliveries`. | 422 invalid pagination. |
| `GET /api/v1/information-requests/{request_id}` | No body; 200 request detail with `direction` and recipient status. | 404 request not owned by the hospital. |
| `POST /api/v1/information-requests/{request_id}/response` | Encrypted envelope described below; 200 `{"status":"pending"}` or `{"status":"received"}`. | 404 not a recipient; 409 declined or conflicting response; 422 invalid envelope. |
| `POST /api/v1/information-requests/{request_id}/decline` | No body; 200 `{"status":"declined"}`. | 404 not a recipient; 409 already delivered or pending. |
| `POST /api/v1/information-requests/{request_id}/ack/{responding_site}` | No body; 200 `{"status":"received"}`. | 404 not the requester or recipient absent; 409 declined or response unavailable. |

Record-wise submission sends one token position at a time. Required headers are
`Authorization`, `Idempotency-Key`, `X-Submission-Digest`, `X-Record-Index`,
`X-Token-Index`, `X-Token-Count`, `X-Original-Filename`, `X-Token-Version`,
`X-Key-ID` and `X-Method`. The JSON body is, for example,
`{"hospitalID":"hospital1","patientID":"SYN-001","token":"<64 lowercase hex characters>"}`;
an empty token string represents a missing token position. The digest covers the
canonical JSON array of all records, as implemented by the adapter and
`record_digest`: sort object keys, use comma and colon separators without
spaces, ASCII-escape non-ASCII characters, encode as UTF-8 and take SHA-256.
The adapter is responsible for this protocol; hospital EHRs
should not generate it themselves.

The broker validates each token before accepting it. `hospitalID` must be
`hospital` followed by the authenticated numeric site, `patientID` is a
nonblank local ID of at most 200 characters without control characters, and
`token` is either empty or 64 lowercase hexadecimal characters. The total
token count is a multiple of 11; record indices are zero-based and token
positions are `index % 11 + 1`. The filename must be a simple CSV filename;
the version, key ID and `hmac_sha256` method must match broker configuration.
An identical retransmission at an already received index is idempotent; a
different value at that index, or changed submission metadata, returns 409.
The broker persists partial receipt as `receiving`, changes it to `queued`
only after all positions and the full digest validate, and returns 422 for a
rejected complete submission. Matching later changes the submission state;
poll the status and results endpoints. The IDs and tokens are sensitive even
though the broker does not receive demographics.

A broker note response accepts either the versioned signed envelope described
in [application certificates](APPLICATION_CERTIFICATES.md), or this older
unsigned encrypted envelope shape for explicitly configured legacy adapters:

```json
{"algorithm":"RSA-OAEP-256+A256GCM","encrypted_key":"<base64>","nonce":"<base64>","ciphertext":"<base64>"}
```

The broker validates the envelope's shape and routes it; it cannot validate the
clinical plaintext or decrypt it. Polling returns pending ciphertext only to
the requester. A secured adapter rejects unsigned deliveries. The sender keeps
its encrypted outbox until acknowledgement.

For example, `POST /api/v1/information-requests/links` with
`{"patient_id":"SYN-001"}` may return:

```json
{"patient_id":"SYN-001","status":"linked","linked_hospitals":["2"],"latest_request":null}
```

The possible link statuses are `not_submitted`, `awaiting_linkage`, `linked`
and `no_linked_hospitals`. Request creation may return `201` with
`{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","recipient_count":1}`.
The patient ID is scoped to the authenticated site, not a global identifier.

The list operation defaults both offsets to zero, `limit` to 10 and
`incoming_history` to false. Offsets must be nonnegative and `limit` must be
between 1 and 50. Its response has `outgoing`, `incoming`, `deliveries`,
`incoming_total`, `outgoing_total`, `incoming_offset`, `outgoing_offset` and
`limit`. A pending delivery contains `request_id`, responding `site_id`, the
requester's `patient_id` and an encrypted envelope. Up to 20 pending
deliveries are returned independently of the list page. A hospital can read
only its own incoming and outgoing requests.

The relay's pending envelopes are held in the broker process's memory, while
the sender retains the encrypted durable outbox until acknowledgement. A broker
restart loses the in-memory relay copy; the sender must retry it. The current
relay is process-local and is not a shared queue for multiple broker workers.
After successful local verification and durable persistence, the requesting
adapter acknowledges with `POST /api/v1/information-requests/{request_id}/ack/{responding_site}`;
the broker responds `{"status":"received"}`. A repeated acknowledgement is
idempotent. An envelope whose signed routing identities do not match the
authenticated request is rejected with 403; a different response while one is
pending is rejected with 409. The broker does not verify the clinical sender's
application signature: that verification is the recipient adapter's duty.

Operator routes under `/api/v1/admin` include `overview`, `patients`,
`patients/{pid}`, `records/{rid}/versions`, `submissions`,
`submissions/{sid}`, `reviews` and `reviews/{rid}`. Registry mode adds:

| Method and path | Body and result |
| --- | --- |
| GET `/api/v1/admin/hospitals` | Lists hospital IDs, names, statuses and registration/approval dates; supports `offset` and `limit`. |
| POST `/api/v1/admin/hospitals` | `id` (numeric string), `name`, `credential_hash` (SHA-256 hex); 201 active hospital. |
| POST `/api/v1/admin/hospitals/{site}/certificates` | `certificate_pem`; 201 certificate ID, fingerprint, serial and expiry. |
| GET `/api/v1/admin/hospitals/{site}/certificates` | Lists certificate metadata. |
| POST `/api/v1/admin/certificates/{certificate_id}/revoke` | Revokes the certificate. |
| POST `/api/v1/admin/hospitals/{site}/disable` | Disables the hospital. |
| POST `/api/v1/admin/hospitals/{site}/enable` | Re-enables an existing hospital after administrator approval. |
| GET `/api/v1/admin/registry-audit` | Lists registry changes; optional `site`, `offset`, and `limit`. |

All administrator endpoints use `Authorization: Bearer <administrator-token>`
on the operator HTTPS listener; hospital listener access is rejected. Registry
lists return 200 and paginated `items`, `total`, `offset`, `limit` where
applicable. A successful hospital approval returns 201 with `id`, `name`,
`status`; certificate approval returns 201 with `id`, `hospital_id`,
`fingerprint`, `serial_number`, `expires_at`, `status`. Revoke and
disable/enable return 200 with an ID and status. Missing hospitals or
certificates return 404; duplicate hospital IDs, service hashes or certificate
fingerprints return 409; invalid or expired certificate input returns 422.
`GET /api/v1/admin/hospitals/{site}/certificates` returns an `items` array
including issue and expiry dates. The audit response contains the hospital ID,
optional certificate ID, event, shared administrator role and timestamp, but no
credential hashes or certificate bodies.

| Other administrator route | Request and response |
| --- | --- |
| `GET /api/v1/admin/overview` | No body; 200 counts of patients, hospital records, submissions, linked records, pending reviews and queued submissions. |
| `GET /api/v1/admin/patients` | Optional `q`, `offset`, `limit`; 200 paginated patient summaries. |
| `GET /api/v1/admin/patients/{pid}` | UUID patient ID; 200 patient summary and member record summaries, or 404. |
| `GET /api/v1/admin/records/{rid}/versions` | UUID record ID and optional pagination; 200 version summaries and assessments, or 404. |
| `GET /api/v1/admin/submissions` | Optional `status`, `offset`, `limit`; 200 paginated submission summaries. |
| `GET /api/v1/admin/submissions/{sid}` | UUID submission ID and optional pagination; 200 summary and results, or 404. |
| `GET /api/v1/admin/reviews` | Optional `offset`, `limit`; 200 paginated open review summaries. |
| `GET /api/v1/admin/reviews/{rid}` | UUID review ID; 200 reason, record and assessments, or 404. |

Administrator summaries contain local record identifiers and linkage metadata.
Treat them as sensitive, restrict operator access, and do not put these values
in public logs or example screenshots.

### Administrator response fields and pagination

Paged administrator responses have the shape
`{"items":[],"total":0,"offset":0,"limit":20}`. The hospital and registry
audit lists default to `limit=50`; the other paginated administrator lists
default to 20. All offsets are nonnegative and all limits are from 1 to 100.
The `site` registry-audit filter is at most 120 characters. The patients `q`
filter is at most 200 characters and matches global patient IDs or local
patient IDs; the submission `status` filter is at most 30 characters.

The overview response has integer `patients`, `hospital_records`,
`submissions`, `linked_records`, `pending_reviews` and `queued_submissions`.
Patient summaries have `id`, `first_received_at`, `latest_received_at` and
`hospital_count`; patient detail additionally has `members`. A member has
`id`, `site_id`, `local_patient_id`, `status`, `first_received_at`,
`latest_received_at` and `content_changed_at`. Submission summaries contain
`id`, `site_id`, `received_at`, `completed_at`, `status`, `row_count`,
`duplicate_count` and `error`. A submission detail additionally contains a
paged `items` list, `total`, `offset` and `limit`.

A version item has `id`, `received_at`, `submission_id`, `token_version`,
`key_id`, `token_count`, `active_for_matching` and `assessments`. Each
assessment contains `candidate_patient_id`, `candidate_record_id`, `score`,
`evidence` and `scoring_version`. Review summaries contain `id`, `reason`,
`created_at` and `record`; review detail contains `id`, `reason`, `status`,
`record` and `assessments`. UUIDs and timestamps serialize as strings. Some
timestamps and error fields may be null. The response does not include token
values or plaintext demographics.

For example, with an operator listener and a separately protected bearer token:

```sh
curl --cacert operator-ca.crt -H "Authorization: Bearer $ADMIN_TOKEN" \
  'https://broker.example.invalid:9443/api/v1/admin/reviews?offset=0&limit=20'
```

An empty result is `200 {"items":[],"total":0,"offset":0,"limit":20}`.
An unknown review UUID returns `404 {"detail":"Review not found"}`; a
malformed UUID or out-of-range pagination returns 422. Read operations do not
resolve or alter review cases.

The following request targets illustrate the read-only operator operations.
Prefix each with the operator base URL and include the operator bearer token;
replace the sample UUIDs with IDs returned by the relevant list.

```http
GET /api/v1/admin/overview
GET /api/v1/admin/patients?q=SYN-001&offset=0&limit=20
GET /api/v1/admin/patients/2e8b06e1-5fe4-462f-b672-9782eed58d86
GET /api/v1/admin/records/2e8b06e1-5fe4-462f-b672-9782eed58d86/versions?offset=0&limit=20
GET /api/v1/admin/submissions?status=queued&offset=0&limit=20
GET /api/v1/admin/submissions/2e8b06e1-5fe4-462f-b672-9782eed58d86?offset=0&limit=20
GET /api/v1/admin/reviews?offset=0&limit=20
GET /api/v1/admin/reviews/2e8b06e1-5fe4-462f-b672-9782eed58d86
GET /api/v1/admin/hospitals?offset=0&limit=50
GET /api/v1/admin/hospitals/1/certificates
GET /api/v1/admin/hospitals/1/application-certificates
GET /api/v1/admin/registry-audit?site=1&offset=0&limit=50
```

For an empty broker, the overview response is
`{"patients":0,"hospital_records":0,"submissions":0,"linked_records":0,"pending_reviews":0,"queued_submissions":0}`.
Certificate-list operations return `{"items":[]}` when a registered hospital
has no certificates. A missing hospital returns 404. Filtering and pagination
do not change registry or linkage state.

Registry changes use `POST` and the same operator bearer authentication. For
example, these requests have no body (replace the UUID with an actual approved
certificate ID):

```http
POST /api/v1/admin/hospitals/1/disable
POST /api/v1/admin/hospitals/1/enable
POST /api/v1/admin/certificates/2e8b06e1-5fe4-462f-b672-9782eed58d86/revoke
POST /api/v1/admin/application-certificates/2e8b06e1-5fe4-462f-b672-9782eed58d86/revoke
```

The hospital actions return `{"id":"1","status":"disabled"}` or
`{"id":"1","status":"active"}`. Revocation returns the certificate
UUID in `id` and `"status":"revoked"`; repeating it is idempotent. Disabling
blocks hospital authentication; re-enabling is a separate administrator
decision. Revoking an application certificate in the registry does not replace
CA revocation and independent CRL distribution.

Administrator approval is a privileged action performed only after independent
identity verification. Certificate approval calculates the SHA-256 fingerprint
from the supplied PEM's DER representation. At connection time the fingerprint
is calculated again from the certificate Nginx verified; registry and hospital
status are checked on every request. The broker does not sign certificates.
The CA operator must verify the CSR independently and keep the CA key separate.

## Registry deployment and onboarding

The primary `compose.yaml` selects database registry mode. Configure the broker
database and administrator hash, apply the Alembic migrations, and approve each
hospital and its certificates through the operator API. Hospital credential hashes are managed by administrator actions in the registry.

An administrator who has verified the organisation and certificate out of band
can use the operator interface to create a hospital. The hospital service
credential is generated and delivered through an independently protected
channel; the request contains only its SHA-256 hex digest. In the example
below `ADMIN_TOKEN` and `SERVICE_HASH` are local protected values:

```sh
curl --cacert ca.crt -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d "{\"id\":\"4\",\"name\":\"Example Hospital\",\"credential_hash\":\"$SERVICE_HASH\"}" \
  https://broker.example:9443/api/v1/admin/hospitals
```

It returns `201` with `id`, `name`, and `status`. A duplicate ID or credential
returns `409`. For an existing hospital, do not create it again. To approve a
certificate, send `{"certificate_pem":"-----BEGIN CERTIFICATE-----\n..."}`
to `POST /api/v1/admin/hospitals/{id}/certificates`; use a JSON encoder to
escape PEM newlines. The response includes its registry UUID, DER SHA-256
fingerprint, serial and expiry. Never send a private key. Approve a replacement
before switching, verify it works, then revoke the old registry UUID. The broker
does not check the PEM issuer at approval time: Nginx's mTLS CA verification
is required at every connection, and administrator identity verification is a
separate required step. Registry approval, revocation and disablement are
recorded transactionally. The audit identifies the shared administrator role,
not an individual person, and does not record failed attempts; external
operational controls are required for individual attribution and log retention.

Alternatively, `scripts/register_hospital.py` performs the two operator API
calls after manual verification. Supply a protected file containing only the
administrator bearer token and another containing only the hospital service
credential's SHA-256 lowercase hex digest. These are not dotenv files. For a
new hospital, for example:

```sh
python scripts/register_hospital.py --operator-url https://broker.example:9443 \
  --ca /secure/ca.crt --admin-token-file /secure/admin-token \
  --hospital-id 4 --hospital-name 'Example Hospital' \
  --credential-hash-file /secure/hospital4-service-hash \
  --certificate /secure/hospital4-client.crt
```

For an already registered hospital use `--existing-hospital` in place of the
name and credential-hash options. If hospital creation succeeds but certificate
registration fails, retry with `--existing-hospital` after investigating the
error. Never pass or upload the CA, mTLS or E2EE private keys. The tool prints
the approved certificate metadata; save its ID for revocation and rotation.

`tests/compose.registry-integration.yaml` and
`tests/test_registry_mtls_integration.py` exercise Nginx, PostgreSQL and the
registry using disposable synthetic certificates. The test checks unregistered
and revoked certificates and attempts to spoof the forwarded certificate headers.
`tests/compose.adapter-integration.yaml` and `tests/test_adapter_broker_e2e.py`
also exercise two adapters, linkage and encrypted note delivery through Nginx
using locally provisioned E2EE key maps. These are synthetic integration tests,
not proof of deployment security or operational readiness.

For a disposable local test on Windows PowerShell, use an empty output directory
under `.test-artifacts` and ensure ports 28443, 29443 and 28511–28513 are free:

```powershell
python tests/prepare_integration_credentials.py .test-artifacts/e2e-new
$env:REGISTRY_TEST_CERTS = (Resolve-Path .test-artifacts/e2e-new).Path
$env:PPRL_ADAPTER_E2E = '1'
docker compose -p pprl-adapter-e2e -f tests/compose.registry-integration.yaml -f tests/compose.adapter-integration.yaml up -d --build
python -m pytest tests/test_adapter_broker_e2e.py -q
docker compose -p pprl-adapter-e2e -f tests/compose.registry-integration.yaml -f tests/compose.adapter-integration.yaml down --volumes
```

Use a fresh disposable project for every run: the test creates hospitals and
certificates, pauses a recipient container, and checks the sender's encrypted
outbox. The `down --volumes` command above removes only this test project's
containers and volumes; never substitute a project containing real data. The
test checks scoped credentials, invalid recipient-key rejection, recovery after
the key is restored, polling, and outbox removal after acknowledgement.

The primary Compose configuration also has an isolated synthetic override,
`tests/compose.default-integration.yaml`, and corresponding
`tests/test_default_compose_integration.py`. Its test verifies browser login,
rejection before registry approval, connectivity after approval, CSV processing
and broker delivery. Set `HOSPITAL_ID=1`, `PPRL_CERT_DIR` to freshly generated
test credentials, `SIMULATION_TOKEN_FILE` to that directory's `adapter-token`,
and `SIMULATION_HTPASSWD_FILE` to its `users.htpasswd`. Use a distinct disposable
Compose project name and set `PPRL_DEFAULT_COMPOSE_E2E=1` when running pytest.
Its loopback ports are 28680, 28643 and 29643. Do not use this override for a
real hospital or an existing project's volumes.

<!-- BEGIN GENERATED OPERATION EXAMPLES -->
## Operation examples

These synthetic examples illustrate the request and success-response shapes for every exported operation.
Values in angle brackets, PEM certificates, cryptographic fields, IDs, timestamps and key IDs are illustrative;
substitute actual values obtained from the appropriate previous operation. Do not submit placeholder
certificates, signatures or ciphertext. For secured exchanges the adapter constructs the envelope.
The detailed tables above define caller, scope, parameter bounds, errors and retry behavior.
Include the adapter bearer token for adapter calls, mTLS plus the hospital bearer token for broker
hospital calls, and the administrator bearer token on the operator listener for administrator calls.
Broker `GET /api/health` is a health probe. JSON bodies require `Content-Type: application/json`.

### Adapter example index

**GET `/api/jobs/{job_id}/files/{file_id}/consolidation-conflicts`**

- Request: `GET /api/jobs/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/files/001/consolidation-conflicts?offset=20`; body: none.
- Example success: 200 `{"hospital_id":"1","patients":[],"total":1,"offset":20,"limit":20,"revision":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","status":"awaiting_review","saved_decisions":{}}`.

**POST `/api/jobs/{job_id}/files/{file_id}/consolidation-resolutions`**

- Request: `POST /api/jobs/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/files/001/consolidation-resolutions`; body: `{"revision":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","decisions":[{"local_patient_id":"SYN-001","field":"first_name","value":"alice"}]}`.
- Example success: 202 `{"job_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","status":"processing","created_at":"2026-01-01T00:00:00Z","successful_files":0,"failed_files":0,"files":[{"file_id":"001","filename":"synthetic.csv","status":"processing"}]}`.

**GET `/api/health`**

- Request: `GET /api/health`; body: none.
- Example success: 200 `{"status":"ok","token_version":"v7","key_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","max_files":20,"max_file_bytes":10485760,"hospital_database":"connected"}`.

**GET `/api/connectivity`**

- Request: `GET /api/connectivity`; body: none.
- Example success: 200 `{"broker":"connected"}`.

**POST `/api/jobs`**

- Request: `POST /api/jobs`; body: multipart `files=@synthetic.csv`.
- Example success: 202 `{"job_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","status":"queued","created_at":"2026-01-01T00:00:00Z","successful_files":0,"failed_files":0,"files":[{"file_id":"001","filename":"synthetic.csv","status":"queued"}]}`.

**POST `/api/patients`**

- Request: `POST /api/patients`; body: `{"local_patient_id":"SYN-001"}`.
- Example success: 202 `{"job_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","status":"queued","created_at":"2026-01-01T00:00:00Z","successful_files":0,"failed_files":0,"files":[{"file_id":"001","filename":"hospital1.csv","status":"queued"}]}`.

**GET `/api/jobs/{job_id}`**

- Request: `GET /api/jobs/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa`; body: none.
- Example success: 200 `{"job_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","status":"queued","created_at":"2026-01-01T00:00:00Z","successful_files":0,"failed_files":0,"files":[{"file_id":"001","filename":"synthetic.csv","status":"queued"}]}`.

**GET `/api/jobs/{job_id}/files/{file_id}/preview`**

- Request: `GET /api/jobs/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/files/001/preview`; body: none.
- Example success: 200 `{"columns":[],"rows":[],"total_rows":0,"offset":0,"limit":20}`.

**GET `/api/jobs/{job_id}/files/{file_id}/download/{kind}`**

- Request: `GET /api/jobs/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/files/001/download/tokens`; body: none.
- Example success: 200 text/csv.

**GET `/api/jobs/{job_id}/download`**

- Request: `GET /api/jobs/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/download`; body: none.
- Example success: 200 application/zip.

**POST `/api/jobs/{job_id}/files/{file_id}/broker-submission`**

- Request: `POST /api/jobs/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/files/001/broker-submission`; body: none.
- Example success: 200 `{"status":"accepted"}`.

**GET `/api/jobs/{job_id}/files/{file_id}/broker-results`**

- Request: `GET /api/jobs/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/files/001/broker-results`; body: none.
- Example success: 200 `{"delivery":{"status":"not_sent"},"items":[],"total":0,"offset":0,"limit":20}`.

**POST `/api/patients/lookup`**

- Request: `POST /api/patients/lookup`; body: `{"patient_id":"SYN-001"}`.
- Example success: 200 `{"hospital_id":"1","local_patient_id":"SYN-001","revision":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","details":null,"details_status":"awaiting_review","visit_total":0,"offset":0,"visits":[]}`.

**GET `/api/information-requests`**

- Request: `GET /api/information-requests`; body: none.
- Example success: 200 `{"outgoing":[],"incoming":[],"incoming_total":0,"outgoing_total":0,"incoming_offset":0,"outgoing_offset":0,"limit":10,"delivery_errors":[]}`.

**POST `/api/information-requests`**

- Request: `POST /api/information-requests`; body: `{"patient_id":"SYN-001"}`.
- Example success: 201 `{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","recipient_count":0}`.

**POST `/api/information-requests/links`**

- Request: `POST /api/information-requests/links`; body: `{"patient_id":"SYN-001"}`.
- Example success: 200 `{"patient_id":"SYN-001","status":"no_linked_hospitals","linked_hospitals":[],"latest_request":null}`.

**POST `/api/information-requests/{request_id}/response`**

- Request: `POST /api/information-requests/2e8b06e1-5fe4-462f-b672-9782eed58d86/response`; body: `{"note":"Synthetic note"}`.
- Example success: 200 `{"status":"pending"}`.

**GET `/api/information-requests/{request_id}`**

- Request: `GET /api/information-requests/2e8b06e1-5fe4-462f-b672-9782eed58d86`; body: none.
- Example success: 200 `{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","patient_id":"SYN-001","direction":"outgoing","created_at":"2026-01-01T00:00:00Z","recipients":[]}`.

**GET `/api/information-requests/{request_id}/preview`**

- Request: `GET /api/information-requests/2e8b06e1-5fe4-462f-b672-9782eed58d86/preview`; body: none.
- Example success: 200 `{"request":{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","patient_id":"SYN-001","requester_site":"2","created_at":"2026-01-01T00:00:00Z","direction":"incoming","status":"waiting"},"hospital_id":"1","local_patient_id":"SYN-001","details":null,"revision":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","details_status":"awaiting_review","visit_total":0,"offset":0,"visits":[]}`.

**POST `/api/information-requests/{request_id}/selected-response`**

- Request: `POST /api/information-requests/2e8b06e1-5fe4-462f-b672-9782eed58d86/selected-response`; body: `{"revision":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","note":"Synthetic note"}`.
- Example success: 200 `{"status":"pending"}`.

**POST `/api/information-requests/{request_id}/decline`**

- Request: `POST /api/information-requests/2e8b06e1-5fe4-462f-b672-9782eed58d86/decline`; body: none.
- Example success: 200 `{"status":"declined"}`.

**GET `/api/information-responses`**

- Request: `GET /api/information-responses`; body: none.
- Example success: 200 `{"items":[],"total":0,"offset":0,"limit":10,"delivery_errors":[]}`.

**GET `/api/information-responses/{history_id}`**

- Request: `GET /api/information-responses/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb`; body: none.
- Example success: 200 `{"id":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","request_id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","peer_site":"2","local_patient_id":"SYN-001","recorded_at":"2026-01-01T00:00:00Z","status":"received","direction":"received","payload":{"note":"Synthetic note"},"selection_digest":null,"sender_authentication":"signed_verified"}`.

### Broker example index

**GET `/api/health`**

- Request: `GET /api/health`; body: none.
- Example success: 200 `{"status":"ok"}`.

**POST `/api/v1/submissions`**

- Request: `POST /api/v1/submissions`; body: multipart `file=@tokens.csv`.
- Additional required headers: `idempotency-key: synthetic-submission-1`.
- Example success: 202 `{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","site_id":"1","received_at":"2026-01-01T00:00:00Z","completed_at":null,"status":"queued","row_count":0,"duplicate_count":0,"error":null}`.

**POST `/api/v1/submissions/records`**

- Request: `POST /api/v1/submissions/records`; body: `{"hospitalID":"hospital1","patientID":"SYN-001","token":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}`.
- Additional required headers: `idempotency-key: synthetic-submission-1`, `x-submission-digest: <SHA-256 of full token array>`, `x-record-index: 0`, `x-token-index: 1`, `x-token-count: 11`, `x-original-filename: synthetic.csv`, `x-token-version: v7`, `x-key-id: <configured key ID>`, `x-method: hmac_sha256`.
- Example success: 202 `{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","site_id":"1","received_at":"2026-01-01T00:00:00Z","status":"receiving","received_count":1,"expected_count":11,"error":null}`.

**GET `/api/v1/submissions/{sid}`**

- Request: `GET /api/v1/submissions/2e8b06e1-5fe4-462f-b672-9782eed58d86`; body: none.
- Example success: 200 `{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","site_id":"1","received_at":"2026-01-01T00:00:00Z","completed_at":null,"status":"queued","row_count":0,"duplicate_count":0,"error":null}`.

**GET `/api/v1/submissions/{sid}/results`**

- Request: `GET /api/v1/submissions/2e8b06e1-5fe4-462f-b672-9782eed58d86/results`; body: none.
- Example success: 200 `{"items":[],"total":0,"offset":0,"limit":20,"status":"queued"}`.

**POST `/api/v1/information-requests/links`**

- Request: `POST /api/v1/information-requests/links`; body: `{"patient_id":"SYN-001"}`.
- Example success: 200 `{"patient_id":"SYN-001","status":"no_linked_hospitals","linked_hospitals":[],"latest_request":null}`.

**POST `/api/v1/information-requests`**

- Request: `POST /api/v1/information-requests`; body: `{"patient_id":"SYN-001"}`.
- Example success: 201 `{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","recipient_count":0}`.

**GET `/api/v1/information-requests`**

- Request: `GET /api/v1/information-requests`; body: none.
- Example success: 200 `{"outgoing":[],"incoming":[],"deliveries":[],"incoming_total":0,"outgoing_total":0,"incoming_offset":0,"outgoing_offset":0,"limit":10}`.

**GET `/api/v1/information-requests/{request_id}`**

- Request: `GET /api/v1/information-requests/2e8b06e1-5fe4-462f-b672-9782eed58d86`; body: none.
- Example success: 200 `{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","patient_id":"SYN-001","requester_site":"1","created_at":"2026-01-01T00:00:00Z","status":"waiting","direction":"incoming"}`.

**POST `/api/v1/information-requests/{request_id}/response`**

- Request: `POST /api/v1/information-requests/2e8b06e1-5fe4-462f-b672-9782eed58d86/response`; body: `{"version":"pprl-signed-envelope-v1","message_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","request_id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","sender_site":"2","recipient_site":"1","sender_signing_key_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","recipient_encryption_key_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","created_at":"2026-01-01T00:00:00Z","encryption_algorithm":"RSA-OAEP-256+A256GCM","signature_algorithm":"RSA-PSS-SHA256","nonce":"<base64 nonce>","encrypted_key":"<base64 wrapped key>","ciphertext":"<base64 ciphertext>","signature":"<base64 signature>"}`.
- Example success: 200 `{"status":"pending"}`.

**POST `/api/v1/information-requests/{request_id}/decline`**

- Request: `POST /api/v1/information-requests/2e8b06e1-5fe4-462f-b672-9782eed58d86/decline`; body: none.
- Example success: 200 `{"status":"declined"}`.

**POST `/api/v1/information-requests/{request_id}/ack/{responding_site}`**

- Request: `POST /api/v1/information-requests/2e8b06e1-5fe4-462f-b672-9782eed58d86/ack/2`; body: none.
- Example success: 200 `{"status":"received"}`.

**POST `/api/v1/admin/hospitals/{site}/application-certificates`**

- Request: `POST /api/v1/admin/hospitals/1/application-certificates`; body: `{"certificate_pem":"<PEM certificate>","purpose":"encryption"}`.
- Example success: 201 `{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","hospital_id":"1","fingerprint":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","serial_number":"<serial_number>","issued_at":"2026-01-01T00:00:00Z","expires_at":"2027-01-01T00:00:00Z","status":"active","purpose":"encryption","certificate_pem":"<PEM certificate>","key_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","issuer":"<issuer>","is_current":true,"registered_at":"2026-01-01T00:00:00Z","approved_at":"2026-01-01T00:00:00Z"}`.

**GET `/api/v1/admin/hospitals/{site}/application-certificates`**

- Request: `GET /api/v1/admin/hospitals/1/application-certificates`; body: none.
- Example success: 200 `{"items":[]}`.

**POST `/api/v1/admin/application-certificates/{certificate_id}/revoke`**

- Request: `POST /api/v1/admin/application-certificates/2e8b06e1-5fe4-462f-b672-9782eed58d86/revoke`; body: none.
- Example success: 200 `{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","status":"revoked"}`.

**GET `/api/v1/certificates/{site}/{purpose}`**

- Request: `GET /api/v1/certificates/1/encryption`; body: none.
- Example success: 200 `{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","hospital_id":"1","fingerprint":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","serial_number":"<serial_number>","issued_at":"2026-01-01T00:00:00Z","expires_at":"2027-01-01T00:00:00Z","status":"active","purpose":"encryption","certificate_pem":"<PEM certificate>","key_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","issuer":"<issuer>","is_current":true,"registered_at":"2026-01-01T00:00:00Z","approved_at":"2026-01-01T00:00:00Z"}`.

**GET `/api/v1/admin/hospitals`**

- Request: `GET /api/v1/admin/hospitals`; body: none.
- Example success: 200 `{"items":[],"total":0,"offset":0,"limit":50}`.

**POST `/api/v1/admin/hospitals`**

- Request: `POST /api/v1/admin/hospitals`; body: `{"id":"1","name":"Synthetic hospital","credential_hash":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}`.
- Example success: 201 `{"id":"1","status":"active","name":"Synthetic hospital"}`.

**POST `/api/v1/admin/hospitals/{site}/certificates`**

- Request: `POST /api/v1/admin/hospitals/1/certificates`; body: `{"certificate_pem":"<PEM certificate>"}`.
- Example success: 201 `{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","hospital_id":"1","fingerprint":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","serial_number":"<serial_number>","expires_at":"2027-01-01T00:00:00Z","status":"active"}`.

**GET `/api/v1/admin/hospitals/{site}/certificates`**

- Request: `GET /api/v1/admin/hospitals/1/certificates`; body: none.
- Example success: 200 `{"items":[]}`.

**POST `/api/v1/admin/certificates/{certificate_id}/revoke`**

- Request: `POST /api/v1/admin/certificates/2e8b06e1-5fe4-462f-b672-9782eed58d86/revoke`; body: none.
- Example success: 200 `{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","status":"revoked"}`.

**POST `/api/v1/admin/hospitals/{site}/disable`**

- Request: `POST /api/v1/admin/hospitals/1/disable`; body: none.
- Example success: 200 `{"id":"1","status":"disabled"}`.

**POST `/api/v1/admin/hospitals/{site}/enable`**

- Request: `POST /api/v1/admin/hospitals/1/enable`; body: none.
- Example success: 200 `{"id":"1","status":"active"}`.

**GET `/api/v1/admin/registry-audit`**

- Request: `GET /api/v1/admin/registry-audit`; body: none.
- Example success: 200 `{"items":[],"total":0,"offset":0,"limit":50}`.

**GET `/api/v1/admin/overview`**

- Request: `GET /api/v1/admin/overview`; body: none.
- Example success: 200 `{"patients":0,"hospital_records":0,"submissions":0,"linked_records":0,"pending_reviews":0,"queued_submissions":0}`.

**GET `/api/v1/admin/patients`**

- Request: `GET /api/v1/admin/patients`; body: none.
- Example success: 200 `{"items":[],"total":0,"offset":0,"limit":20}`.

**GET `/api/v1/admin/patients/{pid}`**

- Request: `GET /api/v1/admin/patients/2e8b06e1-5fe4-462f-b672-9782eed58d86`; body: none.
- Example success: 200 `{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","first_received_at":"2026-01-01T00:00:00Z","latest_received_at":"2026-01-01T00:00:00Z","hospital_count":0,"members":[]}`.

**GET `/api/v1/admin/records/{rid}/versions`**

- Request: `GET /api/v1/admin/records/2e8b06e1-5fe4-462f-b672-9782eed58d86/versions`; body: none.
- Example success: 200 `{"items":[],"total":0,"offset":0,"limit":20}`.

**GET `/api/v1/admin/submissions`**

- Request: `GET /api/v1/admin/submissions`; body: none.
- Example success: 200 `{"items":[],"total":0,"offset":0,"limit":20}`.

**GET `/api/v1/admin/submissions/{sid}`**

- Request: `GET /api/v1/admin/submissions/2e8b06e1-5fe4-462f-b672-9782eed58d86`; body: none.
- Example success: 200 `{"items":[],"total":0,"offset":0,"limit":20,"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","site_id":"1","received_at":"2026-01-01T00:00:00Z","completed_at":null,"status":"queued","row_count":0,"duplicate_count":0,"error":null}`.

**GET `/api/v1/admin/reviews`**

- Request: `GET /api/v1/admin/reviews`; body: none.
- Example success: 200 `{"items":[],"total":0,"offset":0,"limit":20}`.

**GET `/api/v1/admin/reviews/{rid}`**

- Request: `GET /api/v1/admin/reviews/2e8b06e1-5fe4-462f-b672-9782eed58d86`; body: none.
- Example success: 200 `{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","reason":"<reason>","status":"open","record":{"id":"2e8b06e1-5fe4-462f-b672-9782eed58d86","site_id":"1","local_patient_id":"SYN-001","status":"pending","first_received_at":"2026-01-01T00:00:00Z","latest_received_at":"2026-01-01T00:00:00Z","content_changed_at":"2026-01-01T00:00:00Z"},"assessments":[]}`.

<!-- END GENERATED OPERATION EXAMPLES -->
