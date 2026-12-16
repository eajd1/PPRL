"""Optional synthetic integration against two adapters and a registry broker."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import httpx
import pytest


@pytest.mark.skipif(not os.environ.get("PPRL_ADAPTER_E2E"), reason="Requires isolated adapter integration stack")
def test_linkage_and_encrypted_note_exchange():
    certs = Path(os.environ["REGISTRY_TEST_CERTS"])
    adapter_auth = {"Authorization": "Bearer " + "a" * 40}
    clients = {site: httpx.Client(base_url=f"http://127.0.0.1:{port}", headers=adapter_auth,
                                  trust_env=False, timeout=30) for site, port in ((1, 28511), (2, 28512))}
    try:
        (certs / "admin-token").write_text("admin-test", encoding="utf-8")
        inspected = subprocess.run(["docker", "inspect", "pprl-adapter-e2e-broker-1"],
                                   check=True, capture_output=True, text=True)
        mounts = json.loads(inspected.stdout)[0]["Mounts"]
        assert {mount["Destination"] for mount in mounts} == {"/run/pprl"}
        with httpx.Client(base_url="http://127.0.0.1:28513", trust_env=False) as scoped:
            read_headers = {"Authorization": "Bearer " + "b" * 40}
            assert scoped.get("/api/health").status_code == 401
            assert scoped.get("/api/health", headers=read_headers).status_code == 200
            assert scoped.post("/api/jobs", headers=read_headers).status_code == 403
            assert scoped.get("/api/health", headers=adapter_auth).status_code == 200
        for site in (1, 2):
            hash_file = certs / f"hospital{site}" / "service-hash"
            hash_file.write_text(hashlib.sha256(f"hospital-{site}-test".encode()).hexdigest(), encoding="utf-8")
            registration = subprocess.run([sys.executable, "scripts/register_hospital.py",
                "--operator-url", "https://127.0.0.1:29443", "--ca", str(certs / "ca" / "ca.crt"),
                "--admin-token-file", str(certs / "admin-token"), "--hospital-id", str(site),
                "--hospital-name", f"Synthetic hospital {site}", "--credential-hash-file", str(hash_file),
                "--certificate", str(certs / f"hospital{site}" / "client.crt")], capture_output=True, text=True)
            assert registration.returncode == 0, registration.stderr
            client = clients[site]
            connectivity = client.get("/api/connectivity")
            assert connectivity.status_code == 200 and connectivity.json() == {"broker": "connected"}, connectivity.text
            source = ("hospital_id,local_patient_id,first_name,last_name,date_of_birth,postcode,phone,"
                      "fake_medicare_id,private_healthcare,email\n"
                      f"{site},p{site},Alice,Example,1990-02-03,2000,0412345678,1234567890,0987654321,alice@example.test\n")
            upload = client.post("/api/jobs", files={"files": (f"hospital{site}.csv", source, "text/csv")})
            assert upload.status_code == 202, upload.text
            job = upload.json()["job_id"]
            for _ in range(80):
                state = client.get(f"/api/jobs/{job}").json()
                if state["status"] in ("success", "failure", "partial_success", "awaiting_review"):
                    break
                time.sleep(.25)
            assert state["status"] == "success", state
            assert client.post(f"/api/jobs/{job}/files/001/broker-submission").status_code == 200
            for _ in range(120):
                response = client.get(f"/api/jobs/{job}/files/001/broker-results")
                assert response.status_code == 200, response.text
                result = response.json()
                if result.get("delivery", {}).get("status") == "processed":
                    break
                time.sleep(.25)
            assert result["delivery"]["status"] == "processed", result
        links = clients[1].post("/api/information-requests/links", json={"patient_id": "p1"})
        assert links.status_code == 200 and "2" in links.json()["linked_hospitals"], links.text
        created = clients[1].post("/api/information-requests", json={"patient_id": "p1"})
        assert created.status_code == 201, created.text
        request_id = created.json()["id"]
        peer_file = certs / "hospital2" / "keys.json"
        original_keys = peer_file.read_text(encoding="utf-8")
        try:
            peer_file.write_text(json.dumps({"hospital1": {"public_key": "<<invalid>>"}}), encoding="utf-8")
            rejected = clients[2].post(f"/api/information-requests/{request_id}/response", json={"note": "synthetic clinical note"})
            assert rejected.status_code == 503, rejected.text
            state = clients[1].get(f"/api/information-requests/{request_id}").json()
            assert state["recipients"][0]["status"] == "waiting"
        finally:
            peer_file.write_text(original_keys, encoding="utf-8")
        # Hold the receiving adapter offline so the sender must retain the
        # encrypted outbox until the recipient can acknowledge delivery.
        subprocess.run(["docker", "pause", "pprl-adapter-e2e-adapter1-1"], check=True, capture_output=True)
        try:
            sent = clients[2].post(f"/api/information-requests/{request_id}/response", json={"note": "synthetic clinical note"})
            assert sent.status_code == 200, sent.text
            check = ("from pathlib import Path; p=list(Path('/app/runtime/information/outbox').glob('*.json')); "
                     "assert p and all(b'synthetic clinical note' not in x.read_bytes() for x in p)")
            subprocess.run(["docker", "exec", "pprl-adapter-e2e-adapter2-1", "python", "-c", check],
                           check=True, capture_output=True)
        finally:
            subprocess.run(["docker", "unpause", "pprl-adapter-e2e-adapter1-1"], check=True, capture_output=True)
        for _ in range(80):
            detail = clients[1].get(f"/api/information-requests/{request_id}")
            assert detail.status_code == 200, detail.text
            recipients = detail.json()["recipients"]
            if recipients and recipients[0].get("response", {}).get("note") == "synthetic clinical note":
                break
            time.sleep(.25)
        assert recipients[0]["response"]["note"] == "synthetic clinical note"
        for _ in range(80):
            check = subprocess.run(["docker", "exec", "pprl-adapter-e2e-adapter2-1", "python", "-c",
                "from pathlib import Path; assert not list(Path('/app/runtime/information/outbox').glob('*.json'))"],
                capture_output=True)
            if check.returncode == 0:
                break
            time.sleep(.25)
        assert check.returncode == 0, "Acknowledged response remained in the retry outbox"
    finally:
        for client in clients.values():
            client.close()
