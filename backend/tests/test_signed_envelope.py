import copy
import uuid

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from src.hospital.signed_envelope import encrypt_and_sign, verify_and_decrypt


@pytest.fixture(scope="module")
def keys():
    return [rsa.generate_private_key(public_exponent=65537, key_size=3072) for _ in range(3)]


def test_signed_envelope_binds_metadata_and_ciphertext(keys):
    signing, encryption, other = keys
    request = str(uuid.uuid4())
    sender_id, recipient_id = "a" * 64, "b" * 64
    envelope = encrypt_and_sign("synthetic clinical note", request, "1", "2", sender_id,
                                recipient_id, encryption.public_key(), signing)
    args = (request, "1", "2", sender_id, recipient_id, signing.public_key(), encryption)
    assert verify_and_decrypt(envelope, *args) == "synthetic clinical note"
    for field in ("nonce", "encrypted_key", "ciphertext", "signature"):
        altered = copy.deepcopy(envelope)
        altered[field] = ("A" if altered[field][0] != "A" else "B") + altered[field][1:]
        with pytest.raises(ValueError):
            verify_and_decrypt(altered, *args)
    for field, value in (("sender_site", "3"), ("recipient_site", "3"), ("request_id", str(uuid.uuid4())),
                         ("message_id", uuid.uuid4().hex), ("created_at", "2025-01-01T00:00:00Z"),
                         ("sender_signing_key_id", "c" * 64), ("recipient_encryption_key_id", "d" * 64),
                         ("encryption_algorithm", "invalid"), ("signature_algorithm", "invalid")):
        altered = {**envelope, field: value}
        with pytest.raises(ValueError):
            verify_and_decrypt(altered, *args)
    with pytest.raises(ValueError):
        verify_and_decrypt(envelope, request, "1", "2", sender_id, recipient_id, other.public_key(), encryption)
    with pytest.raises(ValueError):
        verify_and_decrypt(envelope, request, "1", "2", sender_id, recipient_id, signing.public_key(), other)
    with pytest.raises(ValueError):
        verify_and_decrypt({k: v for k, v in envelope.items() if k != "signature"}, *args)
    with pytest.raises(ValueError):
        verify_and_decrypt(envelope, str(uuid.uuid4()), "1", "2", sender_id, recipient_id,
                           signing.public_key(), encryption)
    with pytest.raises(ValueError):
        encrypt_and_sign("note", request, "1", "2", sender_id, recipient_id, signing.public_key(), signing)
    weak = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(ValueError):
        encrypt_and_sign("note", request, "1", "2", sender_id, recipient_id, weak.public_key(), signing)
