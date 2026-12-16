"""Approve synthetic demo public certificates through the operator API.

This is an administrator action for the local demo only. It never uploads a
private key or a plaintext service credential. Existing revoked certificates
are not re-enabled, and existing hospital credentials are not changed.
"""
import argparse
import hashlib
import json
from pathlib import Path
import ssl
from urllib.parse import urlparse

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes


def env_value(path, name):
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip() == name:
            return value.strip().strip('"').strip("'")
    raise ValueError(f"Missing {name} in {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operator-url", default="https://localhost:9443")
    parser.add_argument("--cert-dir", type=Path, default=Path("certs/unified"))
    parser.add_argument("--admin-env", type=Path, default=Path(".env.admin"))
    args = parser.parse_args()
    if urlparse(args.operator_url).scheme != "https":
        parser.error("The operator URL must use HTTPS")
    token = env_value(args.admin_env, "BROKER_ADMIN_TOKEN")
    context = ssl.create_default_context(cafile=str(args.cert_dir / "ca/ca.crt"))
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(base_url=args.operator_url, headers=headers, verify=context, trust_env=False, timeout=30) as client:
        listing = client.get("/api/v1/admin/hospitals")
        listing.raise_for_status()
        hospitals = {item["id"]: item for item in listing.json()["items"]}
        for site in (1, 2, 3):
            sid = str(site)
            if sid not in hospitals:
                raw = env_value(f".env.local-hospital{site}", "PPRL_BROKER_CREDENTIALS")
                credential = json.loads(raw)[sid]
                response = client.post("/api/v1/admin/hospitals", json={"id": sid,
                    "name": f"Synthetic hospital {sid}",
                    "credential_hash": hashlib.sha256(credential.encode()).hexdigest()})
                response.raise_for_status()
            elif hospitals[sid]["status"] != "active":
                raise ValueError(f"Hospital {sid} is disabled; an administrator must review it")
            bundle = args.cert_dir / f"hospital{site}"
            for purpose, filename in ((None, "client.crt"), ("encryption", "application-encryption.crt"),
                                      ("signing", "application-signing.crt")):
                pem = (bundle / filename).read_text(encoding="ascii")
                fingerprint = x509.load_pem_x509_certificate(pem.encode()).fingerprint(hashes.SHA256()).hex()
                suffix = "certificates" if purpose is None else "application-certificates"
                path = f"/api/v1/admin/hospitals/{sid}/{suffix}"
                response = client.get(path)
                response.raise_for_status()
                previous = next((entry for entry in response.json()["items"] if entry["fingerprint"] == fingerprint), None)
                if previous:
                    if previous["status"] != "active" or (purpose and not previous["is_current"]):
                        raise ValueError(f"Hospital {sid} {filename} is revoked or no longer current")
                    continue
                body = {"certificate_pem": pem}
                if purpose:
                    body["purpose"] = purpose
                response = client.post(path, json=body)
                response.raise_for_status()
            print(f"Hospital {sid}: mTLS, encryption and signing public certificates approved.")


if __name__ == "__main__":
    main()
