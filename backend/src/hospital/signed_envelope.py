"""Versioned signed-envelope primitives used by secured delivery.

Callers MUST validate certificate chains, purpose, identity and revocation
before passing public keys here. This module does not establish key trust or
provide replay protection.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid
from datetime import datetime, timezone

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import ValidationError

from .information_crypto import MAX_RESPONSE_BYTES
from ..envelope_schema import SignedEnvelope

VERSION = "pprl-signed-envelope-v1"
ENC_ALGORITHM = "RSA-OAEP-256+A256GCM"
SIGN_ALGORITHM = "RSA-PSS-SHA256"


def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def envelope_digest(envelope):
    try:
        body = SignedEnvelope.model_validate(envelope).model_dump()
    except ValidationError:
        raise ValueError("Invalid signed envelope") from None
    return hashlib.sha256(_canonical(body)).hexdigest()


def _decode(value: str, maximum: int) -> bytes:
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise ValueError("Invalid envelope encoding") from None
    if len(raw) > maximum or base64.b64encode(raw).decode("ascii") != value:
        raise ValueError("Invalid envelope encoding")
    return raw


def _public(key):
    if not isinstance(key, rsa.RSAPublicKey) or not 3072 <= key.key_size <= 8192:
        raise ValueError("Unsupported RSA public key")


def _private(key):
    if not isinstance(key, rsa.RSAPrivateKey) or not 3072 <= key.key_size <= 8192:
        raise ValueError("Unsupported RSA private key")


def _metadata(body):
    return {key: body[key] for key in ("version", "message_id", "request_id", "sender_site", "recipient_site",
        "sender_signing_key_id", "recipient_encryption_key_id", "created_at", "encryption_algorithm", "signature_algorithm")}


def encrypt_and_sign(note, request_id, sender_site, recipient_site, sender_key_id, recipient_key_id,
                     recipient_public_key, signing_private_key):
    _public(recipient_public_key)
    _private(signing_private_key)
    if recipient_public_key.public_numbers() == signing_private_key.public_key().public_numbers():
        raise ValueError("Encryption and signing keys must be distinct")
    raw = note.encode("utf-8")
    if not raw or len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("Invalid clinical response size")
    header = {"version": VERSION, "message_id": uuid.uuid4().hex, "request_id": str(uuid.UUID(str(request_id))),
              "sender_site": str(sender_site), "recipient_site": str(recipient_site),
              "sender_signing_key_id": sender_key_id, "recipient_encryption_key_id": recipient_key_id,
              "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "encryption_algorithm": ENC_ALGORITHM, "signature_algorithm": SIGN_ALGORITHM}
    nonce, key = os.urandom(12), AESGCM.generate_key(bit_length=256)
    ciphertext = AESGCM(key).encrypt(nonce, raw, _canonical(header))
    wrapped = recipient_public_key.encrypt(key, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                                                           algorithm=hashes.SHA256(), label=None))
    unsigned = {**header, "nonce": base64.b64encode(nonce).decode("ascii"),
                "encrypted_key": base64.b64encode(wrapped).decode("ascii"),
                "ciphertext": base64.b64encode(ciphertext).decode("ascii")}
    signature = signing_private_key.sign(_canonical(unsigned), padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                                         salt_length=32), hashes.SHA256())
    result = {**unsigned, "signature": base64.b64encode(signature).decode("ascii")}
    try:
        SignedEnvelope.model_validate(result)
    except ValidationError:
        raise ValueError("Invalid signed envelope metadata") from None
    return result


def verify_and_decrypt(envelope, request_id, sender_site, recipient_site, sender_key_id,
                       recipient_key_id, signing_public_key, recipient_private_key):
    _public(signing_public_key)
    _private(recipient_private_key)
    if signing_public_key.public_numbers() == recipient_private_key.public_key().public_numbers():
        raise ValueError("Encryption and signing keys must be distinct")
    try:
        body = SignedEnvelope.model_validate(envelope).model_dump()
        datetime.strptime(body["created_at"], "%Y-%m-%dT%H:%M:%SZ")
    except (ValidationError, ValueError):
        raise ValueError("Invalid signed envelope") from None
    if (body["request_id"], body["sender_site"], body["recipient_site"], body["sender_signing_key_id"],
        body["recipient_encryption_key_id"]) != (str(uuid.UUID(str(request_id))), str(sender_site),
            str(recipient_site), sender_key_id, recipient_key_id):
        raise ValueError("Signed envelope identity mismatch")
    signature = _decode(body.pop("signature"), 1024)
    try:
        signing_public_key.verify(signature, _canonical(body), padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                                  salt_length=32), hashes.SHA256())
        key = recipient_private_key.decrypt(_decode(body["encrypted_key"], 1024),
            padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
        plaintext = AESGCM(key).decrypt(_decode(body["nonce"], 12),
            _decode(body["ciphertext"], MAX_RESPONSE_BYTES + 16), _canonical(_metadata(body)))
        if not plaintext or len(plaintext) > MAX_RESPONSE_BYTES:
            raise ValueError("Invalid clinical response size")
        return plaintext.decode("utf-8")
    except (InvalidSignature, InvalidTag, ValueError, UnicodeDecodeError):
        raise ValueError("Signed envelope verification or decryption failed") from None
