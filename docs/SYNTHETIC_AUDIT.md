# Synthetic MVP audit

This is a research prototype. It is not approved for real patient data.

An isolated audit exercised the primary Compose deployment plus two local
hospital deployments, using separate test credentials and volumes. The
three-hospital test registered certificates, authenticated adapters, ingested
CSV and JSON records, resolved a consolidation conflict, submitted tokens,
linked records and delivered selected visits and notes in signed encrypted
responses. The broker container's configured mounts and environment were
inspected for hospital key and HMAC-secret exposure. This check is not a
complete security audit of the image or host.

The secured exchange integration test also exercised recipient encryption key
rotation with an older encrypted delivery pending, signing certificate
rotation, rejection of an unsigned response without acknowledgement, encrypted
outbox recovery after a broker restart, and verified response evidence after an
adapter restart. A
response queued under the older signing certificate was verified and delivered
after signing-key rotation while the recipient was offline.
Unit tests cover certificate and CRL validation, rollback checkpoints,
envelope tampering, replay and idempotency. These tests do not establish
production security or replace independent review.

The latest backend test run passed 144 tests with one dependency deprecation
warning. On Windows, a deeply nested pytest temporary directory exceeded the
path-length limit and caused five consolidation tests to fail. The internal
retry directory was shortened, after which the 17 consolidation and 26 hospital
database tests passed in the deep workspace; the complete suite also passed
with a short temporary directory. Arbitrarily long runtime paths can still hit
the Windows limit. Use a short runtime path or enable and verify long-path
support when operating or testing outside containers.
The primary Compose test, three-hospital Compose test and separate secured
exchange test each passed once. These are distinct runs, not additional tests
included in the 144-test backend count. The separate synthetic linkage run and
its results are described in [Synthetic linkage evaluation](LINKAGE_EVALUATION.md).

The internal API reference includes an example for each exported operation,
authentication and scope requirements, validation and error details, retry
behavior and links to the response schemas. Some nested clinical and linkage
content remains open-ended by design, and the static OpenAPI exports do not
enumerate every runtime error status. Download content types match CSV, JSON
and ZIP responses. Automated checks compare the inventory and example index
with both exported schemas. Production deployment would
additionally require independent security review, operational monitoring,
key and CRL governance, validated recovery procedures and clinical approval.
