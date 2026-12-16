"""End-to-end encryption for hospital information notes."""
from __future__ import annotations

import base64
import json
import os
import re
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag

ALGORITHM = "RSA-OAEP-256+A256GCM"
MAX_RESPONSE_BYTES = 128 * 1024


def _b64(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _unb64(value: str, maximum: int) -> bytes:
    if not isinstance(value, str) or len(value) > maximum * 2:
        raise ValueError("Invalid encrypted note")
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise ValueError("Invalid encrypted note") from None
    if len(decoded) > maximum:
        raise ValueError("Invalid encrypted note")
    return decoded


def _site(value: str) -> str:
    if not re.fullmatch(r"[0-9]+", str(value)):
        raise ValueError("Invalid hospital identity")
    return str(value)


def _aad(request_id: str, sender_site: str, requester_site: str) -> bytes:
    return json.dumps({"request_id": request_id, "sender_site": _site(sender_site),
                       "requester_site": _site(requester_site)}, sort_keys=True,
                      separators=(",", ":")).encode("ascii")


def encrypt_note(note: str, request_id: str, sender_site: str, requester_site: str) -> dict:
    if len(note.encode("utf-8")) > MAX_RESPONSE_BYTES:
        raise ValueError("Selected information exceeds the response size limit")
    root = Path(os.environ.get("PPRL_TLS_DIR", "/run/hospital-tls"))
    public_config = os.environ.get("PPRL_E2EE_PUBLIC_KEYS_FILE")
    if public_config:
        try:
            entries = json.loads(Path(public_config).read_text(encoding="utf-8"))
            pem = entries[f"hospital{_site(requester_site)}"]["public_key"]
            public_key = serialization.load_pem_public_key(pem.encode("utf-8"))
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            raise ValueError("Recipient encryption key is missing or invalid") from None
    else:
        public_path = root / f"hospital{_site(sender_site)}" / "peers" / f"hospital{_site(requester_site)}.pub"
        public_key = serialization.load_pem_public_key(public_path.read_bytes())
    if not isinstance(public_key, rsa.RSAPublicKey) or public_key.key_size < 3072:
        raise ValueError("Recipient encryption key is invalid")
    content_key = AESGCM.generate_key(bit_length=256)
    nonce = os.urandom(12)
    ciphertext = AESGCM(content_key).encrypt(nonce, note.encode("utf-8"),
                                             _aad(request_id, sender_site, requester_site))
    encrypted_key = public_key.encrypt(content_key, padding.OAEP(
        mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    return {"algorithm": ALGORITHM, "encrypted_key": _b64(encrypted_key),
            "nonce": _b64(nonce), "ciphertext": _b64(ciphertext)}


def decrypt_note(envelope: dict, request_id: str, sender_site: str, requester_site: str) -> str:
    if envelope.get("algorithm") != ALGORITHM:
        raise ValueError("Unsupported encrypted note algorithm")
    root = Path(os.environ.get("PPRL_TLS_DIR", "/run/hospital-tls"))
    private_path = Path(os.environ.get("PPRL_E2EE_PRIVATE_KEY_FILE") or
                        root / f"hospital{_site(requester_site)}" / "encryption.key")
    private_key = serialization.load_pem_private_key(private_path.read_bytes(), password=None)
    if not isinstance(private_key, rsa.RSAPrivateKey) or private_key.key_size < 3072:
        raise ValueError("Hospital encryption key is invalid")
    content_key = private_key.decrypt(_unb64(envelope.get("encrypted_key"), 512), padding.OAEP(
        mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    try:
        plaintext = AESGCM(content_key).decrypt(_unb64(envelope.get("nonce"), 12),
            _unb64(envelope.get("ciphertext"), MAX_RESPONSE_BYTES + 16), _aad(request_id, sender_site, requester_site))
    except InvalidTag:
        raise ValueError("Encrypted note authentication failed") from None
    note = plaintext.decode("utf-8")
    if not note or len(note.encode("utf-8")) > MAX_RESPONSE_BYTES:
        raise ValueError("Decrypted note is invalid")
    return note
