"""Submit the repository synthetic dataset to a disposable adapter test stack."""
import hashlib
import json
import os
from pathlib import Path
import ssl
import time

import httpx


def main():
    certs = Path(os.environ["REGISTRY_TEST_CERTS"])
    context = ssl.create_default_context(cafile=str(certs / "ca" / "ca.crt"))
    admin = {"Authorization": "Bearer admin-test"}
    token = {"Authorization": "Bearer " + "a" * 40}
    with httpx.Client(base_url="https://127.0.0.1:29443", verify=context, trust_env=False) as operator:
        for site in (1, 2, 3):
            body = {"id": str(site), "name": f"Synthetic hospital {site}",
                    "credential_hash": hashlib.sha256(f"hospital-{site}-test".encode()).hexdigest()}
            registered = operator.post("/api/v1/admin/hospitals", headers=admin, json=body)
            if registered.status_code != 409:
                registered.raise_for_status()
            pem = (certs / f"hospital{site}" / "client.crt").read_text()
            registered = operator.post(f"/api/v1/admin/hospitals/{site}/certificates", headers=admin,
                                       json={"certificate_pem": pem})
            if registered.status_code != 409:
                registered.raise_for_status()
    for site in (1, 2, 3):
        with httpx.Client(base_url=f"http://127.0.0.1:{28510 + site}", headers=token,
                          trust_env=False, timeout=60) as client:
            source = Path(f"backend/dataset/hospital{site}.csv")
            with source.open("rb") as handle:
                response = client.post("/api/jobs", files={"files": (source.name, handle, "text/csv")})
            response.raise_for_status()
            job_id = response.json()["job_id"]
            for _ in range(300):
                response = client.get(f"/api/jobs/{job_id}")
                response.raise_for_status()
                status = response.json()["status"]
                if status in {"success", "failure", "partial_success", "awaiting_review"}:
                    break
                time.sleep(1)
            blanked = 0
            if status == "awaiting_review":
                base = f"/api/jobs/{job_id}/files/001"
                decisions, offset = [], 0
                while True:
                    review = client.get(base + "/consolidation-conflicts", params={"offset": offset, "limit": 100})
                    review.raise_for_status()
                    page = review.json()
                    decisions.extend({"local_patient_id": patient["local_patient_id"], "field": field["field"], "value": ""}
                                     for patient in page["patients"] for field in patient["fields"])
                    offset += len(page["patients"])
                    if offset >= page["total"]:
                        break
                blanked = len(decisions)
                response = client.post(base + "/consolidation-resolutions",
                                       json={"revision": page["revision"], "decisions": decisions})
                response.raise_for_status()
                for _ in range(300):
                    status = client.get(f"/api/jobs/{job_id}").json()["status"]
                    if status != "processing":
                        break
                    time.sleep(1)
            if status != "success":
                raise RuntimeError(f"Hospital {site} input did not complete: {status}")
            response = client.post(f"/api/jobs/{job_id}/files/001/broker-submission")
            response.raise_for_status()
            for _ in range(600):
                response = client.get(f"/api/jobs/{job_id}/files/001/broker-results")
                response.raise_for_status()
                delivery = response.json()["delivery"]
                if delivery["status"] in {"processed", "failed"}:
                    break
                time.sleep(1)
            if delivery["status"] != "processed":
                raise RuntimeError(f"Hospital {site} delivery did not complete: {delivery['status']}")
            print(json.dumps({"hospital": site, "delivery": "processed", "review_fields_blanked": blanked}), flush=True)


if __name__ == "__main__":
    main()
