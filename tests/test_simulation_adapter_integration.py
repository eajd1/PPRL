"""Optional tests against two isolated synthetic adapter instances."""
import csv
import io
import os
import time

import httpx
import pytest


@pytest.mark.skipif(not os.environ.get("PPRL_SIMULATION_INTEGRATION"), reason="Requires two isolated simulation instances")
def test_independent_simulation_adapters_share_tokenisation():
    outputs = []
    for site, port in (("1", 28501), ("2", 28502)):
        url = f"http://127.0.0.1:{port}"
        with httpx.Client(base_url=url, auth=("demo", "synthetic-password"), trust_env=False) as client:
            assert httpx.get(url + "/api/health", trust_env=False).status_code == 401
            assert client.get("/api/health").status_code == 200
            source = ("hospital_id,local_patient_id,first_name,last_name,date_of_birth,postcode,phone,"
                      "fake_medicare_id,private_healthcare,email\n"
                      f"{site},p{site},Alice,Example,1990-02-03,2000,0412345678,1234567890,0987654321,alice@example.test\n")
            response = client.post("/api/jobs", files={"files": (f"hospital{site}.csv", source, "text/csv")})
            assert response.status_code == 202
            job_id = response.json()["job_id"]
            for _ in range(40):
                job = client.get(f"/api/jobs/{job_id}").json()
                if job["status"] in ("success", "failure", "partial_success", "awaiting_review"):
                    break
                time.sleep(0.25)
            assert job["status"] == "success", job
            response = client.get(f"/api/jobs/{job_id}/files/001/download/tokens")
            assert response.status_code == 200
            row = next(csv.DictReader(io.StringIO(response.text)))
            outputs.append([row[f"token{i}"] for i in range(1, 12)])
    assert outputs[0] == outputs[1]
