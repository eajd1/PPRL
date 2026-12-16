"""Administrator-controlled hospital and certificate registration.

Identity and CSR verification must be performed out of band before this tool
is used. No private key or plaintext hospital service credential is uploaded.
"""
import argparse
import json
import re
import ssl
from pathlib import Path
from urllib.parse import urlparse

import httpx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operator-url", required=True)
    parser.add_argument("--ca", required=True, type=Path)
    parser.add_argument("--admin-token-file", required=True, type=Path)
    parser.add_argument("--hospital-id", required=True)
    parser.add_argument("--certificate", required=True, type=Path)
    parser.add_argument("--hospital-name")
    parser.add_argument("--credential-hash-file", type=Path)
    parser.add_argument("--existing-hospital", action="store_true")
    args = parser.parse_args()
    if urlparse(args.operator_url).scheme != "https":
        parser.error("The operator URL must use HTTPS")
    if not re.fullmatch(r"[0-9]{1,120}", args.hospital_id):
        parser.error("Hospital ID must contain only digits")
    if not args.existing_hospital and (not args.hospital_name or not args.credential_hash_file):
        parser.error("A new hospital requires --hospital-name and --credential-hash-file")
    token = args.admin_token_file.read_text(encoding="utf-8").strip()
    if not token:
        parser.error("Administrator token file is empty")
    headers = {"Authorization": f"Bearer {token}"}
    context = ssl.create_default_context(cafile=str(args.ca))
    with httpx.Client(base_url=args.operator_url.rstrip("/"), verify=context, trust_env=False, timeout=30) as client:
        if not args.existing_hospital:
            credential_hash = args.credential_hash_file.read_text(encoding="utf-8").strip()
            if not re.fullmatch(r"[0-9a-f]{64}", credential_hash):
                parser.error("Credential hash must be lowercase SHA-256 hexadecimal")
            response = client.post("/api/v1/admin/hospitals", headers=headers, json={
                "id": args.hospital_id, "name": args.hospital_name, "credential_hash": credential_hash})
            response.raise_for_status()
        pem = args.certificate.read_text(encoding="utf-8")
        response = client.post(f"/api/v1/admin/hospitals/{args.hospital_id}/certificates",
                               headers=headers, json={"certificate_pem": pem})
        response.raise_for_status()
        print(json.dumps(response.json(), indent=2))


if __name__ == "__main__":
    main()
