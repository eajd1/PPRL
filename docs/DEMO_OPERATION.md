# Operating the three-hospital demo

This single-machine demonstration uses synthetic data only. It is not a
production deployment or a substitute for hospital identity, privacy, CA and
security review. The three sites use the same adapter implementation with
separate hospital identities, mTLS certificates, E2EE encryption and signing
keys, runtime directories and local databases.

## Architecture and access

```text
Hospital browser -> hospital frontend -> local adapter -> broker proxy -> broker
                                              |                         |
                                     local hospital database     broker database
```

The frontend proxies `/api/` only to its own adapter. Each frontend and its
adapter share a hospital-facing network; the broker proxy is not on that
network. The adapter also joins the broker network and initiates mTLS requests
and polling. The broker backend uses a private Unix socket and cannot initiate
hospital connections. The hospital database is on a separate private network;
the broker database is also private. Browser and broker ports bind to loopback
by default. The adapter is the hospital system's integration point.

Open hospitals 1, 2 and 3 at `http://localhost:8082`, `:8083` and `:8084`.
Their local synthetic browser login is in the ignored file
`secrets/simulation/browser-credentials.txt`. The browser proxy authenticates
with a local adapter token; neither token nor private keys are exposed to the
browser. The administrator dashboard is at `https://localhost:9443`; its
credential remains in `.env.admin`. The shared browser login is suitable only
for the local synthetic demo; real hospitals need separate authorised callers,
independently protected credentials and encrypted browser connections.

## Fresh synthetic setup

From the repository root, install Docker, OpenSSL and the Python dependencies.
Generate demo secrets only on a trusted local machine, never commit them, and
limit access using operating-system permissions:

```powershell
python backend/scripts/setup_demo.py
python scripts/generate_certificates.py --broker-host broker-proxy --broker-host localhost --broker-host 127.0.0.1
python scripts/configure_hospital_database.py
python scripts/split_demo_credentials.py
python scripts/provision_demo_application_keys.py
python scripts/prepare_demo_auth.py
docker compose -p pprl -f compose.yaml up -d --build
python scripts/register_demo_certificates.py
```

The setup scripts refuse to overwrite existing credentials. The last command
uses the local administrator credential to approve the three mTLS, encryption
and signing *public* certificates. It does not upload private keys. For the
second and third sites, run the following with IDs/ports `2`/`8083` and then
`3`/`8084`, respectively:

```powershell
$env:LOCAL_HOSPITAL_ID = '2'
$env:LOCAL_HOSPITAL_PORT = '8083'
$env:SIMULATION_TOKEN_FILE = (Resolve-Path secrets/simulation/adapter-token).Path
$env:SIMULATION_HTPASSWD_FILE = (Resolve-Path secrets/simulation/users.htpasswd).Path
docker compose -p pprlhospital2 -f compose.local-hospitals.yaml up -d --build
```

Use a distinct project name for hospital 3. The browser's self-signed TLS trust
for the administrator dashboard must be configured separately according to the
local machine's policy; the Python registration script explicitly uses the
demo CA. Upload synthetic CSV data through a hospital page and choose **Request
linkage**. The adapter handles broker communication and encrypted responses.

## Maintenance and migration

The demo application certificates expire after 30 days and its CA-signed CRL
after seven days. Before CRL expiry, run `python scripts/renew_demo_crl.py` on
the trusted demo host. It increments the CRL number and preserves revoked serials;
all three adapters read the renewed files from their own mounts. For certificate
rotation or compromise, use the separately documented CA and registry workflow
in [application certificates](APPLICATION_CERTIFICATES.md); do not recreate
credentials or delete volumes as a shortcut. The helper scripts use the demo CA
on one machine and are not a real hospital onboarding workflow.

Each hospital has its own local database volume and runtime directory. Jobs
are not imported automatically between stores. Unsigned response history is
labelled unverified. Backups and runtime files may contain sensitive data:
restrict access and follow your retention policy. Before a migration, back up
every relevant local database and runtime directory and check for pending
deliveries.

For a real installation, generate each hospital's keys and CSRs within its own
environment, use an independent CA operator and independently distributed trust
and CRLs, and follow the [hospital guide](HOSPITAL_INTEGRATION_GUIDE.md). The
demo's experimental OIDs, shared synthetic login, local CA arrangements and
other limitations require review before any real deployment.
