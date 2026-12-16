"""Offline demo CA issuance of a single hospital application certificate.

The operator must independently verify the hospital identity, CSR and purpose.
This tool never sends the CA key or performs broker registration. Its private
OID arc defaults to a demonstration value and must be configured to an
organisational allocation for real deployment.
"""
import argparse
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from src.certificate_profiles import (ENCRYPTION_EKU, SIGNING_EKU, ENCRYPTION_POLICY,
                                               SIGNING_POLICY, HOSPITAL_URI_PREFIX)


def issue(csr_pem, ca_pem, ca_key_pem, hospital_id, purpose, days=30):
    if not re.fullmatch(r"[0-9]{1,120}", hospital_id) or purpose not in {"encryption", "signing"}:
        raise ValueError("Invalid verified hospital identity or certificate purpose")
    if not 1 <= days <= 90:
        raise ValueError("Validity must be between 1 and 90 days")
    csr = x509.load_pem_x509_csr(csr_pem)
    if not csr.is_signature_valid:
        raise ValueError("Invalid CSR signature")
    public_key = csr.public_key()
    if not isinstance(public_key, rsa.RSAPublicKey) or not 3072 <= public_key.key_size <= 8192:
        raise ValueError("Application key must be RSA 3072 to 8192 bits")
    ca = x509.load_pem_x509_certificate(ca_pem)
    ca_key = serialization.load_pem_private_key(ca_key_pem, password=None)
    if (not isinstance(ca_key, rsa.RSAPrivateKey) or not isinstance(ca.public_key(), rsa.RSAPublicKey)
            or ca_key.public_key().public_numbers() != ca.public_key().public_numbers()):
        raise ValueError("CA key does not match CA certificate")
    if public_key.public_numbers() == ca_key.public_key().public_numbers():
        raise ValueError("The application public key must differ from the CA key")
    ca_constraints = ca.extensions.get_extension_for_class(x509.BasicConstraints).value
    ca_usage = ca.extensions.get_extension_for_class(x509.KeyUsage).value
    now = datetime.now(timezone.utc)
    expiry = now + timedelta(days=days)
    if not ca_constraints.ca or not ca_usage.key_cert_sign or not ca.not_valid_before_utc <= now < expiry <= ca.not_valid_after_utc:
        raise ValueError("CA cannot issue a certificate for this validity period")
    encryption = purpose == "encryption"
    eku = ENCRYPTION_EKU if encryption else SIGNING_EKU
    policy = ENCRYPTION_POLICY if encryption else SIGNING_POLICY
    cert = (x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"PPRL hospital {hospital_id} {purpose}")]))
        .issuer_name(ca.subject).public_key(public_key).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1)).not_valid_after(expiry)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=not encryption, content_commitment=False,
            key_encipherment=encryption, data_encipherment=False, key_agreement=False,
            key_cert_sign=False, crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([eku]), critical=True)
        .add_extension(x509.CertificatePolicies([x509.PolicyInformation(policy, None)]), critical=False)
        .add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(HOSPITAL_URI_PREFIX + hospital_id)]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csr", type=Path, required=True)
    parser.add_argument("--ca-certificate", type=Path, required=True)
    parser.add_argument("--ca-key", type=Path, required=True)
    parser.add_argument("--hospital-id", required=True)
    parser.add_argument("--purpose", choices=("encryption", "signing"), required=True)
    parser.add_argument("--identity-verified", action="store_true", required=True,
                        help="Confirm the CA operator independently verified the identity and purpose")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = issue(args.csr.read_bytes(), args.ca_certificate.read_bytes(), args.ca_key.read_bytes(),
                   args.hospital_id, args.purpose, args.days)
    with args.output.open("xb") as output:
        output.write(result)
    print("Application certificate issued; private keys were not included.")


if __name__ == "__main__":
    main()
