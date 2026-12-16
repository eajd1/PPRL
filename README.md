# Privacy-preserving record linkage

This project links records across hospitals without sending patient names or
other plaintext demographics to the central broker. A hospital exports records
from its own system to a locally operated adapter. The adapter standardises
the data, creates keyed tokens, communicates with the broker and handles
encrypted clinical information exchange.

```text
Hospital system -> local hospital adapter -> central broker
```

The adapter is the hospital's integration point. It uses outbound mTLS and
polling; the broker does not connect to hospitals. Hospital API callers use
their own local bearer credentials and do not need broker credentials.

The project has been tested with synthetic data. It requires independent
security, privacy, clinical and operational review before use with real data.

## Components

| Path | Purpose |
| --- | --- |
| `hospital_adapter/` | Reusable authenticated adapter entry point and standalone deployment. |
| `backend/src/hospital/` | Local validation, cleaning, tokenisation, storage, encryption and delivery. |
| `backend/src/broker/` | Broker API, hospital and certificate registry, matching and routing. |
| `broker/` | Broker mTLS reverse-proxy configuration and operating notes. |
| `simulation/`, `frontend/` | Local hospital demonstration using the same adapter. |
| `broker-dashboard/` | Restricted administrator dashboard. |
| `docs/` | Integration, security, API and deployment documentation. |
| `tests/`, `backend/tests/` | Synthetic automated and isolated integration tests. |

## Run the synthetic demonstration

Follow [demo operation](docs/DEMO_OPERATION.md) to provision synthetic
credentials, start the broker and three adapters, and register their public
certificates. The hospital pages bind to loopback on ports 8082, 8083 and 8084;
the administrator dashboard uses HTTPS on port 9443. The generated hospital
browser login is stored in the ignored `secrets/simulation/` directory.

The Compose deployment uses persistent database volumes and local runtime
directories. Back up the broker and each hospital's database, runtime files and
keys before upgrading or replacing a deployment. Do not use `down --volumes`
on a deployment containing data you need.

## Hospital integration

[The hospital integration guide](docs/HOSPITAL_INTEGRATION_GUIDE.md) describes
the CSV and individual-record JSON schemas, local authentication, patient submission, linkage, clinical
requests and response retrieval. Hospitals extract records from their own
systems; the adapter does not connect directly to an EHR database.

Deploy the adapter independently using `hospital_adapter/compose.yaml` and
the instructions in [hospital_adapter/README.md](hospital_adapter/README.md).
Its API binds to loopback in the example and must remain within authorised
hospital infrastructure. Protect local storage, backups, logs, API credentials,
the shared linkage secret and private keys.

## Security

Each hospital has distinct mTLS, encryption and signing key pairs. The adapter
independently verifies application certificates and signed revocation lists
against locally provisioned CA trust. Clinical responses use AES-256-GCM,
RSA-OAEP-SHA-256 key wrapping and RSA-PSS-SHA-256 signatures. The broker routes
encrypted envelopes and public certificates; it cannot decrypt notes. A
correctly configured adapter rejects untrusted certificates and certificates
for the wrong hospital or purpose. A broker can still withhold a newer
certificate or present an older valid one before the adapter has seen an update.

The broker can still observe routing metadata, withhold certificates, delay or
drop messages, and manipulate unsigned request or linkage routing. Requests and
declines are not application-signed. A real installation must configure an
organisation-controlled `PPRL_APPLICATION_OID_BASE` consistently across the
CA issuer, broker and adapters. The bundled default is for demonstration only.
See [application certificates](docs/APPLICATION_CERTIFICATES.md) for the
certificate profiles, trust, key rotation, revocation and replay handling.

## Linkage and verification

The active linkage scheme is v7: 11 tokens, four weighted groups, maximum score
23, match threshold 10 and review threshold 6. See
[linkage rules](docs/LINKAGE_RULES.md) for combinations and weights. The
[synthetic evaluation](docs/LINKAGE_EVALUATION.md) records the measured results.

Run the local backend tests with `python -m pytest backend/tests`. Tests that
require PostgreSQL need `BROKER_TEST_DATABASE_URL` pointing to a disposable,
migrated `pprl_test*` database. Run the current isolated mTLS registry test
with `python scripts/test_secure_broker.py`; Docker and the Python project
dependencies are required. The integration tests under `tests/` describe
additional isolated deployment requirements in their skip conditions.
For Windows test runs, use a short pytest temporary directory if a deeply
nested workspace exceeds the operating system's path limit. The latest
synthetic test results and limitations are in the [audit](docs/SYNTHETIC_AUDIT.md).

The [internal API documentation](docs/INTERNAL_API_DOCUMENTATION.md) and static
OpenAPI exports describe adapter and restricted broker interfaces. Interactive
API documentation is not exposed by the deployed adapter or broker. The
reference includes operation examples and documents the open-ended portions of
clinical and linkage responses.
