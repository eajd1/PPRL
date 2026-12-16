"""Renew the synthetic demo's full CRL using its local demo CA.

This tool is only for the single-machine synthetic demonstration. It preserves
the current revoked serials and increases the CRL number; it does not revoke or
unrevoke certificates. Real CA operators need an independent revocation process.
"""
import argparse
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from issue_application_crl import issue_crl


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cert-dir", type=Path, default=Path("certs/unified"))
    args = parser.parse_args()
    root = args.cert_dir
    ca_pem, ca_key = (root / "ca/ca.crt").read_bytes(), (root / "ca/ca.key").read_bytes()
    ca = x509.load_pem_x509_certificate(ca_pem)
    paths = [root / f"hospital{site}/application.crl" for site in (1, 2, 3)]
    crls = [x509.load_pem_x509_crl(path.read_bytes()) for path in paths]
    if len({crl.fingerprint(hashes.SHA256()) for crl in crls}) != 1:
        raise ValueError("Hospital CRLs differ; investigate before renewal")
    previous = crls[0]
    if previous.issuer != ca.subject or not previous.is_signature_valid(ca.public_key()):
        raise ValueError("Current CRL is not signed by the configured demo CA")
    if any(isinstance(ext.value, (x509.DeltaCRLIndicator, x509.IssuingDistributionPoint)) for ext in previous.extensions):
        raise ValueError("Delta and indirect CRLs are not supported")
    number = previous.extensions.get_extension_for_class(x509.CRLNumber).value.crl_number
    serials = [format(item.serial_number, "x") for item in previous]
    updated = issue_crl(ca_pem, ca_key, number + 1, serials, hours=168)
    for path in paths:
        temporary = path.with_suffix(".crl.new")
        temporary.write_bytes(updated)
        temporary.replace(path)
    print(f"Renewed demo CRL number {number + 1} for all three hospitals.")


if __name__ == "__main__":
    main()
