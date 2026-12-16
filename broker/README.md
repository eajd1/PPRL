# Central broker

The broker receives protected linkage tokens and encrypted clinical response
envelopes from hospital adapters. PostgreSQL stores linkage records, hospital
identities, certificate registrations and operational metadata. The broker does
not receive plaintext patient demographics, clinical notes, hospital private
keys, the shared linkage secret or the CA signing key.

Hospital adapters initiate all communication. Nginx verifies their mTLS client
certificates and passes verified certificate information to the broker over a
private Unix socket. The broker checks the certificate fingerprint, hospital
status and service credential against its database-backed registry. The
administrator interface uses a separate listener and administrator credential.
Do not expose the broker socket or database to untrusted clients.

The broker distributes approved application certificates as public data.
Adapters independently validate their chains, signed identity and purpose,
validity and independently provisioned CRLs. Administrative registration is
not a substitute for CA trust or identity verification.

## Deployment and operation

Use `compose.yaml` with `compose.broker.yaml` for the broker services. Configure
the database and administrator credentials, independently provision the TLS
server certificate and CA trust, and set `PPRL_APPLICATION_OID_BASE` to the
organisation's allocated application-certificate arc. Hospital administrators
must approve each hospital, its mTLS certificate and its application
certificates before it can participate.

The [internal API reference](../docs/INTERNAL_API_DOCUMENTATION.md) documents
registry operations and the restricted endpoints. See
[application certificates](../docs/APPLICATION_CERTIFICATES.md) for issuance,
rotation and revocation, and [demo operation](../docs/DEMO_OPERATION.md) for a
synthetic single-machine setup. Protect database backups, tokens, audit records
and routing metadata; they are sensitive even without direct identifiers.

## Matching and tests

The active v7 linkage scheme has 11 tokens and a match threshold of 10.
[Linkage rules](../docs/LINKAGE_RULES.md) describes the weights and
[the synthetic evaluation](../docs/LINKAGE_EVALUATION.md) gives measured
results. Run `python scripts/test_secure_broker.py` for an isolated synthetic
mTLS registry test; the command creates and removes only its own Compose
project and refuses to reuse existing project resources.

This implementation has been exercised with synthetic data. It does not by
itself establish production readiness. Deployments need independent security,
CA, privacy, operational and clinical review.
