"""Optional synthetic test of the primary Compose deployment."""
import hashlib
import json
import os
from pathlib import Path
import ssl
import subprocess
import time

import httpx
import pytest


@pytest.mark.skipif(not os.environ.get("PPRL_DEFAULT_COMPOSE_E2E"), reason="Requires isolated default Compose stack")
def test_default_demo_uses_authenticated_adapter_and_registry():
    inspection = subprocess.run(["docker", "inspect", "pprl-default-e2e-frontend-1",
        "pprl-default-e2e-backend-1", "pprl-default-e2e-broker-proxy-1"],
        check=True, capture_output=True, text=True)
    frontend, adapter, broker = [set(item["NetworkSettings"]["Networks"])
                                 for item in json.loads(inspection.stdout)]
    assert frontend & adapter
    assert not frontend & broker
    assert adapter & broker
    certs = Path(os.environ["PPRL_CERT_DIR"])
    context = ssl.create_default_context(cafile=str(certs / "ca" / "ca.crt"))
    with httpx.Client(base_url="http://127.0.0.1:28680", trust_env=False) as browser, \
         httpx.Client(base_url="https://127.0.0.1:29643", verify=context, trust_env=False) as operator:
        assert browser.get("/api/health").status_code == 401
        browser.auth = ("demo", "synthetic-password")
        assert browser.get("/api/health").status_code == 200
        assert browser.get("/api/connectivity").status_code == 403
        admin = {"Authorization": "Bearer admin-test"}
        body = {"id": "1", "name": "Synthetic hospital 1",
                "credential_hash": hashlib.sha256(b"hospital-1-test").hexdigest()}
        assert operator.post("/api/v1/admin/hospitals", headers=admin, json=body).status_code == 201
        certificate = (certs / "hospital1" / "client.crt").read_text()
        assert operator.post("/api/v1/admin/hospitals/1/certificates", headers=admin,
                             json={"certificate_pem": certificate}).status_code == 201
        for purpose in ("encryption", "signing"):
            certificate = (certs / "hospital1" / f"application-{purpose}.crt").read_text()
            response = operator.post("/api/v1/admin/hospitals/1/application-certificates", headers=admin,
                                     json={"certificate_pem": certificate, "purpose": purpose})
            assert response.status_code == 201, response.text
        assert browser.get("/api/connectivity").json() == {"broker": "connected"}
        source = ("hospital_id,local_patient_id,first_name,last_name,date_of_birth,postcode,phone,"
                  "fake_medicare_id,private_healthcare,email\n"
                  "1,p1,Alice,Example,1990-02-03,2000,0412345678,1234567890,0987654321,alice@example.test\n")
        response = browser.post("/api/jobs", files={"files": ("hospital1.csv", source, "text/csv")})
        assert response.status_code == 202, response.text
        job = response.json()["job_id"]
        for _ in range(80):
            result = browser.get(f"/api/jobs/{job}").json()
            if result["status"] in ("success", "failure", "partial_success", "awaiting_review"):
                break
            time.sleep(.25)
        assert result["status"] == "success", result
        delivery = browser.post(f"/api/jobs/{job}/files/001/broker-submission")
        assert delivery.status_code == 200, delivery.text
        for _ in range(120):
            response = browser.get(f"/api/jobs/{job}/files/001/broker-results")
            assert response.status_code == 200, response.text
            result = response.json()
            if result["delivery"]["status"] in ("processed", "failed"):
                break
            time.sleep(.25)
        assert result["delivery"]["status"] == "processed", result
