"""Add secured E2EE credentials to existing synthetic demo bundles.

This local-only convenience is for the single-machine demonstration, where the
CA operator and synthetic hospitals share a host. Real hospitals must generate
their keys locally and send only CSRs to an independent CA operator. Existing
keys, certificates and revocation lists are never overwritten by this script.
"""
import argparse
import json
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from issue_application_certificate import issue
from issue_application_crl import issue_crl


def provision(root: Path):
    ca_pem = (root / "ca/ca.crt").read_bytes()
    ca_key = (root / "ca/ca.key").read_bytes()
    names = ("application-ca.crt", "application.crl", "application-encryption.crt",
             "application-signing.crt", "signing.key", "keyring.json")
    for site in (1, 2, 3):
        bundle = root / f"hospital{site}"
        if any((bundle / name).exists() for name in names):
            raise ValueError(f"Hospital {site} already has application credentials; refusing to overwrite")
        if not (bundle / "encryption.key").is_file():
            raise ValueError(f"Hospital {site} is missing its existing encryption key")
    crl = issue_crl(ca_pem, ca_key, 1, [], hours=168)
    for site in (1, 2, 3):
        bundle = root / f"hospital{site}"
        encryption_key = serialization.load_pem_private_key((bundle / "encryption.key").read_bytes(), password=None)
        signing_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        (bundle / "signing.key").write_bytes(signing_key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        (bundle / "signing.key").chmod(0o600)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Synthetic hospital {site}")])
        for purpose, key in (("encryption", encryption_key), ("signing", signing_key)):
            csr = x509.CertificateSigningRequestBuilder().subject_name(subject).sign(key, hashes.SHA256())
            pem = issue(csr.public_bytes(serialization.Encoding.PEM), ca_pem, ca_key, str(site), purpose)
            (bundle / f"application-{purpose}.crt").write_bytes(pem)
        cert = x509.load_pem_x509_certificate((bundle / "application-encryption.crt").read_bytes())
        fingerprint = cert.fingerprint(hashes.SHA256()).hex()
        path = f"/run/hospital-tls/hospital{site}"
        (bundle / "keyring.json").write_text(json.dumps({fingerprint: {
            "certificate": f"{path}/application-encryption.crt", "private_key": f"{path}/encryption.key"}}, indent=2), encoding="utf-8")
        (bundle / "application-ca.crt").write_bytes(ca_pem)
        (bundle / "application.crl").write_bytes(crl)
    print("Prepared three synthetic application-key bundles; no existing credentials were overwritten.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cert-dir", type=Path, default=Path("certs/unified"))
    provision(parser.parse_args().cert_dir)
