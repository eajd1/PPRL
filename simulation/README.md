# Authenticated simulation

This optional browser frontend uses the same authenticated adapter image as the
hospital deployment. Layer `simulation/compose.yaml` over
`hospital_adapter/compose.yaml` and use a different Compose project, hospital
configuration, runtime volume, API port, browser port and credential directory
for each synthetic hospital. The root and `compose.local-hospitals.yaml`
configurations also use the same adapter and authenticated frontend; existing
running containers must be recreated to apply those changes.

Provision the adapter secrets as described in `hospital_adapter/README.md`.
For the simulation proxy, use a random adapter token containing at least 32
characters from `A-Z`, `a-z`, `0-9`, `_` and `-`. Configure a separate Nginx
htpasswd file and set `SIMULATION_HTPASSWD_FILE` to its absolute path. Set
`SIMULATION_PORT` and `PPRL_ADAPTER_PORT` to unused ports, together with
`PPRL_ADAPTER_ENV_FILE`, `PPRL_ADAPTER_SECRETS_DIR` and `PPRL_ADAPTER_TLS_DIR`.
For example, after setting those variables:

```sh
docker compose -p simulated-hospital1 -f hospital_adapter/compose.yaml \
  -f simulation/compose.yaml up --build -d
```

Open the configured loopback browser port and sign in using the htpasswd
account. The frontend proxy checks that account and forwards its own local
adapter bearer credential. Both published ports bind to loopback only. This is
a local development setup using HTTP Basic over loopback; do not expose it on a
network or use it with real patient data. The optional test
`tests/test_simulation_adapter_integration.py` exercises two isolated instances
with synthetic inputs and checks that their shared HMAC configuration produces
the same tokens.
