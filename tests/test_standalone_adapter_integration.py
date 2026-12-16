"""Exercise the shipped standalone Compose adapter against a synthetic broker."""
import hashlib
import os
from pathlib import Path
import ssl
import time

import httpx
import pytest


@pytest.mark.skipif(not os.environ.get("PPRL_STANDALONE_E2E"), reason="Requires isolated standalone Compose stack")
def test_standalone_secured_adapter():
    root = Path(os.environ["REGISTRY_TEST_CERTS"])
    assert {path.name for path in (root / "adapter-tls" / "hospital1").iterdir()} == {
        "ca.crt", "client.crt", "client.key"}
    assert not (root / "adapter-tls" / "hospital2").exists()
    tls = ssl.create_default_context(cafile=str(root / "ca/ca.crt"))
    admin = {"Authorization": "Bearer admin-test"}
    with httpx.Client(base_url="https://127.0.0.1:29443", verify=tls, trust_env=False) as operator:
        registered = operator.post("/api/v1/admin/hospitals", headers=admin, json={"id": "1",
            "name": "Synthetic hospital 1", "credential_hash": hashlib.sha256(b"hospital-1-test").hexdigest()})
        assert registered.status_code == 201, registered.text
        for purpose, filename in ((None, "client.crt"), ("encryption", "application-encryption.crt"),
                                  ("signing", "application-signing.crt")):
            suffix = "certificates" if purpose is None else "application-certificates"
            body = {"certificate_pem": (root / "hospital1" / filename).read_text()}
            if purpose:
                body["purpose"] = purpose
            result = operator.post(f"/api/v1/admin/hospitals/1/{suffix}", headers=admin, json=body)
            assert result.status_code == 201, result.text
    with httpx.Client(base_url="http://127.0.0.1:28520", trust_env=False, timeout=30) as client:
        assert client.get("/api/health").status_code == 401
        client.headers["Authorization"] = "Bearer " + "a" * 40
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/connectivity").json() == {"broker": "connected"}
        csv = ("hospital_id,local_patient_id,first_name,last_name,date_of_birth,postcode,phone,"
               "fake_medicare_id,private_healthcare,email\n"
               "1,SYN-001,Alice,Example,1990-02-03,2000,0412345678,1234567890,0987654321,alice@example.test\n")
        submitted = client.post("/api/jobs", files={"files": ("hospital1.csv", csv, "text/csv")})
        assert submitted.status_code == 202, submitted.text
        job = submitted.json()["job_id"]
        for _ in range(100):
            state = client.get(f"/api/jobs/{job}").json()
            if state["status"] in ("success", "failure", "partial_success", "awaiting_review"):
                break
            time.sleep(.2)
        assert state["status"] == "success", state
        response = client.post(f"/api/jobs/{job}/files/001/broker-submission")
        assert response.status_code == 200, response.text
        for _ in range(120):
            result = client.get(f"/api/jobs/{job}/files/001/broker-results").json()
            if result["delivery"]["status"] in ("processed", "failed"):
                break
            time.sleep(.25)
        assert result["delivery"]["status"] == "processed", result
