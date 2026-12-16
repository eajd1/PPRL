# Hospital adapter

The adapter provides an authenticated local API, runs the hospital processing
pipeline, and initiates all broker communication. It supports CSV and individual
JSON patient ingestion and updates, linkage results, information requests, signed
and encrypted responses, polling and retries. The standalone Compose example
binds its API to loopback only. See the
[hospital integration guide](../docs/HOSPITAL_INTEGRATION_GUIDE.md) for the
input schema and complete hospital-facing workflow.

This implementation has been exercised with synthetic data, including the
standalone Compose deployment and signed response exchange. It is a prototype,
not a validated clinical deployment: the certificate profile currently uses
an example OID arc unless `PPRL_APPLICATION_OID_BASE` is configured, and
site-specific security and operational review,
independent CA/CRL operation, staff authorisation and backup procedures remain
necessary. The [internal API documentation](../docs/INTERNAL_API_DOCUMENTATION.md)
describes the adapter and restricted broker interfaces.

Provision these files independently in the hospital's private environment:

* `adapter-token`: a random ASCII token of at least 32 characters, without whitespace.
* `linkage-key`: the shared HMAC key in the format accepted by the existing
  token generator. The same linkage key, key ID and version must be used by
  participating hospitals; never provide this secret to the broker.
* `application-ca.crt` and `application.crl`: independently provisioned CA
  trust and a current, full CA-signed CRL. A CRL is required for each issuer
  in the application certificate chain. The hospital must update them before
  expiry through a channel independent of the broker.
* `signing.crt` and `signing.key`: this hospital's separately issued
  application-signing certificate and RSA private key (3072 bits or stronger).
* `encryption-keyring.json`: the hospital's own encryption certificates and
  corresponding private-key paths, keyed by lowercase SHA-256 DER certificate
  fingerprint. See `encryption-keyring.example.json`; retain an old key while
  messages encrypted to it may still be pending.
* A TLS directory containing `hospital<ID>/ca.crt`, `client.crt`, and
  `client.key`. Keep the private keys readable only by the adapter service
  account. The mTLS, encryption and signing keys must all be distinct.

`PPRL_E2EE_MODE=secured` is the adapter default. Peer certificates are fetched
through the authenticated broker and verified against local trust and CRLs;
the broker is not trusted to authenticate their keys. Missing or invalid
configuration fails closed. The legacy public-key map and private-key files
are used only with the explicit `PPRL_E2EE_MODE=legacy` setting; legacy notes
do not have application-level sender signatures. See
[the certificate and signed-message guide](../docs/APPLICATION_CERTIFICATES.md)
for provisioning, rotation, revocation and pending-delivery migration.

Alternatively configure `PPRL_TLS_CA_FILE`, `PPRL_TLS_CERT_FILE` and
`PPRL_TLS_KEY_FILE` with explicit paths inside the container. Mount the CA
certificate from an independently provisioned trust source.

Copy `.env.example` outside the repository and replace its placeholders. Set
`PPRL_ADAPTER_ENV_FILE`, `PPRL_ADAPTER_SECRETS_DIR`, and
`PPRL_ADAPTER_TLS_DIR` to the configuration and private directories, then run
`docker compose -f hospital_adapter/compose.yaml up --build -d`. The container
runs as UID 10001, so grant that user read access to mounted credentials and
write access to its runtime volume. The local API uses `Authorization: Bearer
<adapter-token>`; keep the token out of command history and logs. The separate
synthetic demo frontend uses an authenticated local proxy to supply its token.

`PPRL_POLL_INTERVAL_SECONDS` defaults to 5 seconds. The secured multi-adapter
test covers signed responses, encryption and signing key rotation, and rejection
of unsigned deliveries. The standalone Compose test covers authentication,
hospital registration, local CSV processing and linkage.

The adapter creates its own storage tables at startup; its configured database
account therefore needs permission to create missing tables. The additive
`signed_response_evidence` table stores each new verified encrypted envelope
and sender public certificate alongside the replay marker. Back up the local
database and runtime files together before upgrading. Evidence received before
this table existed cannot be reconstructed automatically; retaining it does
not prove historical certificate validity or a trusted signing time.

By default the single `adapter-token` grants read and write access. For
separate integration credentials, create a protected JSON file using
`credentials.example.json`: replace each placeholder with the lowercase SHA-256
digest of a different high-entropy random token and choose `read`, `write` or
both. Provision the plaintext token separately to its authorised caller. To use
this mode with the Compose example, set `PPRL_ADAPTER_TOKEN_FILE` to an empty
string and `PPRL_ADAPTER_CREDENTIALS_FILE` to the container path of the mounted
JSON file. GET requests and the patient-lookup and linkage-check POSTs require
`read`; other requests require `write`. Credentials are read at startup, so
restart after rotation. A read credential can access patient data and clinical
notes exposed by the read endpoints; grant it only to authorised callers.
This scope model does not provide per-patient or individual-user authorization.
