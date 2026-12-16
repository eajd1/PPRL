import uuid
from datetime import datetime, timedelta, timezone

import pytest
from src.hospital.database import HospitalStore, SignedResponseEvidence


def test_encryption_certificate_rollback_checkpoint_survives_restart(tmp_path):
    url = "sqlite:///" + str(tmp_path / "certificate-checkpoint.db")
    issued = datetime.now(timezone.utc).replace(microsecond=0)
    store = HospitalStore(url, hospital_id="1")
    store.checkpoint_certificate("2", "encryption", "a" * 64, issued)
    store.checkpoint_certificate("2", "encryption", "b" * 64, issued + timedelta(seconds=1))
    store.close()
    store = HospitalStore(url, hospital_id="1")
    store.checkpoint_certificate("2", "encryption", "b" * 64, issued + timedelta(seconds=1))
    with pytest.raises(ValueError, match="rollback"):
        store.checkpoint_certificate("2", "encryption", "a" * 64, issued)
    with pytest.raises(ValueError, match="ambiguous"):
        store.checkpoint_certificate("2", "encryption", "c" * 64, issued + timedelta(seconds=1))
    store.close()


def test_verified_response_replay_state_survives_restart(tmp_path):
    url = "sqlite:///" + str(tmp_path / "hospital.db")
    request_id, message_id = str(uuid.uuid4()), uuid.uuid4().hex
    data = dict(site="1", sender="2", request_id=request_id, patient_id="synthetic-1",
                message_id=message_id, envelope_digest="a" * 64, payload={"note": "synthetic"},
                envelope={"ciphertext": "synthetic-encrypted"}, signing_certificate_pem="synthetic-public-cert")
    store = HospitalStore(url, hospital_id="1")
    store.save_outgoing_request_binding("1", request_id, "synthetic-1", ["2"])
    saved = store.save_verified_response(**data)
    assert not saved["duplicate"]
    store.close()
    store = HospitalStore(url, hospital_id="1")
    duplicate = store.save_verified_response(**data)
    assert duplicate == {"response_id": saved["response_id"], "duplicate": True}
    with store.transaction() as db:
        evidence = db.get(SignedResponseEvidence, message_id)
        assert evidence.envelope == data["envelope"]
        assert evidence.signing_certificate_pem == data["signing_certificate_pem"]
    for change in ({"envelope_digest": "b" * 64}, {"request_id": str(uuid.uuid4())},
                   {"sender": "3"}, {"patient_id": "other"}, {"payload": {"note": "changed"}},
                   {"message_id": uuid.uuid4().hex}, {"envelope": {"ciphertext": "modified"}},
                   {"signing_certificate_pem": "other"}):
        with pytest.raises(ValueError):
            store.save_verified_response(**{**data, **change})
    assert store.information_history("1", "received")["total"] == 1
    assert store.information_history("1", "received")["items"][0]["sender_authentication"] == "signed_verified"
    store.save_information_response("1", "received", str(uuid.uuid4()), "2", "synthetic-1",
                                    {"note": "legacy synthetic"}, "received")
    history = store.information_history("1", "received")["items"]
    assert {item["sender_authentication"] for item in history} == {"signed_verified", "unverified_or_legacy"}
    store.close()
