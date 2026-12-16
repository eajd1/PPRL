"""Issue a full CA-signed application CRL offline; never use broker key storage."""
import argparse
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def issue_crl(ca_pem, ca_key_pem, number, revoked_serials, hours=24):
    if not 0 <= number <= 2147483647 or not 1 <= hours <= 168:
        raise ValueError("Invalid CRL number or validity period")
    ca = x509.load_pem_x509_certificate(ca_pem)
    private = serialization.load_pem_private_key(ca_key_pem, password=None)
    if (not isinstance(private, rsa.RSAPrivateKey) or not isinstance(ca.public_key(), rsa.RSAPublicKey)
            or private.public_key().public_numbers() != ca.public_key().public_numbers()):
        raise ValueError("CA key does not match CA certificate")
    if not ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca or not ca.extensions.get_extension_for_class(x509.KeyUsage).value.crl_sign:
        raise ValueError("Issuer is not authorized to sign CRLs")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    expires = now + timedelta(hours=hours)
    if not ca.not_valid_before_utc <= now < expires <= ca.not_valid_after_utc:
        raise ValueError("CRL validity exceeds issuer validity")
    if not isinstance(revoked_serials, list) or any(not isinstance(s, str) or not re.fullmatch(r"[0-9a-fA-F]{1,40}", s) for s in revoked_serials):
        raise ValueError("Revoked serials must be hexadecimal strings")
    serials = [int(serial, 16) for serial in revoked_serials]
    if any(serial <= 0 for serial in serials) or len(set(serials)) != len(serials):
        raise ValueError("Revoked serials must be positive and unique")
    builder = (x509.CertificateRevocationListBuilder().issuer_name(ca.subject)
        .last_update(now).next_update(expires).add_extension(x509.CRLNumber(number), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(private.public_key()), critical=False))
    for serial in serials:
        builder = builder.add_revoked_certificate(x509.RevokedCertificateBuilder().serial_number(serial)
                                                   .revocation_date(now).build())
    return builder.sign(private, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ca-certificate", type=Path, required=True)
    parser.add_argument("--ca-key", type=Path, required=True)
    parser.add_argument("--number", type=int, required=True, help="CA-maintained monotonically increasing CRL number")
    parser.add_argument("--revoked-serials", type=Path, required=True, help="JSON array of revoked hexadecimal serial strings")
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = issue_crl(args.ca_certificate.read_bytes(), args.ca_key.read_bytes(), args.number,
                       json.loads(args.revoked_serials.read_text(encoding="utf-8")), args.hours)
    with args.output.open("xb") as output:
        output.write(result)
    print("Full application CRL signed; distribute independently to hospitals.")


if __name__ == "__main__":
    main()
