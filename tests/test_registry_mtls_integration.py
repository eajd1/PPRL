"""Optional isolated Nginx/PostgreSQL registry integration test."""
import hashlib
import os
from pathlib import Path
import ssl
from urllib.parse import quote

import httpx
import pytest


@pytest.mark.skipif(not os.environ.get("REGISTRY_TEST_CERTS"), reason="Requires isolated registry integration stack")
def test_verified_certificate_registry_and_proxy_header_overwrite():
    root = Path(os.environ["REGISTRY_TEST_CERTS"])
    ca = str(root / "ca" / "ca.crt")
    operator = httpx.Client(verify=ca, trust_env=False, base_url="https://127.0.0.1:29443")
    admin = {"Authorization": "Bearer admin-test"}
    context = ssl.create_default_context(cafile=ca)
    context.load_cert_chain(str(root / "hospital1" / "client.crt"), str(root / "hospital1" / "client.key"))
    hospital = httpx.Client(verify=context, trust_env=False, base_url="https://127.0.0.1:28443")
    other_context = ssl.create_default_context(cafile=ca)
    other_context.load_cert_chain(str(root / "hospital2" / "client.crt"), str(root / "hospital2" / "client.key"))
    other = httpx.Client(verify=other_context, trust_env=False, base_url="https://127.0.0.1:28443")
    headers = {"Authorization": "Bearer hospital-test"}
    path = "/api/v1/information-requests/links"
    payload = {"patient_id": "synthetic-1"}
    try:
        assert hospital.post(path, headers=headers, json=payload).status_code == 403
        body = {"id": "1", "name": "Synthetic hospital", "credential_hash": hashlib.sha256(b"hospital-test").hexdigest()}
        assert operator.post("/api/v1/admin/hospitals", headers=admin, json=body).status_code == 201
        cert = (root / "hospital1" / "client.crt").read_text()
        response = operator.post("/api/v1/admin/hospitals/1/certificates", headers=admin, json={"certificate_pem": cert})
        assert response.status_code == 201, response.text
        certificate_id = response.json()["id"]
        assert hospital.post(path, headers=headers, json=payload).status_code == 200
        # Nginx must replace caller-supplied identity headers with its own TLS state.
        spoof = {**headers, "X-Client-Verify": "SUCCESS", "X-Client-Cert": quote(cert), "X-Proxy-Role": "hospital"}
        assert other.post(path, headers=spoof, json=payload).status_code == 403
        replacement = (root / "hospital2" / "client.crt").read_text()
        rotated = operator.post("/api/v1/admin/hospitals/1/certificates", headers=admin,
                                json={"certificate_pem": replacement})
        assert rotated.status_code == 201, rotated.text
        assert other.post(path, headers=headers, json=payload).status_code == 200
        assert operator.post(f"/api/v1/admin/certificates/{certificate_id}/revoke", headers=admin).status_code == 200
        assert hospital.post(path, headers=headers, json=payload).status_code == 403
        assert other.post(path, headers=headers, json=payload).status_code == 200
    finally:
        operator.close()
        hospital.close()
        other.close()
