from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.broker.auth import hospital_identity
from src.broker.config import credential_hash
from src.broker.models import Hospital, HospitalCertificate


def test_broker_requires_registry_outside_explicit_in_process_tests(monkeypatch):
    from src.broker.config import Settings
    monkeypatch.delenv("BROKER_CERTIFICATE_REGISTRY", raising=False)
    settings = Settings(database_url="postgresql+psycopg://test/test", admin_hash=credential_hash("admin"))
    assert settings.certificate_registry
    settings.validate()
    settings.certificate_registry = False
    with pytest.raises(ValueError, match="registry is required"):
        settings.validate()


def test_registry_checks_verified_certificate_revocation_and_identity():
    engine = create_engine("sqlite://")
    Hospital.__table__.create(engine)
    HospitalCertificate.__table__.create(engine)
    sessions = sessionmaker(engine)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "hospital")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=1)).sign(key, hashes.SHA256()))
    with sessions.begin() as db:
        db.add(Hospital(id="1", credential_hash=credential_hash("one"), enabled=True))
        db.add(Hospital(id="2", credential_hash=credential_hash("two"), enabled=True))
        db.add(HospitalCertificate(hospital_id="1", fingerprint=cert.fingerprint(hashes.SHA256()).hex(),
            serial_number="1", issued_at=now-timedelta(minutes=1), expires_at=now+timedelta(days=1), status="active"))
    settings = SimpleNamespace(certificate_registry=True)
    headers = {"x-proxy-role": "hospital", "x-client-verify": "SUCCESS",
               "x-client-cert": quote(cert.public_bytes(serialization.Encoding.PEM).decode())}
    request = SimpleNamespace(headers=headers, app=SimpleNamespace(state=SimpleNamespace(settings=settings, sessions=sessions)))
    auth = lambda secret: HTTPAuthorizationCredentials(scheme="Bearer", credentials=secret)
    assert hospital_identity(request, auth("one")) == "1"
    with pytest.raises(HTTPException):
        hospital_identity(request, auth("two"))
    with sessions.begin() as db:
        db.query(HospitalCertificate).one().status = "revoked"
    with pytest.raises(HTTPException):
        hospital_identity(request, auth("one"))
    headers["x-client-verify"] = "NONE"
    with pytest.raises(HTTPException):
        hospital_identity(request, auth("one"))
    engine.dispose()


