# Application certificates and signed responses (work in progress)

This design is implemented for the reusable adapter and has been exercised in
isolated synthetic deployments, including signed exchange, certificate
rotation, restart and retry. Independent production security and operational
verification remain outstanding. Use synthetic data only. It uses
demonstration private OIDs under `1.3.6.1.4.1.55555`; this project does not
establish ownership of that arc. A real deployment must obtain an
organisation-controlled private enterprise OID allocation and set the identical
`PPRL_APPLICATION_OID_BASE` on the offline issuer, broker and every adapter
before issuing certificates. For example, an organisation with enterprise arc
`1.3.6.1.4.1.12345` could use an allocated subarc such as
`1.3.6.1.4.1.12345.99`; the numbers here are illustrative, not an allocation.
The implementation appends `.1.1` and `.1.2` for the two EKUs and `.2.1` and
`.2.2` for the policies. Restart services after changing the value. Certificates
issued under the prior arc will fail validation under the new arc; coordinate
reissuance and pending-message handling rather than changing it in place.
Review the profiles before deployment. Separate issuing intermediates for mTLS, encryption and signing
would provide stronger operational separation; the present implementation uses
the existing CA infrastructure and purpose-specific policies and EKUs.

## Trust and provisioning

Each hospital retains three different private keys: mTLS for broker transport,
application encryption for wrapping note keys, and application signing for
response signatures. Use RSA 3072–8192 bits for the latter two. Generate keys
and CSRs locally, protect them with hospital file permissions, and send only the
CSRs to the independent CA operator. For example (run inside the hospital):

```sh
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out encryption.key
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out signing.key
openssl req -new -key encryption.key -subj '/CN=Hospital example' -out encryption.csr
openssl req -new -key signing.key -subj '/CN=Hospital example' -out signing.csr
chmod 600 encryption.key signing.key
```

The CA operator independently verifies the hospital ID, CSR and requested
purpose and checks that the public keys are distinct from each other and the
mTLS key. On the isolated CA host, with the project's Python dependencies:

```sh
python scripts/issue_application_certificate.py --csr encryption.csr --ca-certificate ca.crt --ca-key ca.key --hospital-id 1 --purpose encryption --identity-verified --output encryption.crt
python scripts/issue_application_certificate.py --csr signing.csr --ca-certificate ca.crt --ca-key ca.key --hospital-id 1 --purpose signing --identity-verified --output signing.crt
python scripts/issue_application_crl.py --ca-certificate ca.crt --ca-key ca.key --number 1 --revoked-serials revoked.json --hours 24 --output application.crl
```

`revoked.json` is a complete JSON array of revoked hexadecimal serial numbers,
for example `[]` initially. Maintain the list and monotonically increasing CRL
number durably on the CA side; issue a fresh full CRL before `nextUpdate`.
Provision the root and CRLs to hospitals independently of the broker, including
a full CRL for each issuer in an intermediate chain. Set
`PPRL_E2EE_INTERMEDIATES_FILE` to a PEM bundle if intermediates are used.
Root trust and root revocation are managed out of band. The broker must never
mount the CA key or any hospital private key.

Configure the adapter paths shown in `hospital_adapter/compose.yaml`. Put only
the hospital's own encryption certificate/private-key pairs in the keyring;
its JSON keys are lowercase SHA-256 fingerprints of the certificate DER bytes.
The signing certificate and key occupy separate paths. An administrator verifies
and registers each public certificate through the operator interface. Registering
a new certificate of a purpose makes it current; previously registered active
certificates remain retrievable by fingerprint for pending deliveries. Broker
registry revocation must be accompanied by CA revocation and independent CRL
distribution: broker status alone cannot protect against a compromised broker.

## Envelope and validation

The broker distributes PEM certificates but does not authenticate their keys
for hospitals. Adapters independently check the chain to local trust, validity,
signed URI identity, exact purpose EKU and policy, key usage, key strength, and
current CA-signed revocation information. Persistent CRL checkpoints reject
rollback after a newer CRL has been observed. The key ID is the lowercase
SHA-256 fingerprint of the complete DER certificate. An encryption certificate
checkpoint rejects older certificates after a newer one has been observed.
First-use rollback within valid locally provisioned revocation information and
withholding by the broker remain possible. CRLs are distributed out of band;
there is no automatic retrieval or freshness guarantee beyond their validity
and the persistent checkpoints.

The envelope has `version`, `message_id`, `request_id`, `sender_site`,
`recipient_site`, `sender_signing_key_id`, `recipient_encryption_key_id`,
`created_at`, `encryption_algorithm`, `signature_algorithm`, `nonce`,
`encrypted_key`, `ciphertext`, and `signature`. See the static broker OpenAPI
schema for constraints. Binary values use canonical padded base64. The signed
bytes are the UTF-8/ASCII encoding of JSON with keys sorted lexicographically,
no insignificant whitespace, ASCII escaping and the `signature` field omitted.
The same canonical encoding of the metadata fields through
`signature_algorithm` is AES-GCM associated data. The ciphertext includes the
GCM tag. Each response uses a fresh AES-256 key and 12-byte nonce, wraps that key
with RSA-OAEP-SHA256, and signs the complete unsigned envelope with RSA-PSS
SHA-256 and a 32-byte salt. The broker sees routing metadata and ciphertext,
never the AES key or plaintext.

The receiver checks the local request and expected sender, validates the
signing certificate and signature, selects its local private encryption key by
fingerprint, decrypts, and durably records the response and replay marker before
acknowledging. Identical retries are idempotent; a conflicting message ID is
rejected. Local persistent storage and its backups must be protected and
retained. Failure to verify, decrypt or persist leaves delivery unacknowledged.
For new verified messages the encrypted signed envelope and sender's public
certificate are stored locally in the same transaction as the response and
replay marker. This evidence does not establish trusted historical signing time
or replace retention of CA trust and revocation records. Messages received
before this capability do not automatically gain evidence.
Received response history and request details label authenticated deliveries
`sender_authentication: signed_verified`; older responses without a durable
verification marker are labelled `unverified_or_legacy`.
Requests and declines are not application-signed; a compromised broker can
manipulate initial linkage and request routing, delay or drop messages, replay
them, withhold certificates and observe metadata. Signatures do not prevent
these actions.

## Rotation and migration

For routine encryption rotation, issue and register the new certificate, install
its key and retain the old key and certificate until all pending messages and
the hospital's retention period have passed. Historical messages require an
unexpired, unrevoked certificate and current CRL: a signed timestamp does not
override certificate expiry or revocation. Rotation of signing certificates is
independent; retain historical public certificates in the broker registry for
pending verification, subject to those same validity checks. For compromise,
revoke with both registry and CA, distribute the updated CRL promptly, and
investigate or reissue affected messages; do not treat historical timestamps
as proof that use preceded compromise.

Unsigned envelopes cannot be verified as signed. Explicit compatibility mode
(`PPRL_E2EE_MODE=legacy`) uses a manually trusted peer public-key map and does
not provide sender signatures. Secured mode never retries unsigned messages.
Do not run competing instances on the same storage. Back up queues and local
stores, inspect pending deliveries, provision and register credentials, and
test a cutover and rollback procedure before changing a deployment.

Use the `hospital_adapter` entry point for secured deployments. It enforces
local authentication and defaults to secured delivery.
