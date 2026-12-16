import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from src.hospital.information_crypto import decrypt_note, encrypt_note


def test_configured_keys_and_invalid_recipient(tmp_path, monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    private = tmp_path / "private.pem"
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    public = key.public_key().public_bytes(serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    peers = tmp_path / "peers.json"
    peers.write_text(json.dumps({"hospital2": {"public_key": public}}))
    monkeypatch.setenv("PPRL_E2EE_PUBLIC_KEYS_FILE", str(peers))
    monkeypatch.setenv("PPRL_E2EE_PRIVATE_KEY_FILE", str(private))
    envelope = encrypt_note("synthetic note", "request-1", "1", "2")
    assert decrypt_note(envelope, "request-1", "1", "2") == "synthetic note"
    with pytest.raises(ValueError, match="missing or invalid"):
        encrypt_note("synthetic note", "request-1", "1", "3")
    peers.write_text(json.dumps({"hospital2": {"public_key": "<<public key>>"}}))
    with pytest.raises(ValueError, match="missing or invalid"):
        encrypt_note("synthetic note", "request-1", "1", "2")
