"""Optional synthetic mTLS, CA-certified signed-note integration test."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import ssl
import subprocess
import time

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


@pytest.mark.skipif(not os.environ.get("PPRL_SIGNED_E2E"), reason="Requires isolated secured integration stack")
def test_signed_note_exchange_and_legacy_rejection():
    root = Path(os.environ["REGISTRY_TEST_CERTS"])
    ca = str(root / "ca/ca.crt")
    admin = {"Authorization": "Bearer admin-test"}
    token = {"Authorization": "Bearer " + "a" * 40}
    tls = ssl.create_default_context(cafile=ca)
    with httpx.Client(base_url="https://127.0.0.1:29443", verify=tls, trust_env=False) as operator:
        for site in (1, 2):
            response = operator.post("/api/v1/admin/hospitals", headers=admin, json={
                "id": str(site), "name": f"Synthetic hospital {site}",
                "credential_hash": hashlib.sha256(f"hospital-{site}-test".encode()).hexdigest()})
            assert response.status_code == 201, response.text
            mtls = (root / f"hospital{site}/client.crt").read_text()
            response = operator.post(f"/api/v1/admin/hospitals/{site}/certificates", headers=admin,
                                     json={"certificate_pem": mtls})
            assert response.status_code == 201, response.text
            for purpose in ("encryption", "signing"):
                pem = (root / f"hospital{site}/application-{purpose}.crt").read_text()
                response = operator.post(f"/api/v1/admin/hospitals/{site}/application-certificates", headers=admin,
                                         json={"certificate_pem": pem, "purpose": purpose})
                assert response.status_code == 201, response.text
    clients = {site: httpx.Client(base_url=f"http://127.0.0.1:{28510 + site}", headers=token,
                                  trust_env=False, timeout=30) for site in (1, 2)}
    try:
        for site, client in clients.items():
            source = ("hospital_id,local_patient_id,first_name,last_name,date_of_birth,postcode,phone,"
                      "fake_medicare_id,private_healthcare,email\n"
                      f"{site},p{site},Alice,Example,1990-02-03,2000,0412345678,1234567890,0987654321,alice@example.test\n")
            if site == 1:
                response = client.post("/api/jobs", files={"files": (f"hospital{site}.csv", source, "text/csv")})
            else:
                response = client.post("/api/patients", json={"hospital_id": "2", "local_patient_id": "p2",
                    "first_name": "Alice", "last_name": "Example", "date_of_birth": "1990-02-03",
                    "postcode": "2000", "phone": "0412345678", "fake_medicare_id": "1234567890",
                    "private_healthcare": "0987654321", "email": "alice@example.test"})
            assert response.status_code == 202, response.text
            job = response.json()["job_id"]
            for _ in range(80):
                state = client.get(f"/api/jobs/{job}").json()
                if state["status"] in ("success", "failure", "partial_success", "awaiting_review"):
                    break
                time.sleep(.25)
            assert state["status"] == "success", state
            assert client.post(f"/api/jobs/{job}/files/001/broker-submission").status_code == 200
            for _ in range(120):
                result = client.get(f"/api/jobs/{job}/files/001/broker-results").json()
                if result["delivery"]["status"] in ("processed", "failed"):
                    break
                time.sleep(.25)
            assert result["delivery"]["status"] == "processed", result
        # Only protected token records and routing IDs reach broker storage.
        query = "SELECT coalesce(string_agg(payload::text, ''), '') FROM submissions"
        stored = subprocess.run(["docker", "exec", "pprl-adapter-e2e-database-1", "psql", "-U", "pprl",
                                 "-d", "pprl_test", "-Atc", query], check=True, capture_output=True, text=True).stdout.lower()
        for secret in ("alice", "example.test", "1990-02-03", "0412345678", "1234567890"):
            assert secret not in stored
        created = clients[1].post("/api/information-requests", json={"patient_id": "p1"})
        assert created.status_code == 201, created.text
        request_id = created.json()["id"]
        subprocess.run(["docker", "pause", "pprl-adapter-e2e-adapter1-1"], check=True, capture_output=True)
        try:
            response = clients[2].post(f"/api/information-requests/{request_id}/response", json={"note": "synthetic signed note"})
            assert response.status_code == 200, response.text
            check = ("import json; from pathlib import Path; p=list(Path('/app/runtime/information/outbox').glob('*.json')); "
                     "assert p; e=json.loads(p[0].read_text())['envelope']; "
                     "assert e['version']=='pprl-signed-envelope-v1' and e['signature']; "
                     "assert 'synthetic signed note' not in p[0].read_text()")
            subprocess.run(["docker", "exec", "pprl-adapter-e2e-adapter2-1", "python", "-c", check], check=True, capture_output=True)
            recipient_tls = ssl.create_default_context(cafile=ca)
            recipient_tls.load_cert_chain(str(root / "hospital1/client.crt"), str(root / "hospital1/client.key"))
            with httpx.Client(base_url="https://127.0.0.1:28443", verify=recipient_tls, trust_env=False) as broker:
                listing = broker.get('/api/v1/information-requests', headers={'Authorization': 'Bearer hospital-1-test'})
                assert listing.status_code == 200, listing.text
                from src.broker.response_contracts import InformationListing
                validated = InformationListing.model_validate(listing.json())
                assert any(item.request_id == request_id for item in validated.deliveries)
            # The broker relay is volatile. Its restart must not lose the
            # durable sender outbox, which should repopulate the relay.
            subprocess.run(["docker", "restart", "pprl-adapter-e2e-broker-1"], check=True, capture_output=True)
            sender_detail = None
            for _ in range(120):
                try:
                    sender_detail = clients[2].get(f"/api/information-requests/{request_id}")
                    if sender_detail.status_code == 200 and sender_detail.json().get("status") == "sending":
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(.25)
            assert sender_detail is not None and sender_detail.status_code == 200 and sender_detail.json()["status"] == "sending"
            # Rotate the recipient encryption certificate while the old-key
            # envelope is pending; retain its private key in the local ring.
            new_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
            subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic hospital 1")])
            csr = x509.CertificateSigningRequestBuilder().subject_name(subject).sign(new_key, hashes.SHA256())
            spec = importlib.util.spec_from_file_location("test_offline_issuer", Path("scripts/issue_application_certificate.py"))
            issuer = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(issuer)
            pem = issuer.issue(csr.public_bytes(serialization.Encoding.PEM), (root / "ca/ca.crt").read_bytes(),
                               (root / "ca/ca.key").read_bytes(), "1", "encryption")
            (root / "hospital1/rotated-encryption.crt").write_bytes(pem)
            (root / "hospital1/rotated-encryption.key").write_bytes(new_key.private_bytes(serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            fingerprint = x509.load_pem_x509_certificate(pem).fingerprint(hashes.SHA256()).hex()
            ring_path = root / "hospital1/keyring.json"
            ring = json.loads(ring_path.read_text())
            ring[fingerprint] = {"certificate": "/run/hospital-tls/hospital1/rotated-encryption.crt",
                                 "private_key": "/run/hospital-tls/hospital1/rotated-encryption.key"}
            ring_path.write_text(json.dumps(ring))
            with httpx.Client(base_url="https://127.0.0.1:29443", verify=tls, trust_env=False) as operator:
                rotated = operator.post("/api/v1/admin/hospitals/1/application-certificates", headers=admin,
                    json={"certificate_pem": pem.decode(), "purpose": "encryption"})
                assert rotated.status_code == 201, rotated.text
        finally:
            subprocess.run(["docker", "unpause", "pprl-adapter-e2e-adapter1-1"], check=True, capture_output=True)
        for _ in range(100):
            detail = clients[1].get(f"/api/information-requests/{request_id}").json()
            if detail["recipients"][0].get("response", {}).get("note") == "synthetic signed note":
                break
            time.sleep(.25)
        assert detail["recipients"][0]["response"]["note"] == "synthetic signed note"
        assert detail["recipients"][0]["sender_authentication"] == "signed_verified"
        evidence_check = ("import sqlite3; c=sqlite3.connect('/app/runtime/hospital.db'); "
                          "row=c.execute('select envelope, signing_certificate_pem from signed_response_evidence').fetchone(); "
                          "assert row and 'synthetic signed note' not in row[0] and 'BEGIN CERTIFICATE' in row[1]")
        subprocess.run(["docker", "exec", "pprl-adapter-e2e-adapter1-1", "python", "-c", evidence_check],
                       check=True, capture_output=True)
        # The verified response and replay marker must survive an adapter restart.
        subprocess.run(["docker", "restart", "pprl-adapter-e2e-adapter1-1"], check=True, capture_output=True)
        for _ in range(100):
            try:
                if clients[1].get("/api/health").status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(.25)
        history = clients[1].get("/api/information-responses?direction=received").json()
        assert history["total"] == 1
        assert clients[1].get(f"/api/information-requests/{request_id}").json()["recipients"][0]["response"]["note"] == "synthetic signed note"
        subprocess.run(["docker", "exec", "pprl-adapter-e2e-adapter1-1", "python", "-c", evidence_check],
                       check=True, capture_output=True)

        # Queue a signed response, then rotate the sender while the recipient
        # is offline. Its historical certificate must verify the pending note.
        pending = clients[1].post('/api/information-requests', json={'patient_id': 'p1'})
        assert pending.status_code == 201, pending.text
        pending_id = pending.json()['id']
        subprocess.run(['docker', 'pause', 'pprl-adapter-e2e-adapter1-1'], check=True, capture_output=True)
        queued = clients[2].post(f'/api/information-requests/{pending_id}/response',
                                 json={'note': 'synthetic historical signing certificate'})
        assert queued.status_code == 200, queued.text
        old_signing = x509.load_pem_x509_certificate((root / "hospital2/application-signing.crt").read_bytes())
        old_signing_id = old_signing.fingerprint(hashes.SHA256()).hex()
        next_signing = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic hospital 2")])
        csr = x509.CertificateSigningRequestBuilder().subject_name(subject).sign(next_signing, hashes.SHA256())
        next_pem = issuer.issue(csr.public_bytes(serialization.Encoding.PEM), (root / "ca/ca.crt").read_bytes(),
                                (root / "ca/ca.key").read_bytes(), "2", "signing")
        with httpx.Client(base_url="https://127.0.0.1:29443", verify=tls, trust_env=False) as operator:
            rotated = operator.post("/api/v1/admin/hospitals/2/application-certificates", headers=admin,
                json={"certificate_pem": next_pem.decode(), "purpose": "signing"})
            assert rotated.status_code == 201, rotated.text
        (root / "hospital2/signing.key").write_bytes(next_signing.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        (root / "hospital2/application-signing.crt").write_bytes(next_pem)
        sender_tls = ssl.create_default_context(cafile=ca)
        sender_tls.load_cert_chain(str(root / "hospital2/client.crt"), str(root / "hospital2/client.key"))
        with httpx.Client(base_url="https://127.0.0.1:28443", verify=sender_tls, trust_env=False) as broker:
            historical = broker.get(f"/api/v1/certificates/2/signing?key_id={old_signing_id}",
                                    headers={"Authorization": "Bearer hospital-2-test"})
            assert historical.status_code == 200 and historical.json()["is_current"] is False
        subprocess.run(['docker', 'unpause', 'pprl-adapter-e2e-adapter1-1'], check=True, capture_output=True)
        for _ in range(100):
            historical_detail = clients[1].get(f'/api/information-requests/{pending_id}').json()
            if historical_detail['recipients'][0].get('response', {}).get('note') == 'synthetic historical signing certificate':
                break
            time.sleep(.25)
        assert historical_detail['recipients'][0]['response']['note'] == 'synthetic historical signing certificate'
        assert historical_detail['recipients'][0]['sender_authentication'] == 'signed_verified'
        selected_request = clients[1].post("/api/information-requests", json={"patient_id": "p1"})
        assert selected_request.status_code == 201, selected_request.text
        selected_id = selected_request.json()["id"]
        preview = clients[2].get(f"/api/information-requests/{selected_id}/preview")
        assert preview.status_code == 200, preview.text
        approved = clients[2].post(f"/api/information-requests/{selected_id}/selected-response", json={
            "revision": preview.json()["revision"], "fields": [],
            "visit_ids": [preview.json()["visits"][0]["id"]], "note": "synthetic selected response"})
        assert approved.status_code == 200, approved.text
        for _ in range(100):
            selected_detail = clients[1].get(f"/api/information-requests/{selected_id}").json()
            if selected_detail["recipients"][0].get("response", {}).get("note") == "synthetic selected response":
                break
            time.sleep(.25)
        assert selected_detail["recipients"][0]["response"]["note"] == "synthetic selected response"

        # A valid mTLS sender can submit a legacy shape to the broker, but a
        # secured recipient must neither persist nor acknowledge it.
        created = clients[1].post("/api/information-requests", json={"patient_id": "p1"})
        assert created.status_code == 201, created.text
        rid = created.json()["id"]
        with httpx.Client(base_url="https://127.0.0.1:28443", verify=sender_tls, trust_env=False) as broker:
            legacy = {"algorithm": "RSA-OAEP-256+A256GCM", "nonce": "YQ==", "encrypted_key": "YQ==", "ciphertext": "YQ=="}
            response = broker.post(f"/api/v1/information-requests/{rid}/response",
                headers={"Authorization": "Bearer hospital-2-test"}, json=legacy)
            assert response.status_code == 200
        for _ in range(40):
            listing = clients[1].get("/api/information-requests").json()
            if any(error["request_id"] == rid for error in listing.get("delivery_errors", [])):
                break
            time.sleep(.25)
        assert any(error["request_id"] == rid for error in listing["delivery_errors"])
        assert clients[1].get(f"/api/information-requests/{rid}").json()["recipients"][0]["status"] == "waiting"
    finally:
        subprocess.run(['docker', 'unpause', 'pprl-adapter-e2e-adapter1-1'], capture_output=True)
        for client in clients.values():
            client.close()
