"""Prepare synthetic files for the actual standalone adapter Compose example."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python tests/prepare_standalone_integration.py EMPTY_DIRECTORY")
    root = Path(sys.argv[1]).resolve()
    subprocess.run([sys.executable, "tests/prepare_integration_credentials.py", str(root)], check=True)
    secrets = root / "adapter-secrets"
    secrets.mkdir()
    shutil.copyfile(root / "adapter-token", secrets / "adapter-token")
    (secrets / "linkage-key").write_text("aa" * 32, encoding="ascii")
    bundle = root / "hospital1"
    tls_bundle = root / "adapter-tls" / "hospital1"
    tls_bundle.mkdir(parents=True)
    for name in ("ca.crt", "client.crt", "client.key"):
        shutil.copyfile(bundle / name, tls_bundle / name)
    for source, target in (("application-ca.crt", "application-ca.crt"),
                           ("application.crl", "application.crl"),
                           ("application-signing.crt", "signing.crt"), ("signing.key", "signing.key"),
                           ("application-encryption.crt", "encryption.crt"), ("encryption.key", "encryption.key")):
        shutil.copyfile(bundle / source, secrets / target)
    cert = x509.load_pem_x509_certificate((secrets / "encryption.crt").read_bytes())
    fingerprint = cert.fingerprint(hashes.SHA256()).hex()
    (secrets / "encryption-keyring.json").write_text(json.dumps({fingerprint: {
        "certificate": "/run/pprl-secrets/encryption.crt", "private_key": "/run/pprl-secrets/encryption.key"}}))
    (root / "adapter.env").write_text(
        'HOSPITAL_ID=1\nPPRL_BROKER_URL=https://proxy:8443\n'
        'PPRL_BROKER_CREDENTIALS={"1":"hospital-1-test"}\n'
        'PPRL_TOKEN_VERSION=v7\nPPRL_KEY_ID=pprl-linkage-2026-01\n'
        'PPRL_E2EE_MODE=secured\nHOSPITAL_DATABASE_URL=sqlite:////app/runtime/hospital.db\n', encoding="utf-8")


if __name__ == "__main__":
    main()
