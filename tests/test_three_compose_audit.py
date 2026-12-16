"""Synthetic three-hospital test for the primary and local-hospital Compose files.

Run after test_default_compose_integration against the same isolated broker;
that test registers site 1 and submits its synthetic patient p1.
"""
import hashlib
import json
import os
from pathlib import Path
import ssl
import subprocess
import time

import httpx
import pytest


@pytest.mark.skipif(not os.environ.get("PPRL_THREE_COMPOSE_AUDIT"), reason="Requires three isolated Compose projects")
def test_three_hospital_linkage_and_signed_responses():
    root = Path(os.environ["PPRL_CERT_DIR"])
    context = ssl.create_default_context(cafile=str(root / "ca/ca.crt"))
    admin = {"Authorization": "Bearer admin-test"}
    with httpx.Client(base_url="https://127.0.0.1:29643", verify=context, trust_env=False) as operator:
        for site in (2, 3):
            response = operator.post("/api/v1/admin/hospitals", headers=admin, json={"id": str(site),
                "name": f"Synthetic hospital {site}", "credential_hash": hashlib.sha256(f"hospital-{site}-test".encode()).hexdigest()})
            assert response.status_code == 201, response.text
            for purpose, filename in ((None, "client.crt"), ("encryption", "application-encryption.crt"),
                                      ("signing", "application-signing.crt")):
                suffix = "certificates" if purpose is None else "application-certificates"
                body = {"certificate_pem": (root / f"hospital{site}" / filename).read_text()}
                if purpose:
                    body["purpose"] = purpose
                response = operator.post(f"/api/v1/admin/hospitals/{site}/{suffix}", headers=admin, json=body)
                assert response.status_code == 201, response.text
    info = json.loads(subprocess.check_output(["docker", "inspect", "pprl-default-e2e-broker-1"]))[0]
    assert {m["Destination"] for m in info["Mounts"]} == {"/run/pprl"}
    assert not any(e.split("=", 1)[0].startswith(("PPRL_TOKEN_KEY", "PPRL_E2EE")) for e in info["Config"]["Env"])
    clients = {site: httpx.Client(base_url=f"http://127.0.0.1:{28679 + site}",
               auth=("demo", "synthetic-password"), trust_env=False, timeout=30) for site in (1, 2, 3)}
    try:
        for site in (2, 3):
            client = clients[site]
            assert client.get("/api/health").status_code == 200
            assert client.get("/api/connectivity").json() == {"broker": "connected"}
            if site == 2:
                result = client.post("/api/patients", json={"local_patient_id": "p2", "first_name": "Alice",
                    "last_name": "Example", "date_of_birth": "1990-02-03", "postcode": "2000",
                    "phone": "0412345678", "fake_medicare_id": "1234567890", "private_healthcare": "0987654321",
                    "email": "alice@example.test", "clinical_fields": {"note": "synthetic visit"}})
            else:
                header = ("hospital_id,local_patient_id,first_name,last_name,date_of_birth,postcode,phone,"
                          "fake_medicare_id,private_healthcare,email,visit_date,note\n")
                def row(name, date):
                    return f"3,p3,{name},Example,1990-02-03,2000,0412345678,1234567890,0987654321,alice@example.test,{date},synthetic visit\n"
                result = client.post("/api/jobs", files={"files": ("hospital3.csv", header + row("Alice", "2026-01-01") + row("Alicia", "2026-01-02"), "text/csv")})
            assert result.status_code == 202, result.text
            job = result.json()["job_id"]
            for _ in range(100):
                state = client.get(f"/api/jobs/{job}").json()
                if state["status"] in ("success", "failure", "awaiting_review", "partial_success"):
                    break
                time.sleep(.25)
            if state["status"] == "awaiting_review":
                base = f"/api/jobs/{job}/files/001"
                review = client.get(base + "/consolidation-conflicts").json()
                decisions = [{"local_patient_id": patient["local_patient_id"], "field": field["field"],
                              "value": "alice" if field["field"] == "first_name" else ""}
                             for patient in review["patients"] for field in patient["fields"]]
                response = client.post(base + "/consolidation-resolutions", json={"revision": review["revision"], "decisions": decisions})
                assert response.status_code == 202, response.text
                for _ in range(100):
                    state = client.get(f"/api/jobs/{job}").json()
                    if state["status"] != "processing":
                        break
                    time.sleep(.25)
            assert state["status"] == "success", state
            assert client.post(f"/api/jobs/{job}/files/001/broker-submission").status_code == 200
            for _ in range(120):
                status = client.get(f"/api/jobs/{job}/files/001/broker-results").json()
                if status["delivery"]["status"] in ("processed", "failed"):
                    break
                time.sleep(.25)
            assert status["delivery"]["status"] == "processed", status
        response = clients[1].post("/api/information-requests", json={"patient_id": "p1"})
        assert response.status_code == 201, response.text
        request_id = response.json()["id"]
        assert response.json()["recipient_count"] == 2
        for site in (2, 3):
            preview = clients[site].get(f"/api/information-requests/{request_id}/preview")
            assert preview.status_code == 200, preview.text
            data = preview.json()
            sent = clients[site].post(f"/api/information-requests/{request_id}/selected-response", json={
                "revision": data["revision"], "fields": [], "visit_ids": [data["visits"][0]["id"]],
                "note": f"Synthetic response from {site}"})
            assert sent.status_code == 200, sent.text
        for _ in range(120):
            detail = clients[1].get(f"/api/information-requests/{request_id}").json()
            if all(recipient.get("sender_authentication") == "signed_verified" for recipient in detail["recipients"]):
                break
            time.sleep(.25)
        assert len(detail["recipients"]) == 2
        assert all(recipient.get("sender_authentication") == "signed_verified" for recipient in detail["recipients"])
        assert {r["response"]["note"] for r in detail["recipients"]} == {"Synthetic response from 2", "Synthetic response from 3"}
    finally:
        for client in clients.values():
            client.close()
