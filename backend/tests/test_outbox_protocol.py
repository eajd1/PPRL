import json
import uuid

from src.hospital import information_crypto
from app import main


def test_secured_mode_does_not_retry_unsigned_pending_response(tmp_path, monkeypatch):
    request_id = str(uuid.uuid4())
    outbox = tmp_path / "information/outbox"
    outbox.mkdir(parents=True)
    path = outbox / f"{request_id}_1.json"
    path.write_text(json.dumps({"request_id": request_id, "envelope": {
        "algorithm": information_crypto.ALGORITHM, "encrypted_key": "YQ==", "nonce": "YQ==", "ciphertext": "YQ=="}}))
    calls = []
    monkeypatch.setattr(main, "RUNTIME", tmp_path)
    monkeypatch.setenv("HOSPITAL_ID", "1")
    monkeypatch.setenv("PPRL_E2EE_MODE", "secured")
    monkeypatch.setattr(main.broker_client, "information_request", lambda *args: calls.append(args))
    main.retry_information_responses()
    assert calls == [] and path.exists()
