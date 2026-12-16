"""Hospital note storage and acknowledgement ordering."""
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from app import main
from src.hospital import information_crypto
from src.hospital.database import HospitalStorageError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


class InformationLocalTests(unittest.TestCase):
    def test_outgoing_list_reports_unavailable_response_store(self):
        class UnavailableStore:
            def information_history(self, *args, **kwargs):
                raise HospitalStorageError("offline")
        result = {"incoming": [], "outgoing": [{"id": str(uuid.uuid4()), "recipients": []}], "deliveries": []}
        with tempfile.TemporaryDirectory() as tmp, patch.object(main, "RUNTIME", Path(tmp)), \
                patch.dict("os.environ", {"HOSPITAL_ID": "1"}), \
                patch.object(main.app.state, "hospital_store", UnavailableStore(), create=True), \
                patch.object(main.broker_client, "information_request", return_value=result):
            with self.assertRaises(HTTPException) as error:
                main.information_requests()
            self.assertEqual(error.exception.status_code, 503)

    def test_outgoing_list_labels_a_verified_response(self):
        request_id = str(uuid.uuid4())
        class Store:
            def information_history(self, site, direction, **kwargs):
                return {"items": [{"peer_site": "2", "sender_authentication": "signed_verified",
                                   "payload": {"note": "verified synthetic"}}]}
        with tempfile.TemporaryDirectory() as tmp, patch.object(main, "RUNTIME", Path(tmp)), \
                patch.dict("os.environ", {"HOSPITAL_ID": "1"}), \
                patch.object(main.app.state, "hospital_store", Store(), create=True):
            main.save_information(main.information_file("received", request_id, "2"), {"note": "modified runtime file"})
            result = {"incoming": [], "outgoing": [{"id": request_id,
                "recipients": [{"site_id": "2", "status": "waiting"}]}], "deliveries": []}
            with patch.object(main.broker_client, "information_request", return_value=result):
                recipient = main.information_requests()["outgoing"][0]["recipients"][0]
            self.assertEqual(recipient["sender_authentication"], "signed_verified")
            self.assertEqual(recipient["note"], "verified synthetic")
            detail = {"direction": "outgoing", "recipients": [{"site_id": "2", "status": "waiting"}]}
            with patch.object(main.broker_client, "information_request", return_value=detail):
                recipient = main.information_detail(uuid.UUID(request_id))["recipients"][0]
            self.assertEqual(recipient["response"]["note"], "verified synthetic")

    def test_save_before_ack_and_retry_outbox(self):
        request_id = str(uuid.uuid4())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "tls"
            for site in ("1", "2"):
                key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
                bundle = root / f"hospital{site}"
                (bundle / "peers").mkdir(parents=True, exist_ok=True)
                (bundle / "encryption.key").write_bytes(key.private_bytes(serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
                for sender in ("1", "2"):
                    peer_dir = root / f"hospital{sender}" / "peers"
                    peer_dir.mkdir(parents=True, exist_ok=True)
                    (peer_dir / f"hospital{site}.pub").write_bytes(key.public_key().public_bytes(
                        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
            runtime = Path(tmp) / "runtime"
            environment = {"HOSPITAL_ID": "1", "PPRL_TLS_DIR": str(root)}
            with patch.object(main, "RUNTIME", runtime), patch.dict("os.environ", environment):
                envelope = information_crypto.encrypt_note("private note", request_id, "2", "1")
                delivery = {"request_id": request_id, "site_id": "2", "patient_id": "local", **envelope}
                self.assertEqual(information_crypto.decrypt_note(envelope, request_id, "2", "1"), "private note")
                large_note = "clinical observation\n" * 1000
                large_envelope = information_crypto.encrypt_note(large_note, request_id, "2", "1")
                self.assertEqual(information_crypto.decrypt_note(large_envelope, request_id, "2", "1"), large_note)
                with self.assertRaises(ValueError):
                    information_crypto.decrypt_note(large_envelope, str(uuid.uuid4()), "2", "1")
                tampered = {**envelope, "ciphertext": envelope["ciphertext"][:-2] + "AA"}
                with self.assertRaises(ValueError):
                    information_crypto.decrypt_note(tampered, request_id, "2", "1")

                def broker(site, method, suffix, body=None):
                    if method == "GET":
                        return {"incoming": [], "outgoing": [{"id": request_id, "recipients": [{"site_id": "2", "status": "waiting"}]}], "deliveries": [delivery]}
                    path = main.information_file("received", request_id, "2")
                    self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["note"], "private note")
                    raise HTTPException(503, "temporary outage")
                with patch.object(main.broker_client, "information_request", side_effect=broker):
                    result = main.information_requests()
                self.assertEqual(result["outgoing"][0]["recipients"][0]["note"], "private note")
                self.assertEqual(result["outgoing"][0]["recipients"][0]["sender_authentication"], "unverified_or_legacy")
                outbox = main.information_file("outbox", request_id, "1")
                main.save_information(outbox, {"request_id": request_id, "envelope": envelope})
                with patch.object(main.broker_client, "information_request", return_value={"status": "pending"}):
                    main.retry_information_responses()
                self.assertTrue(outbox.exists())
                with patch.object(main.broker_client, "information_request", return_value={"status": "received"}):
                    main.retry_information_responses()
                self.assertFalse(outbox.exists())


if __name__ == "__main__":
    unittest.main()