def test_postgres_registry_onboarding_and_revocation():
    import os
    import uuid
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import make_url
    from src.broker.api import create_app
    from src.broker.config import Settings
    from src.broker import response_contracts as contract

    url = os.environ.get("BROKER_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Requires a disposable PostgreSQL database with migrations applied")
    assert make_url(url).database.startswith("pprl_test")
    settings = Settings(database_url=url, admin_hash=credential_hash("admin-test"),
                        hospitals={}, certificate_registry=True)
    app = create_app(settings, start_worker=False)
    site = str(uuid.uuid4().int)[:15]
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test hospital")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=1))
        .not_valid_after(now+timedelta(days=1)).add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False).sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    admin = {"Authorization": "Bearer admin-test", "x-proxy-role": "operator"}
    service_credential = "service-test-" + site
    hospital = {"Authorization": "Bearer " + service_credential, "x-proxy-role": "hospital",
                "x-client-verify": "SUCCESS", "x-client-cert": quote(pem)}
    with TestClient(app) as client:
        body = {"id": site, "name": "Synthetic hospital", "credential_hash": credential_hash(service_credential)}
        assert client.post("/api/v1/admin/hospitals", json=body).status_code == 403
        assert client.post("/api/v1/admin/hospitals", headers=admin, json=body).status_code == 201
        hospitals = client.get("/api/v1/admin/hospitals", headers=admin)
        assert hospitals.status_code == 200
        contract.Page[contract.Hospital].model_validate(hospitals.json())
        assert any(item["id"] == site and item["status"] == "active" for item in hospitals.json()["items"])
        assert "credential_hash" not in hospitals.text and "service-test" not in hospitals.text
        assert client.get("/api/v1/submissions/00000000-0000-0000-0000-000000000000", headers=hospital).status_code == 403
        response = client.post(f"/api/v1/admin/hospitals/{site}/certificates", headers=admin, json={"certificate_pem": pem})
        assert response.status_code == 201, response.text
        contract.CertificateCreated.model_validate(response.json())
        certificate_id = response.json()["id"]
        assert client.get("/api/v1/submissions/00000000-0000-0000-0000-000000000000", headers=hospital).status_code == 404
        from test_application_certificate_issuance import issued
        issuer, ca, ca_key, csr = issued.__wrapped__()
        ca_pem = ca.public_bytes(serialization.Encoding.PEM)
        ca_key_pem = ca_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption())
        def make_cert(csr_value, purpose):
            return issuer.issue(csr_value.public_bytes(serialization.Encoding.PEM), ca_pem, ca_key_pem,
                                site, purpose).decode()
        encryption_pem = make_cert(csr, "encryption")
        path = f"/api/v1/admin/hospitals/{site}/application-certificates"
        enc = client.post(path, headers=admin, json={"purpose": "encryption", "certificate_pem": encryption_pem})
        assert enc.status_code == 201, enc.text
        contract.ApplicationCertificate.model_validate(enc.json())
        contract.Items[contract.ApplicationCertificate].model_validate(client.get(path, headers=admin).json())
        contract.Items[contract.Certificate].model_validate(client.get(f"/api/v1/admin/hospitals/{site}/certificates", headers=admin).json())
        directory = client.get(f"/api/v1/certificates/{site}/encryption", headers=hospital)
        assert directory.status_code == 200 and directory.json()["fingerprint"] == enc.json()["fingerprint"]
        assert client.get(f"/api/v1/certificates/{site}/encryption").status_code == 403
        reused = client.post(path, headers=admin, json={"purpose": "signing", "certificate_pem": make_cert(csr, "signing")})
        assert reused.status_code == 409
        signing_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        signing_csr = x509.CertificateSigningRequestBuilder().subject_name(ca.subject).sign(signing_key, hashes.SHA256())
        signing = client.post(path, headers=admin, json={"purpose": "signing", "certificate_pem": make_cert(signing_csr, "signing")})
        assert signing.status_code == 201, signing.text
        assert client.post(f"/api/v1/admin/hospitals/{site}/certificates", headers=admin,
                           json={"certificate_pem": signing.json()["certificate_pem"]}).status_code == 422
        assert client.get(f"/api/v1/certificates/{site}/signing?key_id={signing.json()['key_id']}", headers=hospital).status_code == 200
        assert client.post(f"/api/v1/admin/application-certificates/{enc.json()['id']}/revoke", headers=admin).status_code == 200
        assert client.get(f"/api/v1/certificates/{site}/encryption", headers=hospital).status_code == 404
        assert client.post(f"/api/v1/admin/certificates/{certificate_id}/revoke", headers=admin).status_code == 200
        assert client.get("/api/v1/submissions/00000000-0000-0000-0000-000000000000", headers=hospital).status_code == 403
        assert client.post(f"/api/v1/admin/certificates/{certificate_id}/revoke", headers=admin).status_code == 200
        assert client.get("/api/v1/admin/registry-audit").status_code == 403
        audit = client.get(f"/api/v1/admin/registry-audit?site={site}", headers=admin)
        assert audit.status_code == 200
        contract.Page[contract.RegistryEvent].model_validate(audit.json())
        events = [item["event"] for item in audit.json()["items"]]
        assert sorted(events) == ["application_certificate_approved", "application_certificate_approved",
                                  "application_certificate_revoked", "certificate_approved", "certificate_revoked", "hospital_approved"]
        assert "service-test" not in audit.text and pem not in audit.text
        assert client.post(f"/api/v1/admin/hospitals/{site}/disable", headers=admin).status_code == 200
        assert client.post(f"/api/v1/admin/hospitals/{site}/enable", headers=admin).status_code == 200
        events = [item["event"] for item in client.get(f"/api/v1/admin/registry-audit?site={site}", headers=admin).json()["items"]]
        assert "hospital_disabled" in events and "hospital_enabled" in events
