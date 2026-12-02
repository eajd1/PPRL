"""Hospital note storage and acknowledgement ordering."""
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from app import main


class InformationLocalTests(unittest.TestCase):
    def test_save_before_ack_and_retry_outbox(self):
        request_id = str(uuid.uuid4())
        delivery = {"request_id": request_id, "site_id": "2", "patient_id": "local", "note": "private note"}
        with tempfile.TemporaryDirectory() as tmp, patch.object(main, "RUNTIME", Path(tmp)), patch.dict("os.environ", {"HOSPITAL_ID": "1"}):
            def broker(site, method, suffix, body=None):
                if method == "GET":
                    return {"incoming": [], "outgoing": [{"id": request_id, "recipients": [{"site_id": "2", "status": "waiting"}]}], "deliveries": [delivery]}
                path = main.information_file("received", request_id, "2")
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), delivery)
                raise HTTPException(503, "temporary outage")
            with patch.object(main.broker_client, "information_request", side_effect=broker):
                result = main.information_requests()
            self.assertEqual(result["outgoing"][0]["recipients"][0]["note"], "private note")
            outbox = main.information_file("outbox", request_id, "1")
            main.save_information(outbox, {"request_id": request_id, "note": "retry me"})
            with patch.object(main.broker_client, "information_request", return_value={"status": "pending"}):
                main.retry_information_responses()
            self.assertTrue(outbox.exists())
            with patch.object(main.broker_client, "information_request", return_value={"status": "received"}):
                main.retry_information_responses()
            self.assertFalse(outbox.exists())


if __name__ == "__main__":
    unittest.main()
