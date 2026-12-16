"""Strict public schema for versioned signed clinical envelopes."""
from pydantic import BaseModel, ConfigDict, Field


class SignedEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: str = Field(pattern=r"^pprl-signed-envelope-v1$")
    message_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    request_id: str = Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
    sender_site: str = Field(pattern=r"^[0-9]{1,120}$")
    recipient_site: str = Field(pattern=r"^[0-9]{1,120}$")
    sender_signing_key_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    recipient_encryption_key_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_at: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
    encryption_algorithm: str = Field(pattern=r"^RSA-OAEP-256\+A256GCM$")
    signature_algorithm: str = Field(pattern=r"^RSA-PSS-SHA256$")
    nonce: str = Field(min_length=1, max_length=32)
    encrypted_key: str = Field(min_length=1, max_length=2048)
    ciphertext: str = Field(min_length=1, max_length=180000)
    signature: str = Field(min_length=1, max_length=2048)
