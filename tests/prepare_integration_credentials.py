"""Create disposable synthetic credentials for the isolated integration stack."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from generate_certificates import generate
from issue_application_certificate import issue
from issue_application_crl import issue_crl
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python tests/prepare_integration_credentials.py EMPTY_OUTPUT_DIRECTORY")
    root = Path(sys.argv[1]).resolve()
    if root.exists() and any(root.iterdir()):
        raise SystemExit("Refusing to overwrite existing test credentials")
    generate(root, ["proxy", "broker-proxy", "localhost", "127.0.0.1"])
    (root / "adapter-token").write_text("a" * 40, encoding="ascii")
    password_hash = subprocess.run(["openssl", "passwd", "-apr1", "-stdin"],
        input="synthetic-password\n", text=True, capture_output=True, check=True).stdout.strip()
    (root / "users.htpasswd").write_text(f"demo:{password_hash}\n", encoding="ascii")
    credentials = [{"sha256": hashlib.sha256((char * 40).encode()).hexdigest(), "scopes": scopes}
                   for char, scopes in (("a", ["read", "write"]), ("b", ["read"]))]
    (root / "adapter-credentials.json").write_text(json.dumps(credentials), encoding="utf-8")
    peers = {f"hospital{site}": {"public_key": (root / f"hospital{site}" / "encryption.pub").read_text()}
             for site in (1, 2, 3)}
    for site in (1, 2, 3):
        (root / f"hospital{site}" / "keys.json").write_text(json.dumps(peers), encoding="utf-8")
    ca_pem = (root / "ca" / "ca.crt").read_bytes()
    ca_key = (root / "ca" / "ca.key").read_bytes()
    crl = issue_crl(ca_pem, ca_key, 1, [])
    for site in (1, 2, 3):
        bundle = root / f"hospital{site}"
        encryption_key = serialization.load_pem_private_key((bundle / "encryption.key").read_bytes(), password=None)
        signing_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        (bundle / "signing.key").write_bytes(signing_key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"synthetic hospital {site}")])
        for purpose, key in (("encryption", encryption_key), ("signing", signing_key)):
            csr = x509.CertificateSigningRequestBuilder().subject_name(subject).sign(key, hashes.SHA256())
            cert = issue(csr.public_bytes(serialization.Encoding.PEM), ca_pem, ca_key, str(site), purpose)
            (bundle / f"application-{purpose}.crt").write_bytes(cert)
        cert = x509.load_pem_x509_certificate((bundle / "application-encryption.crt").read_bytes())
        fingerprint = cert.fingerprint(hashes.SHA256()).hex()
        keyring = {fingerprint: {"certificate": f"/run/hospital-tls/hospital{site}/application-encryption.crt",
                                 "private_key": f"/run/hospital-tls/hospital{site}/encryption.key"}}
        (bundle / "keyring.json").write_text(json.dumps(keyring), encoding="utf-8")
        (bundle / "application-ca.crt").write_bytes(ca_pem)
        (bundle / "application.crl").write_bytes(crl)


if __name__ == "__main__":
    main()
