"""Hospital-side certificate verification and signed note envelope operations."""
import json
import os
import re
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from ..envelope_schema import SignedEnvelope
from . import broker_client, signed_envelope
from .application_certificates import verify_application_certificate


def _required(name):
    path = os.environ.get(name, "")
    if not path:
        raise ValueError(f"Missing {name}")
    return Path(path)


def _trust():
    roots = x509.load_pem_x509_certificates(_required("PPRL_E2EE_CA_CERT_FILE").read_bytes())
    intermediate_path = os.environ.get("PPRL_E2EE_INTERMEDIATES_FILE", "")
    intermediates = x509.load_pem_x509_certificates(Path(intermediate_path).read_bytes()) if intermediate_path else []
    crl_pem = _required("PPRL_E2EE_CRL_FILE").read_bytes()
    blocks = re.findall(br"-----BEGIN X509 CRL-----\s+.*?-----END X509 CRL-----", crl_pem, flags=re.DOTALL)
    if not blocks:
        raise ValueError("No CA-signed revocation lists configured")
    return roots, intermediates, [x509.load_pem_x509_crl(block) for block in blocks]


def _validate(pem, site, purpose, store):
    if store is None:
        raise ValueError("Secure delivery requires persistent local storage")
    cert = x509.load_pem_x509_certificate(pem.encode("utf-8") if isinstance(pem, str) else pem)
    roots, intermediates, crls = _trust()
    key, fingerprint = verify_application_certificate(cert, hospital_id=site, purpose=purpose,
        roots=roots, intermediates=intermediates, crls=crls, crl_checkpoint=store.checkpoint_crl)
    return cert, key, fingerprint


def _load_private(path):
    key = serialization.load_pem_private_key(Path(path).read_bytes(), password=None)
    if not isinstance(key, rsa.RSAPrivateKey) or not 3072 <= key.key_size <= 8192:
        raise ValueError("Unsupported private key")
    return key


def _matching_key(private, public):
    if private.public_key().public_numbers() != public.public_numbers():
        raise ValueError("Private key does not match certificate")


def _tls_public(site):
    path = os.environ.get("PPRL_TLS_CERT_FILE") or str(
        Path(os.environ.get("PPRL_TLS_DIR", "/run/hospital-tls")) / f"hospital{site}" / "client.crt")
    public = x509.load_pem_x509_certificate(Path(path).read_bytes()).public_key()
    if not isinstance(public, rsa.RSAPublicKey):
        raise ValueError("mTLS certificate must contain an RSA key")
    return public


def validate_local_configuration(site, store):
    """Fail closed on missing trust, key material or key-purpose reuse."""
    _, signing_public, _ = _validate(_required("PPRL_E2EE_SIGNING_CERT_FILE").read_bytes(), site, "signing", store)
    signing_private = _load_private(_required("PPRL_E2EE_SIGNING_KEY_FILE"))
    _matching_key(signing_private, signing_public)
    tls_public = _tls_public(site)
    if tls_public.public_numbers() == signing_public.public_numbers():
        raise ValueError("mTLS and signing keys must be distinct RSA keys")
    keyring = json.loads(_required("PPRL_E2EE_ENCRYPTION_KEYRING_FILE").read_text(encoding="utf-8"))
    if not isinstance(keyring, dict) or not keyring:
        raise ValueError("At least one local encryption key is required")
    for expected_id, entry in keyring.items():
        _, public, fingerprint = _validate(Path(entry["certificate"]).read_bytes(), site, "encryption", store)
        if expected_id != fingerprint:
            raise ValueError("Encryption keyring fingerprint mismatch")
        _matching_key(_load_private(entry["private_key"]), public)
        if public.public_numbers() in (signing_public.public_numbers(), tls_public.public_numbers()):
            raise ValueError("mTLS, encryption and signing keys must be distinct")


def encrypt_response(note, request_id, site, recipient, store):
    signing_cert, signing_public, signing_id = _validate(_required("PPRL_E2EE_SIGNING_CERT_FILE").read_bytes(), site, "signing", store)
    signing_private = _load_private(_required("PPRL_E2EE_SIGNING_KEY_FILE"))
    _matching_key(signing_private, signing_public)
    if signing_public.public_numbers() == _tls_public(site).public_numbers():
        raise ValueError("mTLS and signing keys must be distinct")
    # Ensure the sender's independently verified certificate is available to peers.
    published = broker_client.application_certificate(site, site, "signing", signing_id)
    _, _, published_id = _validate(published, site, "signing", store)
    if published_id != signing_id:
        raise ValueError("Published signing certificate does not match local identity")
    recipient_pem = broker_client.application_certificate(site, recipient, "encryption")
    recipient_cert, recipient_public, recipient_id = _validate(recipient_pem, recipient, "encryption", store)
    store.checkpoint_certificate(recipient, "encryption", recipient_id, recipient_cert.not_valid_before_utc)
    return signed_envelope.encrypt_and_sign(note, request_id, site, recipient, signing_id, recipient_id,
                                            recipient_public, signing_private)


def decrypt_response(envelope, request_id, sender, site, store):
    if store is None:
        raise ValueError("Secure delivery requires persistent local storage")
    body = SignedEnvelope.model_validate(envelope).model_dump()
    patient_id = store.outgoing_request_binding(site, request_id, sender)
    signing_pem = broker_client.application_certificate(site, sender, "signing", body["sender_signing_key_id"])
    _, signing_public, signing_id = _validate(signing_pem, sender, "signing", store)
    if signing_id != body["sender_signing_key_id"]:
        raise ValueError("Signing certificate identifier mismatch")
    keyring = json.loads(_required("PPRL_E2EE_ENCRYPTION_KEYRING_FILE").read_text(encoding="utf-8"))
    entry = keyring[body["recipient_encryption_key_id"]]
    _, recipient_public, recipient_id = _validate(Path(entry["certificate"]).read_bytes(), site, "encryption", store)
    if recipient_id != body["recipient_encryption_key_id"]:
        raise ValueError("Encryption certificate identifier mismatch")
    private = _load_private(entry["private_key"])
    _matching_key(private, recipient_public)
    _, local_signing_public, _ = _validate(_required("PPRL_E2EE_SIGNING_CERT_FILE").read_bytes(), site, "signing", store)
    if recipient_public.public_numbers() in (local_signing_public.public_numbers(), _tls_public(site).public_numbers()):
        raise ValueError("mTLS, encryption and signing keys must be distinct")
    plaintext = signed_envelope.verify_and_decrypt(body, request_id, sender, site, signing_id, recipient_id,
                                                    signing_public, private)
    return plaintext, patient_id, signed_envelope.envelope_digest(body), body["message_id"], signing_pem
