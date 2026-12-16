import importlib.util
import json
import uuid
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from src.hospital import secure_information, signed_envelope
from src.hospital.database import HospitalStore
from test_application_certificate_issuance import issued


def test_broker_cannot_substitute_another_hospitals_certificates(issued, tmp_path, monkeypatch):
    issuer, ca, ca_key, _ = issued
    ca_pem = ca.public_bytes(serialization.Encoding.PEM)
    ca_key_pem = ca_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption())
    spec = importlib.util.spec_from_file_location("crl_test_issuer", Path(__file__).resolve().parents[2] / "scripts/issue_application_crl.py")
    crl_issuer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(crl_issuer)
    (tmp_path / "ca.crt").write_bytes(ca_pem)
    (tmp_path / "ca.crl").write_bytes(crl_issuer.issue_crl(ca_pem, ca_key_pem, 1, []))
    monkeypatch.setenv("PPRL_E2EE_CA_CERT_FILE", str(tmp_path / "ca.crt"))
    monkeypatch.setenv("PPRL_E2EE_CRL_FILE", str(tmp_path / "ca.crl"))
    def material(site, purpose):
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic")])
        csr = x509.CertificateSigningRequestBuilder().subject_name(subject).sign(key, hashes.SHA256())
        pem = issuer.issue(csr.public_bytes(serialization.Encoding.PEM), ca_pem, ca_key_pem, site, purpose)
        fingerprint = x509.load_pem_x509_certificate(pem).fingerprint(hashes.SHA256()).hex()
        return key, pem, fingerprint
    signer, signer_pem, signer_id = material("1", "signing")
    recipient, recipient_pem, recipient_id = material("1", "encryption")
    attacker, attacker_pem, _ = material("3", "encryption")
    attacker_signing, attacker_signing_pem, _ = material("3", "signing")
    sender, sender_pem, sender_id = material("2", "signing")
    tls_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    monkeypatch.setattr(secure_information, "_tls_public", lambda site: tls_key.public_key())
    (tmp_path / "signing.crt").write_bytes(signer_pem)
    (tmp_path / "signing.key").write_bytes(signer.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    monkeypatch.setenv("PPRL_E2EE_SIGNING_CERT_FILE", str(tmp_path / "signing.crt"))
    monkeypatch.setenv("PPRL_E2EE_SIGNING_KEY_FILE", str(tmp_path / "signing.key"))
    store = HospitalStore("sqlite:///" + str(tmp_path / "local.db"), hospital_id="1")
    request = str(uuid.uuid4())
    store.save_outgoing_request_binding("1", request, "synthetic-patient", ["2"])
    # A key rotated after startup must still be checked against the mTLS key.
    monkeypatch.setattr(secure_information, "_tls_public", lambda site: signer.public_key())
    with pytest.raises(ValueError, match="distinct"):
        secure_information.encrypt_response("synthetic note", request, "1", "2", store)
    monkeypatch.setattr(secure_information, "_tls_public", lambda site: tls_key.public_key())
    monkeypatch.setattr(secure_information.broker_client, "application_certificate",
        lambda site, peer, purpose, key_id="": signer_pem.decode() if purpose == "signing" and str(peer) == "1" else attacker_pem.decode())
    with pytest.raises(ValueError, match="identity"):
        secure_information.encrypt_response("synthetic note", request, "1", "2", store)
    (tmp_path / "recipient.crt").write_bytes(recipient_pem)
    (tmp_path / "recipient.key").write_bytes(recipient.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (tmp_path / "keyring.json").write_text(json.dumps({recipient_id: {"certificate": str(tmp_path / "recipient.crt"),
                                                                      "private_key": str(tmp_path / "recipient.key")}}))
    monkeypatch.setenv("PPRL_E2EE_ENCRYPTION_KEYRING_FILE", str(tmp_path / "keyring.json"))
    envelope = signed_envelope.encrypt_and_sign("synthetic note", request, "2", "1", sender_id, recipient_id,
                                                recipient.public_key(), sender)
    monkeypatch.setattr(secure_information.broker_client, "application_certificate", lambda *args: attacker_signing_pem.decode())
    with pytest.raises(ValueError, match="identity"):
        secure_information.decrypt_response(envelope, request, "2", "1", store)
    store.close()
